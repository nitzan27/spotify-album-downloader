"""Finds popular albums that are blocked in a market, whoever is asking.

The other two lists start from one friend's library. This one starts from what
people listen to in general: ListenBrainz's sitewide statistics, which are free
and need no key, or a year's ratings chart (see web/charts.py). Each album is
found on Spotify and kept if it is blocked.

Nothing here is private, so it needs no Spotify login, and everything looked up
goes into the shared web/catalog_cache.py.
"""

import time
from itertools import chain, zip_longest

import requests

from album_downloader import MUSICBRAINZ_USER_AGENT, get_spotify_client
from sync_missing import ALBUMS_BATCH_SIZE, REQUEST_PAUSE_SECONDS, _album_meta, _chunked
from track_matching import pick_album
from web import artist_suggestions, catalog_cache, charts
from web.jobs import Job
from web.scan_adapter import SPOTIFY_FAILURES, build_sync_queue, check_batch, drop_available_editions

_STATS_URL = "https://api.listenbrainz.org/1/stats/sitewide/release-groups"
_PAGE_SIZE = 100  # ListenBrainz's maximum
# How far down each chart to go. This year's and last year's are there for new
# releases, which take years to show up among the all-time ones.
_CHARTS = {"all_time": 500, "this_year": 400, "year": 300}
# A few very devoted fan bases otherwise fill the recent chart by themselves.
_MAX_PER_ARTIST = 5
_ATTEMPTS = 4


def _get_page(chart: str, offset: int) -> requests.Response:
    """One page of a chart. ListenBrainz sometimes drops a connection or is
    briefly unavailable, and one such page shouldn't lose the whole search."""
    for attempt in range(_ATTEMPTS):
        try:
            response = requests.get(
                _STATS_URL,
                params={"range": chart, "count": _PAGE_SIZE, "offset": offset},
                headers={"User-Agent": MUSICBRAINZ_USER_AGENT},
                timeout=20,
            )
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            print(f"[popular_albums] ListenBrainz attempt {attempt + 1}/{_ATTEMPTS} failed: {exc}", flush=True)
            if attempt == _ATTEMPTS - 1:
                raise
            time.sleep(2 ** (attempt + 1))


def _fetch_chart(chart: str, size: int) -> list[tuple[str, str]]:
    """(artist, album) pairs, most-played first."""
    albums, per_artist = [], {}
    for offset in range(0, size, _PAGE_SIZE):
        response = _get_page(chart, offset)
        if response.status_code == 204:  # this chart isn't calculated right now
            break
        for entry in response.json()["payload"]["release_groups"]:
            artist, album = entry["artist_name"], entry["release_group_name"]
            per_artist[artist] = per_artist.get(artist, 0) + 1
            if per_artist[artist] <= _MAX_PER_ARTIST:
                albums.append((artist, album))
        time.sleep(1)  # ListenBrainz asks for at most one request a second
    return albums


def fetch_popular() -> list[tuple[str, str]]:
    """All the charts, alternating, so stopping early still covers each of them."""
    charts = [_fetch_chart(chart, size) for chart, size in _CHARTS.items()]
    return list(dict.fromkeys(pair for pair in chain(*zip_longest(*charts)) if pair))


def _find_on_spotify(sp, artist: str, album: str, market: str) -> dict | None:
    """The album as listed in `market`, or None if Spotify doesn't have it."""
    cached = catalog_cache.get_album_match(artist, album, market)
    if cached is not None:
        return cached or None
    page = sp.search(q=f"album:{album} artist:{artist}", type="album", limit=5, market=market)
    # Full albums only, like the suggestions by artist.
    items = [item for item in page["albums"]["items"] if item and item.get("album_type") == "album"]
    match = pick_album(items, artist, album)
    found = {**_album_meta(match), "id": match["id"], "total_tracks": match.get("total_tracks") or 0} if match else {}
    catalog_cache.set_album_match(artist, album, market, found)
    time.sleep(REQUEST_PAUSE_SECONDS)
    return found or None


def process_popular_job(job: Job) -> None:
    """Sets job.results to the blocked albums, most popular first."""
    job.progress = "Getting the popular albums from ListenBrainz..."
    try:
        popular = fetch_popular()
    except (requests.RequestException, ValueError, KeyError) as exc:
        raise RuntimeError("Couldn't get the popular albums from ListenBrainz. Try again later.") from exc
    queue, summary = _find_blocked(job, popular, "popular album")
    job.results = [{**entry, "popular": True} for entry in queue]
    job.progress = summary


def process_chart_job(job: Job) -> None:
    """Sets job.results to the blocked albums of a ratings chart, best first.
    The chart was either pasted in (job.chart_albums) or is fetched now."""
    albums, name = job.chart_albums, "Your pasted list"
    if albums is None:
        name = f"{charts.SOURCES[job.chart_source]['name']} {job.chart_year}"
        job.progress = f"Getting the {name} chart..."
        albums = charts.fetch_chart(job.chart_source, job.chart_year)
    queue, summary = _find_blocked(job, albums, "album")
    job.results = [{**entry, "chart": True} for entry in queue]
    job.progress = f"{name}: {summary}"


def _find_blocked(job: Job, popular: list[tuple[str, str]], noun: str) -> tuple[list[dict], str]:
    """The blocked ones among `popular`, in the same order, and a summary line.

    If Spotify stops answering partway, delivers what was found so far: all of
    it is cached, so trying again later continues from there.
    """
    # App-only client on purpose, see scan_adapter._suggest_albums().
    sp = get_spotify_client()
    catalog_market = artist_suggestions.catalog_market(job.market)
    albums: dict[str, dict] = {}
    blocked: list[str] = []
    locked: dict[str, list] = {}
    checked = 0
    summary = ""

    try:
        for batch in _chunked(popular, ALBUMS_BATCH_SIZE):
            job.progress = f"Checking {noun}s ({checked}/{len(popular)}), {len(blocked)} blocked so far..."
            found = {}
            for artist, name in batch:
                album = _find_on_spotify(sp, artist, name, catalog_market)
                if album and album["id"] not in albums:
                    found[album["id"]] = album
            statuses = catalog_cache.get_lock_statuses(found, job.market)
            pending = [album_id for album_id in found if album_id not in statuses]
            if pending:
                statuses.update(check_batch(sp, pending, job.market, catalog_market))
                time.sleep(REQUEST_PAUSE_SECONDS)
            albums.update(found)
            locked.update(statuses)
            blocked += [i for i in found if artist_suggestions.is_blocked(found[i], statuses.get(i) or [])]
            checked += len(batch)
    except SPOTIFY_FAILURES as exc:
        print(f"[popular_albums] stopped early: {exc}", flush=True)
        if not checked:
            raise RuntimeError("Spotify isn't answering right now. Try again in a few minutes.") from exc
        summary = " Spotify cut the search short - try again later for the rest."

    job.progress = f"Making sure {len(blocked)} album(s) aren't available under another edition..."
    blocked = drop_available_editions(sp, albums, blocked, job.market, catalog_market)
    queue = build_sync_queue({"albums_meta": albums}, locked, blocked)
    return queue, f"{checked} {noun}(s) checked: {len(queue)} blocked.{summary}"
