import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from album_downloader import AlbumDownloadError
    from web import downloader_adapter
    from web.jobs import Job
except ImportError as exc:
    raise unittest.SkipTest(f"needs requirements.txt installed: {exc}")


class DownloadJobTest(unittest.TestCase):
    def test_a_total_failure_keeps_each_tracks_reason(self):
        failed = [{"title": "Juna", "reason": "YouTube: Video unavailable"}]
        job = Job(id="x", job_type="download", artist="Clairo", album="Charm")
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(downloader_adapter, "_job_dir", return_value=folder), \
                mock.patch.object(downloader_adapter, "download_album",
                                  side_effect=AlbumDownloadError("Clairo", "Charm", failed)):
            with self.assertRaises(AlbumDownloadError):
                downloader_adapter.process_job(job)
        self.assertEqual((job.failed_tracks, job.total_tracks), (failed, 1))


if __name__ == "__main__":
    unittest.main()
