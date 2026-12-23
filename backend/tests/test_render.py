"""Render validation (no render without a valid saved selection) and output naming."""

from app.api.render import _build_output_path


def test_render_requires_a_clip_with_a_selection(client, project_id, make_clip, media_file):
    media = media_file("downloads", "r1.mp4")
    # READY but no saved selection (start == end == 0).
    make_clip(file_path=str(media), duration=100.0, status="READY", start_time=0.0, end_time=0.0)
    resp = client.post(f"/api/render/{project_id}", json={})
    assert resp.status_code == 400


def test_render_ignores_clips_that_are_not_ready(client, project_id, make_clip, media_file):
    media = media_file("downloads", "r2.mp4")
    make_clip(file_path=str(media), duration=100.0, status="ERROR", start_time=0.0, end_time=30.0)
    assert client.post(f"/api/render/{project_id}", json={}).status_code == 400


def test_render_rejects_missing_media(client, project_id, make_clip):
    make_clip(file_path="/nonexistent/x.mp4", duration=60.0, status="READY",
              start_time=0.0, end_time=60.0)
    resp = client.post(f"/api/render/{project_id}", json={})
    assert resp.status_code == 400
    assert "Missing media" in resp.json()["detail"]


def test_output_path_is_sanitized():
    for name in ["../../etc/passwd", "a/b\\c", "Rock & Roll!", "", "   "]:
        path = _build_output_path(name, 1, 2)
        assert path.parent.name == "renders"
        assert "/" not in path.name and ".." not in path.name
    assert _build_output_path("Rock & Roll!", 1, 2).name == "power_hour_rock_roll_1_render_2.mp4"


def test_render_reports_skipped_clips(client, project_id, make_clip, media_file, monkeypatch):
    import app.api.render as render_api

    async def noop_render(*args, **kwargs):
        return None

    monkeypatch.setattr(render_api, "_run_render", noop_render)

    good = media_file("clips", "good.mp4")
    make_clip(file_path=str(good), duration=60.0, status="READY", start_time=0.0, end_time=60.0)
    make_clip(status="PENDING")
    resp = client.post(f"/api/render/{project_id}", json={})
    assert resp.status_code == 200
    body = resp.json()
    assert body["clips_included"] == 1
    assert len(body["clips_skipped"]) == 1


def test_cancel_render_deletes_row_and_file(client, project_id, db, media_file):
    out = media_file("renders", "cancel_me.mp4")
    db.execute(
        "INSERT INTO renders (project_id, output_path, status, progress, resolution, error_message)"
        " VALUES (?, ?, 'COMPLETE', 100, '1280x720', '')", (project_id, str(out)),
    )
    db.commit()
    render_id = db.execute("SELECT MAX(id) FROM renders").fetchone()[0]
    assert client.delete(f"/api/render/{render_id}").status_code == 200
    assert not out.exists()
    assert client.delete(f"/api/render/{render_id}").status_code == 404


def _measure(monkeypatch, stats_json: str):
    """Run RenderPipeline._measure_loudnorm against a fake ffmpeg that prints ``stats_json``."""
    import asyncio

    from app.services.ffmpeg import RenderPipeline

    class FakeProc:
        returncode = 0

        async def communicate(self):
            return b"", f"[Parsed_loudnorm_0 @ 0x1]\n{stats_json}\n".encode()

    async def fake_exec(*cmd, **_):
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    pipeline = RenderPipeline(clips=[], output_path="x.mp4", resolution="640x360",
                              transition_type="crossfade", include_countdown=False)
    return asyncio.run(pipeline._measure_loudnorm("clip.mp4", 0.0, 4.0))


def test_loudnorm_measurement_of_silence_falls_back_to_single_pass(monkeypatch):
    silent = ('{"input_i": "-inf", "input_tp": "-inf", "input_lra": "0.00", '
              '"input_thresh": "-70.00", "target_offset": "inf"}')
    assert _measure(monkeypatch, silent) is None  # caller then uses single-pass loudnorm


def test_loudnorm_measurement_of_normal_audio_is_kept(monkeypatch):
    normal = ('{"input_i": "-14.20", "input_tp": "-0.50", "input_lra": "6.10", '
              '"input_thresh": "-24.30", "target_offset": "0.40"}')
    assert _measure(monkeypatch, normal)["input_i"] == "-14.20"


def test_finalize_trims_source_clips_after_a_good_render(make_clip, db, monkeypatch):
    """The review flow renders from full sources, then trims each clip to its range and
    deletes the sources; already-trimmed clips are left alone."""
    import asyncio
    from pathlib import Path

    from app.core.config import settings
    from app.core.database import async_session
    from app.services import clip_media

    source = settings.downloads_dir / "fin_src.mp4"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"x")
    done = settings.clips_dir / "done_1.mp4"
    done.parent.mkdir(parents=True, exist_ok=True)
    done.write_bytes(b"x")
    a = make_clip("fin", file_path=str(source), duration=900.0, status="READY", start_time=30.0, end_time=90.0)
    b = make_clip("fin", file_path=str(source), duration=900.0, status="READY", start_time=400.0, end_time=455.0)
    c = make_clip("done", file_path=str(done), duration=60.0, status="READY", start_time=0.0, end_time=60.0)
    cuts = []

    async def fake_extract(source_path, output_path, start_time, end_time):
        cuts.append((start_time, end_time))
        Path(output_path).write_bytes(b"clip")

    async def run():
        async with async_session() as session:
            pid = db.execute("SELECT project_id FROM clips WHERE id = ?", (a,)).fetchone()[0]
            return await clip_media.finalize_project_media(session, pid, extract=fake_extract)

    counts = asyncio.run(run())
    assert counts == {"trimmed": 2, "failed": 0}
    assert sorted(cuts) == [(15.0, 105.0), (385.0, 470.0)]  # 15s of footage kept either side
    assert not source.exists() and done.exists()
    rows = {r["id"]: r for r in db.execute("SELECT id, file_path, start_time, end_time FROM clips")}
    assert Path(rows[a]["file_path"]).parent == settings.clips_dir
    assert (rows[b]["start_time"], rows[b]["end_time"]) == (15.0, 70.0)
    assert rows[c]["file_path"] == str(done)


def test_edge_fades_dip_every_clip_without_adding_time():
    """A quick dip to black / sound fade at both edges of every clip; very short clips get
    proportionally shorter fades so in and out never overlap."""
    from app.services.ffmpeg import edge_fades

    video, audio = edge_fades(60.0)
    assert "fade=t=in:st=0:d=0.150" in video and "fade=t=out:st=59.750:d=0.250" in video
    assert "afade=t=in:st=0:d=0.200" in audio and "afade=t=out:st=59.600:d=0.400" in audio
    short_v, short_a = edge_fades(1.0)  # half the normal fades
    assert "d=0.075" in short_v and "fade=t=out:st=0.875:d=0.125" in short_v
    assert "afade=t=out:st=0.800:d=0.200" in short_a
    assert edge_fades(0) == ("", "")


def test_finished_tapes_download_as_an_attachment(client, project_id, db, media_file):
    out = media_file("renders", "party_tape.mp4")
    db.execute(
        "INSERT INTO renders (project_id, output_path, status, progress, resolution, error_message)"
        " VALUES (?, ?, 'COMPLETE', 100, '1280x720', '')", (project_id, str(out)),
    )
    db.commit()
    render_id = db.execute("SELECT MAX(id) FROM renders").fetchone()[0]

    entry = next(e for e in client.get("/api/render/library").json() if e["render_id"] == render_id)
    assert entry["download_url"] == f"/api/render/{render_id}/download"
    assert entry["size_bytes"] == out.stat().st_size > 0

    resp = client.get(entry["download_url"])
    assert resp.status_code == 200 and resp.content == out.read_bytes()
    assert resp.headers["content-disposition"].startswith("attachment")
    assert "party_tape.mp4" in resp.headers["content-disposition"]

    out.unlink()
    assert client.get(entry["download_url"]).status_code == 404
    assert client.get("/api/render/999999/download").status_code == 404


def test_health_reports_the_lan_address_for_share_links(client):
    body = client.get("/api/health").json()
    assert "lan_host" in body and "frontend_port" in body


def test_songs_are_numbered_and_skip_the_countdown_before_a_transition():
    from app.services.ffmpeg import mark_song_positions

    clips = [{"title": "a"}, {"is_changeover": True}, {"title": "b"}, {"title": "c"}]
    mark_song_positions(clips)
    songs = [c for c in clips if not c.get("is_changeover")]
    assert [(c["song_number"], c["song_total"]) for c in songs] == [(1, 3), (2, 3), (3, 3)]
    assert [c["followed_by_changeover"] for c in songs] == [True, False, False]
    assert "song_number" not in clips[1]  # transitions are never counted

    # A card (halfway, a rule, the ending) has no drink countdown, so the song keeps its own.
    with_card = [{"title": "a"}, {"is_changeover": True, "card": {"title": "THE END"}}]
    mark_song_positions(with_card)
    assert with_card[0]["followed_by_changeover"] is False


def test_song_counter_overlay_renders_with_real_ffmpeg(tmp_path):
    import shutil
    import subprocess

    import pytest

    from app.services.ffmpeg import song_counter_filter
    from app.services.transition_fx import _find_font

    if not shutil.which("ffmpeg") or not _find_font():
        pytest.skip("ffmpeg or a bold font not installed")
    shutil.copyfile(_find_font(), tmp_path / "font.ttf")  # bare name: no drive colon in the graph
    out = tmp_path / "counter.mp4"
    result = subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=320x180:d=1",
         "-vf", song_counter_filter(12, 60, 180, fontfile="font.ttf"), str(out)],
        capture_output=True, text=True, cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    assert out.stat().st_size > 0


def test_renaming_a_tape_changes_its_label_and_download_name_only(client, db, project_id, media_file):
    video = media_file("renders", "power_hour_test_1.mp4")
    render_id = db.execute(
        "INSERT INTO renders (project_id, status, output_path) VALUES (?, 'COMPLETE', ?)", (project_id, str(video))
    ).lastrowid
    db.commit()

    def tape():
        return next(t for t in client.get("/api/render/library").json() if t["render_id"] == render_id)

    before = tape()
    assert before["title"] == "Test Hour"  # rows from before the column existed have no title
    assert client.patch(f"/api/render/{render_id}", json={"title": "  Xmas:  Part 1/2 "}).status_code == 200
    after = tape()
    assert after == {**before, "title": "Xmas: Part 1/2"} and video.exists()
    download = client.get(f"/api/render/{render_id}/download")
    assert download.status_code == 200 and "Xmas%20Part%201%202.mp4" in download.headers["content-disposition"].replace(" ", "%20")
    for bad in ("   ", "x" * 101):
        assert client.patch(f"/api/render/{render_id}", json={"title": bad}).status_code == 422
    assert client.patch("/api/render/99999", json={"title": "x"}).status_code == 404


# ─── one render at a time, sources safe until it is done ───

def _source_clip(make_clip, media_file, name, **columns):
    path = media_file("downloads", f"{name}.mp4")
    return make_clip(name, **{"file_path": str(path), "duration": 200.0, "status": "READY",
                              "start_time": 30.0, "end_time": 90.0, **columns}), path


def test_no_second_render_until_the_first_has_trimmed_its_clips(client, db, project_id, make_clip, media_file, monkeypatch):
    """The Christmas bug: a render started during the last one's trimming lost its files."""
    import threading
    import time
    from pathlib import Path

    from app.api import render as render_api
    from app.services import clip_media

    first, _ = _source_clip(make_clip, media_file, "one")
    second, _ = _source_clip(make_clip, media_file, "two")
    left_out, left_out_file = _source_clip(make_clip, media_file, "three", start_time=0.0, end_time=0.0)
    encoding, trimming = threading.Event(), threading.Event()

    async def wait_for(event):
        import asyncio
        while not event.is_set():
            await asyncio.sleep(0.01)

    async def fake_render(self):
        self.progress_callback(50.0)
        await wait_for(encoding)

    async def fake_extract(source_path, output_path, start_time, end_time):
        await wait_for(trimming)
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"clip")

    monkeypatch.setattr(render_api.RenderPipeline, "render", fake_render)
    monkeypatch.setattr(render_api, "extract_clip_segment", fake_extract)

    def until(check):
        for _ in range(500):
            if check():
                return True
            time.sleep(0.01)
        return False

    def cleanup():
        return client.get(f"/api/projects/{project_id}").json()["cleanup"]

    try:
        started = client.post(f"/api/render/{project_id}", json={"finalize_sources": True})
        assert started.status_code == 200 and started.json()["clips_included"] == 2
        render_id = started.json()["render_id"]

        # Encoding: no second render, and its clips' files can't be taken away.
        again = client.post(f"/api/render/{project_id}", json={})
        assert again.status_code == 409 and "already being rendered" in again.json()["detail"]
        assert client.delete(f"/api/clips/{first}").status_code == 409
        assert client.post(f"/api/clips/{first}/commit", json={"start_time": 30, "end_time": 90}).status_code == 409
        assert client.post(f"/api/downloads/{first}/start").status_code == 409
        # A clip that is not in it can still be worked on.
        assert client.patch(f"/api/clips/{left_out}", json={"start_time": 10, "end_time": 70}).status_code == 200

        encoding.set()
        assert until(lambda: cleanup() is not None)
        assert client.get(f"/api/render/{render_id}/status").json()["status"] == "complete"
        assert until(lambda: render_id not in render_api._render_progress)
        with client.websocket_connect(f"/api/render/ws/{render_id}") as live:
            assert live.receive_json()["status"] == "complete"  # not "rendering" until trimming ends
        assert cleanup()["total"] == 2
        blocked = client.post(f"/api/render/{project_id}", json={})
        assert blocked.status_code == 409 and "still trimming" in blocked.json()["detail"]
    finally:
        encoding.set()
        trimming.set()
    assert until(lambda: project_id not in render_api._busy_projects)
    assert cleanup() is None and not clip_media.clips_rendering and not clip_media.trims_in_progress

    paths = {r["id"]: Path(r["file_path"]).parent.name for r in db.execute("SELECT id, file_path FROM clips")}
    assert paths[first] == paths[second] == "clips"
    # Given a range after the render began, so it was not on the tape: its full video stays.
    assert paths[left_out] == "downloads" and left_out_file.exists()
    after = client.post(f"/api/render/{project_id}", json={})
    assert after.status_code == 200
    assert until(lambda: project_id not in render_api._busy_projects)


def test_a_render_that_cannot_start_does_not_block_the_next(client, project_id):
    for _ in range(2):
        assert client.post(f"/api/render/{project_id}", json={}).status_code == 400


def test_trimming_after_a_render_survives_a_clip_deleted_meanwhile(client, db, project_id, make_clip, media_file):
    import asyncio
    from pathlib import Path

    from app.core.database import async_session
    from app.services import clip_media

    clips = [_source_clip(make_clip, media_file, f"gone{i}")[0] for i in range(3)]

    async def extract(source_path, output_path, start_time, end_time):
        if db.execute("SELECT 1 FROM clips WHERE id = ?", (clips[1],)).fetchone():
            db.execute("DELETE FROM clips WHERE id IN (?, ?)", (clips[0], clips[1]))  # one mid-trim, one before its turn
            db.commit()
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"clip")

    async def run():
        async with async_session() as session:
            return await clip_media.finalize_project_media(session, project_id, extract=extract)

    assert asyncio.run(run()) == {"trimmed": 1, "failed": 1}
    left = [Path(r["file_path"]).parent.name for r in db.execute("SELECT file_path FROM clips WHERE project_id = ?", (project_id,))]
    assert left == ["clips"]


def test_downloads_come_back_with_a_pick_in_ai_projects_only(client, db, make_clip, media_file, monkeypatch):
    import asyncio

    from app.api import downloads

    source = media_file("downloads", "again.mp4")

    async def download(youtube_id, file_stem):
        return {"file_path": str(source), "duration": 200}

    async def analyze(path, **_):
        return {"waveform": [0.5], "duration": 200.0, "suggested_start": 40.0, "suggested_end": 100.0}

    monkeypatch.setattr(downloads, "download_video", download)
    monkeypatch.setattr(downloads, "analyze_audio", analyze)
    ranges = {}
    for description in ("", "AI generated from prompt: xmas"):
        pid = client.post("/api/projects/", json={"name": "p", "description": description}).json()["id"]
        clip_id = make_clip("again", project_id=pid)
        asyncio.run(downloads._download_and_analyze(clip_id, "again"))
        row = db.execute("SELECT start_time, end_time, status FROM clips WHERE id = ?", (clip_id,)).fetchone()
        ranges[description[:2]] = tuple(row)
    assert ranges == {"": (0.0, 0.0, "READY"), "AI": (40.0, 100.0, "READY")}
