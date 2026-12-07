"""Build the double-click desktop app with PyInstaller.

    python packaging/build.py

Produces, in dist/:
  * Windows: YT2MP3-Windows.exe                 (single file)
  * macOS:   YT2MP3-macOS-<arch>.zip            (contains YT2MP3.app)
  * Linux:   YT2MP3-Linux                       (single file, mainly for testing)

FFmpeg/ffprobe and Deno (the JavaScript runtime yt-dlp needs for YouTube) are bundled,
so users don't need Python or anything else installed.

Requirements: pip install -r requirements.txt pyinstaller pillow
"""

from __future__ import annotations

import io
import os
import platform
import plistlib
import shutil
import stat
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build"
BIN = BUILD / "bin"
DIST = ROOT / "dist"

WIN_FFMPEG = "https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl-shared.zip"
MAC_FFMPEG = "https://ffmpeg.martin-riedl.de/redirect/latest/macos/{arch}/release/{tool}.zip"

IS_WIN = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"
EXE = ".exe" if IS_WIN else ""


def log(msg: str):
    print(f"==> {msg}", flush=True)


def download(url: str) -> bytes:
    log(f"Downloading {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "yt2mp3-build"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return r.read()


def make_executable(p: Path):
    p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def fetch_ffmpeg():
    if IS_WIN:
        with zipfile.ZipFile(io.BytesIO(download(WIN_FFMPEG))) as zf:
            for name in zf.namelist():
                base = name.rsplit("/", 1)[-1]
                if "/bin/" in name and (base.endswith(".dll") or base in ("ffmpeg.exe", "ffprobe.exe")):
                    (BIN / base).write_bytes(zf.read(name))
    elif IS_MAC:
        arch = "arm64" if platform.machine() == "arm64" else "amd64"
        for tool in ("ffmpeg", "ffprobe"):
            with zipfile.ZipFile(io.BytesIO(download(MAC_FFMPEG.format(arch=arch, tool=tool)))) as zf:
                (BIN / tool).write_bytes(zf.read(tool))
            make_executable(BIN / tool)
    else:
        for tool in ("ffmpeg", "ffprobe"):
            src = shutil.which(tool)
            if not src:
                sys.exit(f"{tool} not found on PATH (needed for the Linux build).")
            shutil.copy2(src, BIN / tool)
    for tool in ("ffmpeg", "ffprobe"):
        out = subprocess.run([str(BIN / f"{tool}{EXE}"), "-hide_banner", "-version"],
                             capture_output=True, text=True, check=True).stdout
        log(out.splitlines()[0])
    encoders = subprocess.run([str(BIN / f"ffmpeg{EXE}"), "-hide_banner", "-encoders"],
                              capture_output=True, text=True, check=True).stdout
    if "libmp3lame" not in encoders:
        sys.exit("The downloaded FFmpeg has no MP3 encoder (libmp3lame).")


def fetch_deno():
    try:
        import deno
    except ImportError:
        sys.exit('Deno not installed. Run: pip install "yt-dlp[default,deno]"')
    src = Path(deno.find_deno_bin())
    shutil.copy2(src, BIN / f"deno{EXE}")
    make_executable(BIN / f"deno{EXE}")
    log(subprocess.run([str(BIN / f"deno{EXE}"), "--version"], capture_output=True, text=True).stdout.splitlines()[0])


def make_icons() -> Path | None:
    """Draw the app icon (red rounded square with a white music note)."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        log("Pillow not installed: building without an icon")
        return None
    s = 1024
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = 72
    d.rounded_rectangle([pad, pad, s - pad, s - pad], radius=200, fill=(229, 50, 45, 255))
    white = (255, 255, 255, 255)
    # note: stem + flag + head
    d.rectangle([560, 250, 630, 690], fill=white)
    d.polygon([(560, 250), (780, 250), (780, 380), (630, 380), (630, 330)], fill=white)
    d.ellipse([340, 580, 630, 800], fill=white)
    png = BUILD / "icon.png"
    img.save(png)
    if IS_WIN:
        out = BUILD / "icon.ico"
        img.save(out, sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    elif IS_MAC:
        out = BUILD / "icon.icns"
        img.save(out)
    else:
        out = png
    return out


def make_splash() -> Path | None:
    """Splash shown by the Windows .exe while it unpacks itself (takes a few seconds)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return None
    w, h = 480, 150
    img = Image.new("RGB", (w, h), (23, 26, 33))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([24, 35, 104, 115], radius=18, fill=(229, 50, 45))
    d.rectangle([66, 52, 74, 96], fill="white")
    d.polygon([(66, 52), (92, 52), (92, 66), (74, 66)], fill="white")
    d.ellipse([46, 86, 76, 108], fill="white")

    def font(size):
        for name in ("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"):
            try:
                return ImageFont.truetype(name, size)
            except OSError:
                pass
        return ImageFont.load_default()

    d.text((124, 45), "YT2MP3", fill="white", font=font(30))
    d.text((124, 88), "Starting... your browser will open soon", fill=(152, 162, 179), font=font(15))
    out = BUILD / "splash.png"
    img.save(out)
    return out


def pyinstaller(icon: Path | None):
    sep = os.pathsep
    args = [
        sys.executable, "-m", "PyInstaller", str(ROOT / "app.py"),
        "--name", "YT2MP3", "--noconfirm", "--clean",
        "--distpath", str(DIST), "--workpath", str(BUILD / "pyinstaller"), "--specpath", str(BUILD),
        "--add-data", f"{ROOT / 'static'}{sep}static",
        "--add-binary", f"{BIN}{sep}bin",
    ]
    if icon:
        args += ["--icon", str(icon)]
    if IS_MAC:
        args += ["--windowed", "--osx-bundle-identifier", "io.github.yt2mp3"]
    else:
        args += ["--onefile", "--console"]
        if IS_WIN and (splash := make_splash()):
            args += ["--splash", str(splash)]
    log("Running PyInstaller")
    subprocess.run(args, check=True)


def package():
    if IS_WIN:
        final = DIST / "YT2MP3-Windows.exe"
        final.unlink(missing_ok=True)
        (DIST / "YT2MP3.exe").rename(final)
    elif IS_MAC:
        app = DIST / "YT2MP3.app"
        plist_path = app / "Contents" / "Info.plist"
        plist = plistlib.loads(plist_path.read_bytes())
        plist["LSUIElement"] = True            # background app: no Dock icon, the UI is the browser tab
        plist["CFBundleDisplayName"] = "YT2MP3"
        plist["NSHumanReadableCopyright"] = "Download only content you have the rights to."
        plist_path.write_bytes(plistlib.dumps(plist))
        # Editing Info.plist breaks the signature: re-sign ad hoc (required on Apple Silicon).
        subprocess.run(["codesign", "--force", "--deep", "--sign", "-", str(app)], check=True)
        arch = "AppleSilicon" if platform.machine() == "arm64" else "Intel"
        final = DIST / f"YT2MP3-macOS-{arch}.zip"
        final.unlink(missing_ok=True)
        subprocess.run(["ditto", "-c", "-k", "--keepParent", str(app), str(final)], check=True)
    else:
        final = DIST / "YT2MP3-Linux"
        final.unlink(missing_ok=True)
        (DIST / "YT2MP3").rename(final)
    log(f"Built {final} ({final.stat().st_size / 1e6:.0f} MB)")
    if gh_out := os.environ.get("GITHUB_OUTPUT"):
        with open(gh_out, "a") as f:
            f.write(f"artifact={final}\n")


def main():
    shutil.rmtree(BUILD, ignore_errors=True)
    BIN.mkdir(parents=True)
    DIST.mkdir(exist_ok=True)
    fetch_ffmpeg()
    fetch_deno()
    pyinstaller(make_icons())
    package()


if __name__ == "__main__":
    main()
