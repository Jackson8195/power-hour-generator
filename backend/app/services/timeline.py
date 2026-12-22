"""What a render plays, in order: intro, songs, transitions, cards, ending.

Used by the real render, the previews and the running-time readout, so all three always agree.
Cards the user doesn't edit (halfway, house rules, the ending) are described here
(``entry["card"]``) and drawn by the pipeline when they are needed.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.api.clip_utils import clip_kind
from app.models.schemas import ClipDB, RenderOptions
from app.services.changeover import apply_changeover_interleave
from app.services.intro import apply_intro
from app.services.titles import now_playing

HALFWAY_SECONDS = 4.5
RULE_SECONDS = 6.0
OUTRO_SECONDS = 7.0
MIN_SONGS_FOR_HALFWAY = 4
CUE_AT_SECONDS = 3.0  # transition cards land the drink cue here: the song has faded by then
MIN_UNDER_SECONDS = 0.5


def song_entry(clip: ClipDB) -> dict:
    title, artist = now_playing(
        clip.source_title, clip.source_artist, clip.display_title or "", clip.display_artist or ""
    )
    return {
        "file_path": clip.file_path,
        "start_time": clip.start_time,
        "end_time": clip.end_time,
        "title": clip.source_title,
        "clip_id": clip.id,
        "media_seconds": clip.duration or 0.0,
        "source_id": clip.youtube_id or "",
        "source_offset": clip.source_offset,
        "source_height": clip.source_height or 0,
        "screen_title": title,
        "screen_artist": artist,
        "is_music": clip_kind(clip) == "song",  # only songs are a guessing game
    }


def _card(kind: str, seconds: float, **card) -> dict:
    return {
        "file_path": "", "start_time": 0.0, "end_time": seconds, "title": card["title"],
        "is_changeover": True, "kind": kind, "card": {**card, "duration": seconds},
    }


def _songs(entries: list[dict]) -> list[int]:
    return [i for i, e in enumerate(entries) if not e.get("is_changeover")]


def _insert_before_songs(entries: list[dict], cards: dict[int, list[dict]]) -> list[dict]:
    """``cards[n]`` go right before song number ``n`` (1-based), after its transition."""
    out, number = [], 0
    for entry in entries:
        if not entry.get("is_changeover"):
            number += 1
            out.extend(cards.get(number, []))
        out.append(entry)
    return out


def rule_positions(songs: int, rules: int) -> list[int]:
    """Song numbers the rules come before, spread evenly and never before song 1."""
    if songs < 2:
        return []
    rules = min(rules, songs - 1)
    return [2 + round(i * (songs - 1) / rules) for i in range(rules)] if rules else []


def add_cards(entries: list[dict], options: RenderOptions, project_name: str) -> list[dict]:
    """Add the halfway card, house rules and the ending."""
    total = len(_songs(entries))
    cards: dict[int, list[dict]] = {}
    if options.include_halfway and total >= MIN_SONGS_FOR_HALFWAY:
        half = total // 2
        cards.setdefault(half + 1, []).append(_card(
            "halfway", HALFWAY_SECONDS, title="HALFWAY", subtitle=f"{half} down · {total - half} to go", osd="AV 1",
        ))
    for number, rule in zip(rule_positions(total, len(options.rules)), options.rules):
        cards.setdefault(number, []).append(_card(
            "rule", RULE_SECONDS, title="NEW RULE", subtitle=rule, osd="AV 1", subtitle_share=0.12,
        ))
    entries = _insert_before_songs(entries, cards)
    if options.include_outro and total:
        entries = [*entries, _card(
            "outro", OUTRO_SECONDS, title="THE END", subtitle=f"{project_name.strip()[:40]} · {total} down",
            osd="STOP", fade_out=True,
        )]
    return entries


def link_music(entries: list[dict]) -> None:
    """Let the music run on under the transitions: the song before one plays on quietly beneath
    it (``music_tail``), and a card right before a song gets that song's lead-in."""
    for i, entry in enumerate(entries):
        if not entry.get("is_changeover") or entry.get("is_intro"):
            continue
        before = entries[i - 1] if i else None
        after = entries[i + 1] if i + 1 < len(entries) else None
        length = float(entry["end_time"]) - float(entry["start_time"])
        if before and not before.get("is_changeover"):
            # A found clip has its own sound: only a short tail, so they don't talk over each other.
            wanted = 0.9 if entry.get("own_audio") else 5.0 if entry.get("card") else CUE_AT_SECONDS
            left = float(before.get("media_seconds") or 0.0) - float(before["end_time"])
            seconds = round(min(wanted, left, length - 0.3), 2)
            if seconds >= MIN_UNDER_SECONDS:
                entry["music_tail"], entry["tail_seconds"], before["runs_on"] = before, seconds, True
        elif entry.get("card") and after and not after.get("is_changeover"):
            seconds = round(min(length - 0.5, float(after["start_time"])), 2)
            if seconds >= MIN_UNDER_SECONDS:
                entry["music_lead"], entry["lead_seconds"], after["eased_in"] = after, seconds, True


async def build_timeline(
    db: AsyncSession, project_id: int, project_name: str, clips: list[ClipDB],
    options: RenderOptions, include_intro: bool = True,
) -> list[dict]:
    entries = await apply_changeover_interleave(db, project_id, [song_entry(c) for c in clips])
    entries = add_cards(entries, options, project_name)
    if include_intro:
        entries = await apply_intro(db, project_id, entries)
    if options.music_under:
        link_music(entries)
    return entries


def describe(entries: list[dict], reveal_seconds: float = 0.0) -> list[dict]:
    """The timeline as plain data: what plays when (stored with the render for the remote).
    ``reveal_seconds``: in "guess it" mode, how long before a song's end its title shows, so
    the remote keeps the answer to itself until ``reveal_at``."""
    out, at, number = [], 0.0, 0
    for entry in entries:
        seconds = float(entry["end_time"]) - float(entry["start_time"])
        song = not entry.get("is_changeover")
        number += song
        kind = "song" if song else "intro" if entry.get("is_intro") else entry.get("kind") or "transition"
        out.append({
            "kind": kind, "start": round(at, 2), "seconds": round(seconds, 2),
            "number": number if song else 0,
            "title": (entry.get("screen_title") if song else entry.get("title")) or "",
            "artist": entry.get("screen_artist", "") if song else "",
            "clip_id": entry.get("clip_id"),
            "reveal_at": round(at + max(0.0, seconds - reveal_seconds), 2) if entry.get("is_music") and reveal_seconds else 0,
        })
        at += seconds
    return out


def join_window(entries: list[dict], clip_id: int, lead: float = 5.0) -> list[dict]:
    """The end of a clip, everything up to the next song, and that song's opening."""
    songs = _songs(entries)
    at = next((i for i in songs if entries[i].get("clip_id") == clip_id), None)
    if at is None:
        return []
    following = next((i for i in songs if i > at), None)
    window = [dict(e) for e in entries[at: (following if following is not None else len(entries) - 1) + 1]]
    window[0]["start_time"] = max(window[0]["start_time"], window[0]["end_time"] - lead)
    window[0]["joined_late"] = True
    if following is not None:
        window[-1]["full_seconds"] = window[-1]["end_time"] - window[-1]["start_time"]
        window[-1]["end_time"] = min(window[-1]["end_time"], window[-1]["start_time"] + lead)
        window[-1].update(cut_early=True, runs_on=False)
    return window


def opening_window(entries: list[dict], seconds: float) -> list[dict]:
    """The first ``seconds`` of the render, cut at the end of whatever is playing by then."""
    out, total = [], 0.0
    for entry in entries:
        out.append(dict(entry))
        total += entry["end_time"] - entry["start_time"]
        if total >= seconds:
            break
    return out
