"""Turn YouTube titles into something worth putting on screen ("now playing")."""

import re

# Bracketed or trailing noise: "(Official Music Video)", "[HD]", "| 4K Remaster", "(Lyrics)".
_NOISE = (
    r"official|video|audio|lyrics?|visuali[sz]er|remaster(?:ed)?|hd|hq|uhd|4k|8k|1080p?|720p?|480p?|"
    r"explicit|clean version|m/?v|full song|high quality|closed.captioned|with lyrics|upscaled?"
)
_BRACKETS = re.compile(rf"\s*[(\[{{][^)\]}}]*\b(?:{_NOISE})\b[^)\]}}]*[)\]}}]", re.IGNORECASE)
_TRAILING = re.compile(
    r"\s*[-–—|•·:]*\s*\b(?:official\s+(?:music\s+|lyric\s+|hd\s+|4k\s+)*(?:video|audio|visuali[sz]er)|"
    r"music\s+video|lyrics?\s+video|hd|hq|4k|1080p|720p)\s*$",
    re.IGNORECASE,
)
_SEPARATOR = re.compile(r"\s+[-–—]\s+|\s*[–—]\s+")
_QUOTES = "\"'“”‘’"
MAX_LINE = 60


def _tidy(text: str) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]", " ", text or "")
    return re.sub(r"\s+", " ", text).strip(" -–—|•·:,")


def _shorten(text: str) -> str:
    return text if len(text) <= MAX_LINE else text[: MAX_LINE - 1].rstrip() + "…"


def clean_channel(channel: str) -> str:
    """"QueenVEVO" / "Queen - Topic" / "Queen Official" -> "Queen"."""
    name = re.sub(r"\s*-\s*topic$", "", channel or "", flags=re.IGNORECASE)
    name = re.sub(r"\s*vevo$", "", name, flags=re.IGNORECASE)
    name = re.sub(r"\s+official(?:\s+channel)?$", "", name, flags=re.IGNORECASE)
    return _tidy(name)


def is_music_channel(channel: str) -> bool:
    return bool(re.search(r"(?:vevo|-\s*topic|\bofficial(?:\s+channel)?)$", (channel or "").strip(), re.IGNORECASE))


def clean_title(title: str) -> str:
    text = _BRACKETS.sub("", title or "")
    for _ in range(3):
        shorter = _TRAILING.sub("", text)
        if shorter == text or not _tidy(shorter):
            break
        text = shorter
    # "Artist - Song | Channel show name": what follows a pipe is nearly always the uploader.
    head = text.split("|")[0]
    return _tidy(head) or _tidy(text) or _tidy(title)


def now_playing(title: str, channel: str = "", own_title: str = "", own_artist: str = "") -> tuple[str, str]:
    """``(title, artist)`` for the screen. The user's own text always wins.

    "Artist - Song (Official Video)" splits at the dash. Without a dash the channel is only
    credited when it is clearly the artist's own (VEVO, Topic, Official): on a show or web clip
    the uploader is just noise.
    """
    text = clean_title(title)
    parts = [p for p in (_tidy(p) for p in _SEPARATOR.split(text, maxsplit=1)) if p]
    if len(parts) == 2:
        artist, name = parts[0], parts[1].strip(_QUOTES + " ")
    else:
        artist, name = (clean_channel(channel) if is_music_channel(channel) else ""), text.strip(_QUOTES + " ")
    return _shorten(_tidy(own_title) or name), _shorten(_tidy(own_artist) or artist)
