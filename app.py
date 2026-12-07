"""YT2MP3 - a small self-hosted YouTube to high-quality MP3 converter.

Backend: Flask + yt-dlp + FFmpeg. The single-page UI lives in static/index.html.

Run:  python app.py      then open http://127.0.0.1:8000
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import sysconfig
import threading
import time
import urllib.request
import uuid
import webbrowser
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yt_dlp
from flask import Flask, abort, jsonify, request, send_file, send_from_directory
from yt_dlp.postprocessor.common import PostProcessor

# --------------------------------------------------------------------------- config

BASE_DIR = Path(__file__).resolve().parent
# When packaged with PyInstaller (the Windows .exe / macOS .app), files live in sys._MEIPASS.
FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
# Optional folder with ffmpeg, ffprobe and deno, shipped inside the desktop builds.
BIN_DIR = Path(os.environ.get("YT2MP3_BIN_DIR", BUNDLE_DIR / "bin"))
EXE = ".exe" if os.name == "nt" else ""


def default_data_dir() -> Path:
    if not FROZEN:
        return BASE_DIR / "data"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "YT2MP3"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "YT2MP3"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "YT2MP3"


DATA_DIR = Path(os.environ.get("YT2MP3_DATA_DIR", default_data_dir())).resolve()
JOBS_DIR = DATA_DIR / "jobs"
COOKIES_FILE = Path(os.environ.get("YT2MP3_COOKIES_FILE", DATA_DIR / "cookies.txt"))

MAX_CONCURRENT = int(os.environ.get("YT2MP3_MAX_CONCURRENT", "2"))
MAX_PLAYLIST_ITEMS = int(os.environ.get("YT2MP3_MAX_PLAYLIST_ITEMS", "100"))
FILE_TTL = int(os.environ.get("YT2MP3_FILE_TTL", "3600"))  # seconds finished files are kept
# Only YouTube links are accepted unless this is set (yt-dlp supports ~1800 sites).
ALLOW_ANY_SITE = os.environ.get("YT2MP3_ALLOW_ANY_SITE", "") == "1"

YOUTUBE_HOSTS = {
    "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com",
    "youtu.be", "www.youtu.be", "youtube-nocookie.com", "www.youtube-nocookie.com",
}

# MP3 quality presets -> yt-dlp FFmpegExtractAudio "preferredquality".
# Numbers > 10 are CBR kbps; "0" is LAME VBR V0 (~245 kbps, transparent).
QUALITY_PRESETS = {
    "320": {"label": "320 kbps CBR (maximum)", "q": "320"},
    "v0": {"label": "VBR V0 (~245 kbps, transparent)", "q": "0"},
    "256": {"label": "256 kbps CBR", "q": "256"},
    "192": {"label": "192 kbps CBR", "q": "192"},
    "128": {"label": "128 kbps CBR", "q": "128"},
}

# SponsorBlock categories that are never music.
SPONSORBLOCK_CATEGORIES = ["sponsor", "selfpromo", "interaction", "intro", "outro", "music_offtopic"]

DATA_DIR.mkdir(parents=True, exist_ok=True)
JOBS_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__, static_folder=str(BUNDLE_DIR / "static"), static_url_path="/static")
app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024  # cookie uploads only

DESKTOP_MODE = False          # set by main() for the double-click desktop builds
IDLE_EXIT_AFTER = 15 * 60     # desktop mode: quit when no browser tab has been open this long
LAST_SEEN = time.time()

# --------------------------------------------------------------------------- helpers


class UserError(Exception):
    """An error whose message can be shown to the user as-is."""


def validate_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise UserError("Please enter a YouTube link.")
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise UserError("That doesn't look like a valid link.")
    if not ALLOW_ANY_SITE and parsed.hostname not in YOUTUBE_HOSTS:
        raise UserError("Only YouTube links are supported (youtube.com, youtu.be, music.youtube.com).")
    return url


def url_has_playlist(url: str) -> bool:
    q = parse_qs(urlparse(url).query)
    lst = q.get("list", [""])[0]
    # "RD..." mixes are endless radio playlists; still allow them, the item limit protects us.
    return bool(lst)


def url_is_pure_playlist(url: str) -> bool:
    p = urlparse(url)
    return p.path.rstrip("/") == "/playlist" or (url_has_playlist(url) and "v" not in parse_qs(p.query))


def parse_timestamp(value) -> float | None:
    """'90', '1:30', '01:01:30', '1:30.5' -> seconds. Empty -> None."""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    if not re.fullmatch(r"\d+(?::\d{1,2}){0,2}(?:\.\d+)?", s):
        raise UserError(f"Invalid time '{s}'. Use seconds or mm:ss / hh:mm:ss.")
    total = 0.0
    for part in s.split(":"):
        total = total * 60 + float(part)
    return total


def safe_name(name: str, default: str = "audio") -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", name or "").strip(" .")
    return (name or default)[:150]


def friendly_error(exc: Exception) -> str:
    msg = re.sub(r"\x1b\[[0-9;]*m", "", str(exc))
    msg = re.sub(r"^ERROR:\s*", "", msg)
    low = msg.lower()
    if "sign in to confirm" in low or "not a bot" in low:
        return ("YouTube is asking this server to sign in (bot check). Upload a cookies.txt "
                "in Settings to fix this.")
    if "private video" in low:
        return "This video is private."
    if "age" in low and ("restrict" in low or "confirm your age" in low):
        return "This video is age-restricted. Upload a cookies.txt from a signed-in account in Settings."
    if "video unavailable" in low or "is not available" in low:
        return "This video is unavailable."
    if "unsupported url" in low:
        return "This link isn't supported."
    if "ffmpeg" in low and "not found" in low:
        return "FFmpeg is not installed on the server."
    return msg[:400] or exc.__class__.__name__


def base_ydl_opts() -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "socket_timeout": 30,
        "retries": 5,
        "fragment_retries": 5,
        "windowsfilenames": True,
        "cachedir": str(DATA_DIR / "cache"),
    }
    if COOKIES_FILE.is_file():
        opts["cookiefile"] = str(COOKIES_FILE)
    if (BIN_DIR / f"ffmpeg{EXE}").is_file():
        opts["ffmpeg_location"] = str(BIN_DIR)
    # YouTube needs a JavaScript runtime (plus the yt-dlp-ejs package) to solve its
    # download challenges. Use the bundled Deno if present, else any installed runtime.
    bundled_deno = BIN_DIR / f"deno{EXE}"
    opts["js_runtimes"] = {
        "deno": {"path": str(bundled_deno)} if bundled_deno.is_file() else {},
        "node": {},
        "bun": {},
    }
    return opts


_JS_RUNTIME_CACHE: list = []


def find_js_runtime() -> str | None:
    """Name and version of the JavaScript runtime yt-dlp will use, e.g. 'deno 2.9.8 (bundled)'."""
    if _JS_RUNTIME_CACHE:
        return _JS_RUNTIME_CACHE[0]
    candidates = [(BIN_DIR / f"deno{EXE}", " (bundled)")] if (BIN_DIR / f"deno{EXE}").is_file() else []
    scripts_deno = Path(sysconfig.get_path("scripts")) / f"deno{EXE}"  # pip install "yt-dlp[deno]"
    if scripts_deno.is_file():
        candidates.append((scripts_deno, ""))
    candidates += [(Path(p), "") for p in map(shutil.which, ("deno", "node", "bun")) if p]
    found = None
    for path, suffix in candidates:
        try:
            out = subprocess.run([str(path), "--version"], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            continue
        if out.returncode == 0 and out.stdout.strip():
            version = out.stdout.strip().splitlines()[0].replace("deno ", "").split(" ")[0].lstrip("v")
            found = f"{path.stem} {version}{suffix}"
            break
    _JS_RUNTIME_CACHE.append(found)
    return found


def find_ffmpeg() -> str | None:
    bundled = BIN_DIR / f"ffmpeg{EXE}"
    return str(bundled) if bundled.is_file() else shutil.which("ffmpeg")


def best_thumbnail(info: dict) -> str | None:
    if info.get("thumbnail"):
        return info["thumbnail"]
    thumbs = info.get("thumbnails") or []
    return thumbs[-1].get("url") if thumbs else None


# --------------------------------------------------------------------------- jobs


class Cancelled(Exception):
    pass


class MetaOverridePP(PostProcessor):
    """Injects user-edited tags as yt-dlp 'meta_*' fields, which FFmpegMetadata writes to ID3."""

    def __init__(self, overrides: dict):
        super().__init__(None)
        self.overrides = overrides

    def run(self, info):
        for key, value in self.overrides.items():
            if value:
                info[f"meta_{key}"] = value
        return [], info


class Job:
    def __init__(self, opts: dict):
        self.id = uuid.uuid4().hex[:12]
        self.opts = opts
        self.url = opts["url"]
        self.status = "queued"  # queued | running | done | error | cancelled
        self.stage = "Waiting in queue"
        self.progress = 0.0
        self.title = opts.get("title") or opts["url"]
        self.thumbnail = opts.get("thumbnail")
        self.error: str | None = None
        self.file: Path | None = None
        self.filename: str | None = None
        self.size: int | None = None
        self.item_index = 1
        self.item_count = 1
        self.speed: float | None = None
        self.eta: int | None = None
        self.created = time.time()
        self.finished: float | None = None
        self.cancel_requested = False
        self.dir = JOBS_DIR / self.id

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "url": self.url,
            "status": self.status,
            "stage": self.stage,
            "progress": round(self.progress, 4),
            "title": self.title,
            "thumbnail": self.thumbnail,
            "error": self.error,
            "filename": self.filename,
            "size": self.size,
            "item_index": self.item_index,
            "item_count": self.item_count,
            "speed": self.speed,
            "eta": self.eta,
            "quality": self.opts.get("quality"),
            "created": self.created,
        }


JOBS: dict[str, Job] = {}
JOBS_LOCK = threading.Lock()
EXECUTOR = ThreadPoolExecutor(max_workers=MAX_CONCURRENT, thread_name_prefix="yt2mp3")

PP_STAGES = {
    "SponsorBlock": "Fetching SponsorBlock segments",
    "FFmpegThumbnailsConvertor": "Preparing cover art",
    "FFmpegExtractAudio": "Encoding MP3",
    "ModifyChapters": "Cutting audio",
    "FFmpegMetadata": "Writing tags",
    "EmbedThumbnail": "Embedding cover art",
    "FFmpegSplitChapters": "Splitting chapters",
    "MoveFiles": "Finishing",
}


def build_ydl_opts(job: Job) -> dict:
    o = job.opts
    playlist = o["playlist"]
    opts = base_ydl_opts()
    quality = QUALITY_PRESETS[o["quality"]]["q"]

    if playlist:
        name_tmpl = "%(playlist_index)03d - %(title).150B.%(ext)s"
    else:
        name_tmpl = "%(title).180B.%(ext)s"

    opts.update({
        "format": "bestaudio/best",
        "paths": {"home": str(job.dir), "temp": str(job.dir / "tmp")},
        "outtmpl": {
            "default": name_tmpl,
            "chapter": "%(section_number)02d - %(section_title).150B.%(ext)s",
            "thumbnail": name_tmpl,
        },
        "noplaylist": not playlist,
        "ignoreerrors": "only_download" if playlist else False,
        "writethumbnail": o["embed_thumbnail"],
        "progress_hooks": [lambda d: on_progress(job, d)],
        "postprocessor_hooks": [lambda d: on_postprocess(job, d)],
        "overwrites": True,
    })
    if playlist:
        opts["playlistend"] = o["limit"]

    pps: list[dict] = []
    if o["sponsorblock"]:
        pps.append({"key": "SponsorBlock", "categories": SPONSORBLOCK_CATEGORIES, "when": "after_filter"})
    if o["embed_thumbnail"]:
        # YouTube thumbnails are webp; MP3 players want JPEG cover art.
        pps.append({"key": "FFmpegThumbnailsConvertor", "format": "jpg", "when": "before_dl"})
    pps.append({"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": quality})

    remove_ranges = []
    start, end = o.get("trim_start"), o.get("trim_end")
    if start:
        remove_ranges.append((0, start))
    if end:
        remove_ranges.append((end, 10 ** 7))
    if o["sponsorblock"] or remove_ranges:
        pps.append({
            "key": "ModifyChapters",
            "remove_chapters_patterns": [],
            "remove_sponsor_segments": SPONSORBLOCK_CATEGORIES if o["sponsorblock"] else [],
            "remove_ranges": remove_ranges,
            "sponsorblock_chapter_title": "[SponsorBlock]: %(category_names)l",
            "force_keyframes": False,
        })
    pps.append({"key": "FFmpegMetadata", "add_chapters": True, "add_metadata": True})
    if o["embed_thumbnail"]:
        pps.append({"key": "EmbedThumbnail", "already_have_thumbnail": False})
    if o["split_chapters"]:
        pps.append({"key": "FFmpegSplitChapters", "force_keyframes": False})
    opts["postprocessors"] = pps
    return opts


def on_progress(job: Job, d: dict):
    if job.cancel_requested:
        raise Cancelled()
    info = d.get("info_dict") or {}
    if job.opts["playlist"]:
        job.item_count = info.get("n_entries") or info.get("playlist_count") or job.item_count
        job.item_index = info.get("playlist_autonumber") or info.get("playlist_index") or job.item_index
    if d["status"] == "downloading":
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        frac = (d.get("downloaded_bytes", 0) / total) if total else 0
        job.speed = d.get("speed")
        job.eta = d.get("eta")
        job.stage = "Downloading audio"
        set_progress(job, min(frac, 1.0) * 0.7)
    elif d["status"] == "finished":
        job.speed = job.eta = None
        set_progress(job, 0.7)


def on_postprocess(job: Job, d: dict):
    if job.cancel_requested:
        raise Cancelled()
    if d["status"] == "started":
        name = d.get("postprocessor")
        job.stage = PP_STAGES.get(name, "Processing")
        order = ["SponsorBlock", "FFmpegExtractAudio", "ModifyChapters", "FFmpegMetadata",
                 "EmbedThumbnail", "FFmpegSplitChapters", "MoveFiles"]
        if name in order:
            set_progress(job, 0.7 + 0.3 * order.index(name) / len(order))


def set_progress(job: Job, item_frac: float):
    n = max(job.item_count, 1)
    idx = min(max(job.item_index, 1), n)
    overall = ((idx - 1) + item_frac) / n
    job.progress = max(job.progress, min(overall, 0.99))  # never move backwards


def run_job(job: Job):
    if job.cancel_requested:
        return
    job.status = "running"
    job.stage = "Fetching video info"
    job.dir.mkdir(parents=True, exist_ok=True)
    try:
        opts = build_ydl_opts(job)
        with yt_dlp.YoutubeDL(opts) as ydl:
            overrides = {k: job.opts.get(k) for k in ("title", "artist", "album")} if not job.opts["playlist"] else {}
            overrides = {k: v for k, v in overrides.items() if v}
            if job.opts.get("custom_tags") and overrides:
                ydl.add_post_processor(MetaOverridePP(overrides), when="pre_process")
            info = ydl.extract_info(job.url, download=True)
        if job.cancel_requested:
            raise Cancelled()
        if info is None:
            raise UserError("Nothing could be downloaded from this link.")
        job.title = info.get("title") or job.title
        job.thumbnail = job.thumbnail or best_thumbnail(info)
        finalize_output(job, info)
        job.status = "done"
        job.stage = "Ready"
        job.progress = 1.0
    except Cancelled:
        job.status = "cancelled"
        job.stage = "Cancelled"
        shutil.rmtree(job.dir, ignore_errors=True)
    except Exception as exc:  # noqa: BLE001 - surface every failure to the UI
        if job.cancel_requested:
            job.status, job.stage = "cancelled", "Cancelled"
        else:
            job.status = "error"
            job.stage = "Failed"
            job.error = str(exc) if isinstance(exc, UserError) else friendly_error(exc)
    finally:
        job.finished = time.time()
        shutil.rmtree(job.dir / "tmp", ignore_errors=True)


def finalize_output(job: Job, info: dict):
    mp3s = sorted(p for p in job.dir.glob("*.mp3") if p.is_file())
    if job.opts["split_chapters"] and len(mp3s) > 1:
        # FFmpegSplitChapters keeps the full file as well; the chapter files are what was asked for.
        full = [p for p in mp3s if not re.match(r"^\d{2} - ", p.name)]
        chapters = [p for p in mp3s if p not in full] or mp3s
        mp3s = chapters
    if not mp3s:
        raise UserError("Conversion produced no MP3 file.")
    if len(mp3s) == 1 and not job.opts["playlist"]:
        job.file = mp3s[0]
    else:
        zip_path = job.dir / f"{safe_name(info.get('title'), 'playlist')}.zip"
        job.stage = "Creating ZIP"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
            for p in mp3s:
                zf.write(p, p.name)
        for p in mp3s:
            p.unlink(missing_ok=True)
        job.file = zip_path
        job.item_count = len(mp3s)
    for leftover in job.dir.iterdir():
        if leftover != job.file:
            if leftover.is_dir():
                shutil.rmtree(leftover, ignore_errors=True)
            else:
                leftover.unlink(missing_ok=True)
    job.filename = job.file.name
    job.size = job.file.stat().st_size


def cleanup_loop():
    while True:
        time.sleep(60)
        cutoff = time.time() - FILE_TTL
        with JOBS_LOCK:
            expired = [j for j in JOBS.values() if j.finished and j.finished < cutoff]
            for j in expired:
                JOBS.pop(j.id, None)
        for j in expired:
            shutil.rmtree(j.dir, ignore_errors=True)


def purge_orphans():
    """Remove job folders left over from a previous run."""
    for p in JOBS_DIR.iterdir():
        shutil.rmtree(p, ignore_errors=True)


# --------------------------------------------------------------------------- routes


@app.errorhandler(UserError)
def handle_user_error(exc):
    return jsonify({"error": str(exc)}), 400


@app.before_request
def require_app_header():
    """Block other websites from driving this local server (CSRF).

    Browsers only let a page from another origin send a custom header after a CORS
    preflight, which this server never approves, so requiring one is enough.
    """
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.path.startswith("/api/"):
        if request.headers.get("X-YT2MP3") != "1":
            return jsonify({"error": "Missing X-YT2MP3 header."}), 403
    return None


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/status")
def api_status():
    return jsonify({
        "ffmpeg": bool(find_ffmpeg()),
        "js_runtime": find_js_runtime(),
        "desktop": DESKTOP_MODE,
        "yt_dlp": yt_dlp.version.__version__,
        "cookies": COOKIES_FILE.is_file(),
        "max_concurrent": MAX_CONCURRENT,
        "max_playlist_items": MAX_PLAYLIST_ITEMS,
        "file_ttl": FILE_TTL,
        "qualities": [{"id": k, "label": v["label"]} for k, v in QUALITY_PRESETS.items()],
    })


@app.post("/api/info")
def api_info():
    data = request.get_json(silent=True) or {}
    url = validate_url(data.get("url"))
    want_playlist = bool(data.get("playlist")) or url_is_pure_playlist(url)
    opts = base_ydl_opts()
    opts.update({
        "skip_download": True,
        "noplaylist": not want_playlist,
        "extract_flat": "in_playlist",
        "playlistend": MAX_PLAYLIST_ITEMS,
    })
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": friendly_error(exc)}), 422

    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        return jsonify({
            "type": "playlist",
            "url": url,
            "title": info.get("title"),
            "uploader": info.get("uploader") or info.get("channel"),
            "thumbnail": best_thumbnail(info) or (best_thumbnail(entries[0]) if entries else None),
            "count": info.get("playlist_count") or len(entries),
            "entries": [{
                "title": e.get("title"),
                "duration": e.get("duration"),
                "url": e.get("url") or e.get("webpage_url"),
            } for e in entries],
        })
    return jsonify({
        "type": "video",
        "url": url,
        "id": info.get("id"),
        "title": info.get("title"),
        "track": info.get("track"),
        "artist": info.get("artist") or (info.get("artists") or [None])[0],
        "album": info.get("album"),
        "uploader": info.get("uploader") or info.get("channel"),
        "duration": info.get("duration"),
        "thumbnail": best_thumbnail(info),
        "chapters": [{"title": c.get("title"), "start": c.get("start_time")} for c in info.get("chapters") or []],
        "has_playlist": url_has_playlist(url),
        "is_live": bool(info.get("is_live")),
    })


@app.post("/api/jobs")
def api_create_job():
    data = request.get_json(silent=True) or {}
    url = validate_url(data.get("url"))
    quality = str(data.get("quality") or "320")
    if quality not in QUALITY_PRESETS:
        raise UserError("Unknown quality preset.")
    playlist = bool(data.get("playlist")) or url_is_pure_playlist(url)
    try:
        limit = int(data.get("limit") or MAX_PLAYLIST_ITEMS)
    except (TypeError, ValueError):
        raise UserError("Playlist limit must be a number.") from None
    limit = max(1, min(limit, MAX_PLAYLIST_ITEMS))
    trim_start = parse_timestamp(data.get("trim_start"))
    trim_end = parse_timestamp(data.get("trim_end"))
    if playlist and (trim_start or trim_end):
        raise UserError("Trimming is only available for single videos.")
    if trim_start and trim_end and trim_end <= trim_start:
        raise UserError("Trim end must be after trim start.")

    def text(key):
        v = data.get(key)
        return str(v).strip()[:200] if v else None

    opts = {
        "url": url,
        "quality": quality,
        "playlist": playlist,
        "limit": limit,
        "trim_start": trim_start,
        "trim_end": trim_end,
        "sponsorblock": bool(data.get("sponsorblock")),
        "embed_thumbnail": data.get("embed_thumbnail", True) is not False,
        "split_chapters": bool(data.get("split_chapters")) and not playlist,
        "custom_tags": bool(data.get("custom_tags")),
        "title": text("title"),
        "artist": text("artist"),
        "album": text("album"),
        "thumbnail": text("thumbnail") if str(data.get("thumbnail") or "").startswith("https://") else None,
    }
    job = Job(opts)
    if not opts["custom_tags"]:
        job.title = text("display_title") or url
    with JOBS_LOCK:
        JOBS[job.id] = job
    EXECUTOR.submit(run_job, job)
    return jsonify(job.to_dict()), 201


@app.get("/api/jobs")
def api_list_jobs():
    ids = [i for i in (request.args.get("ids") or "").split(",") if i]
    with JOBS_LOCK:
        jobs = [JOBS[i] for i in ids if i in JOBS] if ids else list(JOBS.values())
    return jsonify([j.to_dict() for j in jobs])


@app.get("/api/jobs/<job_id>")
def api_get_job(job_id):
    job = JOBS.get(job_id)
    if not job:
        abort(404)
    return jsonify(job.to_dict())


@app.get("/api/jobs/<job_id>/file")
def api_job_file(job_id):
    job = JOBS.get(job_id)
    if not job or job.status != "done" or not job.file or not job.file.is_file():
        return jsonify({"error": "File not available (it may have expired)."}), 404
    mimetype = "audio/mpeg" if job.file.suffix == ".mp3" else "application/zip"
    return send_file(job.file, mimetype=mimetype, as_attachment=True, download_name=job.filename)


@app.delete("/api/jobs/<job_id>")
def api_delete_job(job_id):
    job = JOBS.get(job_id)
    if not job:
        abort(404)
    job.cancel_requested = True
    if job.status == "queued":
        job.status, job.stage = "cancelled", "Cancelled"
    if job.status in ("done", "error", "cancelled"):
        with JOBS_LOCK:
            JOBS.pop(job_id, None)
        shutil.rmtree(job.dir, ignore_errors=True)
    return jsonify({"ok": True})


@app.post("/api/cookies")
def api_upload_cookies():
    f = request.files.get("file")
    if not f:
        raise UserError("No file uploaded.")
    content = f.read().decode("utf-8", errors="replace")
    if "# Netscape HTTP Cookie File" not in content[:200] and "# HTTP Cookie File" not in content[:200]:
        raise UserError("Not a Netscape-format cookies.txt file.")
    COOKIES_FILE.parent.mkdir(parents=True, exist_ok=True)
    COOKIES_FILE.write_text(content, encoding="utf-8")
    os.chmod(COOKIES_FILE, 0o600)
    return jsonify({"ok": True})


@app.delete("/api/cookies")
def api_delete_cookies():
    COOKIES_FILE.unlink(missing_ok=True)
    return jsonify({"ok": True})


@app.post("/api/heartbeat")
def api_heartbeat():
    global LAST_SEEN
    LAST_SEEN = time.time()
    return jsonify({"ok": True})


@app.post("/api/quit")
def api_quit():
    if not DESKTOP_MODE:
        return jsonify({"error": "Quit is only available in the desktop app."}), 400
    threading.Timer(0.5, lambda: os._exit(0)).start()
    return jsonify({"ok": True})


def idle_exit_loop():
    """Desktop mode: stop the background server once the browser tab is gone."""
    while True:
        time.sleep(30)
        busy = any(j.status in ("queued", "running") for j in list(JOBS.values()))
        if not busy and time.time() - LAST_SEEN > IDLE_EXIT_AFTER:
            os._exit(0)


def existing_instance(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=1.5) as r:
            return "max_playlist_items" in json.loads(r.read())
    except Exception:  # noqa: BLE001
        return False


def port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def random_port(host: str) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def close_splash():
    """Close the Windows .exe's "Starting..." splash (only exists in that build)."""
    try:
        import pyi_splash  # type: ignore[import-not-found]
        pyi_splash.close()
    except Exception:  # noqa: BLE001
        pass


def main():
    global DESKTOP_MODE

    # Windowed builds have no console: keep a log file instead of writing to nothing.
    if sys.stdout is None or sys.stderr is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        log = open(DATA_DIR / "yt2mp3.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        sys.stdout = sys.stdout or log
        sys.stderr = sys.stderr or log

    DESKTOP_MODE = FROZEN or "--desktop" in sys.argv
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))

    if DESKTOP_MODE:
        # Already running (e.g. double-clicked twice)? Just open it in the browser.
        for p in range(port, port + 10):
            if existing_instance(p):
                close_splash()
                print(f"YT2MP3 is already running at http://127.0.0.1:{p}/")
                if not os.environ.get("YT2MP3_NO_BROWSER"):
                    webbrowser.open(f"http://127.0.0.1:{p}/")
                return
        port = next((p for p in range(port, port + 10) if port_free(host, p)), None) or random_port(host)

    purge_orphans()
    threading.Thread(target=cleanup_loop, daemon=True).start()
    if not find_ffmpeg():
        print("WARNING: ffmpeg was not found - MP3 conversion will fail.")
    if not find_js_runtime():
        print("WARNING: no JavaScript runtime (deno/node/bun) found - YouTube downloads may fail. "
              "Install with: pip install \"yt-dlp[default,deno]\"")
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}/"
    close_splash()
    print(f"YT2MP3 is running at {url}")
    if DESKTOP_MODE:
        print("Your browser will open now. Keep this window open while converting; close it to quit.")
        # Hide Flask's developer banner and per-request log lines from the user's console.
        import logging
        import flask.cli
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
        flask.cli.show_server_banner = lambda *a, **k: None
        threading.Thread(target=idle_exit_loop, daemon=True).start()
        if not os.environ.get("YT2MP3_NO_BROWSER"):
            threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host=host, port=port, threaded=True)


if __name__ == "__main__":
    main()
