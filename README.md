<p align="center">
  <img src="docs/assets/logo.svg" width="76" alt="Y2obi">
</p>

<h1 align="center">Y2obi</h1>

<p align="center">
  <strong>YouTube downloads and offline transcripts, on your Windows machine.</strong><br>
  Paste a link. Pick a format. Done. No account, no cloud, no installer.
</p>

<p align="center">
  <a href="https://github.com/DesvoSoft/Y2obi/releases/latest"><img src="https://img.shields.io/github/v/release/DesvoSoft/Y2obi?style=flat-square&color=2cdd9c" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-0078D4?style=flat-square&logo=windows" alt="Windows 10/11">
  <img src="https://img.shields.io/badge/license-MIT-green?style=flat-square" alt="MIT">
  <a href="https://github.com/DesvoSoft/Y2obi/releases"><img src="https://img.shields.io/github/downloads/DesvoSoft/Y2obi/total?style=flat-square&color=2cdd9c" alt="Downloads"></a>
</p>

<p align="center">
  <a href="#download">Download</a> ·
  <a href="#features">Features</a> ·
  <a href="#screenshots">Screenshots</a> ·
  <a href="#for-agents">For agents</a> ·
  <a href="#build">Build</a>
</p>

<p align="center">
  <img src="docs/screenshots/hero-dark.png" alt="Y2obi downloading a video, with the window tinted to the job's colour" width="880">
</p>
<p align="center"><sub>One job, one atmosphere: the current flows for downloads, radar rings for analysis, voice bars for transcription.</sub></p>

<p align="center">
  <img src="docs/screenshots/motion.gif" alt="The reactive background in motion during a download" width="600">
</p>
<p align="center"><sub>Motion preview: the current keeps flowing while the job runs.</sub></p>

---

## Download

**[→ Latest release](https://github.com/DesvoSoft/Y2obi/releases/latest)**

1. Download `Y2obi-win.zip` and extract `Y2obi.exe` anywhere.
2. Run it. No installer, no admin rights.
3. Paste a link, pick MP4 / MP3 / WebM / TXT, click Download.

No YouTube account is needed for normal videos. If one is age-restricted or
throttled, the error box offers a one-time sign-in and retries.

The release also contains the raw `Y2obi.exe` and its `Y2obi.exe.sha256` if you
prefer not to use the zip.

> **SmartScreen warning?** Y2obi is unsigned, so Windows may warn about a new
> publisher. [Why it happens and what to click →](docs/TROUBLESHOOTING.md#windows-protected-your-pc)

---

## Features

**Download**
- MP4 or WebM up to 4K; MP3 at 320 kbps with title, artist and cover art
- Queue several links, pause, retry a failure, clear the finished ones
- Whole playlists and channels, search inside the app, and trim a clip
- More connections (1 / 4 / 8) when your link can take it

**Transcribe**
- Any video or audio to `.txt` and `.srt`, fully offline with whisper.cpp
- GPU through Vulkan when available, CPU fallback otherwise
- Six models, 75 MB to 3 GB; `large-v3-turbo` is the default, `small` the fast one
- "Also save a transcript" does the download and the transcript in one job

**Keep**
- History of everything you made: open, reveal, re-download, remove, or jump to the downloads folder
- Local files: transcribe, convert to MP3, or convert to MP4 with a downscale
- Checks GitHub once a day; a verified update is one restart away
- A living backdrop: currents for downloads, radar for analysis, voice bars for transcription, with reduced motion respected
- One `.exe`, three colour families, light or dark, no telemetry

---

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/light-downloading.png" alt="Y2obi light theme during a download" width="100%"></td>
    <td width="50%"><img src="docs/screenshots/settings-light.png" alt="Settings panel with themes, GPU, connections and MP3 tags" width="100%"></td>
  </tr>
  <tr>
    <td><sub><strong>Light theme.</strong> The same job, in the same colour, on a bright sheet.</sub></td>
    <td><sub><strong>Settings.</strong> Themes, GPU, connections, MP3 tags and speech models.</sub></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/queue.png" alt="The download queue with one running and one queued item" width="100%"></td>
    <td><img src="docs/screenshots/history.png" alt="History panel with completed downloads and transcripts" width="100%"></td>
  </tr>
  <tr>
    <td><sub><strong>Queue.</strong> One at a time, with cancel, pause, retry and remove.</sub></td>
    <td><sub><strong>History.</strong> The file is still there after the job is gone.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/screenshots/transcribing-dark.png" alt="Y2obi transcribing with the scene shifted to blue and a live voice field" width="880">
</p>
<p align="center"><sub>Transcribing shifts the whole scene to blue and gives it a live voice field. Downloading is green; a failure is red.</sub></p>

---

## For agents

Y2obi is a window, a CLI and an MCP server. The MCP server is **headless**: it
starts no window and works with the app closed.

For **opencode**, one command:

```powershell
opencode mcp add y2obi -- "C:\path\to\Y2obi.exe" mcp
# add --global to use it in every project
```

Claude Desktop, Cursor and other hosts can use the usual `mcpServers` entry:

```json
{
  "mcpServers": {
    "y2obi": {
      "command": "C:\\path\\to\\Y2obi.exe",
      "args": ["mcp"]
    }
  }
}
```

Then ask normally. You do **not** need to name a tool, a format or a cookie:

> Bájate este video en MP3 y pásalo a texto: https://youtu.be/...

> Transcribí esta reunión: C:\Users\me\Downloads\meeting.mkv

> ¿Qué es este video? https://youtu.be/...

The server publishes its instructions at `initialize`, the repo ships
[`SKILL.md`](SKILL.md), and the tools describe themselves. Jobs return a task
id and `y2obi_wait` follows them; the other tools are `y2obi_analyze`,
`y2obi_download`, `y2obi_transcribe`, `y2obi_convert`, `y2obi_task`,
`y2obi_cancel`, `y2obi_models`, `y2obi_config` and `y2obi_diagnostics`.

The same work is one command away:

```powershell
Y2obi.exe analyze "https://youtu.be/..." --json
Y2obi.exe download "https://youtu.be/..." -f mp3 --json
Y2obi.exe transcribe "https://youtu.be/..." -m small --json
```

JSON goes to stdout, progress to stderr, and no window opens. Details and exit
codes: [`docs/CLI.md`](docs/CLI.md).

---

## Private by default

Everything runs on your machine. The YouTube request and, if you ever connect
one, the session cookie go only to YouTube. There is no telemetry and no account.

| What | Where |
|---|---|
| Downloads and transcripts | `%USERPROFILE%\Downloads\Y2obi\` |
| Settings, history, models | `%APPDATA%\Y2obi\` |
| Window profile and logs | `%LOCALAPPDATA%\Y2obi\` |

[What each file is, and how to remove it →](docs/TROUBLESHOOTING.md#what-it-leaves-on-disk)

---

## Build

Y2obi is Python 3.10+ and ships as a PyInstaller onefile build.

```powershell
run.bat                                  # source run: creates .venv, installs, launches
pyinstaller build.spec                   # dist/Y2obi.exe
python -m unittest discover tests        # 455 tests, stdlib only
```

`core/ffmpeg.exe`, `core/whisper/` and `core/deno/deno.exe` are bundled, not
downloaded at runtime. The exact files, hashes, release workflow and QA gates are
in [`docs/BUILD.md`](docs/BUILD.md).

---

## Troubleshooting

- **Windows protected your PC / browser warning**: unsigned app, new hash.
  [Read this first](docs/TROUBLESHOOTING.md#windows-protected-your-pc).
- **YouTube asks you to sign in**: only for age-restricted, private or throttled
  videos. Y2obi says so in the error box and retries after you connect once. Most
  videos, including the ones in the screenshots, need nothing.
- **Something failed**: Settings → Storage → Diagnostic log → **Copy** puts the
  version, bundled binaries and the last log lines on your clipboard.

More in [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md).

---

<p align="center">
  <sub>Python · Flask · yt-dlp · FFmpeg · whisper.cpp · pywebview</sub><br>
  <sub>MIT licensed. If Y2obi saves you time, a ⭐ helps.</sub>
</p>
