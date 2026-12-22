"""The finished tape: framing, titles, cards, music under transitions, the clip cache,
cancelling, saved settings, previews and the phone remote."""

import asyncio
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.core.config import settings
from app.models.schemas import RenderOptions, RenderRequest
from app.services import ffmpeg, framing, timeline
from app.services.titles import now_playing

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


# ─── titles ───

@pytest.mark.parametrize("title, channel, expected", [
    ("Queen - Bohemian Rhapsody (Official Video Remastered)", "Queen Official", ("Bohemian Rhapsody", "Queen")),
    ("a-ha - Take On Me (Official Video) [Remastered in 4K]", "a-ha", ("Take On Me", "a-ha")),
    ("Toxic (Official HD Video)", "BritneySpearsVEVO", ("Toxic", "BritneySpears")),
    ("Mr. Brightside", "The Killers - Topic", ("Mr. Brightside", "The Killers")),
    ("Big Fight Scene | Best Moments", "Some Uploader", ("Big Fight Scene", "")),
    ("Blink-182 - What's My Age Again? Official Music Video HD", "x", ("What's My Age Again?", "Blink-182")),
    ("(Official Video)", "x", ("Official Video)", "")),
])
def test_youtube_titles_are_cleaned_for_the_screen(title, channel, expected):
    if title == "(Official Video)":
        assert now_playing(title, channel)[0]  # nothing left after cleaning: still shows something
    else:
        assert now_playing(title, channel) == expected


def test_the_users_own_title_wins():
    assert now_playing("Queen - X (HD)", "", "My Title", "Us") == ("My Title", "Us")


# ─── framing ───

def _boxes(*box, n=6):
    return [box] * n


def test_bars_are_only_removed_when_the_picture_left_makes_sense():
    assert framing.choose_crop(1280, 720, _boxes(960, 720, 160, 0))[0] in range(952, 961)  # 4:3 in 16:9
    w, h, x, y = framing.choose_crop(320, 240, _boxes(320, 180, 0, 30))  # widescreen in a 4:3 upload
    assert (w, x) == (320, 0) and 172 <= h <= 180
    assert framing.choose_crop(1280, 720, _boxes(300, 280, 490, 220)) is None  # one spotlight on a dark stage
    assert framing.choose_crop(1280, 720, _boxes(900, 720, 0, 0)) is None  # lopsided: not bars
    assert framing.choose_crop(1280, 720, _boxes(960, 720, 160, 0, n=2)) is None  # too few samples
    # A single full-width frame proves there are no bars.
    assert framing.choose_crop(1280, 720, _boxes(960, 720, 160, 0) + [(1280, 720, 0, 0)]) is None


def test_fit_fills_near_widescreen_blurs_narrow_and_letterboxes_scope():
    near = framing.fit_filter(1920, 1080, framing.Frame(1280, 720))
    narrow = framing.fit_filter(1920, 1080, framing.Frame(640, 480))
    scope = framing.fit_filter(1920, 1080, framing.Frame(1920, 800))
    assert "increase" in near and "gblur" not in near
    assert "gblur" in narrow and "overlay" in narrow
    assert "pad=" in scope and "gblur" not in scope
    assert "gblur" not in framing.fit_filter(1920, 1080, framing.Frame(640, 480), smart=False)
    assert "hqdn3d" in framing.fit_filter(1920, 1080, framing.Frame(320, 240)) and "hqdn3d" not in narrow


# ─── countdown ───

def test_short_clips_still_count_down():
    pipeline = ffmpeg.RenderPipeline(clips=[], output_path="x.mp4")
    for seconds in (20.0, 45.0, 57.0, 60.0, 90.0):
        text = pipeline._build_countdown_filter(seconds)
        assert [n for n in range(1, 10) if f"text='{n}'" in text] == [1, 2, 3, 4, 5]
        assert "DRINK!" in text
    assert "text='2'" in pipeline._build_countdown_filter(3.0) and "text='3'" not in pipeline._build_countdown_filter(3.0)
    assert pipeline._build_countdown_filter(1.0) == ""


# ─── timeline ───

def _song(n, start=20.0, end=80.0, media=200.0):
    return {"clip_id": n, "file_path": f"s{n}.mp4", "start_time": start, "end_time": end, "title": f"s{n}",
            "screen_title": f"s{n}", "media_seconds": media, "is_music": True}


def _tape(count, transitions=True, **options):
    entries = []
    for n in range(1, count + 1):
        entries.append(_song(n))
        if transitions and n < count:
            entries.append({"file_path": "t.mp4", "start_time": 0.0, "end_time": 5.5, "title": "t",
                            "is_changeover": True, "own_audio": False})
    entries = timeline.add_cards(entries, RenderOptions(**options), "Party")
    timeline.link_music(entries)
    return entries


def _kinds(entries):
    return [e["kind"] for e in timeline.describe(entries)]


def test_one_halfway_card_sits_between_the_middle_songs_and_the_tape_ends():
    entries = _tape(60)
    kinds = _kinds(entries)
    assert kinds.count("halfway") == 1 and kinds[-1] == "outro"
    at = kinds.index("halfway")
    assert kinds[:at].count("song") == 30 and kinds[at + 1] == "song"
    assert entries[at]["card"]["subtitle"] == "30 down · 30 to go"
    assert "halfway" not in _kinds(_tape(3))
    plain = _kinds(_tape(60, include_halfway=False, include_outro=False))
    assert "halfway" not in plain and plain[-1] == "song"


def test_guess_mode_tells_the_remote_when_the_answer_shows():
    entries = _tape(2)
    assert all(e["reveal_at"] == 0 for e in timeline.describe(entries))
    hidden = timeline.describe(entries, reveal_seconds=9.0)
    assert hidden[0]["reveal_at"] == 51.0 and hidden[1]["reveal_at"] == 0
    entries[0]["is_music"] = False
    assert timeline.describe(entries, reveal_seconds=9.0)[0]["reveal_at"] == 0


def test_only_songs_are_guessed_and_the_countdown_ends_at_the_answer():
    pipeline = ffmpeg.RenderPipeline(clips=[], output_path="x.mp4", now_playing="reveal")
    song = pipeline._now_playing_filter({"screen_title": "A", "is_music": True}, 60.0, False)
    assert "ceil(51.00-t)" in song and "between(t,51.00,59.70)" in song
    video = pipeline._now_playing_filter({"screen_title": "A", "is_music": False}, 60.0, False)
    assert "ceil(" not in video and "between(t,0.70,6.20)" in video
    window = timeline.join_window(_tape(4), 1)
    assert "ceil(51.00-t)" in pipeline._now_playing_filter(window[-1], 5.0, False)


def test_a_clip_knows_whether_it_is_a_song(client, project_id, make_clip):
    from app.api.clip_utils import save_clip_analysis

    def kind(clip_id):
        clips = client.get(f"/api/projects/{project_id}").json()["clips"]
        return next(c["kind"] for c in clips if c["id"] == clip_id)

    named = make_clip(source_title="Queen - Radio Ga Ga")
    talk = make_clip(source_title="Best Fight Moments", source_artist="Uploader")
    assert (kind(named), kind(talk)) == ("song", "clip")
    save_clip_analysis(talk, {"music_likeness": 0.9})
    assert kind(talk) == "song"
    assert client.patch(f"/api/clips/{talk}", json={"kind": "clip"}).json()["kind"] == "clip"
    assert client.patch(f"/api/clips/{talk}", json={"kind": "opera"}).status_code == 422


def test_rules_are_spread_out_and_never_open_the_tape():
    assert timeline.rule_positions(60, 3) == [2, 22, 41]
    assert timeline.rule_positions(1, 3) == [] and len(set(timeline.rule_positions(3, 10))) == 2
    assert _kinds(_tape(10, rules=["a", "b"])).count("rule") == 2
    assert RenderOptions(rules=["  drink\nup ", "", "x" * 200]).rules == ["drink up", "x" * 60]


def test_music_runs_on_under_cards_only_when_there_is_footage_for_it():
    entries = _tape(4)
    assert entries[1]["music_tail"] is entries[0] and entries[1]["tail_seconds"] == 3.0 and entries[0]["runs_on"]
    halfway = next(e for e in entries if e.get("kind") == "halfway")
    assert halfway["music_lead"]["clip_id"] == 3 and halfway["music_lead"]["eased_in"]
    dry = [_song(1, media=80.0), {"start_time": 0.0, "end_time": 5.5, "is_changeover": True}, _song(2)]
    timeline.link_music(dry)
    assert "music_tail" not in dry[1] and "runs_on" not in dry[0]


def test_join_preview_is_the_end_of_one_clip_into_the_next():
    entries = _tape(4)
    ffmpeg.mark_song_positions(entries)
    window = timeline.join_window(entries, 2)  # the halfway card follows clip 2
    assert _kinds(window) == ["song", "transition", "halfway", "song"]
    assert (window[0]["start_time"], window[0]["end_time"]) == (75.0, 80.0)
    assert (window[-1]["start_time"], window[-1]["end_time"]) == (20.0, 25.0)
    assert window[-1]["song_number"] == 3  # numbered as in the full tape
    assert entries[3]["start_time"] == 20.0 or entries[2]["start_time"] == 20.0  # the tape itself is untouched
    assert _kinds(timeline.join_window(entries, 4))[-1] == "outro"
    assert timeline.join_window(entries, 99) == []


# ─── cache ───

def test_trimming_a_download_does_not_make_its_finished_clip_stale():
    def key(**clip):
        clips = [{"file_path": "a.mp4", "title": "a", "source_id": "vid", "source_height": 720, **clip}]
        return ffmpeg.RenderPipeline(clips=clips, output_path="x.mp4")._cache_path(clips[0])

    full = key(source_offset=0.0, start_time=30.0, end_time=90.0)
    assert full == key(source_offset=15.0, start_time=15.0, end_time=75.0)
    assert full != key(source_offset=0.0, start_time=31.0, end_time=91.0)
    assert key(source_offset=None, start_time=0.0, end_time=9.0) is None  # unknown footage, no file: never cached


def test_cache_drops_the_oldest_clips_over_its_limit():
    import os

    settings.cache_dir.mkdir(parents=True, exist_ok=True)
    files = [settings.cache_dir / f"seg_t{i}.mp4" for i in range(3)]
    for i, f in enumerate(files):
        f.write_bytes(b"x" * 1000)
        os.utime(f, (time.time() - 100 + i, time.time() - 100 + i))
    others = {str(p) for p in settings.cache_dir.glob("seg_*.mp4")} - {str(f) for f in files}
    base = sum(Path(p).stat().st_size for p in others)
    ffmpeg.prune_cache(keep={str(files[0]), *others}, limit_gb=(base + 2000) / 1024 ** 3)
    assert [f.exists() for f in files] == [True, False, True]  # 0 is in use, 1 is the next oldest


# ─── cancelling ───

def test_cancelling_kills_the_running_process(tmp_path):
    from app.core.proc import run_process

    marker = tmp_path / "survived"
    code = f"import time,pathlib; time.sleep(1.5); pathlib.Path({str(marker)!r}).write_text('x')"

    async def go():
        task = asyncio.create_task(run_process([sys.executable, "-c", code]))
        await asyncio.sleep(0.4)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    time.sleep(1.6)
    assert not marker.exists()


def test_a_failed_render_leaves_nothing_behind(monkeypatch, tmp_path):
    async def boom(self, clip, out):
        out.write_bytes(b"half a clip")
        raise RuntimeError("no")

    async def cpu():
        return False

    monkeypatch.setattr(ffmpeg.RenderPipeline, "_encode_clip", boom)
    monkeypatch.setattr(ffmpeg, "_should_use_gpu", cpu)
    out = tmp_path / "o.mp4"
    with pytest.raises(RuntimeError):
        asyncio.run(ffmpeg.RenderPipeline(clips=[_song(1)], output_path=str(out)).render())
    assert not list(settings.temp_dir.glob("render_*")) and not out.exists()


def test_losing_the_gpu_mid_render_redoes_every_clip_on_the_cpu(monkeypatch, tmp_path):
    used = []

    async def encode(self, clip, out):
        out.write_bytes(b"x")
        encoder = "h264_nvenc" if self._use_gpu and clip["clip_id"] == 1 else "libx264"
        used.append((clip["clip_id"], encoder))
        return encoder

    async def gpu():
        return True

    async def join(self, paths):
        self.output_path.write_bytes(b"x")

    monkeypatch.setattr(ffmpeg.RenderPipeline, "_encode_clip", encode)
    monkeypatch.setattr(ffmpeg.RenderPipeline, "_concatenate", join)
    monkeypatch.setattr(ffmpeg, "_should_use_gpu", gpu)
    asyncio.run(ffmpeg.RenderPipeline(clips=[_song(1), _song(2)], output_path=str(tmp_path / "o.mp4")).render())
    assert [e for _, e in used[-2:]] == ["libx264", "libx264"]


# ─── defaults and saved settings ───

def test_everything_defaults_to_1080p(client, project_id):
    from app.core.config import Settings
    from app.services.changeover import render_resolution

    assert RenderRequest().resolution == render_resolution() == "1920x1080"
    assert Settings.model_fields["default_video_quality"].default == 1080
    assert client.get(f"/api/projects/{project_id}/render-settings").json()["resolution"] == "1920x1080"


def test_settings_are_saved_with_the_project_and_used_by_its_renders(client, project_id, make_clip, media_file, monkeypatch):
    import app.api.render as render_api

    seen = {}

    async def fake_run(render_id, clips, output, request, pid, options):
        seen.update(options=options, kinds=_kinds(clips))

    monkeypatch.setattr(render_api, "_run_render", fake_run)
    url = f"/api/projects/{project_id}/render-settings"
    body = {**client.get(url).json(), "now_playing": "reveal", "include_outro": False, "resolution": "1280x720"}
    assert client.put(url, json=body).status_code == 200
    assert client.put(url, json={**body, "resolution": "9x9"}).status_code == 422

    make_clip(file_path=str(media_file("clips", "set.mp4")), duration=60.0, status="READY", start_time=0.0, end_time=60.0)
    assert client.post(f"/api/render/{project_id}", json={"include_counter": False}).status_code == 200
    options = seen["options"]
    assert (options.now_playing, options.resolution, options.include_counter) == ("reveal", "1280x720", False)
    assert seen["kinds"] == ["song"]
    tape = client.get(f"/api/render/timeline/{project_id}").json()
    assert tape["seconds"] == 60.0 and tape["entries"][0]["number"] == 1


def test_unreadable_saved_settings_fall_back(client, project_id, db):
    db.execute("UPDATE projects SET render_settings = ? WHERE id = ?",
               (json.dumps({"framing": "gone", "vcr_start": False}), project_id))
    db.commit()
    saved = client.get(f"/api/projects/{project_id}/render-settings").json()
    assert saved["framing"] == "smart" and saved["vcr_start"] is False


# ─── clips ───

def test_a_range_picked_on_an_old_version_of_the_clip_is_refused(client, make_clip, media_file):
    clip_id = make_clip(file_path=str(media_file("clips", "now.mp4")), duration=90.0, status="READY",
                        start_time=15.0, end_time=75.0)
    body = {"start_time": 40, "end_time": 80}
    stale = client.patch(f"/api/clips/{clip_id}", json={**body, "expected_media": "/media/downloads/old.mp4"})
    assert stale.status_code == 409
    fresh = client.patch(f"/api/clips/{clip_id}", json={**body, "expected_media": "/media/clips/now.mp4"})
    assert fresh.status_code == 200 and fresh.json()["start_time"] == 40


def test_swapping_the_video_keeps_the_slot_and_drops_the_old_file(client, make_clip, media_file):
    old = media_file("downloads", "old_src.mp4")
    clip_id = make_clip(file_path=str(old), duration=90.0, status="READY", start_time=5.0, end_time=65.0, position=7)
    body = client.post(f"/api/clips/{clip_id}/replace-source",
                       json={"youtube_id": "abcdefghijk", "source_title": "Queen - New (HD)"}).json()
    assert (body["position"], body["status"], body["has_selection"]) == (7, "pending", False)
    assert (body["screen_title"], body["screen_artist"]) == ("New", "Queen")
    assert not old.exists()
    assert client.post(f"/api/clips/{clip_id}/replace-source", json={"youtube_id": "../x"}).status_code == 422


def test_trimmed_clips_keep_their_waveform():
    from app.services.audio_analysis import shrink_waveform, slice_analysis

    analysis = {"duration": 100.0, "waveform": [i / 100 for i in range(100)], "suggested_start": 40.0,
                "suggested_end": 90.0, "highlights": [{"start": 40.0, "end": 90.0, "score": 1, "label": "a"},
                                                      {"start": 0.0, "end": 26.0, "score": 1, "label": "gone"}]}
    part = slice_analysis(analysis, 25.0, 100.0)
    assert part["duration"] == 75.0 and len(part["waveform"]) == 75 and part["waveform"][0] == 0.25
    assert (part["suggested_start"], part["suggested_end"]) == (15.0, 65.0)
    assert [h["label"] for h in part["highlights"]] == ["a"]
    assert slice_analysis({}, 0, 10) == {}
    assert shrink_waveform([0.1, 0.9, 0.2, 0.3], 2) == [0.9, 0.3]


def test_most_replayed_part_steers_the_pick():
    pytest.importorskip("librosa")
    import numpy as np
    from app.services import audio_analysis as aa

    rng = np.random.default_rng(1)
    y = (0.2 * rng.standard_normal(200 * aa.ANALYSIS_SAMPLE_RATE)).astype(np.float32)
    heat = [{"start_time": i * 2.0, "end_time": i * 2.0 + 2, "value": 1.0 if i == 0 or 60 <= i < 80 else 0.1}
            for i in range(100)]
    replayed = aa.clean_heatmap(heat, 200.0)
    assert replayed[0]["value"] == 0.0 and replayed[70]["value"] == 1.0  # the start-of-video spike is ignored
    best = aa._rank_highlights(aa._segment_features(y, aa.ANALYSIS_SAMPLE_RATE, 40, None, replayed), 1)[0]
    assert abs(best["start"] - 120) < 8
    assert aa.clean_heatmap(None, 200.0) == [] and aa.clean_heatmap([{"bad": 1}] * 20, 200.0) == []


def test_download_failures_are_explained():
    from app.services.youtube import explain_download_error

    assert "signed-in" in explain_download_error("ERROR: Sign in to confirm your age.")
    assert explain_download_error("something odd") == ""


# ─── remote ───

def test_remote_follows_and_controls_the_player(client):
    with client.websocket_connect("/api/remote/ws?role=remote") as phone:
        assert phone.receive_json() == {"type": "idle"}
        with client.websocket_connect("/api/remote/ws?role=player") as tv:
            tv.send_json({"render_id": 3, "time": 12.5, "paused": False, "junk": "x"})
            state = phone.receive_json()
            assert state["type"] == "state" and state["time"] == 12.5 and "junk" not in state
            phone.send_json({"action": "format_disk"})
            phone.send_json({"action": "seek", "value": "now"})
            phone.send_json({"action": "seek", "value": 60})
            assert tv.receive_json() == {"type": "command", "action": "seek", "value": 60}
        assert phone.receive_json() == {"type": "idle"}


# ─── the real thing ───

def _source(path: Path, seconds: int, size: str, vf: str = "null", audio: bool = True) -> None:
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=s={size}:r=25:d={seconds}"]
    if audio:
        cmd += ["-f", "lavfi", "-i", f"sine=f=330:d={seconds}"]
    subprocess.run([*cmd, "-vf", vf, "-g", "12", "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "ultrafast", str(path)],
                   check=True)


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
def test_a_whole_tape_renders_in_sync_and_the_second_time_comes_from_the_cache(tmp_path, monkeypatch):
    async def cpu():
        return False

    monkeypatch.setattr(ffmpeg, "_should_use_gpu", cpu)
    _source(tmp_path / "bars.mp4", 14, "240x180", "pad=320:180:40:0:black")  # 4:3 with baked-in bars
    _source(tmp_path / "mute.mp4", 14, "320x240", audio=False)  # no sound track at all
    _source(tmp_path / "shot.mp4", 4, "640x360")

    def tape():
        songs = [
            {**_song(i, 4.0, 8.0, 14.0), "file_path": str(tmp_path / name), "screen_title": "It's 100% \\ 'Fine': ok"}
            for i, name in enumerate(["bars.mp4", "mute.mp4", "bars.mp4", "mute.mp4"], start=1)
        ]
        songs[2].update(start_time=5.0, end_time=9.0)
        shot = {"file_path": str(tmp_path / "shot.mp4"), "start_time": 0.0, "end_time": 4.0, "title": "t",
                "is_changeover": True, "own_audio": False}
        entries = timeline.add_cards([songs[0], shot, *songs[1:]], RenderOptions(rules=["sip"]), "Party")
        timeline.link_music(entries)
        return entries

    def render(name):
        out = tmp_path / name
        asyncio.run(ffmpeg.RenderPipeline(
            clips=tape(), output_path=str(out), resolution="640x360", now_playing="reveal").render())
        return out

    out = render("one.mp4")
    expected = sum(e["end_time"] - e["start_time"] for e in tape())
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,duration", "-of", "json",
                            str(out)], capture_output=True, text=True, check=True)
    lengths = {s["codec_type"]: float(s["duration"]) for s in json.loads(probe.stdout)["streams"]}
    assert abs(lengths["video"] - expected) < 0.15 and abs(lengths["audio"] - lengths["video"]) < 0.15

    frame = asyncio.run(framing.detect_frame(str(tmp_path / "bars.mp4"), 4, 8))
    assert frame.crop and 232 <= frame.crop[0] <= 240

    async def never(*args, **kwargs):
        raise AssertionError("nothing changed, so nothing should be encoded")

    monkeypatch.setattr(ffmpeg, "_run_encode_with_fallback", never)
    assert render("two.mp4").stat().st_size == out.stat().st_size
