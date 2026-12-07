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

## Quick start

Requirements: Python 3.10+ and FFmpeg (`apt install ffmpeg`, `brew install ffmpeg` or `winget install ffmpeg`).

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python app.py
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
| `YT2MP3_MAX_CONCURRENT` | `2` | Conversions that run at the same time |
| `YT2MP3_MAX_PLAYLIST_ITEMS` | `100` | Upper limit on playlist tracks |
| `YT2MP3_FILE_TTL` | `3600` | Seconds a finished file is kept |
| `YT2MP3_DATA_DIR` | `./data` | Working files and uploaded cookies |
| `YT2MP3_COOKIES_FILE` | `$DATA_DIR/cookies.txt` | Path of a Netscape cookies.txt |
| `YT2MP3_ALLOW_ANY_SITE` | off | Set to `1` to accept links from every site yt-dlp supports, not just YouTube |

## Troubleshooting

* **"Sign in to confirm you're not a bot"**: YouTube blocks many server and VPN IP addresses.
  Export `cookies.txt` from a browser that is signed in to YouTube and upload it in ⚙️ Settings.
* **Conversion fails on videos that used to work**: YouTube changes often. Update yt-dlp with
  `pip install -U yt-dlp`.
* **About "320 kbps"**: YouTube's own audio is about 128–160 kbps Opus/AAC. Encoding it at 320 kbps
  adds as little extra loss as possible, but it cannot add detail that isn't in the source.
  VBR V0 sounds the same and gives smaller files.

## Development

```bash
pip install pytest
python -m pytest
```

The end-to-end tests run the real yt-dlp + FFmpeg pipeline on a generated audio file served locally,
so they don't need access to YouTube.

## API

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
