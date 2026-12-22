"""The VCR "tape start" on song 1: static, tape distortion, "▶ PLAY"."""

import asyncio
import json
import shutil
import subprocess

import pytest

import app.services.ffmpeg as ffmpeg
from app.services import vcr

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


def test_graph_only_touches_the_opening_and_keeps_the_heavy_part_tiny():
    graph = vcr.vcr_graph(1280, 720, 60, "a", "b")
    assert graph.startswith("[a]split=2") and graph.endswith("concat=n=2:v=1:a=0[b]")
    assert "trim=end=2.6" in graph and "trim=start=2.6" in graph
    # per-row displacement is computed on 2-pixel-wide maps, never per frame pixel
    assert f"s={vcr.MAP_WIDTH}x720" in graph and "displace" in graph
    assert graph.count("geq=") == 2
    assert "noise=c0s=95" in graph  # the heavy static first


def test_short_clips_get_a_shorter_effect():
    assert vcr.vcr_length(60) == vcr.VCR_SECONDS
    assert vcr.vcr_length(3) == 1.5
    assert vcr.vcr_graph(1280, 720, 0, "a", "b") == ""


def test_play_osd_is_drawn_without_a_glyph():
    osd = vcr.play_osd(1280, 720, "", 60)
    assert "text='PLAY'" in osd and "▶" not in osd
    assert osd.count("drawbox") == 18  # 9-row triangle + its shadow
    assert "enable='lt(t,4)'" in osd


def _capture_normalize(monkeypatch):
    commands = []

    async def fake_encode(build_cmd, use_gpu, preset, crf, label):
        commands.append(build_cmd(["-c:v", "libx264"]))

    async def no_loudnorm(self, *args):
        return None

    monkeypatch.setattr(ffmpeg, "_run_encode_with_fallback", fake_encode)
    monkeypatch.setattr(ffmpeg.RenderPipeline, "_measure_loudnorm", no_loudnorm)
    return commands


def _vf(cmd):
    return cmd[cmd.index("-vf") + 1], cmd[cmd.index("-af") + 1]


def test_only_song_one_starts_like_a_tape(monkeypatch, tmp_path):
    commands = _capture_normalize(monkeypatch)
    clips = [
        {"file_path": "intro.mp4", "start_time": 0, "end_time": 8, "is_changeover": True, "is_intro": True},
        {"file_path": "s1.mp4", "start_time": 10, "end_time": 70},
        {"file_path": "shot.mp4", "start_time": 0, "end_time": 5, "is_changeover": True},
        {"file_path": "s2.mp4", "start_time": 0, "end_time": 60},
    ]
    pipeline = ffmpeg.RenderPipeline(clips=clips, output_path=str(tmp_path / "o.mp4"))
    for clip in clips:
        asyncio.run(pipeline._normalize_clip(clip))
    with_vcr = ["displace" in _vf(cmd)[0] for cmd in commands]
    assert with_vcr == [False, True, False, False]
    vf, af = _vf(commands[1])
    assert "text='PLAY'" in vf and "aeval" in af
    # the song's own overlays come after the effect, so they stay crisp
    assert vf.index("concat") < vf.index("text='PLAY'")

    commands.clear()
    off = ffmpeg.RenderPipeline(clips=[dict(clips[1])], output_path=str(tmp_path / "o.mp4"), vcr_start=False)
    asyncio.run(off._normalize_clip(off.clips[0]))
    assert "displace" not in _vf(commands[0])[0] and "aeval" not in _vf(commands[0])[1]


def test_render_request_has_it_on_by_default():
    from app.models.schemas import RenderRequest

    assert RenderRequest().vcr_start is True


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_real_ffmpeg_keeps_the_clip_length(tmp_path):
    src = tmp_path / "src.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=5",
         "-f", "lavfi", "-i", "sine=f=440:d=5", "-shortest", str(src)],
        check=True,
    )
    out = tmp_path / "out.mp4"
    vf = f"null[v0];{vcr.vcr_graph(320, 180, 5, 'v0', 'v1')};[v1]null"
    result = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-vf", vf, "-af", vcr.vcr_audio_filter(5),
         "-r", "30", str(out)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "json", str(out)],
        capture_output=True, text=True, check=True,
    )
    streams = {s["codec_type"]: float(s["duration"]) for s in json.loads(probe.stdout)["streams"]}
    assert abs(streams["video"] - 5) < 0.1 and abs(streams["audio"] - 5) < 0.1
