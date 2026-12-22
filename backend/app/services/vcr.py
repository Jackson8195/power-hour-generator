"""VCR "tape start" on the first song: the power hour starts like pressing PLAY on a VCR.

Timeline (seconds into song 1, ``VCR_SECONDS`` total):

* 0 – 0.3: heavy static. The picture is washed out to grey snow, with a burst of hiss.
* 0.3 – 2.6: magnetic tape distortion over the real video, fading out as the tape locks on:
  rows wobble sideways, a bright tracking band rolls down the frame, red and blue separate,
  the frame jumps vertically, scanlines and flicker, and the snow thins out step by step.
* 0 – 4: a VCR on-screen "▶ PLAY" in the top-left corner. The triangle is drawn from boxes
  so no font needs the ▶ glyph.

Speed: the expensive part, per-row displacement, is computed on a map only 2 pixels wide
(``geq`` over 2×H pixels), stretched to the frame and applied with ``displace``. Everything
else is cheap per-frame filters with time expressions. Only the first ``VCR_SECONDS`` go
through the effect (``split`` / ``trim`` / ``concat``); the rest of the song is untouched.
No user text reaches these filters.
"""

VCR_SECONDS = 2.6  # until the picture is fully clear
STATIC_SECONDS = 0.3  # heavy snow at the very start
OSD_SECONDS = 4.0  # how long "▶ PLAY" stays up
HISS_SECONDS = 0.6
FPS = 30
MAP_WIDTH = 2  # displacement maps are computed this wide, then stretched

# Snow strength steps (luma noise) as the tape locks on: (from, to, strength), as fractions
# of the effect length so a shortened effect keeps the same shape.
_SNOW_STEPS = ((0.0, 0.115, 95), (0.115, 0.27, 55), (0.27, 0.46, 32), (0.46, 0.7, 18), (0.7, 1.0, 8))
# Scanline strength steps: (from, to, alpha).
_SCAN_STEPS = ((0.0, 0.45, 0.4), (0.45, 0.75, 0.25), (0.75, 1.0, 0.12))


def _f(value: float) -> str:
    return f"{value:.4f}".rstrip("0").rstrip(".") or "0"


def vcr_length(clip_seconds: float) -> float:
    """The effect never takes more than half of a (very short) clip."""
    return round(max(0.0, min(VCR_SECONDS, clip_seconds * 0.5)), 3)


def _strength(length: float) -> tuple[str, str]:
    """``(k, static_end)``: ``k`` is 1 during the static, then eases to 0 at ``length``.
    Written with ``T`` (geq); callers swap in ``t`` for other filters."""
    st = min(STATIC_SECONDS, length * 0.2)
    span = max(0.01, length - st)
    return f"pow(max(0,1-max(0,T-{_f(st)})/{_f(span)}),1.6)", _f(st)


def _band_top(var: str = "T", h: str = "H") -> str:
    """Top of the rolling tracking band (about 6% of the height), moving down the frame."""
    return f"(mod({var}*{h}*0.9,{h}*1.3)-{h}*0.15)"


def _maps(width: int, height: int, length: float) -> list[str]:
    """Displacement maps for ``displace`` (gbrp, 128 = stay put): ``xmap`` shifts each row
    sideways (the red plane a little right, blue a little left), ``ymap`` is the vertical
    hold jump, the same for every pixel."""
    k, _ = _strength(length)
    band = f"between(Y,{_band_top()},{_band_top()}+H*0.06)"
    dx = (
        f"({k})*({width}*0.012*sin(Y*0.09+T*31)+{width}*0.004*sin(Y*0.5+T*97)"
        f"+{band}*{width}*0.045*sin(Y*1.7+T*53))"
    )
    cs = f"({k})*{width}*0.007"
    dy = f"pow({k},3)*{height}*0.04*sin(T*17)"

    def px(expr: str) -> str:
        return f"clip(128+{expr},1,255)"

    d = _f(length)
    src = f"color=c=gray:s={MAP_WIDTH}x{height}:r={FPS}:d={d},format=gbrp"
    stretch = f"scale={width}:{height}:flags=neighbor"
    return [
        f"{src},geq=r='{px(dx + '+' + cs)}':g='{px(dx)}':b='{px(dx + '-' + cs)}',{stretch}[vcr_xm]",
        f"{src},geq=r='{px(dy)}':g='{px(dy)}':b='{px(dy)}',{stretch}[vcr_ym]",
    ]


def _look(length: float) -> list[str]:
    """Washout toward grey, flicker, the bright tracking band, scanlines and snow (yuv)."""
    k, st = _strength(length)
    kt = k.replace("T", "t")
    on = f"lt(t,{_f(length)})"
    wash = f"if(lt(t,{st}),0.1,1-0.3*({kt}))"  # contrast: 0.1 = nearly flat grey
    filters = [
        f"eq=eval=frame:contrast='{wash}':brightness='0.06*({kt})*sin(t*90)'"
        f":saturation='if(lt(t,{st}),0.15,1-0.35*({kt}))'",  # near-grey snow first
        f"drawbox=x=0:y='{_band_top('t', 'ih')}':w=iw:h=ih*0.06:color=white@0.18:t=fill:enable='{on}'",
    ]
    for a, b, alpha in _SCAN_STEPS:
        filters.append(
            f"drawgrid=w=iw:h=4:t=2:c=black@{alpha}:enable='between(t,{_f(a * length)},{_f(b * length)})'"
        )
    for a, b, strength in _SNOW_STEPS:
        filters.append(
            f"noise=c0s={strength}:c0f=t:enable='between(t,{_f(a * length)},{_f(b * length)})'"
        )
    return filters


def vcr_graph(width: int, height: int, clip_seconds: float, src: str, dst: str) -> str:
    """Filtergraph section ``[src] -> [dst]``: the tape-start effect over the first
    ``vcr_length`` seconds, the rest of the clip passed through. "" when there's no room."""
    length = vcr_length(clip_seconds)
    if length <= 0:
        return ""
    d = _f(length)
    return ";".join([
        f"[{src}]split=2[vcr_a][vcr_b]",
        *_maps(width, height, length),
        f"[vcr_a]trim=end={d},setpts=PTS-STARTPTS,format=gbrp[vcr_head]",
        "[vcr_head][vcr_xm][vcr_ym]displace=edge=smear,format=yuv420p," + ",".join(_look(length))
        + "[vcr_fx]",
        f"[vcr_b]trim=start={d},setpts=PTS-STARTPTS[vcr_tail]",
        f"[vcr_fx][vcr_tail]concat=n=2:v=1:a=0[{dst}]",
    ])


def play_osd(width: int, height: int, font: str, clip_seconds: float) -> str:
    """VCR-style "▶ PLAY" in the top-left corner (a -vf chain): a right-pointing triangle
    built from stacked boxes (chunky, like a real OSD) and the word, both with a hard shadow."""
    seconds = min(OSD_SECONDS, max(vcr_length(clip_seconds), clip_seconds * 0.6))
    size = max(18, int(height * 0.06))
    x0, y0 = int(width * 0.05), int(height * 0.07)
    rows = 9
    row_h = max(1, size // rows)
    tri_h = row_h * rows
    tri_w = int(tri_h * 0.8)
    shadow = max(2, size // 12)
    on = f"enable='lt(t,{_f(seconds)})'"
    boxes = []
    for off, color in ((shadow, "black@0.8"), (0, "white")):
        for i in range(rows):
            # widest in the middle row, a point at the top and bottom
            w = max(1, int(tri_w * (1 - abs(i - (rows - 1) / 2) / (rows / 2))))
            boxes.append(f"drawbox=x={x0 + off}:y={y0 + off + i * row_h}:w={w}:h={row_h}:color={color}:t=fill:{on}")
    font_opt = f"fontfile='{font}':" if font else ""
    # VT323's capitals are 0.6em tall: size it so PLAY is as tall as the triangle.
    pixel_font = font.endswith("VT323-Regular.ttf")
    text_size = int(tri_h / 0.6) if pixel_font else tri_h + row_h
    text_y = y0 if pixel_font else y0 - row_h // 2
    text = (
        f"drawtext={font_opt}text='PLAY':fontsize={text_size}:fontcolor=white:"
        f"shadowcolor=black@0.8:shadowx={shadow}:shadowy={shadow}:"
        f"x={x0 + tri_w + size // 2}:y={text_y}:{on}"
    )
    return ",".join([*boxes, text])


def vcr_audio_filter(clip_seconds: float) -> str:
    """A burst of tape hiss over the first moment while the song comes up under it."""
    hiss = _f(min(HISS_SECONDS, max(0.05, clip_seconds * 0.15)))
    rise = _f(min(0.5, max(0.05, clip_seconds * 0.12)))
    noise = f"(random({{i}})*2-1)*0.22*max(0,1-t/{hiss})"
    song = f"min(1,t/{rise})"
    left = f"val(0)*{song}+{noise.format(i=0)}"
    right = f"val(1)*{song}+{noise.format(i=1)}"
    return f"aformat=channel_layouts=stereo,aeval=exprs='{left}|{right}':c=same"
