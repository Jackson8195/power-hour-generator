"""Video download management endpoints."""

import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.config import settings
from app.core.security import resolve_managed_path
from app.models.schemas import ClipDB, ClipStatus, ProjectDB
from app.api.clip_utils import is_ai_project, remove_clip_analysis, save_clip_analysis
from app.services.youtube import download_video, explain_download_error
from app.services.audio_analysis import analyze_audio
from app.services.clip_media import clip_busy_reason, release_source

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/downloads", tags=["downloads"])

# Track active downloads
_active_downloads: dict[int, asyncio.Task] = {}
_download_slots = asyncio.Semaphore(settings.max_concurrent_downloads)


DOWNLOAD_FAILURE_MESSAGE = "Download or analysis failed for this clip."


@router.post("/{clip_id}/start")
async def start_download(clip_id: int, db: AsyncSession = Depends(get_db)):
    """Start downloading a video for a clip."""
    result = await db.execute(select(ClipDB).where(ClipDB.id == clip_id))
    clip = result.scalar_one_or_none()

    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found")

    if clip_id in _active_downloads:
        return {"status": "already_downloading", "clip_id": clip_id}

    busy = clip_busy_reason(clip_id)
    if busy:
        raise HTTPException(status_code=409, detail=busy)

    if clip.file_path:
        # Parts of one compilation share a source: only delete it when nobody else needs it.
        await release_source(db, clip.file_path, clip.id)
        clip.file_path = ""
    remove_clip_analysis(clip.id)

    # Update status
    clip.status = ClipStatus.DOWNLOADING
    await db.commit()

    # Start download in background
    task = asyncio.create_task(_download_and_analyze(clip_id, clip.youtube_id))
    _active_downloads[clip_id] = task

    return {"status": "started", "clip_id": clip_id}


def cancel_download(clip_id: int) -> None:
    """Stop a clip's download (it is being deleted), retries included."""
    task = _active_downloads.pop(clip_id, None)
    if task:
        task.cancel()


async def _download_and_analyze(clip_id: int, youtube_id: str):
    """Background task: download video then analyze audio."""
    from app.core.database import async_session

    async with async_session() as db:
        result = await db.execute(select(ClipDB).where(ClipDB.id == clip_id))
        clip = result.scalar_one_or_none()
        if not clip:
            return

        try:
            # Download (waits for a free slot; the clip shows as downloading meanwhile)
            clip.status = ClipStatus.DOWNLOADING
            await db.commit()

            async with _download_slots:
                dl_result = await download_video(youtube_id, file_stem=f"{youtube_id}_{clip_id}")
            source_file_path = dl_result["file_path"]
            resolved_source = resolve_managed_path(source_file_path, settings.media_dir)
            if not resolved_source or not resolved_source.exists():
                raise RuntimeError("Download completed but no local media file was found")

            if dl_result.get("title"):
                clip.source_title = dl_result["title"]
            if dl_result.get("artist"):
                clip.source_artist = dl_result["artist"]

            # Analyze audio
            clip.status = ClipStatus.ANALYZING
            await db.commit()

            analysis = await analyze_audio(
                str(resolved_source), **({"heatmap": dl_result["heatmap"]} if dl_result.get("heatmap") else {})
            )
            if not analysis.get("waveform") or float(analysis.get("duration", 0) or 0) <= 0:
                raise RuntimeError("Audio analysis did not produce waveform data")
            clip.bpm = analysis.get("bpm")
            clip.energy = analysis.get("energy")
            clip.file_path = str(resolved_source)
            clip.duration = float(analysis.get("duration", dl_result.get("duration", 0)) or 0)
            clip.start_time = 0.0
            clip.end_time = 0.0
            if is_ai_project(await db.get(ProjectDB, clip.project_id)):
                # Like the AI build's own clips: the suggestion is saved as a draft on the full
                # source, so a clip downloaded again is not silently left out of the render.
                start = float(analysis.get("suggested_start", 0) or 0)
                end = float(analysis.get("suggested_end", 0) or 0)
                if end > start:
                    clip.start_time, clip.end_time = start, end
            clip.source_offset = 0.0
            clip.source_height = dl_result.get("height") or 0
            clip.suggested_start = float(analysis.get("suggested_start", 0) or 0)
            clip.error_message = ""

            save_clip_analysis(clip.id, analysis)

            clip.status = ClipStatus.READY
            await db.commit()

        except Exception as e:
            logger.error(f"Download/analysis failed for clip {clip_id}: {e}")
            clip.status = ClipStatus.ERROR
            clip.error_message = explain_download_error(e) or DOWNLOAD_FAILURE_MESSAGE
            await db.commit()

        finally:
            _active_downloads.pop(clip_id, None)


@router.get("/{clip_id}/status")
async def download_status(clip_id: int, db: AsyncSession = Depends(get_db)):
    """Check download status for a clip."""
    result = await db.execute(select(ClipDB).where(ClipDB.id == clip_id))
    clip = result.scalar_one_or_none()

    if not clip:
        raise HTTPException(status_code=404, detail="Clip not found")

    return {
        "clip_id": clip.id,
        "status": clip.status,
        "has_media": bool(clip.file_path),
        "error_message": clip.error_message if clip.status == ClipStatus.ERROR else "",
    }
