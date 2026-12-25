"""Run with: python -m unittest discover tests"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from track_matching import pick_album, pick_match


def result(title, duration, channel="Some Uploader"):
    return {"title": title, "duration": duration, "channel": channel}


class PickMatchTest(unittest.TestCase):
    def check(self, artist, title, duration, wrong, right=None):
        """`right` must win over every `wrong` result, and none of the wrong
        ones may be accepted when it's missing."""
        self.assertIsNone(pick_match(wrong, artist, title, duration)[0])
        if right:
            self.assertIs(pick_match([*wrong, right], artist, title, duration)[0], right)

    def test_other_artist_with_same_song_name(self):
        self.check("Clairo", "Sofia", 188, [result("Alvaro Soler - Sofia", 188, "Alvaro Soler")],
                   result("Clairo - Sofia (Official Audio)", 189))
        self.check("Clairo", "Bags", 260, [result("Bags", 260, "Some Other Band")], result("Bags", 261, "Clairo - Topic"))

    def test_other_song_by_same_artist(self):
        self.check("Clairo", "Alewife", 205, [result("Clairo - Alewives", 205), result("Clairo - Amoeba", 205)],
                   result("Clairo - Alewife", 206))
        self.check("Beach House", "Space Song", 320, [result("Beach House - Sparks", 320)],
                   result("Beach House - Space Song", 321))

    def test_part_numbers(self):
        self.check("Pink Floyd", "Another Brick in the Wall, Pt. 2", 239,
                   [result("Pink Floyd - Another Brick in the Wall, Pt. 1", 239),
                    result("Pink Floyd - Another Brick In The Wall (Part 3)", 239)],
                   result("Pink Floyd - Another Brick In The Wall, Part II (Official Music Video)", 245))

    def test_other_versions(self):
        for version in ("(Reverb + 8D Audio)", "(Demo)", "en vivo", "(Piano Version)", "(הופעה חיה)", "Remix", "(Live at KEXP)"):
            with self.subTest(version):
                self.check("Clairo", "Bags", 260, [result(f"Clairo - Bags {version}", 260)],
                           result("Clairo - Bags (Official Video)", 264))
        self.check("Clairo", "Bags", 260, [result("Clairo - Bags", 260, "Sing King Karaoke")])

    def test_version_word_in_wanted_title(self):
        self.check("Oasis", "Live Forever", 276, [], result("Oasis - Live Forever (Official Video)", 276))
        self.check("Nirvana", "About a Girl - Live", 217, [], result("Nirvana - About A Girl (Live)", 218))

    def test_qualifiers_written_differently(self):
        self.check("Clairo", "Bags - Recorded at Electric Lady", 250, [],
                   result("Clairo - Bags (Recorded at Electric Lady)", 250))
        self.check("The Beatles", "Here Comes The Sun - Remastered 2009", 185, [],
                   result("Beatles - Here Comes The Sun (2019 Mix)", 186))
        self.check("Beyoncé", "Don't Hurt Yourself (feat. Jack White)", 233, [],
                   result("Beyonce ft. Jack White: Dont Hurt Yourself", 234, "BeyoncéVEVO"))

    def test_artist_only_in_channel(self):
        self.check("Tyler, The Creator", "EARFQUAKE", 190, [], result("EARFQUAKE", 190, "Tyler, The Creator"))
        self.check("Clairo", "Bags", 260, [], result("Bags", 260, "ClairoVEVO"))

    def test_extra_words_need_the_exact_length(self):
        self.check("Lana Del Rey", "Love", 272, [result("Lana Del Rey - Love Me Again", 260), result("Lana Del Rey - Love Song", 260)])

    def test_official_upload_wins_a_near_tie(self):
        official = result("Bags", 262, "Clairo - Topic")
        self.assertIs(pick_match([result("Clairo - Bags", 260), official], "Clairo", "Bags", 260)[0], official)

    def test_unknown_duration_still_checks_the_song(self):
        self.check("Clairo", "Bags", None, [result("Clairo - Bags and more hits", 3000), result("Bags", 260, "Other")],
                   result("Clairo - Bags", 260))

    def test_hebrew(self):
        self.check("שלמה ארצי", "תרקוד", 240, [result("שלמה ארצי - תרקוד (קריוקי)", 240)],
                   result("שלמה ארצי - תרקוד - הקליפ הרשמי", 243))

    def test_nothing_and_no_length_match_are_explained(self):
        self.assertIn("none of 1", pick_match([result("x", 1)], "Clairo", "Bags", 260)[1])
        self.assertIn("closest was 30s", pick_match([result("Clairo - Bags", 30)], "Clairo", "Bags", 260)[1])


class PickAlbumTest(unittest.TestCase):
    def album(self, artist, name):
        return {"artists": [{"name": artist}], "name": name}

    def test_right_album_over_first_result(self):
        right = self.album("Clairo", "Immunity")
        self.assertIs(pick_album([self.album("Clairo Tribute Band", "Immunity Covers"), right], "clairo", "immunity"), right)

    def test_unrelated_album_is_rejected(self):
        self.assertIsNone(pick_album([self.album("Tribute Band", "Totally Other Album")], "Clairo", "Immunity"))

    def test_typo_edition_and_transliteration_are_accepted(self):
        for wanted, found in ((("daft pnk", "discovry"), ("Daft Punk", "Discovery")),
                              (("Clairo", "Sling"), ("Clairo", "Sling (Deluxe)")),
                              (("עידן רייכל", "ממעמקים"), ("Idan Raichel", "Mima'amakim"))):
            with self.subTest(wanted):
                self.assertIsNotNone(pick_album([self.album(*found)], *wanted))


if __name__ == "__main__":
    unittest.main()
