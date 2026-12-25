"""Finds albums a friend probably wants but can't have in their library.

The library scan only sees what someone managed to save. An album that is
blocked in their country can't be saved (or even seen) there, so a new album
by a favorite singer would never show up in it. This works from the artist
instead: take the artists the friend clearly likes, list each one's albums as
they appear in a country that has them, and keep the ones that are blocked at
home. web/scan_adapter.py's _suggest_albums() drives it.
"""

from sync_missing import _album_meta
from track_matching import words

# Liked songs that make someone a favorite artist. One saved album is enough.
MIN_LIKED_SONGS = 5
SAVED_ALBUM_WEIGHT = 5
# A discography takes a call per 10 albums, against a rate limit shared by the
# whole site, so only the most-liked artists are looked up.
MAX_ARTISTS = 500
# Spotify's maximum page size for an artist's albums.
_PAGE_SIZE = 10
_VARIOUS_ARTISTS_ID = "0LyfQWJT6nXafLPZqxe9Of"


def catalog_market(market: str) -> str:
    """The country whose catalog an artist's albums are listed from."""
    return "US" if market != "US" else "GB"


def favorite_artists(cache: dict) -> list[str]:
    """Artist ids by how much of them is liked or saved, most-liked first.
    Playlists don't count: they are often someone else's."""
    scores = dict(cache["liked_songs"].get("artist_counts") or {})
    for album_id in cache["saved_albums"]["album_ids"]:
        artist_id = cache["albums_meta"].get(album_id, {}).get("artist_id")
        if artist_id:
            scores[artist_id] = scores.get(artist_id, 0) + SAVED_ALBUM_WEIGHT
    scores.pop(_VARIOUS_ARTISTS_ID, None)
    ranked = sorted(scores, key=lambda artist_id: -scores[artist_id])
    return [artist_id for artist_id in ranked if scores[artist_id] >= MIN_LIKED_SONGS][:MAX_ARTISTS]


def fetch_discography(sp, artist_id: str, market: str) -> list[dict]:
    """The artist's own albums (no singles, compilations or guest appearances)."""
    albums = []
    # Not sp.artist_albums(): it sends the country as `country`, a parameter
    # Spotify no longer documents.
    page = sp._get(f"artists/{artist_id}/albums", include_groups="album", market=market, limit=_PAGE_SIZE, offset=0)
    while page:
        albums += [
            {**_album_meta(album), "id": album["id"], "total_tracks": album.get("total_tracks") or 0}
            for album in page["items"]
            if album and album.get("id")
        ]
        page = sp.next(page) if page.get("next") else None
    return albums


def _name_key(meta: dict) -> tuple:
    return tuple(words(meta["artist"])), tuple(words(meta["album"]))


def same_album(a: dict, b: dict) -> bool:
    """By name, so it matches across Spotify ids."""
    return _name_key(a) == _name_key(b)


def not_in_library(albums: dict[str, dict], cache: dict, library_ids) -> dict[str, dict]:
    """Drop albums the friend already has, including under another Spotify id
    (the same album often has a different one in each country)."""
    library_ids = set(library_ids)
    known = {_name_key(cache["albums_meta"][i]) for i in library_ids if i in cache["albums_meta"]}
    return {
        album_id: album for album_id, album in albums.items()
        if album_id not in library_ids and _name_key(album) not in known
    }


def is_blocked(album: dict, locked_tracks: list) -> bool:
    """Most of the album is locked. One missing bonus track doesn't make an
    album that's otherwise available worth suggesting."""
    return len(locked_tracks) * 2 > album["total_tracks"]
