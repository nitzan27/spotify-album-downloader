"""Adapts sync_missing.py's region-lock scan to run as a web Job.

Reuses sync_missing.py's cache-aware, sp-parameterized scan machinery
directly (pure functions, safe across concurrent users' sp clients - see
CLAUDE.md). Two separate caches are involved, split by whether the data is
private to one friend or a shared fact about Spotify's catalog:
  - Each friend's own cache (saved albums, liked songs, playlists - "what
    does this friend have") lives in its own file under WEB_CACHE_DIR, keyed
    by Spotify user id (stable across logins) - never sync_missing.py's
    single local CACHE_PATH - so two friends' library contents never mix.
  - Region-lock status is NOT private - whether album X is locked in market
    Y is true for whoever asks, so it's looked up via web/catalog_cache.py's
    shared SQLite store instead of the per-user file's album_lock_status
    field: once any friend's scan checks an album+market, every other
    friend's scan with an overlapping album reuses that result instead of
    re-paying the 2-API-call lock-check cost.

Progress is written to job.progress (not printed), and the local-library
"already downloaded" check is dropped entirely (the server has no
visibility into any friend's local files - every region-locked album found
is shown, and the friend skips ones they already have).

Because the per-user cache file is durable and updated incrementally by the
same sync_missing.py helpers the CLI uses (each playlist, then each
lock-check batch, saved as it's processed), it doubles as both the
across-scan cache AND the resume mechanism for an interrupted scan - there's
no separate in-memory checkpoint to build or pass around. A rate_limited job
auto-requeues itself (web/jobs.py's MAX_AUTO_RETRIES) or can be resumed
manually via the "Resume scan" button; either way it's just re-running
process_scan_job for the same session, and both caches already have
everything saved from the previous attempt.
"""

import os
import time

import requests
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyOauthError

from album_downloader import get_spotify_client
from sync_missing import (
    ALBUMS_BATCH_SIZE,
    REQUEST_PAUSE_SECONDS,
    _all_cached_album_ids,
    _chunked,
    _gather_library_albums,
    _load_cache,
    _locked_keys_for_batch,
    _album_meta,
    _RECOVERABLE_HTTP_STATUSES,
    _save_cache,
    _track_key,
)
from web import artist_suggestions, catalog_cache
from web.jobs import Job, create_scan_job
from web.sessions import Session, get_session
from web.spotify_auth import get_authenticated_client

SPOTIFY_FAILURES = (SpotifyException, SpotifyOauthError, requests.RequestException)

WEB_CACHE_DIR = os.path.join(os.path.dirname(__file__), ".web_scan_cache")


def _cache_path_for(user_id: str) -> str:
    os.makedirs(WEB_CACHE_DIR, exist_ok=True)
    return os.path.join(WEB_CACHE_DIR, f"{user_id}.json")


def _get_spotify_user_id(session: Session, sp) -> str:
    """Fetch+cache the Spotify user id once per session (web/app.py's /me route
    usually already populated this; this is just a defensive fallback)."""
    if not session.spotify_user_id:
        session.spotify_user_id = sp.current_user()["id"]
    return session.spotify_user_id


def _wrap_call_counter(sp, counter: dict | None = None) -> dict:
    """Monkeypatch this sp instance to count every real Spotify HTTP request it
    makes. Every spotipy public method (playlist_items, albums, next, ...)
    funnels through _internal_call for the actual request, so patching it
    here counts calls regardless of which higher-level helper triggered them.

    Backend-only visibility: printed to the server console at the end of
    process_scan_job, never surfaced to the friend via job.progress/results.
    """
    counter = counter if counter is not None else {"count": 0}
    original_internal_call = sp._internal_call

    def counting_internal_call(*args, **kwargs):
        counter["count"] += 1
        return original_internal_call(*args, **kwargs)

    sp._internal_call = counting_internal_call
    return counter


def build_sync_queue(cache: dict, locked_tracks_by_album: dict, album_ids) -> list[dict]:
    """Like sync_missing._build_sync_queue, minus the local-file check - the
    server can't see any friend's local library, so every locked track found
    is surfaced and the friend decides what they already have.

    Merges by (artist, album) display name, same reasoning as
    sync_missing._build_sync_queue: two different Spotify catalog ids can
    share a display name (reissue/deluxe-edition/regional variant), which
    would otherwise show up as visually duplicate rows in ScanPanel.
    """
    by_key: dict[tuple[str, str], dict] = {}
    for album_id in album_ids:
        locked_tracks = locked_tracks_by_album.get(album_id)
        if not locked_tracks:
            continue
        meta = cache["albums_meta"].get(album_id, {"artist": "Unknown", "album": "Unknown", "cover_url": None})
        missing_titles = [track["name"] for track in locked_tracks]

        key = (meta["artist"], meta["album"])
        existing = by_key.get(key)
        if existing is None:
            by_key[key] = {
                "artist": meta["artist"], "album": meta["album"], "missing_titles": missing_titles,
                "album_ids": [album_id],
                "cover_url": meta.get("cover_url"), "year": meta.get("year"),
            }
        else:
            existing["album_ids"].append(album_id)
            for title in missing_titles:
                if title not in existing["missing_titles"]:
                    existing["missing_titles"].append(title)
            if existing["cover_url"] is None:
                existing["cover_url"] = meta.get("cover_url")

    return list(by_key.values())


def check_batch(sp, album_ids: list[str], market: str, full_market: str | None = None) -> dict:
    """Look up which tracks of up to ALBUMS_BATCH_SIZE albums are locked in
    `market`, and remember the answer in the shared catalog cache."""
    locked_by_album = _locked_keys_for_batch(sp, album_ids, market, full_market)
    entries = {
        album_id: [
            {"track_number": track["track_number"], "name": track["name"]}
            for track in all_items
            if _track_key(track) in locked_keys
        ]
        for album_id, (all_items, locked_keys) in locked_by_album.items()
    }
    catalog_cache.set_lock_statuses(entries, market)
    return entries


def drop_available_editions(sp, albums: dict[str, dict], blocked: list[str], market: str, full_market: str) -> list[str]:
    """`blocked` without the albums that another edition makes available.

    Spotify often lists one album several times, and the copy found from another
    country may be locked at home while the local copy plays fine. `sp` must be
    the app-only client, so that the search really is limited to `market`. A
    Spotify failure keeps the album: an extra suggestion beats losing the list.
    """
    still_blocked = []
    for n, album_id in enumerate(blocked):
        try:
            if not _plays_at_home(sp, albums[album_id], album_id, market, full_market):
                still_blocked.append(album_id)
        except SPOTIFY_FAILURES as exc:
            print(f"[scan_adapter] couldn't check other editions: {exc}", flush=True)
            return still_blocked + blocked[n:]
    return still_blocked


def _plays_at_home(sp, album: dict, album_id: str, market: str, full_market: str) -> bool:
    key = (album["artist"], album["album"], f"{market}:editions")
    editions = catalog_cache.get_album_match(*key)
    if editions is None:
        page = sp.search(q=f"album:{album['album']} artist:{album['artist']}", type="album", limit=5, market=market)
        editions = [
            {"id": item["id"], "total_tracks": item.get("total_tracks") or 0}
            for item in page["albums"]["items"]
            if item and artist_suggestions.same_album(_album_meta(item), album)
        ]
        catalog_cache.set_album_match(*key, editions)
        time.sleep(REQUEST_PAUSE_SECONDS)
    # A much shorter edition isn't the same thing as the album.
    editions = {
        e["id"]: e for e in editions
        if e["id"] != album_id and e["total_tracks"] * 4 >= album["total_tracks"] * 3
    }
    if not editions:
        return False
    statuses = catalog_cache.get_lock_statuses(editions, market)
    pending = [i for i in editions if i not in statuses]
    if pending:
        statuses.update(check_batch(sp, pending, market, full_market))
        time.sleep(REQUEST_PAUSE_SECONDS)
    return any(not artist_suggestions.is_blocked(e, statuses.get(i) or []) for i, e in editions.items())


def _suggest_albums(cache: dict, library_ids, job: Job, call_counter: dict) -> tuple[list[dict], bool]:
    """Albums by the friend's favorite artists that aren't in their library and
    are locked in their market - which is often why they aren't in it, since
    Spotify won't show or save them there. See web/artist_suggestions.py.

    Returns (result entries marked "suggested", whether the search finished).
    Never raises for a Spotify or network failure: the library results it
    adds to are already complete, and must not be lost over an extra.
    """
    artist_ids = artist_suggestions.favorite_artists(cache)
    catalog_market = artist_suggestions.catalog_market(job.market)
    # App-only client on purpose: with a user's token Spotify ignores `market`
    # and lists only what that user's own country has.
    sp = get_spotify_client()
    _wrap_call_counter(sp, call_counter)
    albums: dict[str, dict] = {}
    complete = True

    try:
        for i, artist_id in enumerate(artist_ids, start=1):
            job.progress = f"Looking for other albums by your artists ({i}/{len(artist_ids)})..."
            discography = catalog_cache.get_artist_albums(artist_id, catalog_market)
            if discography is None:
                try:
                    discography = artist_suggestions.fetch_discography(sp, artist_id, catalog_market)
                except SpotifyException as exc:
                    if exc.http_status != 404:
                        raise
                    discography = []  # the artist's page is gone; don't let it block the rest
                catalog_cache.set_artist_albums(artist_id, catalog_market, discography)
                time.sleep(REQUEST_PAUSE_SECONDS)
            albums.update((album["id"], album) for album in discography)
    except SPOTIFY_FAILURES as exc:
        print(f"[scan_adapter] artist album lookup stopped early: {exc}", flush=True)
        complete = False

    albums = artist_suggestions.not_in_library(albums, cache, library_ids)
    locked = catalog_cache.get_lock_statuses(albums, job.market)
    pending = [album_id for album_id in albums if album_id not in locked] if complete else []
    try:
        for batch_ids in _chunked(pending, ALBUMS_BATCH_SIZE):
            locked.update(check_batch(sp, batch_ids, job.market, catalog_market))
            job.progress = f"Checking other albums by your artists ({len(locked)}/{len(albums)})..."
            time.sleep(REQUEST_PAUSE_SECONDS)
    except SPOTIFY_FAILURES as exc:
        print(f"[scan_adapter] artist album check stopped early: {exc}", flush=True)
        complete = False

    blocked = [
        album_id for album_id, album in albums.items()
        if artist_suggestions.is_blocked(album, locked.get(album_id) or [])
    ]
    queue = build_sync_queue({"albums_meta": albums}, locked, blocked)
    return [{**entry, "suggested": True} for entry in queue], complete


def _mark_rate_limited(job: Job, exc: SpotifyException, stage: str, cache: dict, cache_path: str) -> None:
    _save_cache(cache, cache_path)
    if exc.http_status == 429:
        retry_after = (exc.headers or {}).get("Retry-After")
        job.retry_after_seconds = float(retry_after) if retry_after and retry_after.isdigit() else None
        retry_after_display = retry_after or "unknown"
    else:
        job.retry_after_seconds = None
        retry_after_display = "n/a"
    job.progress = f"Rate limited by Spotify while {stage} (retry after {retry_after_display}s) - progress saved."
    job.status = "rate_limited"


def process_scan_job(job: Job) -> None:
    """Scan the job's session's Spotify library for region-locked tracks.

    On success, sets job.results to a sync-queue-shaped list. On a
    429/500/502/503/504 (a 502 storm exhausting spotipy's own retries also
    surfaces as a 429 - see web/spotify_auth.py's status_retries=0 fix),
    sets job.status = "rate_limited" (jobs._run_worker_loop only
    auto-promotes a still-"running" job to "done", so this sticks, and
    either auto-requeues the same job or waits for a manual resume).
    """
    session = get_session(job.session_id)
    if session is None:
        raise RuntimeError("Login session expired; please log in again.")

    sp = get_authenticated_client(session)
    if sp is None:
        raise RuntimeError("Not logged in.")

    call_counter = _wrap_call_counter(sp)
    gather_call_count = 0

    try:
        user_id = _get_spotify_user_id(session, sp)
        cache_path = _cache_path_for(user_id)
        cache = _load_cache(cache_path)
        # Seeded from whatever's cached so a gather-phase failure still lets us
        # return prior-run results instead of nothing; overwritten below if
        # gathering completes successfully.
        all_album_ids = _all_cached_album_ids(cache)

        def progress_cb(msg: str) -> None:
            # sync_missing.py's gather functions prefix these with "[Info] "
            # (kept as-is for the CLI's own console output/logs) - that
            # prefix is internal log dressing, not meant for a friend reading
            # progress text in the browser, so strip it here rather than in
            # sync_missing.py itself.
            job.progress = msg.removeprefix("[Info] ")

        try:
            all_album_ids = _gather_library_albums(sp, cache, progress_cb)
            _save_cache(cache, cache_path)
        except SpotifyException as exc:
            if exc.http_status not in _RECOVERABLE_HTTP_STATUSES:
                raise
            _mark_rate_limited(job, exc, "gathering your library", cache, cache_path)
            return
        finally:
            gather_call_count = call_counter["count"]

        # Region-lock status comes from the shared cross-user catalog cache, not
        # the per-user file - see module docstring. Any album another friend has
        # already checked for this market is reused here at zero API cost.
        locked_tracks_by_album = catalog_cache.get_lock_statuses(all_album_ids, job.market)
        pending_ids = [album_id for album_id in all_album_ids if album_id not in locked_tracks_by_album]
        total = len(all_album_ids)
        checked = total - len(pending_ids)

        try:
            for batch_ids in _chunked(pending_ids, ALBUMS_BATCH_SIZE):
                locked_tracks_by_album.update(check_batch(sp, batch_ids, job.market))
                checked += len(batch_ids)
                meta = cache["albums_meta"].get(batch_ids[-1], {"artist": "Unknown", "album": "Unknown"})
                job.progress = f"Checking {checked}/{total}: {meta['artist']} - {meta['album']}"
                time.sleep(REQUEST_PAUSE_SECONDS)

        except SpotifyException as exc:
            if exc.http_status not in _RECOVERABLE_HTTP_STATUSES:
                raise
            _mark_rate_limited(job, exc, "checking albums", cache, cache_path)
            return

        job.results = build_sync_queue(cache, locked_tracks_by_album, all_album_ids)
        # The playlist count is there so a scan that missed them can be noticed.
        summary = (
            f"{total} album(s) checked, including {len(cache['playlists'])} playlist(s): "
            f"{len(job.results)} with missing tracks."
        )

        # An extra on top of a finished scan, so a failure here delivers what
        # was found instead of holding the library results back. Everything
        # looked up is cached, so scanning again picks up from here.
        suggested, complete = _suggest_albums(cache, all_album_ids, job, call_counter)
        job.results += suggested
        if not complete:
            summary += " The search for other albums by your artists was cut short by Spotify - scan again later for the rest."
        job.progress = summary

    finally:
        # Backend-only diagnostic - never sent to the frontend. Prints on
        # every exit path (success, rate_limited, or an uncaught crash), so
        # even a failed scan tells you how much Spotify API budget it burned.
        #
        # call_counter is a fresh local counter for just this one invocation
        # of process_scan_job - an auto-retry re-enters this function under
        # the same job.id, so a rate-limited scan that takes several attempts
        # would otherwise only ever show each attempt's own (smaller) count,
        # never a true end-to-end total. job.api_call_count accumulates across
        # every attempt (and across a manual "Resume scan" too - see
        # resume_scan_job) so the line printed once the job actually finishes
        # (status isn't "rate_limited" here means it's about to become "done"
        # or "error" - not going to retry again) is the real total for the
        # whole scan, not just its last attempt.
        this_attempt_calls = call_counter["count"]
        job.api_call_count += this_attempt_calls
        is_final = job.status != "rate_limited"
        total_label = "FINAL total" if is_final else "running total, will retry"
        print(
            f"[scan_adapter] job {job.id} (session={job.session_id}, market={job.market}): "
            f"{this_attempt_calls} Spotify API call(s) this attempt "
            f"(gather: {gather_call_count}, lock-check: {this_attempt_calls - gather_call_count}) - "
            f"{total_label}: {job.api_call_count} call(s)",
            flush=True,
        )


def resume_scan_job(old_job: Job) -> Job:
    """Start a fresh scan Job for the same session/market.

    No checkpoint needs to be handed over - the per-user cache file on disk
    already has everything saved from the previous attempt, so the new job
    picks up where the old one left off automatically. api_call_count is
    carried forward so the eventual "FINAL total" log line still covers every
    Spotify API call this logical scan made, including before the manual
    "Resume scan" click.
    """
    return create_scan_job(old_job.session_id, old_job.market, initial_api_call_count=old_job.api_call_count)
