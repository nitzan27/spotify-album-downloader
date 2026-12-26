"""Reads users' rating charts from Album of the Year and Rate Your Music.

Neither site has a public API, and both discourage automated access, so this is
deliberately light: a few pages with a pause between them, kept for days, with
an honest User-Agent and no way around a block. When a site refuses, the answer
is to open the chart in a browser and paste it into the site, which goes
through the same parser (parse_chart).
"""

import re
import time
from datetime import date
from html.parser import HTMLParser

import requests

from web import catalog_cache

_USER_AGENT = "spotify-album-downloader/1.0 (personal chart reader)"
# pages: how many to read. pause: seconds between them.
SOURCES = {
    "aoty": {
        "name": "Album of the Year",
        "url": "https://www.albumoftheyear.org/ratings/user-highest-rated/{year}/",
        "pages": 4,
        "pause": 5,
    },
    "rym": {
        "name": "Rate Your Music",
        "url": "https://rateyourmusic.com/charts/top/album/{year}/",
        "pages": 2,
        "pause": 10,
    },
}
MAX_ALBUMS = 300
# This year's chart still moves; older ones hardly do.
_TTL_DAYS_CURRENT, _TTL_DAYS_PAST = 7, 60
# After a refusal, leave the site alone for a while.
_BLOCK_MEMORY_SECONDS = 3600
_blocked_until: dict[str, float] = {}

_AOTY_ALBUM = re.compile(r"/album/\d+[^/]*\.php")
_RYM_RELEASE = re.compile(r"/release/(album|mixtape)/")
_RYM_ARTIST = re.compile(r"/artist/")
_NUMBERED = re.compile(r"^\s*\d{1,3}\s*[.)]\s+(.+)$")
_DASH = re.compile(r"\s+[-\u2013\u2014]\s+")


class ChartError(RuntimeError):
    """The chart couldn't be read. The message is fit to show."""


class _Links(HTMLParser):
    """Every link on a page, as (href, text)."""

    def __init__(self):
        super().__init__()
        self.links: list[tuple[str, str]] = []
        self._href, self._text = None, []
        # Album of the Year also names each row's album in a <meta> tag.
        self.names: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "meta" and dict(attrs).get("itemprop") == "name":
            self.names.append(dict(attrs).get("content") or "")
        if tag == "a":
            self._href, self._text = dict(attrs).get("href") or "", []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join("".join(self._text).split())))
            self._href = None


def _from_html(html: str) -> list[tuple[str, str]]:
    parser = _Links()
    parser.feed(html)
    albums, title = [], None
    for href, text in parser.links:
        if not text:  # a cover picture
            continue
        if _AOTY_ALBUM.search(href):
            parts = _DASH.split(text, maxsplit=1)
            if len(parts) == 2:
                albums.append((parts[0], parts[1]))
        elif _RYM_RELEASE.search(href):
            title = text
        elif title and _RYM_ARTIST.search(href):  # the first artist after a title
            albums.append((text, title))
            title = None
    if not albums:
        pairs = (_DASH.split(name, maxsplit=1) for name in parser.names)
        albums = [(pair[0], pair[1]) for pair in pairs if len(pair) == 2]
    return albums


def _from_text(text: str) -> list[tuple[str, str]]:
    """Lines of "Artist - Album". If any are numbered, as in a copied chart,
    only those count, so the dates and genres between them are ignored."""
    lines = text.splitlines()
    numbered = [match.group(1) for line in lines if (match := _NUMBERED.match(line))]
    pairs = (_DASH.split(line.strip(), maxsplit=1) for line in numbered or lines)
    return [(artist, album) for artist, album in (p for p in pairs if len(p) == 2) if artist and album]


def parse_chart(text: str = "", html: str = "") -> list[tuple[str, str]]:
    """(artist, album) pairs, in chart order, from a copied or saved chart page
    or from typed lines. The page's links are trusted over its plain text."""
    albums = _from_html(html or text) or _from_text(text)
    return list(dict.fromkeys(albums))[:MAX_ALBUMS]


def _fetch_page(url: str) -> str | None:
    """The page's HTML, or None past the last page."""
    try:
        response = requests.get(url, headers={"User-Agent": _USER_AGENT}, timeout=20)
    except requests.RequestException as exc:
        raise ChartError("couldn't be reached") from exc
    if response.status_code == 404:
        return None
    if response.status_code != 200:
        raise ChartError(f"refused the request (HTTP {response.status_code})")
    return response.text


def fetch_chart(source: str, year: int) -> list[tuple[str, str]]:
    """A year's chart, best rated first, from the cache when it's fresh enough."""
    site = SOURCES[source]
    ttl = _TTL_DAYS_CURRENT if year >= date.today().year else _TTL_DAYS_PAST
    cached = catalog_cache.get_chart(source, year, ttl)
    if cached:
        return cached
    advice = " Open the chart in your browser and paste it here instead."
    if time.monotonic() < _blocked_until.get(source, 0):
        raise ChartError(f"{site['name']} refused us a little while ago.{advice}")

    albums: list[tuple[str, str]] = []
    base = site["url"].format(year=year)
    for page in range(1, site["pages"] + 1):
        if page > 1:
            time.sleep(site["pause"])
        try:
            html = _fetch_page(base if page == 1 else f"{base}{page}/")
            found = _from_html(html) if html else []
            if page == 1 and not found:
                # A bot check answers 200 with no chart in it.
                raise ChartError("didn't send a readable chart")
        except ChartError as exc:
            print(f"[charts] {source} {year} page {page}: {exc}", flush=True)
            _blocked_until[source] = time.monotonic() + _BLOCK_MEMORY_SECONDS
            if albums:  # use what arrived, but don't keep a partial chart
                return list(dict.fromkeys(albums))
            raise ChartError(f"{site['name']} {exc}.{advice}") from exc
        if not found:
            break
        albums += found

    albums = list(dict.fromkeys(albums))
    catalog_cache.set_chart(source, year, albums)
    return albums
