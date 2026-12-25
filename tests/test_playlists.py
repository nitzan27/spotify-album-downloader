import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from spotipy.exceptions import SpotifyException

    import sync_missing
except ImportError as exc:  # track_matching's tests run without any dependencies
    raise unittest.SkipTest(f"needs requirements.txt installed: {exc}")


class FakeSpotify:
    def __init__(self, *answers):
        self.answers = list(answers)

    def current_user_playlists(self, limit):
        names, total = self.answers.pop(0)
        return {"items": [{"id": name} for name in names], "total": total, "next": None}


class ListPlaylistsTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(sync_missing.time, "sleep")
        patch.start()
        self.addCleanup(patch.stop)

    def names(self, sp):
        return [playlist["id"] for playlist in sync_missing._list_playlists(sp)]

    def test_full_list_is_asked_for_once(self):
        self.assertEqual(self.names(FakeSpotify((["a", "b"], 2))), ["a", "b"])

    def test_empty_list_is_asked_for_again(self):
        self.assertEqual(self.names(FakeSpotify(([], 0), (["a"], 1))), ["a"])

    def test_no_playlists_at_all_is_fine(self):
        self.assertEqual(self.names(FakeSpotify(([], 0), ([], 0))), [])

    def test_short_list_stops_the_scan_as_recoverable(self):
        with self.assertRaises(SpotifyException) as caught:
            self.names(FakeSpotify((["a"], 3), (["a"], 3)))
        self.assertIn(caught.exception.http_status, sync_missing._RECOVERABLE_HTTP_STATUSES)


if __name__ == "__main__":
    unittest.main()
