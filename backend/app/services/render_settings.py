"""The look and sound a project's tapes are rendered with, saved with the project so the phone
and the desktop always show (and render) the same thing."""

import json
import logging

from pydantic import ValidationError

from app.models.schemas import ProjectDB, RenderOptions, RenderRequest

logger = logging.getLogger(__name__)


def load_options(project: ProjectDB) -> RenderOptions:
    """The saved options. Anything unreadable or no longer valid falls back to its default."""
    try:
        saved = json.loads(project.render_settings or "{}")
    except ValueError:
        return RenderOptions()
    if not isinstance(saved, dict):
        return RenderOptions()
    try:
        return RenderOptions(**saved)
    except ValidationError as exc:
        bad = {error["loc"][0] for error in exc.errors() if error["loc"]}
        logger.warning("Project %s: ignoring saved render settings %s", project.id, sorted(map(str, bad)))
        return RenderOptions(**{k: v for k, v in saved.items() if k not in bad})


def save_options(project: ProjectDB, options: RenderOptions) -> None:
    project.render_settings = options.model_dump_json()


def options_for(project: ProjectDB, request: RenderRequest) -> RenderOptions:
    """The project's options with whatever this request sets explicitly on top."""
    sent = request.model_dump(include=set(RenderOptions.model_fields) & request.model_fields_set)
    return load_options(project).model_copy(update=sent)
