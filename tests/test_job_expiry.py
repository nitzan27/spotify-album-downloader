import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
try:
    from web import jobs
except ImportError as exc:
    raise unittest.SkipTest(f"needs requirements.txt installed: {exc}")


class ExpiryTest(unittest.TestCase):
    def test_a_waiting_job_never_expires_and_a_finished_one_counts_from_its_end(self):
        old = jobs.time.time() - 2 * jobs.JOB_TTL_SECONDS
        job = jobs.Job(id="x", job_type="download", created_at=old)
        for status in ("queued", "running"):
            job.status = status
            self.assertFalse(jobs._is_expired(job))
        job.status, job.finished_at = "done", jobs.time.time()
        self.assertFalse(jobs._is_expired(job))
        job.finished_at = old
        self.assertTrue(jobs._is_expired(job))


if __name__ == "__main__":
    unittest.main()
