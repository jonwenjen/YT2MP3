"""Tests for YT2MP3.

The end-to-end tests run the real yt-dlp + FFmpeg pipeline against a locally served
audio file, so they need no network access to YouTube.
"""

import functools
import http.server
import json
import os
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path

import pytest

import app as yt2mp3

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


# ----------------------------------------------------------------------------- unit


@pytest.mark.parametrize("value,expected", [
    ("", None), (None, None), ("90", 90), ("1:30", 90), ("01:01:30", 3690), ("0:15.5", 15.5),
])
def test_parse_timestamp(value, expected):
    assert yt2mp3.parse_timestamp(value) == expected


@pytest.mark.parametrize("value", ["abc", "1:2:3:4", "-5", "1:30pm"])
def test_parse_timestamp_rejects_garbage(value):
    with pytest.raises(yt2mp3.UserError):
        yt2mp3.parse_timestamp(value)


@pytest.mark.parametrize("url", [
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "youtu.be/dQw4w9WgXcQ",
    "https://music.youtube.com/watch?v=abc",
    "https://m.youtube.com/watch?v=abc",
])
def test_validate_url_accepts_youtube(url, monkeypatch):
    monkeypatch.setattr(yt2mp3, "ALLOW_ANY_SITE", False)
    assert yt2mp3.validate_url(url).startswith("https://")


@pytest.mark.parametrize("url", ["", "https://example.com/video", "http://127.0.0.1/x", "ftp://youtube.com/x",
                                 "https://youtube.com.evil.com/watch?v=1"])
def test_validate_url_rejects_others(url, monkeypatch):
    monkeypatch.setattr(yt2mp3, "ALLOW_ANY_SITE", False)
    with pytest.raises(yt2mp3.UserError):
        yt2mp3.validate_url(url)



class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

def test_playlist_detection():
    assert yt2mp3.url_is_pure_playlist("https://www.youtube.com/playlist?list=PL123")
    assert not yt2mp3.url_is_pure_playlist("https://www.youtube.com/watch?v=a&list=PL123")
    assert yt2mp3.url_has_playlist("https://www.youtube.com/watch?v=a&list=PL123")
    assert not yt2mp3.url_has_playlist("https://www.youtube.com/watch?v=a")


def test_friendly_error_bot_check():
    msg = yt2mp3.friendly_error(Exception("ERROR: [youtube] x: Sign in to confirm you’re not a bot."))
    assert "cookies" in msg


@pytest.fixture
def client():
    yt2mp3.app.config["TESTING"] = True
    c = yt2mp3.app.test_client()
    c.environ_base["HTTP_X_YT2MP3"] = "1"
    return c


def test_state_changing_requests_need_app_header():
    c = yt2mp3.app.test_client()
    assert c.post("/api/jobs", json={"url": "https://youtu.be/x"}).status_code == 403
    assert c.post("/api/quit").status_code == 403
    assert c.get("/api/status").status_code == 200


def test_quit_refused_outside_desktop_mode(client):
    assert client.post("/api/quit").status_code == 400


def test_ydl_opts_use_bundled_tools(tmp_path, monkeypatch):
    exe = yt2mp3.EXE
    (tmp_path / f"ffmpeg{exe}").write_text("")
    fake_deno = tmp_path / f"deno{exe}"
    fake_deno.write_text("#!/bin/sh\necho 'deno 9.9.9 (stable)'\n")
    fake_deno.chmod(0o755)
    monkeypatch.setattr(yt2mp3, "BIN_DIR", tmp_path)
    monkeypatch.setattr(yt2mp3, "_JS_RUNTIME_CACHE", [])
    opts = yt2mp3.base_ydl_opts()
    assert opts["ffmpeg_location"] == str(tmp_path)
    assert opts["js_runtimes"]["deno"] == {"path": str(fake_deno)}
    if os.name != "nt":
        assert yt2mp3.find_js_runtime() == "deno 9.9.9 (bundled)"


def test_index_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert b"YT2MP3" in r.data


def test_status(client):
    data = client.get("/api/status").get_json()
    assert {q["id"] for q in data["qualities"]} == {"320", "v0", "256", "192", "128"}


def test_create_job_validation(client, monkeypatch):
    monkeypatch.setattr(yt2mp3, "ALLOW_ANY_SITE", False)
    r = client.post("/api/jobs", json={"url": "https://example.com/x"})
    assert r.status_code == 400 and "YouTube" in r.get_json()["error"]
    r = client.post("/api/jobs", json={"url": "https://youtu.be/x", "quality": "999"})
    assert r.status_code == 400
    r = client.post("/api/jobs", json={"url": "https://youtu.be/x", "trim_start": "2:00", "trim_end": "1:00"})
    assert r.status_code == 400


def test_cookie_upload(client, tmp_path, monkeypatch):
    import io
    monkeypatch.setattr(yt2mp3, "COOKIES_FILE", tmp_path / "cookies.txt")
    bad = client.post("/api/cookies", data={"file": (io.BytesIO(b"hello"), "c.txt")})
    assert bad.status_code == 400
    good = client.post("/api/cookies", data={
        "file": (io.BytesIO(b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tX\tY\n"), "c.txt")})
    assert good.status_code == 200
    assert (tmp_path / "cookies.txt").is_file()
    assert client.get("/api/status").get_json()["cookies"] is True
    client.delete("/api/cookies")
    assert not (tmp_path / "cookies.txt").exists()


# ----------------------------------------------------------------------------- end to end


@pytest.fixture(scope="module")
def media_server(tmp_path_factory):
    root = tmp_path_factory.mktemp("media")
    # 20 s stereo test tone in AAC, like a YouTube audio stream.
    subprocess.run([
        "ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=20:sample_rate=44100",
        "-ac", "2", "-c:a", "aac", "-b:a", "160k", str(root / "song.m4a"),
    ], check=True)
    handler = functools.partial(QuietHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.handle_error = lambda *a: None  # cancelled downloads reset the connection
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def ffprobe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def wait_for(client, job_id, timeout=90):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").get_json()
        if job["status"] in ("done", "error", "cancelled"):
            return job
        time.sleep(0.3)
    raise AssertionError("job timed out")


@needs_ffmpeg
def test_convert_320_with_trim_and_tags(client, media_server, tmp_path, monkeypatch):
    monkeypatch.setattr(yt2mp3, "ALLOW_ANY_SITE", True)
    r = client.post("/api/jobs", json={
        "url": f"{media_server}/song.m4a", "quality": "320",
        "trim_start": "0:05", "trim_end": "0:15",
        "custom_tags": True, "title": "My Song", "artist": "The Artist", "album": "Tests",
    })
    assert r.status_code == 201, r.get_json()
    job = wait_for(client, r.get_json()["id"])
    assert job["status"] == "done", job
    assert job["filename"].endswith(".mp3")

    resp = client.get(f"/api/jobs/{job['id']}/file")
    assert resp.status_code == 200 and resp.mimetype == "audio/mpeg"
    out = tmp_path / "out.mp3"
    out.write_bytes(resp.data)
    resp.close()

    info = ffprobe(out)
    stream = info["streams"][0]
    assert stream["codec_name"] == "mp3"
    assert int(stream["bit_rate"]) == 320000
    assert 9.5 <= float(info["format"]["duration"]) <= 10.6  # trimmed 0:05-0:15
    tags = {k.lower(): v for k, v in info["format"].get("tags", {}).items()}
    assert tags["title"] == "My Song"
    assert tags["artist"] == "The Artist"
    assert tags["album"] == "Tests"


@needs_ffmpeg
def test_convert_with_bundled_bin_dir(client, media_server, tmp_path, monkeypatch):
    """Desktop builds point yt-dlp at a bin/ folder (ffmpeg + ffprobe); conversion must work from it."""
    for name in ("ffmpeg", "ffprobe"):
        (tmp_path / name).symlink_to(shutil.which(name))
    monkeypatch.setattr(yt2mp3, "BIN_DIR", tmp_path)
    monkeypatch.setattr(yt2mp3, "ALLOW_ANY_SITE", True)
    r = client.post("/api/jobs", json={"url": f"{media_server}/song.m4a", "quality": "192", "trim_end": "0:08"})
    job = wait_for(client, r.get_json()["id"])
    assert job["status"] == "done", job
    info = ffprobe(yt2mp3.JOBS[job["id"]].file)
    assert int(info["streams"][0]["bit_rate"]) == 192000


@needs_ffmpeg
def test_convert_vbr_v0(client, media_server, monkeypatch):
    monkeypatch.setattr(yt2mp3, "ALLOW_ANY_SITE", True)
    r = client.post("/api/jobs", json={"url": f"{media_server}/song.m4a", "quality": "v0"})
    job = wait_for(client, r.get_json()["id"])
    assert job["status"] == "done", job
    path = yt2mp3.JOBS[job["id"]].file
    info = ffprobe(path)
    assert info["streams"][0]["codec_name"] == "mp3"
    assert abs(float(info["format"]["duration"]) - 20) < 0.6
    # delete removes the file from disk
    client.delete(f"/api/jobs/{job['id']}")
    assert not path.exists()
    assert client.get(f"/api/jobs/{job['id']}").status_code == 404


@needs_ffmpeg
def test_batch_zip_for_multiple_files(client, media_server, monkeypatch):
    """Split-by-chapters/playlist output is zipped; exercise finalize_output directly."""
    job = yt2mp3.Job({"url": "x", "playlist": True, "split_chapters": False, "quality": "320"})
    job.dir.mkdir(parents=True)
    for i in (1, 2):
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=1",
                        "-c:a", "libmp3lame", str(job.dir / f"00{i} - track.mp3")], check=True)
    yt2mp3.finalize_output(job, {"title": "My: Playlist"})
    assert job.filename == "My_ Playlist.zip"
    with zipfile.ZipFile(job.file) as zf:
        assert sorted(zf.namelist()) == ["001 - track.mp3", "002 - track.mp3"]
    assert [p.name for p in job.dir.iterdir()] == [job.filename]
    shutil.rmtree(job.dir)


@needs_ffmpeg
def test_cancel_queued_job(client, media_server, monkeypatch):
    monkeypatch.setattr(yt2mp3, "ALLOW_ANY_SITE", True)
    r = client.post("/api/jobs", json={"url": f"{media_server}/song.m4a"})
    job_id = r.get_json()["id"]
    client.delete(f"/api/jobs/{job_id}")
    job = yt2mp3.JOBS.get(job_id)
    if job:  # may already be running; wait for it to stop
        final = wait_for(client, job_id)
        assert final["status"] in ("cancelled", "done")


def test_unreachable_url_reports_error(client, monkeypatch):
    monkeypatch.setattr(yt2mp3, "ALLOW_ANY_SITE", True)
    r = client.post("/api/jobs", json={"url": "http://127.0.0.1:9/nothing.m4a"})
    job = wait_for(client, r.get_json()["id"], timeout=120)
    assert job["status"] == "error" and job["error"]
