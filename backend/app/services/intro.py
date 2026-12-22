"""The intro: an animated title card that opens the power hour.

One row per project (``IntroDB``, ``kind="intro"``). The card is built by
``transition_fx.build_intro_card``; every text reaches ffmpeg only through a file, colors
only from ``PALETTE`` and cues only from the recorded set. Each build writes a fresh file
name (``project_{id}_intro_{token}.mp4``, so a browser never replays a cached old card) and
the previous file is removed only once the new one is built.

The AI build makes one as an editable draft (``origin="ai"``); nothing is rendered
automatically. The render prepends it (``apply_intro``) only when it is switched on, ready
and its file exists, flagged ``is_changeover`` so it is never counted as a song.
"""

import json
import logging
import re
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.schemas import IntroDB, ProjectDB
from app.services.ai_transitions import DARK_BACKGROUNDS, PALETTE
from app.services.changeover import render_resolution
from app.services.transition_fx import (
    INTRO_HIT_TEXT,
    INTRO_HIT_WORDS,
    INTRO_SECONDS,
    INTRO_SOUND,
    MAX_INTRO_SECONDS,
    MIN_INTRO_SECONDS,
    available_sounds,
    build_intro_card,
    intro_length,
)

logger = logging.getLogger(__name__)

TITLE_CHARS = 40
SUBTITLE_CHARS = 60
DEFAULT_SUBTITLE = "60 MINUTES · 60 SHOTS"
DEFAULT_COLOR = "white"

# The colors offered for the title: the bright half of the transitions' palette.
INTRO_COLORS = {name: hex_ for name, hex_ in PALETTE.items() if name not in DARK_BACKGROUNDS}


def clean_intro_text(value: object, limit: int) -> str:
    """One line, no control characters, at most ``limit`` characters."""
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or ""))
    return " ".join(text.split())[:limit].strip()


def intro_options(title: object, subtitle: object, text_color: object, sound: object,
                  hit_text: object, duration: object) -> dict:
    """Validate the user's (or the AI's) intro settings. Raises ValueError on a bad choice;
    free text is cleaned, never rejected."""
    color = str(text_color or "").strip().lower()
    if color not in INTRO_COLORS:
        raise ValueError(f"Unknown color: {text_color}")
    cue = str(sound or "").strip().lower()
    if cue and cue not in available_sounds():  # "" = no cue
        raise ValueError(f"Unknown sound: {sound}")
    word = str(hit_text or "").strip().upper()
    if word and word not in INTRO_HIT_WORDS:  # "" = no call word
        raise ValueError(f"Unknown call word: {hit_text}")
    try:
        seconds = float(duration)
    except (TypeError, ValueError):
        raise ValueError("Length must be a number") from None
    return {
        "title": clean_intro_text(title, TITLE_CHARS),
        "subtitle": clean_intro_text(subtitle, SUBTITLE_CHARS),
        "text_color": color,
        "sound": cue,
        "hit_text": word,
        "duration": intro_length(seconds),
    }


def catalog() -> dict:
    """What the intro builder can pick from."""
    return {
        "colors": INTRO_COLORS,
        "sounds": list(available_sounds()),
        "words": list(INTRO_HIT_WORDS),
        "min_seconds": MIN_INTRO_SECONDS,
        "max_seconds": MAX_INTRO_SECONDS,
        "default_seconds": INTRO_SECONDS,
        "default_sound": INTRO_SOUND,
        "default_word": INTRO_HIT_TEXT,
        "default_subtitle": DEFAULT_SUBTITLE,
        "default_color": DEFAULT_COLOR,
    }


def preview_url(row: IntroDB) -> str:
    if not row.output_path or row.status != "ready":
        return ""
    return f"/media/changeover/{Path(row.output_path).name}"


def delete_intro_files(project_id: int) -> None:
    """Every intro file of a project (project deletion / removing the intro)."""
    for f in settings.changeover_dir.glob(f"project_{project_id}_intro_*"):
        f.unlink(missing_ok=True)


async def get_intro(db: AsyncSession, project_id: int) -> IntroDB | None:
    result = await db.execute(
        select(IntroDB)
        .where(IntroDB.project_id == project_id, IntroDB.kind == "intro")
        .order_by(IntroDB.id)
        .limit(1)
    )
    return result.scalar_one_or_none()


async def build_intro(db: AsyncSession, row: IntroDB) -> None:
    """Build ``row``'s card into a fresh file. On success the old file goes; on failure the
    row is marked ``error`` and the old file is left alone (it is no longer referenced)."""
    old_path = row.output_path or ""
    output = settings.changeover_dir / f"project_{row.project_id}_intro_{uuid4().hex[:10]}.mp4"
    try:
        length = await build_intro_card(
            str(output),
            title=row.title or "POWER HOUR",
            subtitle=row.subtitle or "",
            text_color=INTRO_COLORS.get(row.text_color or "", INTRO_COLORS[DEFAULT_COLOR]),
            duration=row.duration or INTRO_SECONDS,
            resolution=render_resolution(),
            hit_text=row.hit_text or "",
            sound=row.sound or "",
        )
    except Exception as exc:
        logger.error("Intro build failed for project %s: %s", row.project_id, exc)
        output.unlink(missing_ok=True)
        row.status = "error"
        row.error_message = "Building the intro failed."
        await db.commit()
        return
    row.output_path = str(output)
    row.duration = length
    row.status = "ready"
    row.error_message = ""
    await db.commit()
    if old_path and Path(old_path) != output:
        Path(old_path).unlink(missing_ok=True)


async def suggest_intro_text(prompt: str, project_name: str) -> dict:
    """One small AI call: a title and subtitle for the power hour (the title stays white; the
    user can pick a color). Fails open to the project name and the default subtitle."""
    fallback = {
        "title": clean_intro_text(project_name, TITLE_CHARS) or "POWER HOUR",
        "subtitle": DEFAULT_SUBTITLE,
        "text_color": DEFAULT_COLOR,
    }
    try:
        from app.services.auto_generate import _get_openai_client  # lazy: avoids an import cycle

        client = _get_openai_client()
        response = await client.chat.completions.create(
            model=settings.openai_model,
            response_format={"type": "json_object"},
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You write the title card that opens a drinking-game 'power hour' video "
                        "(a song or clip every minute, a drink between each). Return only strict JSON "
                        '{"title": string, "subtitle": string}. '
                        f"title: a punchy name for this power hour, at most {TITLE_CHARS} characters, "
                        "no emoji. "
                        "The hour may mix songs with clips from shows, films or the web, so never say "
                        "'songs' or 'tracks' unless the prompt is clearly music only. "
                        f"subtitle: a short tagline, at most {SUBTITLE_CHARS} characters, no emoji."
                    ),
                },
                {"role": "user", "content": f"Power hour prompt: {clean_intro_text(prompt, 1000)}\n"
                                            f"Project name: {clean_intro_text(project_name, 120)}"},
            ],
        )
        data = json.loads(response.choices[0].message.content or "{}")
    except Exception as exc:
        logger.warning("Intro text suggestion failed, using the project name: %s", exc)
        return fallback
    return {
        "title": clean_intro_text(data.get("title"), TITLE_CHARS) or fallback["title"],
        "subtitle": clean_intro_text(data.get("subtitle"), SUBTITLE_CHARS),
        "text_color": DEFAULT_COLOR,
    }


async def create_ai_intro(db: AsyncSession, project_id: int, prompt: str) -> IntroDB | None:
    """The AI build's intro: an editable draft. Leaves an intro the user already made alone."""
    if await get_intro(db, project_id) is not None:
        return None
    project = await db.get(ProjectDB, project_id)
    if project is None:
        return None
    text = await suggest_intro_text(prompt, project.name or "")
    row = IntroDB(
        project_id=project_id,
        kind="intro",
        origin="ai",
        enabled=True,
        title=text["title"],
        subtitle=text["subtitle"],
        text_color=text["text_color"],
        sound=INTRO_SOUND,
        hit_text=INTRO_HIT_TEXT,
        duration=INTRO_SECONDS,
        status="building",
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    await build_intro(db, row)
    return row


async def apply_intro(db: AsyncSession, project_id: int, clip_data: list[dict]) -> list[dict]:
    """Put the project's intro in front of the first song, when it is switched on, ready and
    its file exists. ``is_changeover`` keeps it out of the song count and the song countdown."""
    if not clip_data:
        return clip_data
    row = await get_intro(db, project_id)
    if (
        row is None
        or not row.enabled
        or row.status != "ready"
        or not row.output_path
        or not Path(row.output_path).exists()
    ):
        return clip_data
    intro = {
        "file_path": row.output_path,
        "start_time": 0.0,
        "end_time": row.duration,
        "title": row.title or "Intro",
        "is_changeover": True,
        "is_intro": True,
    }
    return [intro, *clip_data]
