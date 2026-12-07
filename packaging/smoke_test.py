"""Start the built desktop app and run a real conversion through it.

    python packaging/smoke_test.py

Uses the ffmpeg in build/bin (from build.py) to make a test tone, serves it locally,
converts it with the packaged app (no YouTube access needed) and checks the MP3.
"""

from __future__ import annotations

import functools
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "build" / "bin"
EXE = ".exe" if sys.platform == "win32" else ""
PORT = 18765



class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

def app_command() -> list[str]:
    dist = ROOT / "dist"
    if sys.platform == "win32":
        return [str(dist / "YT2MP3-Windows.exe")]
    if sys.platform == "darwin":
        return [str(dist / "YT2MP3.app" / "Contents" / "MacOS" / "YT2MP3")]
    return [str(dist / "YT2MP3-Linux")]


def call(method: str, path: str, body: dict | None = None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{PORT}{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-YT2MP3": "1", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        data = r.read()
        return json.loads(data) if r.headers.get_content_type() == "application/json" else data


def main():
    tmp = Path(tempfile.mkdtemp())
    subprocess.run([str(BIN / f"ffmpeg{EXE}"), "-loglevel", "error", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=15", "-ac", "2", "-c:a", "aac", "-b:a", "160k",
                    str(tmp / "song.m4a")], check=True)
    handler = functools.partial(QuietHandler, directory=str(tmp))
    media = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=media.serve_forever, daemon=True).start()

    env = {**os.environ, "PORT": str(PORT), "YT2MP3_NO_BROWSER": "1", "YT2MP3_ALLOW_ANY_SITE": "1",
           "YT2MP3_DATA_DIR": str(tmp / "data")}
    proc = subprocess.Popen(app_command(), env=env)
    try:
        status = None
        for _ in range(120):  # the Windows single-file exe unpacks itself first
            try:
                status = call("GET", "/api/status")
                break
            except OSError:
                if proc.poll() is not None:
                    sys.exit(f"App exited early with code {proc.returncode}")
                time.sleep(1)
        print("status:", status)
        assert status, "app did not start"
        assert status["desktop"] and status["ffmpeg"], status
        assert status["js_runtime"] and "bundled" in status["js_runtime"], status

        job = call("POST", "/api/jobs", {
            "url": f"http://127.0.0.1:{media.server_address[1]}/song.m4a",
            "quality": "320", "trim_start": "0:02", "trim_end": "0:12",
            "custom_tags": True, "title": "Smoke Test", "artist": "CI",
        })
        for _ in range(180):
            job = call("GET", f"/api/jobs/{job['id']}")
            if job["status"] not in ("queued", "running"):
                break
            time.sleep(1)
        print("job:", job)
        assert job["status"] == "done", job

        mp3 = tmp / "out.mp3"
        mp3.write_bytes(call("GET", f"/api/jobs/{job['id']}/file"))
        probe = json.loads(subprocess.run(
            [str(BIN / f"ffprobe{EXE}"), "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(mp3)],
            check=True, capture_output=True, text=True).stdout)
        stream, fmt = probe["streams"][0], probe["format"]
        tags = {k.lower(): v for k, v in fmt.get("tags", {}).items()}
        print("mp3:", stream["codec_name"], stream.get("bit_rate"), fmt["duration"], tags)
        assert stream["codec_name"] == "mp3" and int(stream["bit_rate"]) == 320000
        assert 9.5 <= float(fmt["duration"]) <= 10.6
        assert tags.get("title") == "Smoke Test" and tags.get("artist") == "CI"

        call("POST", "/api/quit")
        proc.wait(timeout=30)
        print("SMOKE TEST PASSED")
    finally:
        if proc.poll() is None:
            proc.kill()
        media.shutdown()


if __name__ == "__main__":
    main()
