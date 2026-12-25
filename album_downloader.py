"""
Spotify Album Downloader & Tagger
==================================

Given an artist name and an album name, this script:
  1. Fetches the official tracklist + album art from the Spotify Web API (via spotipy).
  2. Downloads each track's audio from YouTube (via yt-dlp), converted to .mp3.
  3. Embeds full ID3 metadata (title, artist, album, track number, cover art) with mutagen.
  4. Saves everything into "<BASE_MUSIC_PATH>\\<Artist> - <Album>\\NN Title.mp3".

Setup
-----
1. Install dependencies:
       pip install spotipy yt-dlp mutagen requests
2. Install ffmpeg and make sure it's on your system PATH (required by yt-dlp to
   convert downloaded audio to .mp3).
3. Get free Spotify API credentials at https://developer.spotify.com/dashboard
   (create an app, no user login/OAuth needed - just the Client ID/Secret), then
   set them as environment variables:
       setx SPOTIFY_CLIENT_ID "your_client_id"
       setx SPOTIFY_CLIENT_SECRET "your_client_secret"
   (or hardcode them in the CONFIGURATION section below).
"""

import glob
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.parse
from dataclasses import dataclass
from typing import Optional

import requests
import spotipy
import yt_dlp
from dotenv import load_dotenv
from mutagen.id3 import ID3, ID3NoHeaderError, TIT2, TPE1, TALB, TRCK, APIC
from spotipy.exceptions import SpotifyException
from spotipy.oauth2 import SpotifyClientCredentials

from track_matching import pick_album, pick_match

load_dotenv()

# ---------------------------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------------------------
BASE_MUSIC_PATH = r"C:\Users\nitza\Music\spotify songs"

# Spotify API credentials (free, no user login required - see module docstring).
SPOTIFY_CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "")
SPOTIFY_CLIENT_SECRET = os.environ.get("SPOTIFY_CLIENT_SECRET", "")

# Optional: path to a Netscape-format cookies.txt exported from a real,
# logged-in YouTube session (e.g. via the "Get cookies.txt LOCALLY" browser
# extension). Entirely optional - unset by default, and every YouTube
# request just proceeds without cookies exactly as before if this isn't
# configured or the file doesn't exist. This is a deliberately manual,
# one-time-per-refresh step, not an automated login: scripting an actual
# Google sign-in (e.g. via Selenium) was considered and rejected - Google's
# login flow actively detects and blocks browser automation, and an
# automated-login pattern risks the account itself being locked, which a
# plain exported session cookie doesn't. See the YOUTUBE_COOKIES_STALE note
# on AlbumDownloadResult for how a stale/expired cookie file is surfaced
# once it stops working, rather than failing silently forever.
YOUTUBE_COOKIES_PATH_ENV_VAR = "YOUTUBE_COOKIES_PATH"

# Optional, for running on your own computer: a browser name (e.g. "firefox")
# whose existing YouTube login yt-dlp reads directly, with nothing to export.
YOUTUBE_COOKIES_FROM_BROWSER = os.environ.get("YOUTUBE_COOKIES_FROM_BROWSER", "").strip().lower()

# Where the PO-token sidecar listens, if there is one - see _AUDIO_SOURCES.
POT_PROVIDER_URL = os.environ.get("POT_PROVIDER_URL", "").strip()

# yt-dlp needs a JavaScript engine for YouTube; it uses whichever is installed.
JS_RUNTIMES = {"deno": {}, "node": {}}


class SpotifyLookupError(Exception):
    """Raised for user-facing Spotify lookup failures (missing creds, no match, etc.).

    Raised instead of calling sys.exit() so this code can be reused from a
    non-main thread (e.g. a web backend's job worker) - sys.exit() there would
    silently kill only that thread instead of surfacing an error.
    """


class SpotifyRateLimitError(SpotifyLookupError):
    """A SpotifyLookupError specifically caused by a 429.

    Carries the Retry-After delay (seconds, if Spotify sent one) as a typed
    field so a caller that wants to auto-retry (e.g. the web app's job
    workers - see web/downloader_adapter.py) doesn't have to string-parse the
    human-readable message to find it. Still a plain SpotifyLookupError as
    far as the CLI's __main__ is concerned, so its existing broad
    `except SpotifyLookupError` catch needs no change.
    """

    def __init__(self, message: str, retry_after_seconds: Optional[float] = None):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


def _spotify_lookup_error(exc: SpotifyException) -> SpotifyLookupError:
    """Turn a raw SpotifyException into a SpotifyLookupError, or a
    SpotifyRateLimitError (with the Retry-After delay, if any) for a 429."""
    if exc.http_status == 429:
        retry_after = (exc.headers or {}).get("Retry-After")
        if retry_after:
            try:
                retry_after_seconds = float(retry_after)
            except ValueError:
                retry_after_seconds = None
            return SpotifyRateLimitError(
                f"Spotify rate limit reached; try again in {retry_after}s.", retry_after_seconds
            )
        return SpotifyRateLimitError("Spotify rate limit reached; try again later.")
    return SpotifyLookupError(f"Spotify API error ({exc.http_status}): {exc.msg}")


def _default_progress_callback(event: str, **data) -> None:
    """Reproduces the script's original console output; callers (e.g. a web
    backend) can pass their own callback to track progress structurally instead."""
    if event == "fetching_metadata":
        print(f"[Info] Fetching metadata for '{data['album']}' by '{data['artist']}'...")
    elif event == "musicbrainz_fallback":
        print(f"[Info] '{data['album']}' not found on Spotify - trying MusicBrainz...")
    elif event == "output_folder":
        print(f"[Info] Output folder: {data['dest_folder']}")
    elif event == "track_start":
        print(f"[{data['position']}/{data['total']}] Downloading: {data['title']}...")
    elif event == "track_done":
        if data["success"]:
            print(f"[Success] Tagged {data['filename']} (via {data['source']})")
        else:
            print(f"[Error] {data['error']}")
    elif event == "done":
        print(f"\n[Done] '{data['album']}' by '{data['artist']}' saved to:\n{data['dest_folder']}")
        failed_tracks = data.get("failed_tracks") or []
        if failed_tracks:
            print(f"[Warning] {len(failed_tracks)} track(s) could not be downloaded:")
            for failed in failed_tracks:
                print(f"    - {failed['title']}: {failed['reason']}")
        if data.get("cookies_stale"):
            reason = "is invalid" if _youtube_cookies_configured_but_invalid() else "appears to have expired"
            print(
                f"[Warning] Your YouTube cookies.txt (${YOUTUBE_COOKIES_PATH_ENV_VAR}) "
                f"{reason} - re-export needed."
            )


_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_filename(name: str) -> str:
    """Strip/replace characters that are illegal in Windows file paths."""
    name = name.replace("/", "-").replace("\\", "-")
    name = re.sub(r'[:*?"<>|]', "", name)
    name = name.strip()
    # A trailing dot/space in a path segment is silently dropped by Windows
    # itself, so this was never visible from the CLI - but the web app's
    # File System Access API folder picker enforces the same Windows rule
    # explicitly and raises instead of stripping it, so it must be handled
    # here too (see downloadFolder.ts's sanitizeFilename(), which mirrors
    # this function).
    name = re.sub(r"[. ]+$", "", name)
    if name.split(".")[0].upper() in _WINDOWS_RESERVED_NAMES:
        name += "_"
    return name


def get_spotify_client() -> spotipy.Spotify:
    """Authenticate with Spotify using the Client Credentials flow (no user login)."""
    if not SPOTIFY_CLIENT_ID or not SPOTIFY_CLIENT_SECRET:
        raise SpotifyLookupError(
            "Missing Spotify API credentials. Set SPOTIFY_CLIENT_ID and "
            "SPOTIFY_CLIENT_SECRET environment variables. Get free credentials "
            "at https://developer.spotify.com/dashboard"
        )

    auth_manager = SpotifyClientCredentials(
        client_id=SPOTIFY_CLIENT_ID, client_secret=SPOTIFY_CLIENT_SECRET
    )
    # retries=0: spotipy's default retry adapter sleeps for whatever Retry-After
    # a 429 response gives (can be many hours) before raising anything, which
    # would hang a caller (e.g. a web job's worker thread) instead of failing
    # fast. See fetch_album_metadata() for where the resulting 429 is turned
    # into a clean, user-facing error instead.
    # status_retries=0 too: retries=0 alone only zeroes urllib3's overall
    # `total` retry count - status-code retries (429/500/502/503/504) are a
    # separate counter that defaults to 3 regardless of `retries`, so a run
    # of 502s would still silently retry a few times with backoff first.
    return spotipy.Spotify(auth_manager=auth_manager, retries=0, status_retries=0)


_SEARCH_MARKET_FALLBACKS = ["US", "GB"]

MUSICBRAINZ_BASE = "https://musicbrainz.org/ws/2"
MUSICBRAINZ_USER_AGENT = "spotify-album-downloader/1.0 ( personal hobby project, no support contact )"
COVER_ART_ARCHIVE_BASE = "https://coverartarchive.org"


def _search_spotify_album(sp: spotipy.Spotify, artist_name: str, album_name: str):
    """Try the album search across a few markets, since Spotify's search
    endpoint's market filter doesn't always agree with true catalog-wide
    availability - e.g. My Bloody Valentine's "Loveless" returns 0 results
    for market="US"/"IL"/no-market but 1 for market="GB", even though the
    album's tracks are fully fetchable/playable under market="US" once its
    id is known. Returns (album, market) for the first market with a result
    that is really this album (see track_matching.pick_album), or (None, None) if every fallback market comes back empty."""
    query = f"album:{album_name} artist:{artist_name}"
    for market in _SEARCH_MARKET_FALLBACKS:
        try:
            results = sp.search(q=query, type="album", limit=5, market=market)
        except SpotifyException as exc:
            raise _spotify_lookup_error(exc) from exc
        items = results.get("albums", {}).get("items", [])
        album = pick_album(items, artist_name, album_name)
        if album:
            return album, market
    return None, None


def _musicbrainz_lookup(artist_name: str, album_name: str) -> Optional[tuple]:
    """Fallback for albums genuinely absent from Spotify's catalog under any
    market - MusicBrainz is a free, crowd-sourced discography that covers
    releases never licensed to any streaming service at all. Returns the
    same (real_artist, real_album_name, cover_url, tracklist) shape
    fetch_album_metadata() returns from Spotify, so the rest of the pipeline
    doesn't need to know which source it came from - or None if MusicBrainz
    has no match either (never raises; this is a last-resort lookup)."""
    headers = {"User-Agent": MUSICBRAINZ_USER_AGENT}
    query = f'release:"{album_name}" AND artist:"{artist_name}"'
    try:
        search_resp = requests.get(
            f"{MUSICBRAINZ_BASE}/release/",
            params={"query": query, "fmt": "json", "limit": 1},
            headers=headers,
            timeout=15,
        )
        search_resp.raise_for_status()
        releases = search_resp.json().get("releases", [])
        if not releases:
            return None
        release_id = releases[0]["id"]

        # MusicBrainz's usage policy asks for roughly 1 request/second.
        time.sleep(1)

        detail_resp = requests.get(
            f"{MUSICBRAINZ_BASE}/release/{release_id}",
            params={"inc": "recordings", "fmt": "json"},
            headers=headers,
            timeout=15,
        )
        detail_resp.raise_for_status()
        detail = detail_resp.json()
    except (requests.RequestException, ValueError):
        return None

    raw_tracks = [track for medium in detail.get("media", []) for track in medium.get("tracks", [])]
    if not raw_tracks:
        return None

    artist_credit = detail.get("artist-credit") or []
    real_artist = artist_credit[0]["name"] if artist_credit else artist_name
    real_album_name = detail.get("title", album_name)

    total_tracks = len(raw_tracks)
    tracklist = [
        {
            "track_number": i,
            "title": track["title"],
            "total_tracks": total_tracks,
            "duration_ms": track.get("length"),
        }
        for i, track in enumerate(raw_tracks, start=1)
    ]

    # Not verified to exist (many releases have no art uploaded) - a 404 here
    # is expected and handled by download_cover_image()'s own fallback.
    cover_url = f"{COVER_ART_ARCHIVE_BASE}/release/{release_id}/front"

    return real_artist, real_album_name, cover_url, tracklist


def fetch_album_metadata(
    sp: spotipy.Spotify, artist_name: str, album_name: str, progress_callback=None
):
    """Look up the album and return (artist, album, cover_url, tracklist).

    Tries Spotify first (across _SEARCH_MARKET_FALLBACKS), then falls back to
    MusicBrainz + Cover Art Archive for albums genuinely absent from Spotify's
    catalog under any market - see _search_spotify_album()/_musicbrainz_lookup().
    """
    album, market = _search_spotify_album(sp, artist_name, album_name)

    if album is None:
        if progress_callback:
            progress_callback("musicbrainz_fallback", artist=artist_name, album=album_name)
        fallback = _musicbrainz_lookup(artist_name, album_name)
        if fallback is None:
            raise SpotifyLookupError(
                f"Could not find album '{album_name}' by '{artist_name}' on Spotify or MusicBrainz."
            )
        return fallback

    album_id = album["id"]
    real_artist = album["artists"][0]["name"]
    real_album_name = album["name"]
    cover_url = album["images"][0]["url"] if album["images"] else None

    # Collect all tracks, following pagination in case of long albums.
    try:
        tracks_page = sp.album_tracks(album_id, market=market)
        raw_tracks = list(tracks_page["items"])
        while tracks_page["next"]:
            tracks_page = sp.next(tracks_page)
            raw_tracks.extend(tracks_page["items"])
    except SpotifyException as exc:
        raise _spotify_lookup_error(exc) from exc

    return real_artist, real_album_name, cover_url, _spotify_tracklist(raw_tracks)


def _spotify_tracklist(raw_tracks: list[dict]) -> list[dict]:
    return [
        {
            "track_number": track["track_number"],
            "title": track["name"],
            # The performer to search for: differs from the album artist on
            # compilations ("Various Artists").
            "artist": track["artists"][0]["name"] if track.get("artists") else None,
            "total_tracks": len(raw_tracks),
            "duration_ms": track.get("duration_ms"),
        }
        for track in raw_tracks
    ]


def _title_key(title: str) -> str:
    return sanitize_filename(title).lower()


def fetch_album_metadata_by_ids(sp: spotipy.Spotify, album_ids: list[str]):
    """Same return shape as fetch_album_metadata(), for albums a scan already
    identified - no search, so no chance of landing on another album. Several
    ids are editions of one album under the same name (see
    sync_missing._build_sync_queue); their tracklists are merged by title."""
    result, tracklist, seen = None, [], set()
    try:
        for album_id in album_ids:
            # No market: a market would relink or drop the very tracks that
            # are locked there, and the scan's titles come from this listing.
            album = sp.album(album_id)
            page = album["tracks"]
            raw_tracks = list(page["items"])
            while page.get("next"):
                page = sp.next(page)
                raw_tracks.extend(page["items"])
            if result is None:
                cover_url = album["images"][0]["url"] if album.get("images") else None
                result = album["artists"][0]["name"], album["name"], cover_url
            tracks = [t for t in _spotify_tracklist(raw_tracks) if _title_key(t["title"]) not in seen]
            seen.update(_title_key(t["title"]) for t in tracks)
            tracklist.extend(tracks)
    except SpotifyException as exc:
        raise _spotify_lookup_error(exc) from exc
    return (*result, tracklist)


def download_cover_image(cover_url: str, dest_folder: str) -> str | None:
    """Download the album cover to '00 cover.jpg' inside dest_folder.

    This is a transient file, not part of the delivered album: it's only
    fetched so tag_mp3() can embed it into each track's own tags, and
    download_album() deletes it before the folder is promoted/zipped - see
    the removal step there.
    """
    if not cover_url:
        print("[Warning] No album art available; skipping cover download.")
        return None

    cover_path = os.path.join(dest_folder, "00 cover.jpg")
    try:
        response = requests.get(cover_url, timeout=15)
        response.raise_for_status()
    except requests.RequestException:
        # Expected for the Cover Art Archive fallback URL - many releases
        # never had art uploaded there, unlike Spotify's own cover_url which
        # is always valid when present.
        print("[Warning] Could not download album art; skipping.")
        return None

    with open(cover_path, "wb") as f:
        f.write(response.content)

    print(f"[Success] Downloaded album cover -> {cover_path}")
    return cover_path


# Headroom for the matching rules in track_matching.py, which reject several of
# the top results (live, remix, lyric video...) for a popular track. Cheap: it's
# one search request on YouTube/SoundCloud whatever the count, and Mail.ru
# returns everything regardless (see _search_entries).
_SEARCH_CANDIDATES = 8


class TrackNotFoundError(Exception):
    """Raised when no search result on any source (YouTube, then SoundCloud,
    then Mail.ru Music) is the wanted track - see track_matching.pick_match()."""


class AlbumDownloadError(Exception):
    """Raised by download_album() when every track failed on every source -
    nothing worth keeping was produced, so no folder is left on disk (see the
    staging-directory handling in download_album()). Distinct from
    SpotifyLookupError: the album's metadata was found fine, its audio just
    wasn't downloadable anywhere."""

    def __init__(self, artist: str, album: str, failed_tracks: list[dict]):
        total = len(failed_tracks)
        self.failed_tracks = failed_tracks
        message = f"Could not download any tracks for '{album}' by '{artist}' (0/{total} succeeded)."
        self.cookies_stale = _cookies_stale(failed_tracks)
        if self.cookies_stale:
            message += (
                " Your YouTube cookies.txt is either invalid or has expired - re-export needed."
                if _youtube_cookies_configured_but_invalid()
                else " Your YouTube cookies.txt appears to have expired - re-export needed."
            )
        super().__init__(message)
        self.artist = artist
        self.album = album
        self.failed_tracks = failed_tracks


@dataclass
class AlbumDownloadResult:
    """download_album()'s return value: where it ended up, and which tracks
    succeeded/failed getting there."""

    dest_folder: str
    artist: str
    album: str
    succeeded_tracks: list[dict]  # [{"title": str, "source": str}, ...]
    failed_tracks: list[dict]  # [{"title": str, "reason": str}, ...]
    # True when YOUTUBE_COOKIES_PATH is configured but at least one track
    # still hit YouTube's bot-check anyway - the one error a genuinely valid
    # session cookie should never produce, so seeing it despite cookies
    # being configured is a reliable "the cookie file has gone stale"
    # signal, not just an ordinary per-track failure. See _cookies_stale().
    cookies_stale: bool = False


def _is_netscape_cookies_file(path: str) -> bool:
    """Sanity-check the file's actual *content*, not just that it exists.

    Confirmed live: a malformed cookies.txt (wrong export format, a partial/
    corrupted upload, etc.) makes yt-dlp raise "does not look like a
    Netscape format cookies file" - and unlike a missing file (which
    degrades to "proceed without cookies" harmlessly), this fires on every
    single YouTube attempt, hard-breaking YouTube entirely for every album
    instead of just not helping. Validating the header before ever handing
    the path to yt-dlp is what actually prevents that - a malformed file
    now degrades the same way a missing one always has.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            first_line = f.readline()
    except OSError:
        return False
    return first_line.startswith("# Netscape HTTP Cookie File") or first_line.startswith("# HTTP Cookie File")


def _cookies_path_from_env(env_var: str) -> Optional[str]:
    path = os.environ.get(env_var)
    if not path or not os.path.exists(path) or not _is_netscape_cookies_file(path):
        return None
    return path


def _youtube_cookies_path() -> Optional[str]:
    return _cookies_path_from_env(YOUTUBE_COOKIES_PATH_ENV_VAR)


_writable_cookies_source: Optional[str] = None
_writable_cookies_path: Optional[str] = None


def _yt_dlp_cookiefile_path(env_var: str) -> Optional[str]:
    """The path to actually hand yt-dlp as `cookiefile`, or None if not
    configured/invalid (see _cookies_path_from_env).

    yt-dlp writes its cookiejar back to `cookiefile` after use (e.g. to
    persist a fresh session/consent cookie issued during YouTube's bot-check
    flow) - but on Render, YOUTUBE_COOKIES_PATH points at a Secret File,
    which is mounted read-only. Passing that path directly crashed every
    single track with "[Errno 30] Read-only file system" the instant yt-dlp
    tried to save (confirmed live via /debug/youtube-test) - a validly
    uploaded cookies.txt was silently never working because of this. Copying
    it once into a writable temp file, and reusing that same copy for every
    track/job in this process's lifetime, lets yt-dlp read/update/save
    freely (closer to how a real, evolving browser session behaves across
    multiple requests, not further from it) without ever touching the
    read-only secret mount. Re-copies only if the source path itself
    changes, which in practice means never within one running process."""
    global _writable_cookies_source, _writable_cookies_path
    source_path = _cookies_path_from_env(env_var)
    if source_path is None:
        return None
    if _writable_cookies_source != source_path:
        fd, new_path = tempfile.mkstemp(suffix="_youtube_cookies.txt")
        os.close(fd)
        shutil.copyfile(source_path, new_path)
        _writable_cookies_source = source_path
        _writable_cookies_path = new_path
    return _writable_cookies_path


def _youtube_cookies_configured_but_invalid() -> bool:
    """True when YOUTUBE_COOKIES_PATH points at a file that exists but isn't
    valid Netscape-format cookies - distinct from "not configured at all",
    so a friend/maintainer gets told about it (via cookies_stale, same
    banner/remedy: re-export) instead of it silently doing nothing."""
    path = os.environ.get(YOUTUBE_COOKIES_PATH_ENV_VAR)
    return bool(path) and os.path.exists(path) and not _is_netscape_cookies_file(path)


_YOUTUBE_BOT_CHECK_SIGNATURE = "Sign in to confirm"


def _cookies_stale(failed_tracks: list[dict]) -> bool:
    """See AlbumDownloadResult.cookies_stale. Covers two distinct cases that
    share the same remedy (re-export cookies.txt): a session that used to
    work but expired (detected via the bot-check signature reappearing
    despite cookies being configured), and a configured file that was never
    valid in the first place (wrong format, corrupted upload)."""
    if _youtube_cookies_configured_but_invalid():
        return True
    if _youtube_cookies_path() is None:
        return False
    return any(_YOUTUBE_BOT_CHECK_SIGNATURE in t["reason"] for t in failed_tracks)


def _youtube_download_target(entry: dict) -> str:
    # Flat search entries already carry the full watch URL in "url" - fall
    # back to reconstructing it from "id" defensively in case that ever changes.
    return entry.get("url") or f"https://www.youtube.com/watch?v={entry['id']}"


def _soundcloud_download_target(entry: dict) -> str:
    # Unlike YouTube, SoundCloud's flat-search "url" field is an
    # api.soundcloud.com/tracks/... endpoint that yt-dlp can't re-extract -
    # "webpage_url" (https://soundcloud.com/...) is the one that actually
    # downloads (confirmed live).
    return entry["webpage_url"]


def _mailru_search_query(artist: str, title: str) -> str:
    # Mail.ru Music has no ytsearch-style "prefix:query" shortcut - its
    # yt-dlp extractor only accepts a real search-page URL.
    return f"https://my.mail.ru/music/search/{urllib.parse.quote(f'{artist} {title}')}"


def _mailru_download_target(entry: dict) -> str:
    # Unlike YouTube/SoundCloud, "url" here is already a direct, no-further-
    # extraction-needed .mp3 file link (confirmed live) - "webpage_url" is
    # useless for this extractor (it's just the search page, identical for
    # every entry).
    return entry["url"]


# Tried in order for every track: YouTube first (primary source - broadest
# catalog coverage), then SoundCloud, then Mail.ru Music as a last resort.
# SoundCloud doesn't hit YouTube's bot-check at all, and its uploads skew
# toward exactly the kind of independent/underground tracks that tend to
# fail YouTube's duration match in the first place - it stays a strong
# fallback for exactly the tracks YouTube can't find, even with YouTube tried
# first. Mail.ru is tried last - it's the least clean integration (no
# bounded search, see below) and the one most likely to host tracks with no
# legitimate rights-holder relationship at all, so it's a fallback of last
# resort rather than a peer of the other two. Each source's own ydl_opts
# stays scoped to that source - e.g. YouTube's bot-check extractor_args (see
# below) would be a harmless no-op against a SoundCloud/Mail.ru URL, but
# scoping it out avoids a future reader wondering why a non-YouTube download
# references a YouTube PO-token sidecar.
_AUDIO_SOURCES = [
    {
        "label": "YouTube",
        # "(Audio)" biases YouTube's search toward audio-only/lyric-video
        # uploads over live performances etc. - not a SoundCloud/Mail.ru convention.
        "build_search_query": lambda artist, title: f"ytsearch{_SEARCH_CANDIDATES}:{artist} - {title} (Audio)",
        "download_target": _youtube_download_target,
        # Only where the PO-token sidecar runs (the Docker image sets
        # POT_PROVIDER_URL). Anywhere else, e.g. on a home computer, yt-dlp's
        # own maintained choice of clients is used: the pinned web client
        # needs a token that nothing there can provide.
        "extractor_args": {} if not POT_PROVIDER_URL else {
            # The web client's extraction path triggers YouTube's "Sign in to
            # confirm you're not a bot" check far more readily from datacenter
            # IPs (e.g. cloud hosts) than from residential ones. The Android/iOS
            # client bypass alone stopped being reliable as of mid-2026 - YouTube
            # started requiring a proof-of-origin (PO) token even from those
            # clients too. The bgutil-ytdlp-pot-provider package (requirements.txt)
            # registers itself with yt-dlp automatically and fetches a token from
            # a sidecar server at 127.0.0.1:4416 (started by docker/start.sh in
            # the deployed container - see the Dockerfile's bgutil-build stage)
            # with no YouTube account or manually exported cookies needed - this
            # alone still isn't enough for every video from a datacenter IP,
            # though (confirmed live: works for extremely popular/canonical
            # videos, still bot-checked for ordinary ones) - see
            # YOUTUBE_COOKIES_PATH_ENV_VAR above for the (optional) real fix.
            # IMPORTANT: bgutil implements BotGuard, which only mints a
            # *web*-client PO token - a PO token from one client can't be used
            # by another (confirmed via yt-dlp's own PO Token Guide: Android
            # needs a DroidGuard token, iOS needs iOSGuard, neither of which
            # bgutil provides). Confirmed live on Render: with android/ios
            # listed ahead of web, every single track failed with "Sign in to
            # confirm you're not a bot" even though the sidecar was up and
            # successfully minting tokens (checked via /debug/pot-status in
            # web/app.py) - the token just couldn't help the client types
            # being tried. player_client is "web" only for exactly this
            # reason; do not add android/ios back without also adding a token
            # provider for those specific client types.
            "youtube": {"player_client": ["web"]},
            "youtubepot-bgutilhttp": {"base_url": [POT_PROVIDER_URL]},
        },
    },
    {
        "label": "SoundCloud",
        "build_search_query": lambda artist, title: f"scsearch{_SEARCH_CANDIDATES}:{artist} - {title}",
        "download_target": _soundcloud_download_target,
        "extractor_args": {},
    },
    {
        "label": "Mail.ru Music",
        "build_search_query": _mailru_search_query,
        "download_target": _mailru_download_target,
        "extractor_args": {},
    },
]


def youtube_cookie_opts() -> dict:
    """yt-dlp options for the configured YouTube login, if any. An exported
    cookies.txt wins over reading the browser's."""
    cookiefile = _yt_dlp_cookiefile_path(YOUTUBE_COOKIES_PATH_ENV_VAR)
    if cookiefile:
        return {"cookiefile": cookiefile}
    if YOUTUBE_COOKIES_FROM_BROWSER:
        return {"cookiesfrombrowser": (YOUTUBE_COOKIES_FROM_BROWSER,)}
    return {}


def _search_entries(search_query: str, cookie_opts: Optional[dict] = None) -> list[dict]:
    """cookie_opts is optional and only meaningful for YouTube - without it,
    the search itself runs as an anonymous, logged-out request, which
    confirmed live can return literally zero results for an innocuous query
    that merely contains a word associated with adult content (e.g. a real
    song titled "Cowboy Nudes") even though the same query from a real,
    logged-in browser session surfaces the actual video fine - anonymous
    YouTube search appears to apply stricter content moderation than a
    logged-in session does. Passing the same cookies the download step
    already uses (see youtube_cookie_opts) makes the search itself run
    as that authenticated session instead."""
    search_opts = {"extract_flat": "in_playlist", "quiet": True, "no_warnings": True, **(cookie_opts or {})}
    with yt_dlp.YoutubeDL(search_opts) as ydl:
        info = ydl.extract_info(search_query, download=False)
    entries = (info or {}).get("entries") or []
    # Unlike YouTube/SoundCloud's search prefixes, Mail.ru's search extractor
    # has no result-count limit and eagerly fetches everything server-side
    # (confirmed live: 262 results for a single well-known track) - trimming
    # here doesn't save that network cost, but keeps match consideration
    # consistent with the other two sources (trust the search engine's
    # top-N relevance ranking rather than scanning its entire result set).
    return entries[:_SEARCH_CANDIDATES]


def _download_from_source(
    source: dict, artist: str, title: str, expected_duration_sec: Optional[float], file_path: str
) -> None:
    """Try a single source (SoundCloud, YouTube, or Mail.ru Music); raises on
    any failure - no matching candidate, or a real yt-dlp download error - for the caller to catch and move on to
    the next source."""
    search_query = source["build_search_query"](artist, title)
    cookie_opts = youtube_cookie_opts() if source["label"] == "YouTube" else {}

    entries = _search_entries(search_query, cookie_opts)
    if not entries:
        raise TrackNotFoundError(f"no {source['label']} search results found")
    best, reason = pick_match(entries, artist, title, expected_duration_sec)
    if best is None:
        raise TrackNotFoundError(reason)
    download_target = source["download_target"](best)

    # yt-dlp appends the real extension itself; strip our fixed ".mp3" for the template.
    output_template = file_path[:-len(".mp3")] + ".%(ext)s"

    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": output_template,
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "320",
            }
        ],
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "extractor_args": source["extractor_args"],
        **cookie_opts,
        # YouTube's web client format URLs are signature/n-parameter
        # obfuscated; solving that now requires both a JS runtime (node,
        # already installed for the bgutil sidecar - see the Dockerfile) and
        # yt-dlp's actual challenge-solving code, which yt-dlp externalized
        # into a separate "EJS" component. The yt-dlp-ejs pip package
        # (requirements.txt) bundles that locally so it doesn't need to be
        # fetched at runtime (the alternative, --remote-components ejs:github,
        # would mean fetching third-party code from GitHub on every cold
        # start - less reproducible, an extra runtime dependency on GitHub
        # being reachable). Harmless no-op for SoundCloud/Mail.ru (neither
        # needs JS challenge-solving) and degrades to the same warning as
        # before this existed on a machine with no Node installed (e.g. the
        # CLI run outside Docker) - it doesn't hard-fail either way.
        "js_runtimes": JS_RUNTIMES,
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([download_target])
    except Exception:
        # Clean up any partial artifact (a half-written .mp3, or the raw
        # pre-postprocessing stream) so it can't confuse the next source's
        # attempt or the caller's file-exists check.
        for stray in glob.glob(file_path[:-len(".mp3")] + ".*"):
            try:
                os.remove(stray)
            except OSError:
                pass
        raise


def download_track_audio(
    artist: str, title: str, expected_duration_sec: Optional[float], file_path: str
) -> str:
    """Try each source in _AUDIO_SOURCES (YouTube, then SoundCloud, then
    Mail.ru Music) in turn and download/convert the best match to mp3 at
    file_path. Returns the label of whichever source it actually came from
    (e.g. "SoundCloud") - callers that want to know where a track was found
    (download_album() does, to populate AlbumDownloadResult.succeeded_tracks)
    don't have to guess.

    Which search result counts as "the best match" is decided by
    track_matching.pick_match(). Raises TrackNotFoundError (aggregating every
    source's specific rejection reason) once every source has failed.
    """
    failure_reasons = []
    for source in _AUDIO_SOURCES:
        try:
            _download_from_source(source, artist, title, expected_duration_sec, file_path)
            return source["label"]
        except Exception as exc:
            failure_reasons.append(f"{source['label']}: {exc}")

    raise TrackNotFoundError(
        f"Could not find '{title}' on any source - " + "; ".join(failure_reasons)
    )


def tag_mp3(
    file_path: str,
    title: str,
    artist: str,
    album: str,
    track_number: int,
    total_tracks: int,
    cover_path: str | None,
) -> None:
    """Embed ID3 metadata (and cover art) into the mp3 file, replacing any existing tags."""
    try:
        ID3(file_path).delete(file_path)
    except ID3NoHeaderError:
        pass

    audio = ID3()
    audio["TIT2"] = TIT2(encoding=3, text=title)
    audio["TPE1"] = TPE1(encoding=3, text=artist)
    audio["TALB"] = TALB(encoding=3, text=album)
    audio["TRCK"] = TRCK(encoding=3, text=f"{track_number}/{total_tracks}")

    if cover_path and os.path.exists(cover_path):
        with open(cover_path, "rb") as img:
            audio["APIC"] = APIC(
                encoding=3,
                mime="image/jpeg",
                type=3,  # 3 = front cover
                desc="Cover",
                data=img.read(),
            )

    audio.save(file_path, v2_version=3)


def download_album(
    artist_name: str,
    album_name: str,
    dest_root: str = BASE_MUSIC_PATH,
    progress_callback=_default_progress_callback,
    album_ids: Optional[list[str]] = None,
    only_titles: Optional[list[str]] = None,
) -> AlbumDownloadResult:
    """Main pipeline: fetch metadata, download tracks, tag them, all in one album folder.

    Returns an AlbumDownloadResult (destination folder + which tracks
    succeeded/failed). `dest_root` lets callers (e.g. a web backend) redirect
    output to a per-job temp directory instead of the hardcoded
    BASE_MUSIC_PATH. `progress_callback` lets callers observe progress
    structurally instead of scraping stdout. `album_ids` (from a scan) skips
    the by-name search, and `only_titles` limits the download to those tracks;
    if none of them is on the album, the whole album is downloaded.

    Tracks are downloaded into a private staging directory first and only
    promoted to the real "<Artist> - <Album>" folder if at least one
    succeeded - so a totally-failed album (nothing found on any source)
    raises AlbumDownloadError instead of leaving a stray folder behind with
    nothing but a cover image in it.
    """
    sp = get_spotify_client()

    progress_callback("fetching_metadata", artist=artist_name, album=album_name)
    if album_ids:
        real_artist, real_album_name, cover_url, tracklist = fetch_album_metadata_by_ids(sp, album_ids)
    else:
        real_artist, real_album_name, cover_url, tracklist = fetch_album_metadata(
            sp, artist_name, album_name, progress_callback=progress_callback
        )
    if only_titles:
        wanted = {_title_key(title) for title in only_titles}
        tracklist = [t for t in tracklist if _title_key(t["title"]) in wanted] or tracklist

    folder_name = sanitize_filename(f"{real_artist} - {real_album_name}")
    dest_folder = os.path.join(dest_root, folder_name)
    # Reported now (the final destination is already decided), even though
    # nothing exists on disk at this path yet - see the staging/promotion
    # step below.
    progress_callback("output_folder", dest_folder=dest_folder)

    os.makedirs(dest_root, exist_ok=True)
    # Staged as a sibling of dest_folder (same volume => cheap os.rename to
    # promote) rather than the system temp dir, so a leftover from a hard
    # crash shows up right next to where the user is already looking instead
    # of being buried in %TEMP%. The dot-prefix + tempfile's random suffix
    # keeps it short (mitigates Windows MAX_PATH) and unmistakably not a real
    # album folder. Known, accepted limitation: a hard-killed process
    # (kill -9, power loss) skips the except-block cleanup below and leaves
    # this orphaned with no automatic cleanup - not solved here, same
    # category as this repo's other accepted gaps (see web/CLAUDE.md).
    staging_dir = tempfile.mkdtemp(prefix=".staging-", dir=dest_root)

    try:
        cover_path = download_cover_image(cover_url, staging_dir)

        succeeded_tracks: list[dict] = []
        failed_tracks: list[dict] = []

        total = len(tracklist)
        for position, track in enumerate(tracklist, start=1):
            track_num = track["track_number"]
            title = track["title"]
            safe_title = sanitize_filename(title)
            filename = f"{track_num:02d} {safe_title}.mp3"
            file_path = os.path.join(staging_dir, filename)

            duration_ms = track.get("duration_ms")
            expected_duration_sec = duration_ms / 1000 if duration_ms else None

            progress_callback("track_start", position=position, track_number=track_num, total=total, title=title)
            try:
                source = download_track_audio(track.get("artist") or real_artist, title, expected_duration_sec, file_path)
            except Exception as exc:
                reason = f"Failed to download '{title}': {exc}"
                failed_tracks.append({"title": title, "reason": reason})
                progress_callback(
                    "track_done", track_number=track_num, title=title, filename=filename,
                    success=False, error=reason, source=None,
                )
                continue

            if not os.path.exists(file_path):
                reason = f"Expected file not found after download: {file_path}"
                failed_tracks.append({"title": title, "reason": reason})
                progress_callback(
                    "track_done", track_number=track_num, title=title, filename=filename,
                    success=False, error=reason, source=None,
                )
                continue

            try:
                tag_mp3(
                    file_path,
                    title,
                    real_artist,
                    real_album_name,
                    track_num,
                    track["total_tracks"],
                    cover_path,
                )
                succeeded_tracks.append({"title": title, "source": source})
                progress_callback(
                    "track_done", track_number=track_num, title=title, filename=filename,
                    success=True, error=None, source=source,
                )
            except Exception as exc:
                reason = f"Failed to tag '{filename}': {exc}"
                failed_tracks.append({"title": title, "reason": reason})
                progress_callback(
                    "track_done", track_number=track_num, title=title, filename=filename,
                    success=False, error=reason, source=None,
                )

        # The cover was only ever needed for embedding into each track's own
        # tags (see tag_mp3 above) - no reason to also leave a redundant
        # standalone copy sitting in the delivered folder.
        if cover_path and os.path.exists(cover_path):
            os.remove(cover_path)

        if not succeeded_tracks:
            raise AlbumDownloadError(real_artist, real_album_name, failed_tracks)

        if os.path.isdir(dest_folder):
            # Re-running for a previously-partial or already-downloaded
            # album: merge in rather than clobbering the whole folder.
            # Same-named files (e.g. re-downloading a track that failed last
            # time) are overwritten, matching today's always-overwrite-in-place
            # behavior.
            shutil.copytree(staging_dir, dest_folder, dirs_exist_ok=True)
            shutil.rmtree(staging_dir, ignore_errors=True)
        else:
            try:
                os.rename(staging_dir, dest_folder)
            except OSError:
                # Defensive only - staging_dir and dest_folder share
                # dest_root's volume by construction, so this shouldn't
                # actually trigger.
                shutil.copytree(staging_dir, dest_folder, dirs_exist_ok=True)
                shutil.rmtree(staging_dir, ignore_errors=True)
    except Exception:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise

    cookies_stale = _cookies_stale(failed_tracks)
    progress_callback(
        "done", artist=real_artist, album=real_album_name, dest_folder=dest_folder,
        succeeded_tracks=succeeded_tracks, failed_tracks=failed_tracks, cookies_stale=cookies_stale,
    )
    return AlbumDownloadResult(
        dest_folder, real_artist, real_album_name, succeeded_tracks, failed_tracks, cookies_stale
    )


def download_queue_entry(entry: dict) -> AlbumDownloadResult:
    """Download one sync-queue entry: only its missing tracks if it lists any,
    otherwise the whole album."""
    return download_album(
        entry["artist"],
        entry["album"],
        album_ids=entry.get("album_ids"),
        only_titles=entry.get("missing_titles"),
    )


def download_from_queue_file(queue_path: str) -> None:
    """Read a JSON sync queue (as produced by sync_missing.py) and download every album in it."""
    with open(queue_path, "r", encoding="utf-8") as f:
        queue = json.load(f)

    print(f"[Info] Loaded {len(queue)} album(s) from '{queue_path}'.")
    for entry in queue:
        print(f"\n[Info] Downloading '{entry['album']}' by '{entry['artist']}'...")
        try:
            download_queue_entry(entry)
        except (AlbumDownloadError, SpotifyLookupError) as exc:
            # One album failing entirely (nothing found on any source, or
            # missing from Spotify/MusicBrainz both) shouldn't abort the rest
            # of the batch.
            print(f"[Error] {exc}")
            continue


if __name__ == "__main__":
    try:
        if len(sys.argv) > 1:
            # A queue file was passed - download everything in it, no prompts.
            download_from_queue_file(sys.argv[1])
        else:
            artist_input = input("Enter Artist Name: ").strip()
            album_input = input("Enter Album Name: ").strip()

            if not artist_input or not album_input:
                print("[Error] Artist and Album name cannot be empty.")
                sys.exit(1)

            download_album(artist_input, album_input)
    except (SpotifyLookupError, AlbumDownloadError) as exc:
        print(f"[Error] {exc}")
        sys.exit(1)
