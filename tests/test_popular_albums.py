import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from spotipy.exceptions import SpotifyException

    from web import catalog_cache, popular_albums
except ImportError as exc:
    raise unittest.SkipTest(f"needs requirements.txt installed: {exc}")


class FakeSpotify:
    """Has every album searched for, two tracks each; `blocked` ones have none in IL."""

    def __init__(self, blocked=(), absent=(), fail_after=None):
        self.blocked, self.absent, self.fail_after = blocked, absent, fail_after
        self.searches = 0
        self.edition_searches = 0
        self.local_edition = set()

    def search(self, q, type, limit, market):
        if market == "IL":  # what the home country lists
            self.edition_searches += 1
            name, artist = q.removeprefix("album:").split(" artist:")
            found = [{"id": f"{name} (IL)", "name": name, "total_tracks": 2, "images": [],
                      "artists": [{"id": artist, "name": artist}]}] if name in self.local_edition else []
            return {"albums": {"items": found}}
        if self.searches == self.fail_after:
            raise SpotifyException(429, -1, "slow down")
        self.searches += 1
        name, artist = q.removeprefix("album:").split(" artist:")
        if name in self.absent:
            return {"albums": {"items": []}}
        item = {"id": name, "name": name, "total_tracks": 2, "images": [], "artists": [{"id": artist, "name": artist}]}
        return {"albums": {"items": [{**item, "id": "single", "album_type": "single"}, {**item, "album_type": "album"}]}}

    def albums(self, ids, market=None):
        def tracks(album_id):
            count = 0 if market == "IL" and album_id in self.blocked else 2
            return [{"track_number": n + 1, "name": f"{album_id} {n + 1}"} for n in range(count)]

        return {"albums": [{"id": i, "tracks": {"items": tracks(i), "next": None}} for i in ids]}


class PopularTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for patch in (
            mock.patch.object(catalog_cache, "DB_PATH", os.path.join(folder.name, "catalog.db")),
            mock.patch.object(popular_albums.time, "sleep"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def run_job(self, sp, popular):
        job = SimpleNamespace(market="IL", progress="", results=None)
        with (
            mock.patch.object(popular_albums, "get_spotify_client", return_value=sp),
            mock.patch.object(popular_albums, "fetch_popular", return_value=popular),
        ):
            popular_albums.process_popular_job(job)
        return job

    def test_keeps_blocked_albums_in_order_of_popularity(self):
        sp = FakeSpotify(blocked={"Virgin", "Mezzanine"}, absent={"Rare"})
        popular = [("Massive Attack", "Mezzanine"), ("X", "Rare"), ("Radiohead", "Kid A"), ("Lorde", "Virgin")]
        job = self.run_job(sp, popular)
        self.assertEqual([r["album"] for r in job.results], ["Mezzanine", "Virgin"])
        self.assertEqual(job.results[0]["album_ids"], ["Mezzanine"])
        self.assertTrue(job.results[0]["popular"])
        self.run_job(sp, popular)
        self.assertEqual(sp.searches, 4)  # the second run came from the cache, misses included

    def test_an_album_with_a_playable_local_edition_is_not_suggested(self):
        sp = FakeSpotify(blocked={"Scorpion", "Virgin"})
        sp.local_edition = {"Scorpion"}
        job = self.run_job(sp, [("Drake", "Scorpion"), ("Lorde", "Virgin")])
        self.assertEqual([r["album"] for r in job.results], ["Virgin"])

    def test_a_rate_limit_delivers_what_was_found_and_resumes(self):
        popular = [("Lorde", f"Album {n:02}") for n in range(30)]
        blocked = {"Album 00", "Album 29"}
        job = self.run_job(FakeSpotify(blocked, fail_after=25), popular)
        self.assertEqual([r["album"] for r in job.results], ["Album 00"])
        self.assertIn("try again later", job.progress)
        sp = FakeSpotify(blocked)
        self.assertEqual(len(self.run_job(sp, popular).results), 2)
        self.assertEqual(sp.searches, 5)

    def test_fails_clearly_when_nothing_was_checked(self):
        with self.assertRaisesRegex(RuntimeError, "Spotify"):
            self.run_job(FakeSpotify(fail_after=0), [("Lorde", "Virgin")])

    def test_a_pasted_chart_keeps_its_blocked_albums(self):
        job = SimpleNamespace(market="IL", progress="", results=None, chart_albums=[("Lorde", "Virgin"), ("X", "Kid A")])
        with mock.patch.object(popular_albums, "get_spotify_client", return_value=FakeSpotify(blocked={"Virgin"})):
            popular_albums.process_chart_job(job)
        self.assertEqual([(r["album"], r["chart"]) for r in job.results], [("Virgin", True)])
        self.assertIn("2 album(s) checked: 1 blocked", job.progress)

    def test_charts_are_mixed_and_no_artist_fills_them(self):
        charts = {
            "all_time": [("Radiohead", "Kid A"), ("Lorde", "Virgin")],
            "this_year": [("BTS", f"Album {n}") for n in range(9)] + [("Radiohead", "Kid A")],
        }

        def get(url, params, **kwargs):
            entries = charts.get(params["range"], []) if params["offset"] == 0 else []
            groups = [{"artist_name": artist, "release_group_name": album} for artist, album in entries]
            return SimpleNamespace(
                status_code=200, raise_for_status=lambda: None, json=lambda: {"payload": {"release_groups": groups}}
            )

        with mock.patch.object(popular_albums.requests, "get", get):
            popular = popular_albums.fetch_popular()
        self.assertEqual(popular[:3], [("Radiohead", "Kid A"), ("BTS", "Album 0"), ("Lorde", "Virgin")])
        self.assertEqual(sum(artist == "BTS" for artist, _ in popular), 5)
        self.assertEqual(popular.count(("Radiohead", "Kid A")), 1)

    def test_a_dropped_connection_is_retried(self):
        page = SimpleNamespace(status_code=204, raise_for_status=lambda: None)
        dropped = popular_albums.requests.ConnectionError("reset")
        with mock.patch.object(popular_albums.requests, "get", side_effect=[dropped, page, page, page]) as get:
            self.assertEqual(popular_albums.fetch_popular(), [])
        self.assertEqual(get.call_count, 4)
        with mock.patch.object(popular_albums.requests, "get", side_effect=dropped):
            with self.assertRaises(popular_albums.requests.ConnectionError):
                popular_albums.fetch_popular()


if __name__ == "__main__":
    unittest.main()
