"""FFmpeg-based video rendering pipeline.

Handles clip extraction, normalization, transitions, countdown overlays,
and final concatenation into a Power Hour video.
"""

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Callable, Optional
from uuid import uuid4

from app.core.config import settings
from app.core.proc import run_process
from app.services.framing import detect_frame, fit_filter
from app.services.vcr import play_osd, vcr_audio_filter, vcr_graph

logger = logging.getLogger(__name__)


def _nvenc_args(crf: int) -> list[str]:
    """ffmpeg -c:v arguments for NVIDIA GPU encoding. crf is reused as the NVENC
    constant-quality (-cq) target so output size stays comparable to libx264."""
    return [
        "-c:v", "h264_nvenc",
        "-preset", settings.nvenc_preset,
        "-rc", "vbr", "-cq", str(crf), "-b:v", "0",
    ]


def _libx264_args(x264_preset: str, crf: int) -> list[str]:
    """ffmpeg -c:v arguments for CPU (software) encoding."""
    return ["-c:v", "libx264", "-preset", x264_preset, "-crf", str(crf)]


async def _probe_nvenc() -> bool:
    """Return True if h264_nvenc actually works *right now*.

    Probed fresh on every call (no caching) so laptops that toggle the dGPU — e.g.
    tools that disable it on battery — are re-evaluated per render job instead of
    sticking to a stale result. The image may ship an ffmpeg with NVENC compiled in
    while the GPU is powered down or not passed through, so encoder presence is not
    enough; we do a tiny real encode and check the exit code.
    """
    cmd = [
        settings.ffmpeg_path, "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=black:s=256x256:d=0.1",
        "-c:v", "h264_nvenc", "-f", "null", "-",
    ]
    try:
        returncode, _, stderr = await run_process(cmd)
        if returncode == 0:
            logger.info("NVENC (h264_nvenc) available; using GPU encoding.")
            return True
        logger.warning(
            "NVENC requested but unavailable now (GPU off/disabled?); using libx264. %s",
            stderr.decode(errors="replace")[-300:],
        )
        return False
    except Exception as e:  # pragma: no cover - defensive
        logger.warning("NVENC probe error; using libx264: %s", e)
        return False


async def _should_use_gpu() -> bool:
    """Whether this render job should attempt NVENC (flag on AND a live probe passes)."""
    return settings.use_nvenc and await _probe_nvenc()


async def _run_encode_with_fallback(
    build_cmd: "Callable[[list[str]], list[str]]",
    use_gpu: bool,
    x264_preset: str,
    crf: int,
    label: str,
) -> str:
    """Run an ffmpeg encode, preferring NVENC then falling back to libx264. Returns the encoder
    that did the work.

    `build_cmd` takes the chosen -c:v args and returns the full ffmpeg command. If the
    GPU attempt fails (e.g. the dGPU was cut mid-render), we retry once on the CPU so a
    render never dies just because hardware encoding became unavailable.
    """
    attempts: list[tuple[str, list[str]]] = []
    if use_gpu:
        attempts.append(("h264_nvenc", _nvenc_args(crf)))
    attempts.append(("libx264", _libx264_args(x264_preset, crf)))

    last_err = ""
    for name, enc_args in attempts:
        cmd = build_cmd(enc_args)
        returncode, _, stderr = await run_process(cmd)
        if returncode == 0:
            return name
        last_err = stderr.decode(errors="replace")[-500:]
        if name == "h264_nvenc":
            logger.warning(
                "%s: NVENC encode failed, retrying on CPU (libx264). %s", label, last_err
            )
    raise RuntimeError(f"{label}: ffmpeg encode failed. {last_err}")


async def build_changeover_clip(
    output_path: str,
    duration: float,
    resolution: str = "1280x720",
    image_path: str | None = None,
    audio_path: str | None = None,
    audio_trim_start: float = 0.0,
    video_path: str | None = None,
    trim_start: float = 0.0,
    trim_end: float = 0.0,
) -> str:
    """Build a short changeover (shot notification) clip.

    Source priority: video_path > image_path/audio_path.
    At least one of video_path, image_path, or audio_path must be provided.
    """
    w, h = map(int, resolution.split("x"))
    scale_pad = (
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
        f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1"
    )
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    codec_flags = [
        "-c:v", "libx264", "-preset", "fast", "-crf", "23",
        "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
        "-r", "30", "-movflags", "+faststart",
    ]

    if video_path:
        clip_duration = (trim_end - trim_start) if trim_end > trim_start else duration
        frame = await detect_frame(video_path, trim_start, clip_duration)
        cmd = [
            settings.ffmpeg_path, "-y",
            "-ss", str(trim_start),
            "-i", video_path,
            "-t", str(clip_duration),
            "-vf", fit_filter(w, h, frame),
            *codec_flags,
            str(output),
        ]
    elif image_path and audio_path:
        audio_input_flags = ["-ss", str(audio_trim_start)] if audio_trim_start > 0 else []
        cmd = [
            settings.ffmpeg_path, "-y",
            "-loop", "1", "-i", image_path,
            *audio_input_flags, "-i", audio_path,
            "-t", str(duration),
            "-vf", scale_pad,
            *codec_flags,
            str(output),
        ]
    elif image_path:
        cmd = [
            settings.ffmpeg_path, "-y",
            "-loop", "1", "-i", image_path,
            "-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo",
            "-t", str(duration),
            "-vf", scale_pad,
            *codec_flags,
            "-shortest",
            str(output),
        ]
    elif audio_path:
        audio_input_flags = ["-ss", str(audio_trim_start)] if audio_trim_start > 0 else []
        cmd = [
            settings.ffmpeg_path, "-y",
            "-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r=30",
            *audio_input_flags, "-i", audio_path,
            "-t", str(duration),
            *codec_flags,
            str(output),
        ]
    else:
        # Defensive fallback: black + silent
        cmd = [
            settings.ffmpeg_path, "-y",
            "-f", "lavfi", "-i", f"color=c=black:s={w}x{h}:r=30",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-t", str(duration),
            *codec_flags,
            "-shortest",
            str(output),
        ]

    returncode, _, stderr = await run_process(cmd)

    if returncode != 0:
        logger.error(f"FFmpeg changeover build failed: {stderr.decode()[-500:]}")
        raise RuntimeError(f"Failed to build changeover clip: {stderr.decode()[-200:]}")

    return str(output)


async def build_text_card(
    output_path: str,
    headline: str,
    subline: str = "",
    text_color: str = "#FFE600",
    bg_color: str = "#000000",
    duration: float = 5.5,
    resolution: str = "1280x720",
    hit_text: str = "DRINK!",
    sound: str = "can",
) -> float:
    """Build an animated transition card and return its exact length in seconds.

    Timeline: a small 3·2·1 countdown ticks in the top-right corner while the headline
    slides in (subline fades in under it), then at 3s a flash + screen shake + punch-zoomed
    ``hit_text`` lands on the recorded drink cue. See ``transition_fx``.

    All text goes to ffmpeg through files with ``expansion=none`` rather than into the filter
    string, so AI-written text can never break or inject into the filter graph. Colors must be
    ``#RRGGBB`` (callers validate).
    """
    from app.services.transition_fx import build_animated_card

    return await build_animated_card(
        output_path,
        headline=headline,
        subline=subline,
        text_color=text_color,
        bg_color=bg_color,
        duration=duration,
        resolution=resolution,
        hit_text=hit_text,
        sound=sound,
    )


async def build_default_shot_card(
    output_path: str,
    duration: float = 5.5,
    resolution: str = "1280x720",
) -> str:
    """Build the default transition card: the animated card with a corner 3·2·1
    countdown under "GET READY", then a "SHOT!" hit on the default drink cue.

    Used as the automatic transition between songs when the user did not configure
    a custom changeover clip.
    """
    await build_text_card(
        output_path,
        headline="GET READY",
        subline="",
        text_color="#FFE600",
        bg_color="#000000",
        duration=duration,
        resolution=resolution,
        hit_text="SHOT!",
        sound="can",
    )
    return str(output_path)


async def extract_clip_segment(
    source_path: str,
    output_path: str,
    start_time: float,
    end_time: float,
) -> str:
    """Create a standalone clip file from a source video. Near-lossless (crf 18): this file is
    encoded once more by the render, and quality lost here can't be won back."""
    duration = max(end_time - start_time, 0.1)
    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)

    def build_cmd(encoder_args: list[str]) -> list[str]:
        return [
            settings.ffmpeg_path,
            "-y",
            "-ss", str(start_time),
            "-i", source_path,
            "-t", str(duration),
            *encoder_args,
            "-c:a", "aac",
            "-b:a", "192k",
            "-movflags", "+faststart",
            str(output),
        ]

    await _run_encode_with_fallback(
        build_cmd, await _should_use_gpu(), "fast", 18,
        label=f"extract clip from {source_path}",
    )
    return str(output)


# A very quick "breath" at every clip edge (songs, video clips and transitions), so a song
# doesn't slam into the countdown card mid-note: dip to black and fade the sound. Fades eat
# into each clip's own edges, so no time is added and the hour keeps its exact timing.
EDGE_FADE_IN_VIDEO = 0.15
EDGE_FADE_IN_AUDIO = 0.2
EDGE_FADE_OUT_VIDEO = 0.25
EDGE_FADE_OUT_AUDIO = 0.4


def edge_fades(duration: float) -> tuple[str, str]:
    """``(video, audio)`` filter suffixes fading a clip of ``duration`` seconds in and out.
    Very short clips get proportionally shorter fades so they never overlap."""
    scale = min(1.0, max(0.0, duration) / 2.0)
    vin, vout = EDGE_FADE_IN_VIDEO * scale, EDGE_FADE_OUT_VIDEO * scale
    ain, aout = EDGE_FADE_IN_AUDIO * scale, EDGE_FADE_OUT_AUDIO * scale
    if duration <= 0 or scale == 0:
        return "", ""
    video = f"fade=t=in:st=0:d={vin:.3f},fade=t=out:st={max(0.0, duration - vout):.3f}:d={vout:.3f}"
    audio = f"afade=t=in:st=0:d={ain:.3f},afade=t=out:st={max(0.0, duration - aout):.3f}:d={aout:.3f}"
    return video, audio


def mark_song_positions(clips: list[dict]) -> None:
    """Tag each song with ``song_number`` / ``song_total`` (transitions don't count) and
    ``followed_by_changeover`` when the next entry is a transition."""
    songs = [clip for clip in clips if not clip.get("is_changeover")]
    for number, clip in enumerate(songs, start=1):
        clip["song_number"], clip["song_total"] = number, len(songs)
    for clip, following in zip(clips, clips[1:] + [None]):
        if not clip.get("is_changeover"):
            # Cards (halfway, rules, the ending) have no drink countdown of their own.
            clip["followed_by_changeover"] = bool(
                following and following.get("is_changeover") and not following.get("card")
            )


def _filter_path(path: Path) -> str:
    """``path`` for use inside single quotes in a filter graph; "" when it can't be written
    safely (a quote in the path)."""
    text = path.resolve().as_posix()
    return "" if "'" in text else text.replace(":", "\\:")


def _counter_font() -> str:
    """The transitions' bold font for the counter ("" = fontconfig's default)."""
    from app.services.transition_fx import _find_font  # lazy: transition_fx imports this module

    font = _find_font()
    return _filter_path(font) if font else ""


def _osd_font(text: str = "") -> str:
    """The intro's VCR font (PLAY, "now playing"), so every on-screen label matches. It only
    covers Latin: other scripts, or a missing file, use the counter's font."""
    from app.services.transition_fx import _intro_font

    font, _ = _intro_font(text)
    return _filter_path(font) if font else ""


NOW_PLAYING_AT = 0.7
NOW_PLAYING_SECONDS = 5.5
REVEAL_SECONDS = 9.0  # "guess it" mode: the answer shows over the last seconds
GUESS_PROMPT = "Guess the Song"


def lower_third(lines: list[tuple[str, str, float]], width: int, height: int, start: float, end: float) -> str:
    """drawtext chain for text in the bottom-left corner, VCR style. ``lines`` are
    ``(text file path, text, size as a share of the height)``, top to bottom; the text itself is
    only measured here, ffmpeg reads it from the file. A line without a file is a countdown in
    whole seconds to ``end``."""
    from app.services.transition_fx import _intro_font

    if end - start < 1.0:
        return ""
    filters, bottom = [], height * 0.93
    for path, text, share in reversed(lines):
        _, char_width = _intro_font(text)
        size = max(14, min(int(height * share), int(width * 0.8 / (char_width * max(len(text), 1)))))
        bottom -= size * 0.95
        font = _osd_font(text)
        font_opt = f"fontfile='{font}':" if font else ""
        shadow = max(2, size // 14)
        alpha = f"min(1,min(max(0,(t-{start:.2f})/0.35),max(0,({end:.2f}-t)/0.5)))"
        source = (
            f"textfile='{path}':expansion=none" if path
            else rf"text='%{{eif\:max(1,ceil({end:.2f}-t))\:d}}':expansion=normal"
        )
        filters.append(
            f"drawtext={font_opt}{source}:fontsize={size}:fontcolor=white:"
            f"borderw={max(1, size // 22)}:bordercolor=black@0.8:shadowcolor=black@0.7:shadowx={shadow}:shadowy={shadow}:"
            f"x={int(width * 0.05)}:y={int(bottom)}:alpha='{alpha}':enable='between(t,{start:.2f},{end:.2f})'"
        )
    return ",".join(reversed(filters))


# Music under the transitions: how loud the song stays, and how long it takes to get there.
UNDER_LEVEL = 0.4
UNDER_RAMP = 0.6


def song_edges(duration: float, runs_on: bool, eased_in: bool) -> str:
    """Audio fades for a song. Where its music carries on under the neighbouring card or
    transition it dips to that quiet level instead of fading to silence."""
    scale = min(1.0, max(0.0, duration) / 2.0)
    if scale == 0:
        return ""
    ramp, drop = UNDER_RAMP * scale, 1 - UNDER_LEVEL
    head = (
        f"volume='if(lt(t,{ramp:.3f}),{UNDER_LEVEL}+{drop}*t/{ramp:.3f},1)':eval=frame" if eased_in
        else f"afade=t=in:st=0:d={EDGE_FADE_IN_AUDIO * scale:.3f}"
    )
    at = duration - ramp
    out = EDGE_FADE_OUT_AUDIO * scale
    tail = (
        f"volume='if(gt(t,{at:.3f}),max({UNDER_LEVEL},1-{drop}*(t-{at:.3f})/{ramp:.3f}),1)':eval=frame" if runs_on
        else f"afade=t=out:st={max(0.0, duration - out):.3f}:d={out:.3f}"
    )
    return f"{head},{tail}"


def song_counter_filter(number: int, total: int, height: int, fontfile: str | None = None) -> str:
    """drawtext for the small "12 / 60" in the top-right corner (only integers reach ffmpeg)."""
    size = max(18, int(height * 0.045))
    pad = max(6, int(height * 0.014))
    font = _counter_font() if fontfile is None else fontfile
    font_opt = f"fontfile='{font}':" if font else ""
    return (
        f"drawtext={font_opt}text='{int(number)} / {int(total)}':fontsize={size}:fontcolor=white@0.9:"
        f"box=1:boxcolor=black@0.55:boxborderw={pad}:borderw=1:bordercolor=black:"
        f"x=w-text_w-w*0.03-{pad}:y=h*0.04+{pad}"
    )


TARGET_LUFS = -16.0
CACHE_VERSION = 2  # bump when the look or sound of a normalized clip changes
CACHE_MAX_AGE_DAYS = 45


def prune_cache(keep: set[str], limit_gb: float | None = None) -> None:
    """Drop cached clips nobody has used for a while, then the oldest ones over the size limit."""
    limit = (settings.render_cache_gb if limit_gb is None else limit_gb) * 1024 ** 3
    files = []
    for path in settings.cache_dir.glob("seg_*.mp4"):
        try:
            files.append((path.stat().st_mtime, path.stat().st_size, path))
        except OSError:
            continue
    total, oldest_allowed = sum(size for _, size, _ in files), time.time() - CACHE_MAX_AGE_DAYS * 86400
    for used_at, size, path in sorted(files, key=lambda f: f[0]):
        if str(path) in keep or (total <= limit and used_at >= oldest_allowed):
            continue
        try:
            path.unlink(missing_ok=True)
            total -= size
        except OSError:
            pass  # in use by another render


class RenderPipeline:
    """Renders a Power Hour video from a list of clips."""

    def __init__(
        self,
        clips: list[dict],
        output_path: str,
        resolution: str = "1920x1080",
        transition_type: str = "crossfade",
        include_countdown: bool = True,
        progress_callback: Optional[Callable[[float], None]] = None,
        on_encoder_selected: Optional[Callable[[bool], None]] = None,
        include_counter: bool = True,
        vcr_start: bool = True,
        now_playing: str = "off",
        framing: str = "smart",
        draft: bool = False,
        numbered: bool = False,
    ):
        self.clips = clips  # List of {file_path, start_time, end_time, title}, see services/timeline
        # Song position ("12 / 60") in the top-right corner of every song (never transitions).
        self.include_counter = include_counter
        # The VCR "tape start" (static -> tape distortion -> clear, "▶ PLAY") on song 1.
        self.vcr_start = vcr_start
        # Title and artist in the bottom-left corner: "start", "reveal" (at the end) or "off".
        self.now_playing = now_playing
        self.framing = framing
        # A quick low-quality look: fastest encode, nothing cached.
        self.draft = draft
        if not numbered:  # a preview is cut from a timeline that already has its numbers
            mark_song_positions(self.clips)
        self.output_path = Path(output_path)
        self.width, self.height = map(int, resolution.split("x"))
        self.transition_type = transition_type
        self.include_countdown = include_countdown
        self.progress_callback = progress_callback
        # Called once with True/False after the encoder is chosen for this job, so the
        # caller can surface whether GPU (NVENC) encoding is active.
        self.on_encoder_selected = on_encoder_selected
        self._use_gpu = False
        self._gpu_failed = False
        self._workdir: Path | None = None
        self._loudness: dict[tuple, "dict | None"] = {}

    async def render(self) -> str:
        """Execute the full render pipeline."""
        self.output_path.parent.mkdir(parents=True, exist_ok=True)

        # Decide the encoder once per render job. Re-probing here (rather than caching
        # for the process lifetime) means a GPU that was toggled on/off between renders
        # is picked up without restarting the backend.
        self._use_gpu = await _should_use_gpu()
        if self.on_encoder_selected:
            self.on_encoder_selected(self._use_gpu)

        # Everything temporary lives in one folder that goes away however this ends.
        settings.temp_dir.mkdir(parents=True, exist_ok=True)
        self._workdir = Path(tempfile.mkdtemp(prefix="render_", dir=str(settings.temp_dir)))
        try:
            paths = await self._normalize_all()
            if self._gpu_failed:
                # The GPU went away part-way. Clips from two encoders can't be joined without
                # re-encoding, so redo the GPU ones on the CPU (the CPU ones are cached).
                logger.warning("GPU encoding failed mid-render; redoing its clips on the CPU")
                self._use_gpu = False
                if self.on_encoder_selected:
                    self.on_encoder_selected(False)
                paths = await self._normalize_all()
            await self._concatenate(paths)
            if self.progress_callback:
                self.progress_callback(100)
            if not self.draft:
                prune_cache(keep=set(paths))
        except BaseException:
            self.output_path.unlink(missing_ok=True)
            raise
        finally:
            shutil.rmtree(self._workdir, ignore_errors=True)
            self._workdir = None
        return str(self.output_path)

    async def _normalize_all(self) -> list[str]:
        """Normalize every clip, a few at a time; the results come back in order."""
        slots = asyncio.Semaphore(settings.render_workers or (3 if self._use_gpu else 1))
        done = 0

        async def one(clip: dict) -> str:
            nonlocal done
            async with slots:
                path = await self._normalize_clip(clip)
            done += 1
            if self.progress_callback:
                self.progress_callback(done / (len(self.clips) + 1) * 95)
            return path

        tasks = [asyncio.create_task(one(clip)) for clip in self.clips]
        try:
            return list(await asyncio.gather(*tasks))
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    # ─── cache ───

    @staticmethod
    def _identity(clip: dict) -> "list | None":
        """What footage a clip shows. A YouTube clip is known by its place in the original video,
        so trimming the download afterwards doesn't make the finished clip stale."""
        if clip.get("card"):
            return ["card", clip["card"]]
        start, end = round(float(clip["start_time"]), 3), round(float(clip["end_time"]), 3)
        if clip.get("source_id") and clip.get("source_offset") is not None:
            offset = float(clip["source_offset"])
            return ["yt", clip["source_id"], clip.get("source_height") or 0,
                    round(offset + start, 2), round(offset + end, 2)]
        try:
            stat = Path(clip["file_path"]).stat()
        except OSError:
            return None
        return ["file", Path(clip["file_path"]).name, stat.st_size, stat.st_mtime_ns, start, end]

    def _cache_path(self, clip: dict) -> "Path | None":
        if self.draft:
            return None
        identity = self._identity(clip)
        neighbours = [self._identity(clip[k]) if clip.get(k) else None for k in ("music_tail", "music_lead")]
        if identity is None or any(clip.get(k) and n is None for k, n in zip(("music_tail", "music_lead"), neighbours)):
            return None
        song = not clip.get("is_changeover")
        recipe = [
            CACHE_VERSION, identity, neighbours, clip.get("tail_seconds"), clip.get("lead_seconds"),
            self.width, self.height, self.framing, "nvenc" if self._use_gpu else "x264",
            settings.nvenc_preset if self._use_gpu else "",
        ]
        if song:
            recipe += [
                self.include_countdown and not clip.get("followed_by_changeover"),
                [clip.get("song_number"), clip.get("song_total")] if self.include_counter else None,
                self.vcr_start and clip.get("song_number") == 1,
                [self.now_playing, clip.get("screen_title"), clip.get("screen_artist"), bool(clip.get("is_music"))]
                if self.now_playing != "off" else None,
                bool(clip.get("runs_on")), bool(clip.get("eased_in")),
            ]
        digest = hashlib.sha256(json.dumps(recipe, sort_keys=True).encode()).hexdigest()[:32]
        return settings.cache_dir.resolve() / f"seg_{digest}.mp4"

    # ─── one clip ───

    def _temp(self, suffix: str) -> Path:
        folder = self._workdir or settings.temp_dir
        folder.mkdir(parents=True, exist_ok=True)
        return folder.resolve() / f"{uuid4().hex[:12]}{suffix}"

    async def _normalize_clip(self, clip: dict) -> str:
        """The finished version of one clip: from the cache when nothing about it changed."""
        cached = self._cache_path(clip)
        if cached and cached.is_file():
            os.utime(cached)  # keeps it from being pruned
            return str(cached)
        out = self._temp(".mp4")
        encoder = await self._encode_clip(clip, out)
        if self._use_gpu and encoder == "libx264":
            self._gpu_failed = True
            return str(out)
        if cached and out.is_file():
            try:
                cached.parent.mkdir(parents=True, exist_ok=True)
                os.replace(out, cached)
                return str(cached)
            except OSError as exc:
                logger.warning("Could not keep a finished clip in the cache: %s", exc)
        return str(out)

    async def _encode_clip(self, clip: dict, out: Path) -> "str | None":
        """Trim, frame, level and label one clip, or draw a card."""
        file_path = clip["file_path"]
        start_time = clip.get("start_time", 0)
        end_time = clip.get("end_time", 60)
        duration = end_time - start_time
        card = clip.get("card")
        if card:
            from app.services.transition_fx import build_title_card  # lazy: it imports this module

            file_path = str(self._temp(".mp4"))
            await build_title_card(file_path, resolution=f"{self.width}x{self.height}", **card)
        song = not clip.get("is_changeover")

        # Finished transitions already fill the frame, and their corner countdown sits on any
        # bars: only songs are inspected.
        frame = (
            await detect_frame(file_path, start_time, duration, find_bars=self.framing == "smart") if song else None
        )
        parts = [fit_filter(self.width, self.height, frame, smart=self.framing == "smart"), "fps=30"]
        audio = [] if card else [self._level_filter(await self._loudness_of(file_path, start_time, duration))]

        # Song 1 starts like a tape: the effect goes right after scaling, so the song's own
        # overlays (counter, PLAY) stay crisp on top of the distortion.
        vcr = (
            vcr_graph(self.width, self.height, duration, "vcr_in", "vcr_out")
            if self.vcr_start and clip.get("song_number") == 1 and song and not clip.get("joined_late")
            else ""
        )
        if vcr:
            parts = [f"{','.join(parts)}[vcr_in];{vcr};[vcr_out]null"]
            audio.append(vcr_audio_filter(duration))
        # Changeover ("SHOT!") clips are interstitials between songs — they must not
        # get the per-song countdown/DRINK overlay. A song followed by a transition skips it
        # too: the transition does its own 3·2·1 + call word, and two countdowns back to back
        # clash. Songs with no transition after them (or the last song) keep it.
        if self.include_countdown and song and not clip.get("followed_by_changeover") and not clip.get("cut_early"):
            parts.append(self._build_countdown_filter(duration))
        if self.include_counter and clip.get("song_number") and clip.get("song_total"):
            parts.append(song_counter_filter(clip["song_number"], clip["song_total"], self.height))
        if song:
            parts.append(self._now_playing_filter(clip, duration, bool(vcr)))
        if vcr:
            parts.append(play_osd(self.width, self.height, _osd_font(), duration))
        # Last, so the countdown overlay dips to black with the picture.
        fade_v, fade_a = edge_fades(duration)
        parts.append(fade_v)
        audio.append(song_edges(duration, bool(clip.get("runs_on")), bool(clip.get("eased_in"))) if song else fade_a)
        parts.append("format=yuv420p,setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709")
        vf = ",".join(p for p in parts if p)
        af = ",".join(p for p in audio if p) or "anull"

        inputs = ["-ss", str(start_time), "-t", str(duration), "-i", file_path]
        maps = ["-vf", vf, "-af", af]
        under = await self._music_under(clip, duration)
        silent = Path(file_path).is_file() and not await self._has_audio(file_path)
        if silent:
            # Every clip needs a sound track or the joined file loses sync from here on.
            inputs += ["-f", "lavfi", "-t", str(duration), "-i", "anullsrc=r=44100:cl=stereo"]
            maps = ["-map", "0:v:0", "-map", "1:a:0", "-vf", vf]
        elif under:
            extra, chain = under
            inputs += extra
            maps = [
                "-filter_complex",
                f"[0:v]{vf}[ph_v];[0:a]{af},aresample=44100,aformat=channel_layouts=stereo,apad[ph_a];"
                f"[1:a]{chain}[ph_b];[ph_a][ph_b]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
                f"atrim=duration={duration},alimiter=limit=0.84:level=false[ph_m]",
                "-map", "[ph_v]", "-map", "[ph_m]",
            ]

        def build_cmd(encoder_args: list[str]) -> list[str]:
            return [
                settings.ffmpeg_path, "-y", "-nostdin", *inputs, "-t", str(duration), *maps,
                # Video codec chosen by the caller (NVENC or libx264)
                *encoder_args,
                "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                "-r", "30", "-video_track_timescale", "15360",
                "-movflags", "+faststart",
                str(out),
            ]

        preset, crf = ("ultrafast", 28) if self.draft else ("medium", 21)
        return await _run_encode_with_fallback(
            build_cmd, self._use_gpu, preset, crf, label=f"normalize clip {file_path}",
        )

    @staticmethod
    async def _has_audio(path: str) -> bool:
        from app.services.transition_fx import _has_audio_stream

        return await _has_audio_stream(path)

    def _now_playing_filter(self, clip: dict, duration: float, after_vcr: bool) -> str:
        title, artist = clip.get("screen_title") or "", clip.get("screen_artist") or ""
        if self.now_playing == "off" or not title:
            return ""

        def line(text: str, share: float) -> "tuple[str, str, float] | None":
            path = self._temp(".txt")
            path.write_text(text, encoding="utf-8")
            safe = _filter_path(path)
            return (safe, text, share) if safe else None

        # After the tape effect has cleared, so it doesn't fight the static.
        first = NOW_PLAYING_AT + (2.4 if after_vcr else 0.0)
        credit = [x for x in (line(title, 0.085), line(artist, 0.058) if artist else None) if x]
        if self.now_playing == "reveal" and clip.get("is_music"):
            # A join preview only plays the clip's opening: count to where the reveal really is.
            start = max(first, (clip.get("full_seconds") or duration) - REVEAL_SECONDS)
            prompt = [x for x in (line(GUESS_PROMPT, 0.085),) if x] + [("", "000", 0.085)]
            chain = [
                "" if clip.get("joined_late") else
                lower_third(prompt, self.width, self.height, first, start),
                "" if clip.get("cut_early") else
                lower_third(credit, self.width, self.height, start, duration - 0.3),
            ]
            return ",".join(c for c in chain if c)
        if clip.get("joined_late"):
            return ""
        return lower_third(credit, self.width, self.height, first, min(first + NOW_PLAYING_SECONDS, duration - 0.3))

    async def _music_under(self, clip: dict, duration: float) -> "tuple[list[str], str] | None":
        """``(ffmpeg input args, filter chain)`` for the song playing quietly under this card or
        transition: the one before it running on, or the next one coming in."""
        tail, lead = clip.get("music_tail"), clip.get("music_lead")
        song, seconds = (tail, clip.get("tail_seconds")) if tail else (lead, clip.get("lead_seconds"))
        if not song or not seconds:
            return None
        if not Path(song["file_path"]).is_file() or not await self._has_audio(song["file_path"]):
            return None
        stats = await self._loudness_of(song["file_path"], song["start_time"], song["end_time"] - song["start_time"])
        gain = max(-20.0, min(20.0, TARGET_LUFS - float(stats["input_i"]))) if stats else 0.0
        at = song["end_time"] if tail else song["start_time"] - seconds
        fade = seconds * 0.6
        shape = (
            f"afade=t=out:st={seconds - fade:.3f}:d={fade:.3f}" if tail
            else f"afade=t=in:st=0:d={fade:.3f},adelay={int((duration - seconds) * 1000)}:all=1"
        )
        chain = (
            f"volume={gain:.2f}dB,volume={UNDER_LEVEL},aresample=44100,aformat=channel_layouts=stereo,{shape}"
        )
        return ["-ss", f"{at:.3f}", "-t", f"{seconds:.3f}", "-i", song["file_path"]], chain

    @staticmethod
    def _level_filter(stats: "dict | None") -> str:
        # Two-pass loudnorm: measure first so pass 2 can use linear=true (no look-ahead
        # buffer delay), which keeps audio and video in sync. Fall back to single-pass
        # if the measurement fails for any reason.
        if not stats:
            return "loudnorm=I=-16:TP=-1.5:LRA=11"
        return (
            "loudnorm=I=-16:TP=-1.5:LRA=11"
            f":measured_I={stats['input_i']}:measured_LRA={stats['input_lra']}"
            f":measured_TP={stats['input_tp']}:measured_thresh={stats['input_thresh']}"
            f":offset={stats['target_offset']}:linear=true"
        )

    async def _loudness_of(self, file_path: str, start: float, duration: float) -> "dict | None":
        """``_measure_loudnorm``, once per stretch of footage (a song is also measured for the
        transition it plays under)."""
        key = (file_path, start, duration)
        if key not in self._loudness:
            self._loudness[key] = await self._measure_loudnorm(file_path, start, duration)
        return self._loudness[key]

    async def _measure_loudnorm(self, file_path: str, start_time: float, duration: float) -> "dict | None":
        """Run loudnorm pass 1 (audio-only) to measure loudness stats for a clip segment.

        Returns a dict with keys input_i, input_lra, input_tp, input_thresh, target_offset,
        or None if measurement fails (caller should fall back to single-pass loudnorm).
        """
        cmd = [
            settings.ffmpeg_path,
            "-y",
            "-ss", str(start_time),
            "-i", file_path,
            "-t", str(duration),
            "-af", "loudnorm=I=-16:TP=-1.5:LRA=11:print_format=json",
            "-vn",
            "-f", "null",
            "-",
        ]
        try:
            returncode, _, stderr = await run_process(cmd)
        except Exception as e:
            logger.warning(f"loudnorm pass 1 subprocess error for {file_path}: {e}")
            return None

        if returncode != 0:
            logger.warning(f"loudnorm pass 1 failed for {file_path}: {stderr.decode()[-300:]}")
            return None

        stderr_text = stderr.decode(errors="replace")
        matches = re.findall(r'\{[^{}]+\}', stderr_text, re.DOTALL)
        if not matches:
            logger.warning(f"loudnorm pass 1 produced no JSON for {file_path}")
            return None

        try:
            data = json.loads(matches[-1])
        except json.JSONDecodeError as e:
            logger.warning(f"loudnorm pass 1 JSON parse error for {file_path}: {e}")
            return None

        required = {"input_i", "input_lra", "input_tp", "input_thresh", "target_offset"}
        if not required.issubset(data.keys()):
            logger.warning(f"loudnorm pass 1 missing keys for {file_path}: got {set(data.keys())}")
            return None

        # Silent audio (generated cards, quiet intros) measures as "-inf"/"nan", which the second
        # pass rejects ("Numerical result out of range"). Treat that as a failed measurement so
        # the caller falls back to single-pass loudnorm.
        try:
            if not all(math.isfinite(float(data[key])) for key in required):
                logger.info(f"loudnorm pass 1 measured silence for {file_path}; using single-pass")
                return None
        except (TypeError, ValueError):
            logger.warning(f"loudnorm pass 1 returned non-numeric stats for {file_path}")
            return None

        return data

    def _build_countdown_filter(self, clip_duration: float) -> str:
        """Build FFmpeg drawtext filter for the 5-4-3-2-1 + DRINK! over a clip's last seconds,
        whatever its length (a very short clip counts from fewer)."""
        count = min(5, int(clip_duration) - 1)
        if count <= 0:
            return ""

        size = self.height / 720
        font = _counter_font()
        font_opt = f"fontfile='{font}':" if font else ""
        filters = []
        for i in range(count, 0, -1):
            appear_time = clip_duration - i
            filters.append(
                f"drawtext={font_opt}text='{i}':"
                f"fontsize={int(120 * size)}:fontcolor=white:borderw={max(2, int(4 * size))}:bordercolor=black:"
                f"x=(w-text_w)/2:y=(h-text_h)/2:"
                f"enable='between(t,{appear_time},{appear_time + 0.9})'"
            )

        # "DRINK!" text at the very end. The "1" digit's window is
        # [clip_duration - 1, clip_duration - 0.1] (see loop above, i=1 is always
        # included here since count >= 1), so start DRINK! right as
        # "1" finishes instead of at a fixed offset that cut into it.
        one_end_time = (clip_duration - 1) + 0.9
        filters.append(
            f"drawtext={font_opt}text='DRINK!':"
            f"fontsize={int(100 * size)}:fontcolor=yellow:borderw={max(2, int(4 * size))}:bordercolor=black:"
            f"x=(w-text_w)/2:y=(h-text_h)/2:"
            f"enable='between(t,{one_end_time},{clip_duration})'"
        )

        return ",".join(filters)

    async def _concatenate(self, clip_paths: list[str]) -> None:
        """Concatenate normalized clips into final video."""
        if self.transition_type == "hard_cut":
            await self._concat_hard_cut(clip_paths)
        else:
            # Default: use concat demuxer for gapless playback
            await self._concat_demuxer(clip_paths)

    async def _concat_demuxer(self, clip_paths: list[str]) -> None:
        """Concatenate using FFmpeg concat demuxer (fast, no re-encode)."""
        # Create concat file list
        concat_file = self._temp(".txt")
        concat_file.write_text(
            "".join("file '" + Path(p).as_posix().replace("'", "'\\''") + "'\n" for p in clip_paths), encoding="utf-8"
        )

        cmd = [
            settings.ffmpeg_path,
            "-y",
            "-f", "concat",
            "-safe", "0",
            "-i", str(concat_file),
            "-c", "copy",
            "-movflags", "+faststart",
            str(self.output_path),
        ]

        returncode, _, stderr = await run_process(cmd)

        concat_file.unlink(missing_ok=True)

        if returncode != 0:
            raise RuntimeError(f"Concatenation failed: {stderr.decode()[-500:]}")

    async def _concat_hard_cut(self, clip_paths: list[str]) -> None:
        """Simple hard-cut concatenation."""
        await self._concat_demuxer(clip_paths)  # Same for now


async def get_video_duration(file_path: str) -> float:
    """Get video duration using ffprobe."""
    cmd = [
        "ffprobe",
        "-v", "quiet",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        file_path,
    ]
    _, stdout, _ = await run_process(cmd)
    try:
        return float(stdout.decode().strip())
    except ValueError:
        return 0.0
