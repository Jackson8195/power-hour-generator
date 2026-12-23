"""Clip media that may be shared: the AI flow's compilation parts all point at one source file.

Trimming or deleting one part must never delete a source another clip still reviews or renders
from, so every source removal goes through ``release_source``.
"""

from pathlib import Path
from typing import Awaitable, Callable, Iterable, Optional

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.clip_utils import load_clip_analysis, remove_clip_analysis, save_clip_analysis
from app.core.config import settings
from app.core.security import resolve_managed_path, unlink_managed_file
from app.models.schemas import ClipDB
from app.services.audio_analysis import slice_analysis

# Footage kept either side of a trimmed range: enough to move an edge by a phrase or two, and
# for the song to play on under the transition after it.
HANDLE_SECONDS = 15.0

Extractor = Callable[..., Awaitable[object]]

# One backend process serves every device, so in-memory bookkeeping is enough.
# Clips being trimmed right now, by the user or after a render.
trims_in_progress: set[int] = set()
# Clips a render is reading right now, per project.
clips_rendering: dict[int, set[int]] = {}


def clip_busy_reason(clip_id: int) -> str:
    """Why this clip's file must not be deleted or replaced right now ("" when it may be)."""
    if clip_id in trims_in_progress:
        return "This clip is being trimmed. Try again in a moment."
    if any(clip_id in clip_ids for clip_ids in clips_rendering.values()):
        return "This clip is being rendered. Wait for the render to finish, or cancel it."
    return ""


def clip_output_path(clip_id: int, youtube_id: str) -> Path:
    safe_stem = youtube_id or f"clip_{clip_id}"
    return settings.clips_dir / f"{safe_stem}_{clip_id}.mp4"


def is_trimmed(file_path: str) -> bool:
    """A clip is trimmed once its file lives in the clips folder (sources live in downloads)."""
    resolved = resolve_managed_path(file_path, settings.media_dir) if file_path else None
    return bool(resolved and resolved.parent == settings.clips_dir.resolve())


async def used_by_other_clips(db: AsyncSession, file_path: str, clip_id: int) -> bool:
    if not file_path:
        return False
    count = await db.scalar(
        select(func.count()).select_from(ClipDB).where(ClipDB.file_path == file_path, ClipDB.id != clip_id)
    )
    return bool(count)


async def release_source(db: AsyncSession, file_path: str, clip_id: int) -> bool:
    """Delete ``file_path`` unless another clip still uses it. Returns True when deleted."""
    if not file_path or await used_by_other_clips(db, file_path, clip_id):
        return False
    unlink_managed_file(file_path, settings.media_dir)
    return True


async def trim_clip(db: AsyncSession, clip: ClipDB, start: float, end: float, extract: Extractor) -> None:
    """Cut ``start``..``end`` of the clip's source into its own clip file, plus up to
    ``HANDLE_SECONDS`` either side so the range can still be nudged, then release the source (kept while other compilation parts still need it). The source is only touched
    after ``extract`` succeeds. Caller commits."""
    source = clip.file_path
    resolved = resolve_managed_path(source, settings.media_dir)
    if not resolved or not resolved.exists():
        raise FileNotFoundError("No source media available for this clip")
    output_path = clip_output_path(clip.id, clip.youtube_id)
    source_seconds = float(clip.duration or 0.0)
    cut_from = max(0.0, start - HANDLE_SECONDS)
    cut_to = min(source_seconds, end + HANDLE_SECONDS) if source_seconds >= end else end
    await extract(source_path=str(resolved), output_path=str(output_path), start_time=cut_from, end_time=cut_to)

    clip.file_path = str(output_path)
    clip.duration = cut_to - cut_from
    clip.start_time = start - cut_from
    clip.end_time = end - cut_from
    clip.suggested_start = None
    if clip.source_offset is not None:
        clip.source_offset += cut_from
    await db.flush()  # this clip no longer counts as a user of the source
    if resolved != output_path.resolve():
        await release_source(db, source, clip.id)
    # Keep the waveform for what is left, so the trimmed clip still opens in the editor.
    trimmed = slice_analysis(load_clip_analysis(clip.id), cut_from, cut_to)
    if trimmed:
        save_clip_analysis(clip.id, trimmed)
    else:
        remove_clip_analysis(clip.id)


async def finalize_project_media(
    db: AsyncSession,
    project_id: int,
    extract: Extractor,
    clip_ids: Optional[Iterable[int]] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> dict:
    """After a successful render: trim every clip still on its full source to its saved range,
    release those sources, and drop the AI transitions' kept source videos.

    ``clip_ids`` limits it to the clips that were in the render (one left out keeps its full
    video). ``on_progress(done, total)`` follows along. The user may keep editing meanwhile, so
    each clip is read again just before its turn. Each clip is independent: one that fails keeps
    its source (and can still be re-rendered). Returns counts for the log."""
    from app.models.schemas import ChangoverClipDB, ClipStatus  # local: keep import graph small

    def on_source(clip: Optional[ClipDB]) -> bool:
        return bool(
            clip and clip.status == ClipStatus.READY and clip.file_path
            and not is_trimmed(clip.file_path) and clip.end_time > clip.start_time
        )

    clips = (await db.execute(select(ClipDB).where(ClipDB.project_id == project_id))).scalars().all()
    wanted = None if clip_ids is None else set(clip_ids)
    todo = [clip.id for clip in clips if on_source(clip) and (wanted is None or clip.id in wanted)]
    trimmed = failed = 0
    for done, clip_id in enumerate(todo):
        if on_progress:
            on_progress(done, len(todo))
        clip = await db.get(ClipDB, clip_id, populate_existing=True)
        if not on_source(clip) or clip_id in trims_in_progress:
            continue  # deleted, swapped or trimmed by hand since
        trims_in_progress.add(clip_id)
        try:
            await trim_clip(db, clip, clip.start_time, clip.end_time, extract)
            await db.commit()
            trimmed += 1
        except Exception:
            # trim_clip changes nothing until ffmpeg has succeeded, so the clip simply keeps
            # its source and range and can still be rendered again.
            await db.rollback()
            failed += 1
        finally:
            trims_in_progress.discard(clip_id)

    rows = (
        await db.execute(
            select(ChangoverClipDB).where(ChangoverClipDB.project_id == project_id, ChangoverClipDB.origin == "ai")
        )
    ).scalars().all()
    for row in rows:
        path = row.raw_video_path or ""
        if path:
            try:
                file = Path(path).resolve()
                if file.parent == settings.changeover_dir.resolve():
                    file.unlink(missing_ok=True)
                row.raw_video_path = ""
            except OSError:
                # Still open somewhere (Windows locks open files): keep the reference so it isn't
                # orphaned; project deletion removes every project_<id>_ai_* file anyway.
                pass
    await db.commit()
    return {"trimmed": trimmed, "failed": failed}
