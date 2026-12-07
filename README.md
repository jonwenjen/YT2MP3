# YT2MP3

A small self-hosted web app: paste a YouTube link, get a high-quality MP3 (up to 320 kbps)
with tags, chapters and cover art embedded. It uses [yt-dlp](https://github.com/yt-dlp/yt-dlp)
and FFmpeg behind a single HTML page.

## Features

| Feature | Notes | Inspired by |
|---|---|---|
| **High-quality MP3** | 320 kbps CBR (default), LAME VBR V0, 256, 192 or 128 kbps | [ytaudio-converter](https://github.com/AlMonther9/ytaudio-converter) |
| **Preview before converting** | Thumbnail, title, channel, duration, chapter count, playlist track list | ytaudio-converter |
| **Cover art** | Video thumbnail embedded as JPEG album art | — |
| **ID3 tags + chapters** | Title, artist and album filled in automatically and editable before converting; YouTube chapters kept | [podcast-downloader](https://github.com/GerardWu100/podcast-downloader) |
| **Trim** | Keep only `start`–`end` (e.g. `0:15`–`3:42`), cut without re-encoding | — |
| **Remove non-music parts** | SponsorBlock cuts sponsors, intros/outros, self-promo and non-music segments | podcast-downloader |
| **Split by chapters** | One MP3 per chapter, delivered as a ZIP | [MeTube](https://github.com/alexta69/metube) |
| **Playlists → ZIP** | Whole playlist with a max-tracks limit | [Ripcord](https://github.com/Dany0443/Ripcord), MeTube |
| **Queue + live progress** | Several conversions at once (concurrency limit), speed/ETA, cancel, auto-download when ready | MeTube, Ripcord |
| **Batch input** | Paste several links, one per line | — |
| **Cookies upload** | Fixes "Sign in to confirm you're not a bot" and age-restricted videos | MeTube, podcast-downloader |
| **Bookmarklet** | One click on a YouTube page opens it in YT2MP3 (`/?url=…`) | MeTube, [gropple](https://github.com/tardisx/gropple) |
| **History, dark mode** | History is stored in your browser; theme follows the system | — |
| **Auto-cleanup** | Finished files are deleted from the server after 1 hour | — |

## Download (no Python needed)

Get the newest version from the **[Releases page](https://github.com/jonwenjen/YT2MP3/releases/latest)**:

| Your computer | File |
|---|---|
| Windows 10/11 | [YT2MP3-Windows.exe](https://github.com/jonwenjen/YT2MP3/releases/latest/download/YT2MP3-Windows.exe) |
| Mac with Apple Silicon (M1 and newer) | [YT2MP3-macOS-AppleSilicon.zip](https://github.com/jonwenjen/YT2MP3/releases/latest/download/YT2MP3-macOS-AppleSilicon.zip) |
| Mac with Intel | [YT2MP3-macOS-Intel.zip](https://github.com/jonwenjen/YT2MP3/releases/latest/download/YT2MP3-macOS-Intel.zip) |

Double-click it and YT2MP3 opens in your browser. FFmpeg and Deno are built in, so nothing else needs to be installed.

* **Windows:** a small black window shows that YT2MP3 is running. Close it to quit.
  On first start, if "Windows protected your PC" appears, click **More info → Run anyway**.
  Each start takes 10–30 seconds while the app unpacks itself; a "Starting…" window shows meanwhile.
* **Mac:** unzip, drag **YT2MP3** into Applications and open it. It runs in the background with no Dock icon,
  so quit it from ⚙️ Settings → **Quit YT2MP3 now**. It also quits by itself 15 minutes after you close the tab.
  On first start, if macOS says the app "cannot be opened" or "could not be verified", go to
  **System Settings → Privacy & Security**, scroll down and click **Open Anyway**.
  (These warnings appear because the app is not signed with a paid Apple/Microsoft developer certificate.)

The apps are rebuilt every week with the newest yt-dlp, because YouTube changes often.
If downloads start failing, download the latest version again.

## Run from source (Python)

Requirements: Python 3.10+ and FFmpeg (`apt install ffmpeg`, `brew install ffmpeg` or `winget install ffmpeg`).

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt    # includes yt-dlp's YouTube solver and the Deno runtime
python app.py                      # add --desktop to open the browser automatically
```

Open <http://127.0.0.1:8000>.

### Docker

```bash
docker build -t yt2mp3 .
docker run -p 8000:8000 -v yt2mp3-data:/data yt2mp3
```

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `HOST` / `PORT` | `127.0.0.1` / `8000` | Listen address. Use `0.0.0.0` to allow other devices on your network. |
| `YT2MP3_NO_BROWSER` | off | Desktop mode: don't open the browser automatically |
| `YT2MP3_MAX_CONCURRENT` | `2` | Conversions that run at the same time |
| `YT2MP3_MAX_PLAYLIST_ITEMS` | `100` | Upper limit on playlist tracks |
| `YT2MP3_FILE_TTL` | `3600` | Seconds a finished file is kept |
| `YT2MP3_DATA_DIR` | `./data` (desktop app: your user app-data folder) | Working files and uploaded cookies |
| `YT2MP3_COOKIES_FILE` | `$DATA_DIR/cookies.txt` | Path of a Netscape cookies.txt |
| `YT2MP3_ALLOW_ANY_SITE` | off | Set to `1` to accept links from every site yt-dlp supports, not just YouTube |

## Troubleshooting

* **"Sign in to confirm you're not a bot"**: YouTube blocks many server and VPN IP addresses.
  Export `cookies.txt` from a browser that is signed in to YouTube and upload it in ⚙️ Settings.
* **Conversion fails on videos that used to work**: YouTube changes often. Download the newest app
  version, or if you run from source, run `pip install -U -r requirements.txt`.
* **"No JavaScript runtime" warning (running from source)**: yt-dlp needs Deno (or Node/Bun) to solve
  YouTube's download challenges. `pip install -r requirements.txt` installs Deno automatically.
* **About "320 kbps"**: YouTube's own audio is about 128–160 kbps Opus/AAC. Encoding it at 320 kbps
  adds as little extra loss as possible, but it cannot add detail that isn't in the source.
  VBR V0 sounds the same and gives smaller files.

## Development

```bash
pip install pytest
python -m pytest
```

Build the desktop app for the computer you're on (downloads FFmpeg, bundles Deno, runs PyInstaller),
then check it with a real conversion:

```bash
pip install pyinstaller pillow
python packaging/build.py          # output in dist/
python packaging/smoke_test.py
```

GitHub Actions (`.github/workflows/build.yml`) builds Windows, Apple Silicon and Intel Mac versions
on every change to `main` and every week, smoke-tests each one, and publishes them as a Release.

The end-to-end tests run the real yt-dlp + FFmpeg pipeline on a generated audio file served locally,
so they don't need access to YouTube.

## API

POST and DELETE requests must send the header `X-YT2MP3: 1`. This stops other websites from controlling your local copy.

| Method | Path | Body / result |
|---|---|---|
| `POST` | `/api/info` | `{url, playlist?}` → video or playlist metadata |
| `POST` | `/api/jobs` | `{url, quality, playlist?, limit?, trim_start?, trim_end?, sponsorblock?, embed_thumbnail?, split_chapters?, custom_tags?, title?, artist?, album?}` → job |
| `GET` | `/api/jobs?ids=a,b` | Job status and progress |
| `GET` | `/api/jobs/<id>/file` | Download the MP3 or ZIP |
| `DELETE` | `/api/jobs/<id>` | Cancel or remove a job |
| `POST`/`DELETE` | `/api/cookies` | Upload or remove cookies.txt |

## Legal

Only download content you own or have permission to use, and respect YouTube's Terms of Service
and your local copyright law.
