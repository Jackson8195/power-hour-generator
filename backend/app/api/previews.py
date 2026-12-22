"""Quick low-res looks at the tape: one join between two clips, or its first minutes.

Previews run through the real pipeline (so what you see is what the render does) as in-memory
background jobs. A project has at most one; asking for another replaces it.
"""

import asyncio
import logging
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.render import load_ready_clips
from app.core.config import settings
from app.core.database import get_db
from app.models.schemas import PreviewRequest
from app.services.ffmpeg import RenderPipeline, mark_song_positions
from app.services.render_settings import load_options
from app.services.timeline import build_timeline, join_window, opening_window

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/previews", tags=["previews"])

PREVIEW_RESOLUTION = "960x540"
OPENING_SECONDS = 180.0

_jobs: dict[int, dict] = {}  # by project id


def delete_preview_files(project_id: int, keep: str = "") -> None:
    for path in settings.previews_dir.glob(f"project_{project_id}_*.mp4"):
        if path.name != keep:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass  # still being watched on Windows; the next preview or a restart gets it


async def cancel_preview(project_id: int) -> None:
    job = _jobs.pop(project_id, None)
    if job and not job["task"].done():
        job["task"].cancel()
        await asyncio.gather(job["task"], return_exceptions=True)


def _public(job: dict) -> dict:
    return {k: job[k] for k in ("preview_id", "kind", "clip_id", "status", "progress", "url", "error_message")}


async def _run(job: dict, project_id: int, entries: list[dict], options, output: Path) -> None:
    try:
        await RenderPipeline(
            clips=entries, output_path=str(output), resolution=PREVIEW_RESOLUTION,
            include_countdown=options.include_countdown, include_counter=options.include_counter,
            vcr_start=options.vcr_start, now_playing=options.now_playing, framing=options.framing,
            draft=True, numbered=True, progress_callback=lambda pct: job.update(progress=pct),
        ).render()
        delete_preview_files(project_id, keep=output.name)
        job.update(status="ready", progress=100.0, url=f"/media/previews/{output.name}")
    except Exception as exc:
        logger.error("Preview for project %s failed: %s", project_id, exc)
        job.update(status="error", error_message="The preview could not be made.")


@router.post("/{project_id}")
async def start_preview(project_id: int, request: PreviewRequest, db: AsyncSession = Depends(get_db)):
    project, clips, _ = await load_ready_clips(db, project_id)
    options = load_options(project)
    entries = await build_timeline(db, project_id, project.name, clips, options)
    mark_song_positions(entries)
    if request.kind == "join":
        entries = join_window(entries, request.clip_id or 0)
        if not entries:
            raise HTTPException(status_code=400, detail="Save a range on this clip first.")
    else:
        entries = opening_window(entries, OPENING_SECONDS)

    await cancel_preview(project_id)
    token = uuid4().hex[:10]
    job = {
        "preview_id": token, "kind": request.kind, "clip_id": request.clip_id, "status": "building",
        "progress": 0.0, "url": "", "error_message": "",
    }
    output = settings.previews_dir / f"project_{project_id}_{token}.mp4"
    job["task"] = asyncio.create_task(_run(job, project_id, entries, options, output))
    _jobs[project_id] = job
    return _public(job)


@router.get("/{project_id}")
async def preview_status(project_id: int):
    job = _jobs.get(project_id)
    if not job:
        raise HTTPException(status_code=404, detail="No preview")
    return _public(job)


@router.delete("/{project_id}")
async def stop_preview(project_id: int):
    await cancel_preview(project_id)
    return {"status": "stopped"}
