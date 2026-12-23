"""Render pipeline endpoints with WebSocket progress updates."""

import asyncio
import json
import logging
import re
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.core.database import get_db, async_session
from app.core.security import public_render_url, resolve_managed_path
from app.core.storage import build_render_output_path
from app.models.schemas import (
    ProjectDB, ClipDB, RenderDB, RenderLibraryEntry, RenderOptions, RenderRequest, RenderProgress, RenderStatus, ClipStatus,
    TapeRename,
)
from app.services.ffmpeg import REVEAL_SECONDS, RenderPipeline, extract_clip_segment
from app.services.clip_media import clips_rendering, finalize_project_media, trims_in_progress
from app.services.render_settings import load_options, options_for
from app.services.timeline import build_timeline, describe

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/render", tags=["render"])

# Active render progress and task tracking
_render_progress: dict[int, float] = {}
_render_tasks: dict[int, asyncio.Task] = {}
# Whether each active render is using GPU (NVENC) encoding, set once the pipeline probes.
_render_gpu: dict[int, bool] = {}
# Projects with a render under way, from the request until its clips are trimmed afterwards.
# A second render in that window would lose its source files halfway through.
_busy_projects: set[int] = set()
# After a render: (clips trimmed so far, clips to trim) per project.
_cleanup: dict[int, tuple[int, int]] = {}


def cleanup_progress(project_id: int) -> dict | None:
    """The trimming that follows a render, while it runs."""
    counts = _cleanup.get(project_id)
    return {"done": counts[0], "total": counts[1]} if counts else None


def _release_project(project_id: int) -> None:
    _busy_projects.discard(project_id)
    _cleanup.pop(project_id, None)
    clips_rendering.pop(project_id, None)


def _build_output_path(project_name: str, project_id: int, render_id: int) -> Path:
    return build_render_output_path(project_name, project_id, render_id)


def _build_output_url(output_path: str) -> str:
    return public_render_url(output_path)


async def load_ready_clips(db: AsyncSession, project_id: int) -> tuple[ProjectDB, list[ClipDB], list[str]]:
    """``(project, clips a render would use in order, titles it would leave out)``. Raises when
    there is nothing to render or a file is gone."""
    result = await db.execute(
        select(ProjectDB)
        .options(selectinload(ProjectDB.clips))
        .where(ProjectDB.id == project_id)
    )
    project = result.scalar_one_or_none()

    if not project:
        raise HTTPException(status_code=404, detail="Project not found")

    ordered = sorted(project.clips, key=lambda c: c.position)
    ready_clips = [
        c for c in ordered
        if c.status == ClipStatus.READY and c.file_path and c.end_time > c.start_time
    ]
    ready_ids = {c.id for c in ready_clips}
    skipped_clips = [c.source_title or f"Clip {c.id}" for c in ordered if c.id not in ready_ids]
    if not ready_clips:
        raise HTTPException(status_code=400, detail="No reviewed clips with a selected range to render")

    missing = [c.source_title or f"Clip {c.id}" for c in ready_clips if not Path(c.file_path).exists()]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"Missing media files for: {', '.join(missing)}. Delete and re-add these clips.",
        )
    return project, ready_clips, skipped_clips


@router.get("/timeline/{project_id}")
async def project_timeline(project_id: int, db: AsyncSession = Depends(get_db)):
    """What a render would play right now, and how long it would run."""
    try:
        project, clips, _ = await load_ready_clips(db, project_id)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise
        return {"seconds": 0.0, "entries": []}
    entries = describe(await build_timeline(db, project_id, project.name, clips, load_options(project)))
    return {"seconds": round(sum(e["seconds"] for e in entries), 1), "entries": entries}


@router.post("/{project_id}")
async def start_render(
    project_id: int,
    request: RenderRequest,
    db: AsyncSession = Depends(get_db),
):
    """Start rendering a Power Hour video."""
    if project_id in _busy_projects:
        detail = (
            "The last render is still trimming its clips. Try again when that is done."
            if project_id in _cleanup else "This power hour is already being rendered."
        )
        raise HTTPException(status_code=409, detail=detail)
    _busy_projects.add(project_id)  # before the first await, so two devices can't both start
    try:
        return await _start_render(project_id, request, db)
    except BaseException:
        _release_project(project_id)
        raise


async def _start_render(project_id: int, request: RenderRequest, db: AsyncSession) -> dict:
    project, ready_clips, skipped_clips = await load_ready_clips(db, project_id)
    if any(clip.id in trims_in_progress for clip in ready_clips):
        raise HTTPException(status_code=409, detail="A clip is still being trimmed. Try again in a moment.")
    clips_rendering[project_id] = {clip.id for clip in ready_clips}
    options = options_for(project, request)

    # Create render record
    render = RenderDB(
        project_id=project_id,
        output_path="",
        resolution=options.resolution,
        status=RenderStatus.QUEUED,
    )
    db.add(render)
    await db.flush()
    await db.refresh(render)

    render_id = render.id
    output_path = _build_output_path(project.name, project_id, render_id)
    render.output_path = str(output_path)
    clip_data = await build_timeline(
        db, project_id, project.name, ready_clips, options, include_intro=request.include_intro
    )
    render.timeline = json.dumps(describe(clip_data, REVEAL_SECONDS if options.now_playing == "reveal" else 0.0))
    await db.commit()

    # Start render in background
    task = asyncio.create_task(_run_render(render_id, clip_data, str(output_path), request, project_id, options))
    _render_tasks[render_id] = task
    # A callback, not the task's own cleanup: a task cancelled before it starts never runs.
    task.add_done_callback(lambda _: _release_project(project_id))

    return {
        "render_id": render_id,
        "status": "queued",
        "clips_included": len(ready_clips),
        "clips_skipped": skipped_clips,
    }


async def _run_render(
    render_id: int,
    clips: list[dict],
    output_path: str,
    request: RenderRequest,
    project_id: int | None = None,
    options: RenderOptions | None = None,
):
    """Background render task."""
    options = options or request
    async with async_session() as db:
        result = await db.execute(select(RenderDB).where(RenderDB.id == render_id))
        render = result.scalar_one_or_none()
        if not render:
            return

        try:
            render.status = RenderStatus.RENDERING
            render.started_at = datetime.utcnow()
            await db.commit()

            def progress_callback(pct: float):
                _render_progress[render_id] = pct

            def on_encoder_selected(gpu_active: bool):
                _render_gpu[render_id] = gpu_active

            pipeline = RenderPipeline(
                clips=clips,
                output_path=output_path,
                resolution=options.resolution,
                transition_type=request.transition_type,
                include_countdown=options.include_countdown,
                include_counter=options.include_counter,
                vcr_start=options.vcr_start,
                now_playing=options.now_playing,
                framing=options.framing,
                progress_callback=progress_callback,
                on_encoder_selected=on_encoder_selected,
            )

            await pipeline.render()

            rendered_ids = clips_rendering.pop(project_id, None)
            if request.finalize_sources and project_id is not None:
                # Set before anyone can see the render as complete.
                _cleanup[project_id] = (0, len(rendered_ids or ()))
            render.status = RenderStatus.COMPLETE
            render.progress = 100.0
            render.completed_at = datetime.utcnow()
            await db.commit()
            # From here the live progress reads "complete": the tape is done, only trimming is left.
            _render_progress.pop(render_id, None)

            if request.finalize_sources and project_id is not None:
                # Only after a good render: a failed one leaves every source for a retry.
                try:
                    counts = await finalize_project_media(
                        db, project_id, extract=extract_clip_segment, clip_ids=rendered_ids,
                        on_progress=lambda done, total: _cleanup.__setitem__(project_id, (done, total)),
                    )
                    logger.info("Render %s: trimmed %s clips from their sources (%s failed)",
                                render_id, counts["trimmed"], counts["failed"])
                except Exception as exc:
                    logger.error("Render %s: trimming sources after the render failed: %s", render_id, exc)

        except asyncio.CancelledError:
            logger.info(f"Render {render_id} cancelled.")
            Path(output_path).unlink(missing_ok=True)

        except Exception as e:
            logger.error(f"Render {render_id} failed: {e}")
            render.status = RenderStatus.ERROR
            render.error_message = "Render failed."
            await db.commit()

        finally:
            _render_progress.pop(render_id, None)
            _render_tasks.pop(render_id, None)
            _render_gpu.pop(render_id, None)


@router.get("/{render_id}/status", response_model=RenderProgress)
async def render_status(render_id: int, db: AsyncSession = Depends(get_db)):
    """Check render progress."""
    result = await db.execute(select(RenderDB).where(RenderDB.id == render_id))
    render = result.scalar_one_or_none()

    if not render:
        raise HTTPException(status_code=404, detail="Render not found")

    return RenderProgress(
        render_id=render.id,
        status=render.status,
        progress=_render_progress.get(render_id, render.progress),
        output_path=_build_output_url(render.output_path) if render.status == RenderStatus.COMPLETE else "",
        error_message=render.error_message if render.status == RenderStatus.ERROR else "",
        gpu_active=_render_gpu.get(render_id, False),
    )


@router.get("/active/{project_id}")
async def get_active_render(project_id: int, db: AsyncSession = Depends(get_db)):
    """Return the in-progress render for a project, if any."""
    result = await db.execute(
        select(RenderDB)
        .where(RenderDB.project_id == project_id)
        .where(RenderDB.status.in_([RenderStatus.QUEUED, RenderStatus.RENDERING]))
        .order_by(RenderDB.id.desc())
    )
    render = result.scalars().first()
    if not render:
        return None
    return {"render_id": render.id, "status": render.status}


@router.delete("/{render_id}")
async def cancel_render(render_id: int, db: AsyncSession = Depends(get_db)):
    """Cancel a running render or delete a completed one. Removes the file and DB row."""
    task = _render_tasks.pop(render_id, None)
    if task:
        task.cancel()
        # Let the render task unwind (it swallows CancelledError) before its DB row is
        # deleted, so it can't commit against a row that no longer exists.
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=10)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):
            pass

    result = await db.execute(select(RenderDB).where(RenderDB.id == render_id))
    render = result.scalar_one_or_none()
    if not render:
        raise HTTPException(status_code=404, detail="Render not found")

    if render.output_path:
        Path(render.output_path).unlink(missing_ok=True)

    await db.delete(render)
    await db.commit()

    return {"status": "deleted"}


@router.get("/library", response_model=list[RenderLibraryEntry])
async def render_library(db: AsyncSession = Depends(get_db)):
    """List completed rendered outputs for mixtape playback."""
    result = await db.execute(
        select(RenderDB, ProjectDB)
        .join(ProjectDB, ProjectDB.id == RenderDB.project_id)
        .where(RenderDB.status == RenderStatus.COMPLETE)
        .order_by(RenderDB.completed_at.desc(), RenderDB.id.desc())
    )

    entries: list[RenderLibraryEntry] = []
    for render, project in result.all():
        if not render.output_path:
            continue
        resolved = resolve_managed_path(render.output_path, settings.render_dir)
        entries.append(
            RenderLibraryEntry(
                render_id=render.id,
                project_id=project.id,
                project_name=project.name,
                title=render.title or project.name,
                output_url=_build_output_url(render.output_path),
                download_url=f"/api/render/{render.id}/download",
                size_bytes=resolved.stat().st_size if resolved and resolved.is_file() else 0,
                completed_at=render.completed_at,
                timeline=json.loads(render.timeline or "[]"),
            )
        )
    return entries


@router.patch("/{render_id}")
async def rename_tape(render_id: int, body: TapeRename, db: AsyncSession = Depends(get_db)):
    """Name a finished tape. Only the label changes: the file keeps its name on disk, so a tape
    that is playing or downloading is not disturbed, and the project keeps its own name."""
    render = await db.get(RenderDB, render_id)
    if not render or render.status != RenderStatus.COMPLETE:
        raise HTTPException(status_code=404, detail="Tape not found")
    render.title = body.title
    await db.commit()
    return {"render_id": render_id, "title": body.title}


def _download_name(title: str) -> str:
    """The tape's name as a file name any system can save ("" when nothing usable is left)."""
    safe = re.sub(r'[<>:"/\\|?*]+', " ", title)
    safe = " ".join(safe.split()).strip(". ")
    return f"{safe}.mp4" if safe else ""


@router.get("/{render_id}/download")
async def download_render(render_id: int, db: AsyncSession = Depends(get_db)):
    """The finished MP4 as a file download (Content-Disposition: attachment), so a phone or
    another computer on the Wi-Fi saves it instead of just playing it."""
    render = await db.get(RenderDB, render_id)
    if not render or render.status != RenderStatus.COMPLETE or not render.output_path:
        raise HTTPException(status_code=404, detail="Tape not found")
    resolved = resolve_managed_path(render.output_path, settings.render_dir)
    if not resolved or not resolved.is_file():
        raise HTTPException(status_code=404, detail="The video file for this tape is missing")
    return FileResponse(resolved, media_type="video/mp4",
                        filename=_download_name(render.title or "") or resolved.name)


@router.websocket("/ws/{render_id}")
async def render_progress_ws(websocket: WebSocket, render_id: int):
    """WebSocket endpoint for real-time render progress."""
    await websocket.accept()

    try:
        while True:
            progress = _render_progress.get(render_id)

            if progress is not None:
                await websocket.send_json({
                    "render_id": render_id,
                    "progress": progress,
                    "status": RenderStatus.RENDERING.value,
                    "output_path": "",
                    "error_message": "",
                    "gpu_active": _render_gpu.get(render_id, False),
                })
            else:
                # Check if render is complete or errored
                async with async_session() as db:
                    result = await db.execute(
                        select(RenderDB).where(RenderDB.id == render_id)
                    )
                    render = result.scalar_one_or_none()
                    if not render:
                        break
                    else:
                        await websocket.send_json({
                            "render_id": render_id,
                            "progress": render.progress,
                            "status": render.status.value,
                            "output_path": _build_output_url(render.output_path) if render.status == RenderStatus.COMPLETE else "",
                            "error_message": render.error_message or "" if render.status == RenderStatus.ERROR else "",
                            "gpu_active": _render_gpu.get(render_id, False),
                        })
                        if render.status in (RenderStatus.COMPLETE, RenderStatus.ERROR):
                            break

            await asyncio.sleep(1)

    except WebSocketDisconnect:
        pass
