"""Shared, cross-user cache of Spotify *catalog* facts - not a per-user cache.

Whether album X has region-locked tracks in market Y is a fact about
Spotify's catalog, true for whoever asks - it doesn't depend on which friend
is scanning. So unlike the per-user scan cache in scan_adapter.py (saved
albums/liked songs/playlists - private "what does this friend have" data,
one file per Spotify user id), the region-lock result for an album is
looked up here once, by whichever friend's scan needs it first, and every
other friend's scan reuses it - cutting the most expensive part of a scan
(2 Spotify API calls per batch of 20 albums) across the whole friend group
instead of paying it once per person.

Keyed by (album_id, market), never just album_id, since lock status is
market-specific and different friends can pick different markets in the
same scan form.

SQLite (stdlib, no new dependency) on the same ephemeral Render disk the
per-user cache files already live on: it survives normal operation (every
friend's scan benefits from every other friend's prior scans for as long as
the instance stays warm) but resets on a spin-down/redeploy, same
limitation as everything else under web/ - see web/CLAUDE.md's "Known
limitations". Not attempting anything fancier (a real hosted DB) given the
scale of a friends-only hobby project.
"""

import json
import os
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from typing import Optional

from sync_missing import LOCK_STATUS_TTL_DAYS

# Much shorter than the lock-status TTL: a new release is the main thing the
# discography lookup is there to find.
ARTIST_ALBUMS_TTL_DAYS = 3

DB_PATH = os.path.join(os.path.dirname(__file__), ".web_scan_cache", "catalog.db")


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS lock_status (
            album_id TEXT NOT NULL,
            market TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            locked_tracks TEXT NOT NULL,
            PRIMARY KEY (album_id, market)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS artist_albums (
            artist_id TEXT NOT NULL,
            market TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            albums TEXT NOT NULL,
            PRIMARY KEY (artist_id, market)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS album_matches (
            artist TEXT NOT NULL,
            album TEXT NOT NULL,
            market TEXT NOT NULL,
            checked_at TEXT NOT NULL,
            match TEXT NOT NULL,
            PRIMARY KEY (artist, album, market)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS charts (
            source TEXT NOT NULL,
            year INTEGER NOT NULL,
            checked_at TEXT NOT NULL,
            albums TEXT NOT NULL,
            PRIMARY KEY (source, year)
        )
        """
    )
    return conn


def get_chart(source: str, year: int, ttl_days: int) -> Optional[list[tuple[str, str]]]:
    """A cached ratings chart as (artist, album) pairs, or None if it isn't
    cached or is older than `ttl_days`."""
    cutoff = (date.today() - timedelta(days=ttl_days)).isoformat()
    with closing(_connect()) as conn, conn:
        row = conn.execute(
            "SELECT albums FROM charts WHERE source = ? AND year = ? AND checked_at >= ?",
            [source, year, cutoff],
        ).fetchone()
    return [tuple(pair) for pair in json.loads(row[0])] if row else None


def set_chart(source: str, year: int, albums: list[tuple[str, str]]) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute(
            "INSERT OR REPLACE INTO charts (source, year, checked_at, albums) VALUES (?, ?, ?, ?)",
            [source, year, date.today().isoformat(), json.dumps(albums)],
        )


def get_album_match(artist: str, album: str, market: str) -> Optional[dict]:
    """Which Spotify album this name was found to be: {} if Spotify doesn't
    have it, or None if that isn't cached or is too old."""
    cutoff = (date.today() - timedelta(days=LOCK_STATUS_TTL_DAYS)).isoformat()
    with closing(_connect()) as conn, conn:
        row = conn.execute(
            "SELECT match FROM album_matches WHERE artist = ? AND album = ? AND market = ? AND checked_at >= ?",
            [artist, album, market, cutoff],
        ).fetchone()
    return json.loads(row[0]) if row else None


def set_album_match(artist: str, album: str, market: str, match: dict) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute(
            "INSERT OR REPLACE INTO album_matches (artist, album, market, checked_at, match) VALUES (?, ?, ?, ?, ?)",
            [artist, album, market, date.today().isoformat(), json.dumps(match)],
        )


def get_artist_albums(artist_id: str, market: str) -> Optional[list[dict]]:
    """An artist's cached discography as listed in `market`, or None if it
    isn't cached or is older than ARTIST_ALBUMS_TTL_DAYS."""
    cutoff = (date.today() - timedelta(days=ARTIST_ALBUMS_TTL_DAYS)).isoformat()
    with closing(_connect()) as conn, conn:
        row = conn.execute(
            "SELECT albums FROM artist_albums WHERE artist_id = ? AND market = ? AND checked_at >= ?",
            [artist_id, market, cutoff],
        ).fetchone()
    return json.loads(row[0]) if row else None


def set_artist_albums(artist_id: str, market: str, albums: list[dict]) -> None:
    with closing(_connect()) as conn, conn:
        conn.execute(
            "INSERT OR REPLACE INTO artist_albums (artist_id, market, checked_at, albums) VALUES (?, ?, ?, ?)",
            [artist_id, market, date.today().isoformat(), json.dumps(albums)],
        )


def get_lock_statuses(album_ids, market: str) -> dict:
    """Return {album_id: [locked_track, ...]} for whichever of `album_ids` have
    a fresh (checked within LOCK_STATUS_TTL_DAYS) cached result for `market`."""
    album_ids = list(album_ids)
    if not album_ids:
        return {}
    cutoff = (date.today() - timedelta(days=LOCK_STATUS_TTL_DAYS)).isoformat()
    placeholders = ",".join("?" * len(album_ids))
    # `with conn:` only wraps the transaction (commit/rollback) - it does NOT
    # close the connection, so `closing()` is needed too or every call leaks
    # a file handle (caught by a Windows PermissionError during cleanup in
    # testing - sqlite's connections aren't auto-closed like most DB-API
    # context managers).
    with closing(_connect()) as conn, conn:
        rows = conn.execute(
            f"SELECT album_id, locked_tracks FROM lock_status "
            f"WHERE market = ? AND checked_at >= ? AND album_id IN ({placeholders})",
            [market, cutoff, *album_ids],
        ).fetchall()
    return {album_id: json.loads(locked_tracks_json) for album_id, locked_tracks_json in rows}


def set_lock_statuses(entries: dict, market: str) -> None:
    """entries: {album_id: [locked_track, ...]} - upserts today's date as checked_at."""
    if not entries:
        return
    today = date.today().isoformat()
    with closing(_connect()) as conn, conn:
        conn.executemany(
            """
            INSERT INTO lock_status (album_id, market, checked_at, locked_tracks)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(album_id, market) DO UPDATE SET
                checked_at = excluded.checked_at,
                locked_tracks = excluded.locked_tracks
            """,
            [(album_id, market, today, json.dumps(tracks)) for album_id, tracks in entries.items()],
        )
