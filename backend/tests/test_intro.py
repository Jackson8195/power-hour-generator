"""The intro title card: builder, API lifecycle, render placement, AI draft."""

import asyncio
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

import app.services.intro as intro_svc
import app.services.transition_fx as fx
from app.core.config import settings
from app.core.database import async_session
from app.services.ffmpeg import mark_song_positions

FFMPEG = shutil.which("ffmpeg") and shutil.which("ffprobe")


class _FakeProc:
    returncode = 0

    async def communicate(self):
        return b"", b""


def _capture_ffmpeg(monkeypatch):
    calls = []

    async def fake_exec(*cmd, **kw):
        cmd = list(cmd)
        cwd = Path(kw.get("cwd") or ".")
        texts = {p.name: p.read_text(encoding="utf-8") for p in cwd.glob("*.txt")}
        calls.append({"cmd": cmd, "graph": cmd[cmd.index("-filter_complex") + 1], "texts": texts})
        return _FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    return calls


@pytest.fixture()
def fake_build(monkeypatch):
    """Skip ffmpeg in API tests: the "card" is a tiny file of the asked length."""
    built = []

    async def fake(output_path, title, subtitle="", duration=fx.INTRO_SECONDS, **kw):
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        Path(output_path).write_bytes(b"intro")
        built.append({"path": output_path, "title": title, "subtitle": subtitle, **kw})
        return fx.intro_length(duration)

    monkeypatch.setattr(intro_svc, "build_intro_card", fake)
    return built


def _wait_ready(client, project_id, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        intro = client.get(f"/api/intro/{project_id}").json()["intro"]
        if intro and intro["status"] != "building":
            return intro
        time.sleep(0.05)
    raise AssertionError("intro never finished building")


# ─── builder ─────────────────────────────────────────────

def test_intro_card_holds_the_title_then_counts_into_song_one(monkeypatch, tmp_path):
    calls = _capture_ffmpeg(monkeypatch)
    nasty = "A'B:%{pts}\\,;[x]"
    length = asyncio.run(fx.build_intro_card(
        str(tmp_path / "i.mp4"), title=nasty, subtitle="sub", duration=10, resolution="640x360"))
    call = calls[-1]
    graph, texts = call["graph"], call["texts"]
    assert length == 10
    assert nasty not in " ".join(call["cmd"])
    assert texts["headline_0.txt"] == nasty and texts["subline.txt"] == "sub"
    assert texts["corner_label.txt"] == "FIRST UP" and texts["osd.txt"] == fx.INTRO_OSD
    # default: no call word, no flash, no cue; the title holds to the end and the
    # 3·2·1 runs over the last three seconds, straight into song 1
    assert "between(t,0.5,10)" in graph
    assert "between(t,7,7.995)" in graph and "between(t,9,9.995)" in graph
    assert "textfile=hit.txt" not in graph and "color=white@0.85:t=fill" not in graph
    assert "-i" not in call["cmd"][:call["cmd"].index("-filter_complex")]  # no recorded cue input
    assert ":\\" not in graph and ":/" not in graph


def test_intro_card_can_still_end_on_a_word_and_cue(monkeypatch, tmp_path):
    calls = _capture_ffmpeg(monkeypatch)
    asyncio.run(fx.build_intro_card(str(tmp_path / "i.mp4"), title="T", duration=10,
                                    resolution="640x360", hit_text="CHEERS!", sound="clink"))
    call = calls[-1]
    assert call["texts"]["hit.txt"] == "CHEERS!"
    assert "between(t,0.5,7.5)" in call["graph"]  # title held until the hit (10 - 2.5)
    assert "between(t,4.5,5.495)" in call["graph"]  # countdown 3 at 4.5s
    assert "textfile=hit.txt" in call["graph"] and "-i" in call["cmd"]


def test_long_intro_titles_wrap_evenly_and_other_scripts_use_the_system_font(monkeypatch):
    assert fx._intro_lines("80s NIGHT") == ["80s NIGHT"]
    assert fx._intro_lines("THE ULTIMATE THROWBACK PARTY HOUR") == ["THE ULTIMATE", "THROWBACK PARTY HOUR"]
    assert fx._intro_lines("X" * 40) == ["X" * 40]
    monkeypatch.setattr(fx, "_find_font", lambda: Path("system.ttf"))
    assert fx._intro_font("Señorita · “Hits”")[0] == fx.INTRO_FONT
    assert fx._intro_font("カラオケ")[0] == Path("system.ttf")


def test_intro_length_is_clamped():
    assert fx.intro_length(1) == fx.MIN_INTRO_SECONDS
    assert fx.intro_length(99) == fx.MAX_INTRO_SECONDS
    assert fx.intro_length(9) == 9


@pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")
@pytest.mark.parametrize("hit_text,sound", [("", ""), ("CHEERS!", "clink")])
def test_real_intro_card_renders_with_audio(tmp_path, hit_text, sound):
    out = tmp_path / "intro.mp4"
    length = asyncio.run(fx.build_intro_card(str(out), title="80s NIGHT", subtitle="hit it",
                                             duration=7, resolution="320x180",
                                             hit_text=hit_text, sound=sound))
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:format=duration", "-of", "json", str(out)],
        capture_output=True, text=True, check=True)
    data = json.loads(probe.stdout)
    assert {s["codec_type"] for s in data["streams"]} == {"video", "audio"}
    assert abs(float(data["format"]["duration"]) - length) < 0.2


# ─── validation ──────────────────────────────────────────

def test_intro_text_is_cleaned_and_choices_are_fixed():
    assert intro_svc.clean_intro_text("  a\nb\x00c  ", 40) == "a b c"
    assert len(intro_svc.clean_intro_text("x" * 100, intro_svc.TITLE_CHARS)) == intro_svc.TITLE_CHARS
    ok = intro_svc.intro_options("T", "S", "Pink", "can", "let's go!", 30)
    assert ok["text_color"] == "pink" and ok["hit_text"] == "LET'S GO!" and ok["duration"] == fx.MAX_INTRO_SECONDS
    plain = intro_svc.intro_options("T", "", "yellow", "", "", 8)
    assert (plain["sound"], plain["hit_text"]) == ("", "")
    for bad in (
        dict(text_color="#123456"), dict(text_color="black"), dict(sound="horn"), dict(hit_text="BOOM"),
        dict(duration="soon"),
    ):
        args = {"title": "T", "subtitle": "", "text_color": "yellow", "sound": "can", "hit_text": "DRINK!",
                "duration": 8, **bad}
        with pytest.raises(ValueError):
            intro_svc.intro_options(**args)


# ─── API ─────────────────────────────────────────────────

def test_intro_lifecycle(client, project_id, fake_build):
    assert client.get(f"/api/intro/{project_id}").json() == {"intro": None}
    cat = client.get("/api/intro/catalog").json()
    assert (cat["default_word"], cat["default_sound"]) == ("", "") and "DRINK!" in cat["words"]

    resp = client.put(f"/api/intro/{project_id}", json={"title": "", "subtitle": "go\ngo", "text_color": "cyan"})
    assert resp.status_code == 202 and resp.json()["status"] == "building"
    intro = _wait_ready(client, project_id)
    assert intro["status"] == "ready" and intro["title"] == "Test Hour"  # blank title -> project name
    assert intro["subtitle"] == "go go" and intro["origin"] == "manual" and intro["enabled"]
    assert (intro["hit_text"], intro["sound"]) == ("", "")  # no call word or cue by default
    first = settings.changeover_dir / Path(intro["preview_url"]).name
    assert first.exists()

    # a rebuild writes a fresh file and removes the old one
    client.put(f"/api/intro/{project_id}", json={"title": "Round two"})
    intro = _wait_ready(client, project_id)
    second = settings.changeover_dir / Path(intro["preview_url"]).name
    assert second != first and second.exists() and not first.exists()

    assert client.put(f"/api/intro/{project_id}", json={"sound": "horn"}).status_code == 422
    assert client.patch(f"/api/intro/{project_id}/enabled", json={"enabled": False}).json()["enabled"] is False

    assert client.delete(f"/api/intro/{project_id}").status_code == 200
    assert not second.exists()
    assert client.get(f"/api/intro/{project_id}").json() == {"intro": None}
    assert client.get("/api/intro/999999").status_code == 404


def test_deleting_the_project_removes_its_intro(client, project_id, fake_build):
    client.put(f"/api/intro/{project_id}", json={"title": "Bye"})
    intro = _wait_ready(client, project_id)
    path = settings.changeover_dir / Path(intro["preview_url"]).name
    assert client.delete(f"/api/projects/{project_id}").status_code == 200
    assert not path.exists()


# ─── render ──────────────────────────────────────────────

def _capture_render(monkeypatch):
    import app.api.render as render_api

    seen = []

    async def fake_run(render_id, clips, *args, **kwargs):
        seen.append(clips)

    monkeypatch.setattr(render_api, "_run_render", fake_run)
    return seen


def test_render_opens_with_the_intro_only_when_switched_on(
    client, project_id, make_clip, media_file, fake_build, monkeypatch
):
    seen = _capture_render(monkeypatch)
    for name in ("a.mp4", "b.mp4"):
        path = media_file("clips", name)
        make_clip(file_path=str(path), duration=60.0, status="READY", start_time=0.0, end_time=60.0)

    client.post(f"/api/render/{project_id}", json={})
    assert not any(c.get("is_intro") for c in seen[-1])  # no intro yet

    client.put(f"/api/intro/{project_id}", json={"title": "Open"})
    _wait_ready(client, project_id)
    client.post(f"/api/render/{project_id}", json={})
    clips = seen[-1]
    assert clips[0]["is_intro"] and clips[0]["is_changeover"]
    mark_song_positions(clips)
    songs = [c for c in clips if not c.get("is_changeover")]
    assert [c["song_number"] for c in songs] == [1, 2] and songs[0]["song_total"] == 2
    assert "song_number" not in clips[0]

    client.post(f"/api/render/{project_id}", json={"include_intro": False})
    assert not any(c.get("is_intro") for c in seen[-1])

    client.patch(f"/api/intro/{project_id}/enabled", json={"enabled": False})
    client.post(f"/api/render/{project_id}", json={})
    assert not any(c.get("is_intro") for c in seen[-1])


# ─── AI draft ────────────────────────────────────────────

def test_ai_intro_is_an_editable_draft_and_fails_open(client, project_id, fake_build, monkeypatch):
    import app.services.auto_generate as ag

    monkeypatch.setattr(ag, "_get_openai_client", lambda: (_ for _ in ()).throw(RuntimeError("no key")))
    text = asyncio.run(intro_svc.suggest_intro_text("90s boy bands", "Boy Band Hour"))
    assert text == {"title": "Boy Band Hour", "subtitle": intro_svc.DEFAULT_SUBTITLE, "text_color": "white"}

    async def suggest(prompt, name):
        return {"title": "BYE BYE BYE", "subtitle": "drink tonight", "text_color": "pink"}

    monkeypatch.setattr(intro_svc, "suggest_intro_text", suggest)

    async def run():
        async with async_session() as db:
            first = await intro_svc.create_ai_intro(db, project_id, "90s boy bands")
            again = await intro_svc.create_ai_intro(db, project_id, "90s boy bands")
            return first, again

    first, again = asyncio.run(run())
    assert again is None  # never replaces an intro that already exists
    intro = client.get(f"/api/intro/{project_id}").json()["intro"]
    assert intro["origin"] == "ai" and intro["status"] == "ready"
    assert (intro["title"], intro["text_color"]) == ("BYE BYE BYE", "pink")

    client.put(f"/api/intro/{project_id}", json={"title": "Mine"})
    assert _wait_ready(client, project_id)["origin"] == "manual"
