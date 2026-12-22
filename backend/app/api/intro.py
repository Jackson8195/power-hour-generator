"""Intro title card endpoints (one intro per project)."""

import asyncio
import logging
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session, get_db
from app.models.schemas import IntroDB, IntroEnabledRequest, IntroResponse, IntroSaveRequest, ProjectDB
from app.services.intro import build_intro, catalog, delete_intro_files, get_intro, intro_options, preview_url

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/intro", tags=["intro"])

# Hold references so fire-and-forget builds aren't garbage-collected mid-run.
_background_tasks: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


def _to_response(row: IntroDB) -> IntroResponse:
    return IntroResponse(
        id=row.id,
        project_id=row.project_id,
        origin=row.origin or "manual",
        enabled=bool(row.enabled),
        title=row.title or "",
        subtitle=row.subtitle or "",
        text_color=row.text_color or "white",
        sound=row.sound or "",
        hit_text=row.hit_text or "",
        duration=row.duration or 0.0,
        status=row.status or "building",
        error_message=row.error_message or "",
        preview_url=preview_url(row),
    )


async def _project_or_404(db: AsyncSession, project_id: int) -> ProjectDB:
    project = await db.get(ProjectDB, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


async def _build_in_background(row_id: int) -> None:
    async with async_session() as db:
        row = await db.get(IntroDB, row_id)
        if row is not None:
            await build_intro(db, row)


@router.get("/catalog")
async def intro_catalog():
    """Colors, cues, call words and length limits the intro builder offers."""
    return catalog()


@router.get("/{project_id}")
async def read_intro(project_id: int, db: AsyncSession = Depends(get_db)):
    """The project's intro (``intro`` is null when it has none)."""
    await _project_or_404(db, project_id)
    row = await get_intro(db, project_id)
    return {"intro": _to_response(row) if row else None}


@router.put("/{project_id}", response_model=IntroResponse, status_code=202)
async def save_intro(project_id: int, body: IntroSaveRequest, db: AsyncSession = Depends(get_db)):
    """Create or change the intro and (re)build it in the background."""
    project = await _project_or_404(db, project_id)
    try:
        options = intro_options(
            body.title or project.name, body.subtitle, body.text_color, body.sound, body.hit_text, body.duration
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    row = await get_intro(db, project_id)
    if row is not None and row.status == "building":
        raise HTTPException(status_code=409, detail="The intro is still building. Try again in a moment.")
    if row is None:
        row = IntroDB(project_id=project_id, kind="intro", enabled=True)
        db.add(row)
    for key, value in options.items():
        setattr(row, key, value)
    row.origin = "manual"  # the user's edit: no longer the AI's draft
    row.status = "building"
    row.error_message = ""
    await db.commit()
    await db.refresh(row)
    _spawn(_build_in_background(row.id))
    return _to_response(row)


@router.patch("/{project_id}/enabled", response_model=IntroResponse)
async def set_intro_enabled(project_id: int, body: IntroEnabledRequest, db: AsyncSession = Depends(get_db)):
    """Switch the intro on or off for renders without deleting it."""
    await _project_or_404(db, project_id)
    row = await get_intro(db, project_id)
    if row is None:
        raise HTTPException(status_code=404, detail="This project has no intro")
    row.enabled = body.enabled
    await db.commit()
    await db.refresh(row)
    return _to_response(row)


@router.delete("/{project_id}")
async def delete_intro(project_id: int, db: AsyncSession = Depends(get_db)):
    await _project_or_404(db, project_id)
    row = await get_intro(db, project_id)
    if row is None:
        raise HTTPException(status_code=404, detail="This project has no intro")
    if row.status == "building":
        raise HTTPException(status_code=409, detail="The intro is still building. Try again in a moment.")
    if row.output_path:
        Path(row.output_path).unlink(missing_ok=True)
    await db.delete(row)
    await db.commit()
    delete_intro_files(project_id)
    return {"status": "deleted", "project_id": project_id}
