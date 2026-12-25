"""Decides whether a search result is really the track we want.

Identity first, duration second: a candidate has to name the right artist and
the right song before its length is even looked at. Length alone (or a fuzzy
title score) can't tell "Pt. 1" from "Pt. 2", or two artists' songs that share
a name - see tests/test_track_matching.py for the cases this exists for.

Rejecting everything is a fine outcome: the caller moves on to its next
source, and a track reported as missing beats a wrong one delivered silently.
"""

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Optional

# Generous on purpose for a candidate whose title is exactly the song: music
# videos and other masterings often differ from Spotify's length.
_EXACT_TOLERANCE_SECONDS = 25
_EXACT_TOLERANCE_RATIO = 0.20
# A title with unexplained extra words ("Love Me Again" for "Love") has to
# match the length almost exactly to be believed.
_EXTRA_WORDS_TOLERANCE_SECONDS = 3
# Within this, a length difference is noise and an official upload wins.
_CLOSE_SECONDS = 5

# Words meaning "a different version of the song". Only counts against a
# candidate if the wanted title/artist doesn't use the word itself. Words that
# are routinely part of official titles (edit, mix, version, session,
# remaster) are left out: they would reject correct results constantly.
_VERSION_WORDS = re.compile(
    r"\b(live|remix|cover|acoustic|instrumental|karaoke|tribute|unplugged|acapella|a cappella|"
    r"mashup|medley|sped up|slowed|nightcore|type beat|backing track|midi|recreation|practice|"
    r"demo|8d|reverb|piano|guitar|drum|bass boosted|lesson|tutorial|reaction|en vivo|ao vivo|"
    r"לייב|הופעה|בהופעה|קאבר|קריוקי|רמיקס|אקוסטי)\b"
)
# Uploaders that only publish re-recordings, often without saying so in the title.
_VERSION_CHANNEL_WORDS = re.compile(r"\b(karaoke|tribute|covers?|nightcore|8d|קריוקי|קאברים)\b")

# Words that say how a song was uploaded, not which song it is.
_NOISE_WORDS = set(
    "official audio video music lyric lyrics visualizer visualiser hd hq 4k uhd mv clip explicit clean "
    "remaster remastered remasterizado stereo mono full topic vevo with version album "
    "קליפ רשמי הקליפ הרשמי מילים אודיו".split()
)
_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9"}

_FEAT = re.compile(r"[(\[]\s*(?:feat|ft|featuring)\b[^)\]]*[)\]]|\s(?:feat|ft|featuring)\b(?:(?!\s[-–—]\s|[:|]).)*", re.IGNORECASE)
_BRACKETED = re.compile(r"[(\[][^)\]]*[)\]]")
_SEPARATORS = re.compile(r"\s[-–—~]\s|:\s|\s*[|•]\s*")
# "Song - Remastered 2009", "Song (2011 Remaster)": the same recording.
_REMASTER = re.compile(r"\s-\s[^-]*\bremaster(?:ed)?\b.*$|[(\[][^)\]]*\bremaster(?:ed)?\b[^)\]]*[)\]]", re.IGNORECASE)


def _fold(text: str) -> str:
    """Lowercase, and drop accents ("Beyoncé" -> "beyonce")."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    return unicodedata.normalize("NFC", "".join(c for c in decomposed if unicodedata.category(c) != "Mn")).lower()


def words(text: str) -> list[str]:
    text = re.sub(r"['’`´״׳]", "", _fold(text)).replace("&", " and ")
    result = re.sub(r"[^\w]|_", " ", text).split()
    for i, word in enumerate(result):
        if word in ("pt", "pts"):
            result[i] = "part"
        elif i and result[i - 1] == "part":
            result[i] = _ROMAN.get(word, word)
    return result


def _contains(haystack: list[str], needle: list[str]) -> bool:
    size = len(needle)
    return size > 0 and any(haystack[i : i + size] == needle for i in range(len(haystack) - size + 1))


def _without(haystack: list[str], needle: list[str]) -> list[str]:
    size = len(needle)
    for i in range(len(haystack) - size + 1):
        if size and haystack[i : i + size] == needle:
            return haystack[:i] + haystack[i + size :]
    return haystack


def _artist_words(artist: str) -> list[str]:
    result = words(artist)
    return result[1:] if len(result) > 1 and result[0] == "the" else result


def _channel(entry: dict) -> str:
    return entry.get("channel") or entry.get("uploader") or ""


def _is_artist_channel(channel: str, artist: list[str]) -> bool:
    """The artist's own channel, including "Artist - Topic" and "ArtistVEVO"."""
    compact = "".join(w for w in words(channel) if w != "the")
    return re.sub(r"(topic|vevo|official|music)+$", "", compact) == "".join(artist)


def _song_words(title: str) -> list[str]:
    return words(_FEAT.sub(" ", _REMASTER.sub(" ", title))) or words(title)


def _title_match(candidate_title: str, artist: list[str], song: list[str]) -> Optional[str]:
    """"exact" if the title is just the song (plus artist and upload noise),
    "extra" if the song's words are there among others, None if they aren't."""
    title = _FEAT.sub(" ", candidate_title)
    if not _contains(words(title), song):
        return None
    for text in (title, _BRACKETED.sub(" ", title)):
        for part in (text, *_SEPARATORS.split(text)):
            part_words = words(part)
            for rest in (part_words, _without(part_words, artist)):
                if rest == song or _contains(rest, song) and all(w in _NOISE_WORDS for w in _without(rest, song)):
                    return "exact"
    return "extra"


def _is_other_version(entry: dict, artist: str, title: str) -> bool:
    wanted = " ".join(words(f"{artist} {title}"))
    found = set(_VERSION_WORDS.findall(" ".join(words(entry["title"]))))
    found |= set(_VERSION_CHANNEL_WORDS.findall(" ".join(words(_channel(entry)))))
    return any(not re.search(rf"\b{re.escape(word)}\b", wanted) for word in found)


def pick_match(entries: list[dict], artist: str, title: str, duration: Optional[float]) -> tuple[Optional[dict], str]:
    """Return (best entry, "") or (None, why nothing qualified).

    `entries` are yt-dlp flat search results. With no known `duration`, only
    an exact title is accepted.
    """
    artist_words, song = _artist_words(artist), _song_words(title)
    ranked, lengths = [], []
    for position, entry in enumerate(entries):
        if not entry.get("title"):
            continue
        channel = _channel(entry)
        own_channel = _is_artist_channel(channel, artist_words)
        credited = words(f"{entry['title']} | {channel} | {entry.get('artist') or ''}")
        if not (own_channel or _contains(credited, artist_words)):
            continue
        match = _title_match(entry["title"], artist_words, song)
        if match is None or _is_other_version(entry, artist, title):
            continue

        difference = 0.0
        if duration is not None:
            if entry.get("duration") is None:
                continue
            lengths.append(entry["duration"])
            difference = abs(entry["duration"] - duration)
            tolerance = (
                max(_EXACT_TOLERANCE_SECONDS, _EXACT_TOLERANCE_RATIO * duration)
                if match == "exact"
                else _EXTRA_WORDS_TOLERANCE_SECONDS
            )
            if difference > tolerance:
                continue
        elif match != "exact":
            continue
        ranked.append(((difference > _CLOSE_SECONDS, match != "exact", not own_channel, difference, position), entry))

    if ranked:
        return min(ranked, key=lambda item: item[0])[1], ""
    if lengths:
        closest = min(lengths, key=lambda length: abs(length - duration))
        return None, f"no matching-length result (expected ~{duration:.0f}s, closest was {closest:.0f}s)"
    return None, f"none of {len(entries)} results is this artist's original version of the song"


def _alphabets(text: str) -> set[str]:
    return {unicodedata.name(c, "?").split()[0] for c in _fold(text) if c.isalpha()}


def _name_score(wanted: str, found: str) -> float:
    if not _alphabets(wanted) & _alphabets(found):
        # "עידן רייכל" vs "Idan Raichel" can't be compared by spelling, so
        # neither trust nor reject it.
        return 0.6
    a, b = " ".join(words(wanted)), " ".join(words(found))
    if _contains(b.split(), a.split()) or _contains(a.split(), b.split()):
        return 1.0 if a == b else 0.9
    return SequenceMatcher(None, a, b).ratio()


def pick_album(albums: list[dict], artist: str, album: str) -> Optional[dict]:
    """The Spotify search result that is really the requested album, or None.
    Tolerates typos and a longer edition name; ties keep Spotify's own order."""
    best, best_score = None, 0.0
    for item in albums:
        artist_score = max((_name_score(artist, a["name"]) for a in item.get("artists") or []), default=0.0)
        album_score = _name_score(album, item["name"])
        if min(artist_score, album_score) >= 0.6 and artist_score + album_score > best_score:
            best, best_score = item, artist_score + album_score
    return best
