import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from spotipy.exceptions import SpotifyException

    from sync_missing import _empty_cache, _gather_liked_song_albums
    from web import artist_suggestions, catalog_cache, scan_adapter
except ImportError as exc:  # track_matching's tests run without any dependencies
    raise unittest.SkipTest(f"needs requirements.txt installed: {exc}")


def album(album_id, name, artist="Clairo", artist_id="clairo", tracks=2):
    return {
        "id": album_id, "name": name, "total_tracks": tracks, "images": [],
        "artists": [{"id": artist_id, "name": artist}],
    }


class FakeSpotify:
    """A catalog where every album has two tracks, and `blocked` ones have
    none of them in IL."""

    def __init__(self, discography, blocked=(), partly_blocked=(), fail_albums=False):
        self.discography, self.blocked, self.partly_blocked = discography, blocked, partly_blocked
        self.fail_albums = fail_albums
        self.calls = []

    def _internal_call(self, *args):
        raise AssertionError("not used")

    def _get(self, path, **params):
        self.calls.append((path, params))
        if path == "artists/gone/albums":
            raise SpotifyException(404, -1, "not found")
        start = params["offset"]
        items = self.discography[start:start + params["limit"]]
        more = start + params["limit"] < len(self.discography)
        return {"items": items, "next": {**params, "path": path, "offset": start + params["limit"]} if more else None}

    def next(self, page):
        params = dict(page["next"])
        return self._get(params.pop("path"), **params)

    def albums(self, ids, market=None):
        if self.fail_albums:
            raise SpotifyException(429, -1, "slow down", headers={"Retry-After": "9000"})
        found = []
        for album_id in ids:
            count = 2
            if market == "IL":
                count = 0 if album_id in self.blocked else 1 if album_id in self.partly_blocked else 2
            tracks = [{"track_number": n + 1, "name": f"{album_id} {n + 1}"} for n in range(count)]
            found.append({"id": album_id, "tracks": {"items": tracks, "next": None}})
        return {"albums": found}


class SuggestionsTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for patch in (
            mock.patch.object(catalog_cache, "DB_PATH", os.path.join(folder.name, "catalog.db")),
            mock.patch.object(scan_adapter.time, "sleep"),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.cache = _empty_cache()
        self.cache["liked_songs"]["artist_counts"] = {"clairo": 9}
        self.job = SimpleNamespace(market="IL", progress="")

    def suggest(self, sp, library_ids=()):
        with mock.patch.object(scan_adapter, "get_spotify_client", return_value=sp):
            return scan_adapter._suggest_albums(self.cache, library_ids, self.job, {"count": 0})

    def test_suggests_only_blocked_albums_outside_the_library(self):
        self.cache["albums_meta"]["lib"] = {"artist": "Clairo", "album": "Sling"}
        sp = FakeSpotify(
            [album("new", "Charm"), album("sling-us", "Sling"), album("open", "Immunity"), album("bonus", "Diary")],
            blocked={"new", "sling-us"}, partly_blocked={"bonus"},
        )
        results, complete = self.suggest(sp, ["lib"])
        self.assertTrue(complete)
        self.assertEqual([r["album"] for r in results], ["Charm"])
        self.assertEqual(results[0]["missing_titles"], ["new 1", "new 2"])
        self.assertEqual(results[0]["album_ids"], ["new"])
        self.assertTrue(results[0]["suggested"])

    def test_lists_the_whole_discography_from_another_country_once(self):
        sp = FakeSpotify([album(f"a{n}", f"Album {n}") for n in range(23)], blocked={"a22"})
        results, _ = self.suggest(sp)
        self.assertEqual([r["album"] for r in results], ["Album 22"])
        self.assertEqual([p["offset"] for _, p in sp.calls], [0, 10, 20])
        self.assertEqual({p["market"] for _, p in sp.calls}, {"US"})
        self.suggest(sp)
        self.assertEqual(len(sp.calls), 3)

    def test_rate_limit_keeps_the_scan_alive_and_resumes(self):
        discography = [album("new", "Charm")]
        self.assertEqual(self.suggest(FakeSpotify(discography, fail_albums=True)), ([], False))
        results, complete = self.suggest(FakeSpotify([], blocked={"new"}))
        self.assertEqual(([r["album"] for r in results], complete), (["Charm"], True))

    def test_a_missing_artist_does_not_stop_the_rest(self):
        self.cache["liked_songs"]["artist_counts"] = {"gone": 20, "clairo": 9}
        results, complete = self.suggest(FakeSpotify([album("new", "Charm")], blocked={"new"}))
        self.assertEqual((len(results), complete), (1, True))

    def test_favorite_artists(self):
        self.cache["liked_songs"]["artist_counts"] = {"few": 4, "many": 30, "some": 5, "0LyfQWJT6nXafLPZqxe9Of": 99}
        self.cache["saved_albums"]["album_ids"] = ["s1", "s2", "old"]
        self.cache["albums_meta"] = {
            "s1": {"artist_id": "saved"}, "s2": {"artist_id": "saved"}, "old": {"artist": "No id"},
        }
        self.assertEqual(artist_suggestions.favorite_artists(self.cache), ["many", "saved", "some"])

    def test_liked_songs_are_counted_per_artist_once(self):
        songs = [{"track": {"id": f"t{n}", "album": album("x", "X"), "artists": [{"id": "clairo"}]}} for n in range(3)]
        sp = SimpleNamespace(current_user_saved_tracks=lambda limit, offset: {"items": songs, "total": 3, "next": None})
        cache = _empty_cache()
        for _ in range(2):
            _gather_liked_song_albums(sp, cache, lambda msg: None)
        self.assertEqual(cache["liked_songs"]["artist_counts"], {"clairo": 3})


if __name__ == "__main__":
    unittest.main()
