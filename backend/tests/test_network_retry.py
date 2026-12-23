"""AI-flow downloads ride out network outages, and a mostly-failed run isn't auto-rendered."""

import asyncio

import pytest

from app.services import auto_generate as ag

DNS_ERROR = (
    "yt-dlp failed: WARNING: [youtube] HTTPSConnection(host='www.youtube.com', port=443): "
    "Failed to resolve 'www.youtube.com' ([Errno -3] Temporary failure in name resolution)"
)


@pytest.fixture
def no_sleep(monkeypatch):
    waits = []

    async def fake_sleep(delay):
        waits.append(delay)

    monkeypatch.setattr(ag.asyncio, "sleep", fake_sleep)
    return waits


def test_dns_failure_is_a_network_error():
    assert ag._is_network_error(RuntimeError(DNS_ERROR))
    assert not ag._is_network_error(RuntimeError("yt-dlp failed: ERROR: Video unavailable"))


def test_download_retries_through_an_outage(monkeypatch, no_sleep):
    calls = []

    async def flaky_download(youtube_id, file_stem, **_):
        calls.append(youtube_id)
        if len(calls) < 3:
            raise RuntimeError(DNS_ERROR)
        return {"file_path": "x.mp4"}

    monkeypatch.setattr(ag, "download_video", flaky_download)
    notices = []

    async def on_wait(delay):
        notices.append(delay)

    result = asyncio.run(ag._download_with_network_retry("abc", "abc_1", on_wait=on_wait))
    assert result == {"file_path": "x.mp4"}
    assert len(calls) == 3
    assert no_sleep == list(ag.NETWORK_RETRY_DELAYS[:2]) == notices


def test_non_network_errors_fail_immediately(monkeypatch, no_sleep):
    async def gone(youtube_id, file_stem, **_):
        raise RuntimeError("yt-dlp failed: ERROR: Video unavailable")

    monkeypatch.setattr(ag, "download_video", gone)
    with pytest.raises(RuntimeError, match="unavailable"):
        asyncio.run(ag._download_with_network_retry("abc", "abc_1"))
    assert no_sleep == []


def test_gives_up_after_the_last_retry(monkeypatch, no_sleep):
    async def down(youtube_id, file_stem, **_):
        raise RuntimeError(DNS_ERROR)

    monkeypatch.setattr(ag, "download_video", down)
    with pytest.raises(RuntimeError, match="name resolution"):
        asyncio.run(ag._download_with_network_retry("abc", "abc_1"))
    assert no_sleep == list(ag.NETWORK_RETRY_DELAYS)


REFUSED = b"ERROR: unable to download video data: HTTP Error 403: Forbidden"


def _fake_ytdlp(monkeypatch, tmp_path, results):
    """yt-dlp answering with ``results`` in turn (error bytes, or None = success)."""
    from app.services import youtube

    calls, waits = [], []

    async def run(cmd, cwd=None):
        error = results[len(calls)]
        calls.append(cmd)
        (tmp_path / "vid_1.f137.mp4.part").write_bytes(b"half")
        if error:
            return 1, b"", error
        (tmp_path / "vid_1.mp4").write_bytes(b"video")
        return 0, b'{"duration": 10, "title": "t", "channel": "c"}\n', b""

    async def sleep(delay):
        waits.append(delay)

    monkeypatch.setattr(youtube, "run_process", run)
    monkeypatch.setattr(youtube.asyncio, "sleep", sleep)
    return youtube, calls, waits


def test_a_refused_download_is_tried_again(monkeypatch, tmp_path):
    youtube, calls, waits = _fake_ytdlp(monkeypatch, tmp_path, [REFUSED, REFUSED, None])
    (tmp_path / "vid_12.f137.mp4.part").write_bytes(b"another clip's download")
    notices = []

    async def on_retry(attempt, attempts):
        notices.append((attempt, attempts))

    asyncio.run(youtube.download_video("vid", output_dir=tmp_path, file_stem="vid_1", on_retry=on_retry))
    assert len(calls) == 3 and waits == list(youtube.REFUSED_RETRY_DELAYS[:2])
    assert notices == [(2, 6), (3, 6)]
    # Half-finished pieces go, the video and other clips' downloads stay.
    assert sorted(f.name for f in tmp_path.iterdir()) == ["vid_1.mp4", "vid_12.f137.mp4.part"]


def test_a_refused_download_gives_up_in_the_end(monkeypatch, tmp_path):
    youtube, calls, waits = _fake_ytdlp(monkeypatch, tmp_path, [REFUSED] * 6)
    with pytest.raises(RuntimeError, match="403"):
        asyncio.run(youtube.download_video("vid", output_dir=tmp_path, file_stem="vid_1"))
    assert len(calls) == 6 and waits == list(youtube.REFUSED_RETRY_DELAYS)
    assert not list(tmp_path.iterdir())


def test_an_age_restricted_video_is_not_tried_again(monkeypatch, tmp_path):
    youtube, calls, waits = _fake_ytdlp(monkeypatch, tmp_path, [b"ERROR: Sign in to confirm your age"])
    with pytest.raises(RuntimeError, match="age"):
        asyncio.run(youtube.download_video("vid", output_dir=tmp_path, file_stem="vid_1"))
    assert len(calls) == 1 and waits == []


def test_the_build_gives_refused_clips_a_second_round(client, db, make_clip, project_id, monkeypatch):
    refused = ag.explain_download_error("http error 403")
    good, unlucky, adult = make_clip("good1"), make_clip("unlucky1"), make_clip("adult1")
    rounds = []

    async def process(clip_ids, job_id, first_index, total_clips):
        clip_id = clip_ids[0]
        rounds.append(clip_id)
        failed = {unlucky: refused, adult: ag.explain_download_error("confirm your age")}
        ok = clip_id == good or (clip_id == unlucky and rounds.count(unlucky) == 2)
        db.execute("UPDATE clips SET status = ?, error_message = ? WHERE id = ?",
                   ("READY" if ok else "ERROR", "" if ok else failed[clip_id], clip_id))
        db.commit()
        return int(ok)

    monkeypatch.setattr(ag, "auto_process_source", process)

    async def run():
        job = await ag.create_auto_generate_job(project_id, 3)
        await ag.start_auto_process_queue(job.job_id, project_id, [good, unlucky, adult])
        return await ag.job_store.get(job.job_id)

    job = asyncio.run(run())
    assert rounds == [good, unlucky, adult, unlucky]
    assert job.phase == "review" and "1 clips failed" in job.current_step


def test_render_needs_most_of_the_playlist():
    assert ag._enough_ready_to_render(60, 60)
    assert ag._enough_ready_to_render(48, 60)
    assert not ag._enough_ready_to_render(17, 60)
    assert not ag._enough_ready_to_render(0, 0)
