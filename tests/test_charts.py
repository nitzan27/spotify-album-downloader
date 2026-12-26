import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from web import catalog_cache, charts
except ImportError as exc:
    raise unittest.SkipTest(f"needs requirements.txt installed: {exc}")

AOTY = """
<div><a href="/album/1-lorde-virgin.php"><img src="x.jpg"></a>
<h2><span>1.</span> <a href="/album/1-lorde-virgin.php">Lorde - Virgin</a></h2>
<a href="/genre/1-pop/">Pop</a></div>
<h2><a href="https://www.albumoftheyear.org/album/2-x.php">Massive Attack - Mezzanine</a></h2>
"""
RYM = """
<a href="/release/album/radiohead/kid-a/"><img></a>
<a href="/release/album/radiohead/kid-a/">Kid A</a> <a href="/artist/radiohead">Radiohead</a>
<a href="/genre/art-rock/">Art Rock</a>
<a href="https://rateyourmusic.com/release/mixtape/a/b/">Some <b>Tape</b></a>
<a href="/artist/a">A</a> &amp; <a href="/artist/b">B</a>
"""


class ParseTest(unittest.TestCase):
    def test_pages_and_pasted_html(self):
        self.assertEqual(charts.parse_chart(html=AOTY), [("Lorde", "Virgin"), ("Massive Attack", "Mezzanine")])
        self.assertEqual(charts.parse_chart(html=RYM), [("Radiohead", "Kid A"), ("A", "Some Tape")])

    def test_names_in_meta_tags_are_the_fallback(self):
        html = '<div class="albumListRow"><meta itemprop="name" content="Lorde - Virgin"></div>'
        self.assertEqual(charts.parse_chart(html=html), [("Lorde", "Virgin")])

    def test_a_copied_chart_as_plain_text_takes_only_the_numbered_lines(self):
        text = "Highest Rated - 2026\n1. Lorde - Virgin\nJune 27 - 2025\nUSER SCORE\n2. Jay-Z - 4:44\n"
        self.assertEqual(charts.parse_chart(text), [("Lorde", "Virgin"), ("Jay-Z", "4:44")])

    def test_typed_lines(self):
        text = "Lorde - Virgin\n\njust words\nBjörk – Post\nLorde - Virgin"
        self.assertEqual(charts.parse_chart(text), [("Lorde", "Virgin"), ("Björk", "Post")])


class FetchTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for patch in (
            mock.patch.object(catalog_cache, "DB_PATH", os.path.join(folder.name, "catalog.db")),
            mock.patch.object(charts.time, "sleep"),
            mock.patch.dict(charts._blocked_until, clear=True),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def get(self, *pages):
        responses = [SimpleNamespace(status_code=status, text=text) for status, text in pages]
        return mock.patch.object(charts.requests, "get", side_effect=responses)

    def test_a_chart_is_fetched_once(self):
        with self.get((200, AOTY), (404, "")) as get:
            first = charts.fetch_chart("aoty", 2020)
            self.assertEqual(charts.fetch_chart("aoty", 2020), first)
        self.assertEqual(get.call_count, 2)

    def test_a_refusal_is_reported_and_the_site_left_alone(self):
        for page in ((403, ""), (200, "<title>Just a moment...</title>")):
            charts._blocked_until.clear()
            with self.get(page) as get:
                for _ in range(2):
                    with self.assertRaisesRegex(charts.ChartError, "paste"):
                        charts.fetch_chart("rym", 2020)
            self.assertEqual(get.call_count, 1)

    def test_a_partial_chart_is_used_but_not_kept(self):
        with self.get((200, RYM), (429, "")):
            self.assertEqual(len(charts.fetch_chart("rym", 2020)), 2)
        self.assertIsNone(catalog_cache.get_chart("rym", 2020, 60))


if __name__ == "__main__":
    unittest.main()
