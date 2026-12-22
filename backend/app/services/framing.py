"""Fit any source into the 16:9 frame without wasting the screen.

Old uploads often carry baked-in black bars, sometimes on all four sides. ``detect_crop`` finds
them, ``fit_filter`` removes them and then fills the frame:

* nearly 16:9 -> zoomed a touch to fill it,
* narrower (4:3, vertical) -> centred over a soft, darkened blur of itself,
* wider (scope) -> black letterbox, as it was shot.

Bars are only removed when they are symmetric AND what is left has a real picture shape, so a
dark stage with one spotlight is never mistaken for a small picture.
"""

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from app.core.config import settings
from app.core.proc import run_process

logger = logging.getLogger(__name__)

COVER_LOSS = 0.08  # crop up to this share of the picture to fill the frame outright
MIN_BAR = 0.03  # bars thinner than this (both sides together) are left alone
MIN_SAMPLES = 4
LOW_RES_HEIGHT = 480
# Shapes video is really made in: vertical, 4:3, 16:9-ish, scope.
PICTURE_SHAPES = ((0.5, 0.8), (1.25, 1.45), (1.6, 1.95), (2.2, 2.5))


@dataclass(frozen=True)
class Frame:
    """The picture inside a source: its size (square pixels) and the part to keep."""

    width: int
    height: int
    sar: float = 1.0
    crop: tuple[int, int, int, int] | None = None  # w, h, x, y

    @property
    def picture(self) -> tuple[int, int]:
        return self.crop[:2] if self.crop else (self.width, self.height)


def _ffprobe() -> str:
    ffmpeg = Path(settings.ffmpeg_path)
    return str(ffmpeg.with_name("ffprobe" + ffmpeg.suffix)) if ffmpeg.parent != Path(".") else "ffprobe"


async def _probe_size(path: str) -> tuple[int, int, float] | None:
    code, out, _ = await run_process([
        _ffprobe(), "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height,sample_aspect_ratio", "-of", "json", path,
    ])
    try:
        stream = json.loads(out)["streams"][0]
        width, height = int(stream["width"]), int(stream["height"])
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    num, _, den = str(stream.get("sample_aspect_ratio") or "1:1").partition(":")
    try:
        sar = float(num) / float(den)
    except (ValueError, ZeroDivisionError):
        sar = 1.0
    return width, height, sar if sar > 0 else 1.0


def _is_picture(width: float, height: float) -> bool:
    ratio = width / height if height else 0
    return any(low <= ratio <= high for low, high in PICTURE_SHAPES)


def _axis(size: int, offset: int, kept: int) -> tuple[int, int]:
    """``(offset, kept)`` for one axis with symmetric bars removed, or the whole axis."""
    before, after = offset, size - offset - kept
    if before + after < size * MIN_BAR or abs(before - after) > max(4, size * 0.03):
        return 0, size
    bar = min(before, after)
    bar += 2 if bar else 0  # the bar's edge is usually blurred into the picture
    bar += bar % 2
    return (bar, size - 2 * bar) if size - 2 * bar >= size * 0.4 else (0, size)


def choose_crop(width: int, height: int, boxes: list[tuple[int, int, int, int]], sar: float = 1.0):
    """The part of the frame to keep from ``cropdetect`` boxes (w, h, x, y), or None."""
    if len(boxes) < MIN_SAMPLES:
        return None
    # The union: a bar has to be black in every sampled frame.
    left, top = min(b[2] for b in boxes), min(b[3] for b in boxes)
    right, bottom = max(b[2] + b[0] for b in boxes), max(b[3] + b[1] for b in boxes)
    x, w = _axis(width, left, right - left)
    y, h = _axis(height, top, bottom - top)
    for crop in ((w, h, x, y), (w, height, x, 0), (width, h, 0, y)):
        if crop[:2] != (width, height) and _is_picture(crop[0] * sar, crop[1]):
            return crop
    return None


async def detect_frame(path: str, start: float, seconds: float, find_bars: bool = True) -> Frame | None:
    """Size and baked-in bars of ``path`` between ``start`` and ``start + seconds``.
    None when the file can't be read (the caller then uses a plain fit)."""
    try:
        size = await _probe_size(path)
        if not size:
            return None
        width, height, sar = size
        crop = None
        if find_bars:
            for keyframes_only in (True, False):  # keyframes are plenty, and ~10x faster
                skip = ["-skip_frame", "nokey"] if keyframes_only else []
                rate = [] if keyframes_only else ["-r", "1"]
                _, _, err = await run_process([
                    settings.ffmpeg_path, "-hide_banner", "-nostdin", *skip, "-ss", str(start), "-t", str(seconds),
                    "-i", path, "-an", "-vf", "cropdetect=limit=24:round=2:reset=1:skip=0", *rate,
                    "-fps_mode", "passthrough" if keyframes_only else "cfr", "-f", "null", "-",
                ])
                boxes = [
                    tuple(int(v) for v in m)
                    for m in re.findall(r"crop=(\d+):(\d+):(\d+):(\d+)", err.decode(errors="replace"))
                ]
                if len(boxes) >= MIN_SAMPLES:
                    crop = choose_crop(width, height, boxes, sar)
                    break
        return Frame(width, height, sar, crop)
    except OSError as exc:
        logger.warning("Could not inspect the picture of %s: %s", path, exc)
        return None


def fit_filter(width: int, height: int, frame: Frame | None, smart: bool = True, tag: str = "fr") -> str:
    """A filter chain (one in, one out) that fits the source into ``width`` x ``height``.
    ``tag`` keeps link labels unique when several are used in one graph."""
    chain: list[str] = []
    if frame and abs(frame.sar - 1) > 0.01:
        chain += ["scale=trunc(iw*sar/2)*2:ih", "setsar=1"]
    if frame and frame.crop and smart:
        w, h, x, y = frame.crop
        if abs(frame.sar - 1) > 0.01:
            w, x = int(w * frame.sar) // 2 * 2, int(x * frame.sar) // 2 * 2
        chain.append(f"crop={w}:{h}:{x}:{y}")
    pic_w, pic_h = frame.picture if frame else (0, 0)
    if frame:
        pic_w = pic_w * frame.sar
    low_res = bool(frame) and pic_h < LOW_RES_HEIGHT
    if low_res:
        chain.append("hqdn3d=1.5:1.5:5:5")  # settle compression noise before it is blown up
    sharpen = ["unsharp=5:5:0.55:5:5:0"] if low_res else []
    colour = "flags=lanczos:out_color_matrix=bt709:out_range=tv"

    ratio, target = (pic_w / pic_h if pic_h else 0), width / height
    loss = 1 - min(ratio, target) / max(ratio, target) if ratio else 1
    if smart and ratio and loss <= COVER_LOSS:
        chain += [f"scale={width}:{height}:force_original_aspect_ratio=increase:{colour}",
                  f"crop={width}:{height}", *sharpen]
    elif smart and ratio and ratio < target:
        bw, bh = width // 8 // 2 * 2, height // 8 // 2 * 2
        chain.append(
            f"split=2[{tag}_a][{tag}_b];"
            f"[{tag}_a]scale={bw}:{bh}:force_original_aspect_ratio=increase:out_color_matrix=bt709:out_range=tv,"
            f"crop={bw}:{bh},gblur=sigma={max(2, bh // 18)},eq=brightness=-0.1:saturation=0.85,"
            f"scale={width}:{height}:flags=bicubic,setsar=1[{tag}_c];"
            f"[{tag}_b]" + ",".join([
                f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2:{colour}",
                *sharpen, "setsar=1",
            ]) + f"[{tag}_d];[{tag}_c][{tag}_d]overlay=(W-w)/2:(H-h)/2"
        )
    else:
        chain += [f"scale={width}:{height}:force_original_aspect_ratio=decrease:{colour}", *sharpen,
                  f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:black"]
    return ",".join([*chain, "setsar=1"])
