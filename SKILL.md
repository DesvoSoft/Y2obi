---
name: y2obi
description: Download YouTube video or audio and transcribe speech offline on Windows with Y2obi. Use when the user asks to download a video or link, extract MP3/MP4, transcribe a video or audio file, get a transcript, or convert local media on this machine.
---

# Y2obi for agents

Y2obi is a Windows desktop app that downloads YouTube video/audio and
transcribes speech offline. It ships as one `.exe` with no installer and no
runtime downloads. It has three faces: the window (optional), a CLI
(`Y2obi.exe <verb>`) and an MCP server (`Y2obi.exe mcp`). For agent work use the
CLI or MCP; neither opens a window.

## If the user just gave you this repository

1. Check that the machine is Windows. There is no macOS/Linux build.
2. Prefer the latest release: download `Y2obi-win.zip` from
   <https://github.com/DesvoSoft/Y2obi/releases/latest> and extract
   `Y2obi.exe` anywhere. The bundled ffmpeg, whisper and deno are inside the
   exe; there is no `core/` folder to place beside it. The release also ships
   `Y2obi.exe.sha256` for verification.
3. From source: `pip install -r requirements.txt`, then `python main.py doctor`
   to see what resolved. FFmpeg downloads itself on first use when running from
   source. `run.bat` is the GUI launcher; do not use it for headless work.
4. Do not open the GUI to do the work. The CLI and MCP are headless.

## Connect the agent (MCP)

For **opencode**, one command:

```powershell
opencode mcp add y2obi -- "C:\path\to\Y2obi.exe" mcp
# add --global to make it available in every project
```

Tools appear after the host reloads/restarts the session. For Claude Desktop,
Cursor, or any host that reads `mcpServers`, use:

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

For a shared engine between agents and terminals, run `Y2obi.exe serve` once;
CLI commands and `Y2obi.exe mcp` attach to `%APPDATA%\Y2obi\session.json` and
share the one-job lock. The GUI starts its own engine; it is separate.

If MCP cannot be registered in this session, use the CLI directly. Each command
writes JSON to stdout and progress to stderr:

```powershell
Y2obi.exe analyze "https://youtu.be/..." --json
Y2obi.exe download "https://youtu.be/..." -f mp3 --json
Y2obi.exe transcribe "https://youtu.be/..." -m small --json
Y2obi.exe convert "C:\path\meeting.mkv" -f mp3 --json
```

Launch the exe with captured handles (`subprocess.run(capture_output=True)` or
`Start-Process -Wait`); a windowed exe returns the shell prompt immediately.

## What the user says -> what you do

| The user says | Do this |
|---|---|
| "download this video" / "bajate este video" | `y2obi_analyze` first, then `y2obi_download` with `format=mp4`, then `y2obi_wait` |
| "just the audio" / "en MP3" / "solo el audio" | `y2obi_download` with `format=mp3` |
| "transcribe this" / "pasalo a texto" / "give me the text" | `y2obi_transcribe`, then `y2obi_wait` |
| "download it and transcribe it" | download first, wait, then transcribe and wait. Two jobs; one-call mode is planned for 1.9 |
| "what is this video?" / "does it have audio?" | `y2obi_analyze` |
| "convert this local file" | `y2obi_convert` |
| "which models are there?" / first transcript | `y2obi_models`; `small` is ~488 MB, the default `large-v3-turbo` is ~1.6 GB |
| "it failed" / a tool returned an unexplained error | `y2obi_diagnostics` |

Never ask the user to name a tool or to read this file. The MCP server returns
these instructions at `initialize`, and every tool has a self-describing schema.

## Rules

- Every job returns a `task_id` immediately. Call `y2obi_wait` with it: default
  55 s, max 600 s. If it answers `done=false`, call it again.
- Only one media job runs at a time per engine. A second returns
  `busy_task_id`; wait for it or cancel it first.
- Return absolute Windows paths to the user. Files land in
  `Downloads\Y2obi` unless the user configured another folder.
- To answer questions about a transcript, read the `.txt`; do not paste a whole
  hour-long transcript into the conversation.
- Only bring up signing in when a tool returns `needs_cookies`. Then ask the
  user to run `Y2obi.exe --signin` once and retry. Do not ask preemptively.
- There is no search tool on purpose. Find the video with your own tools and
  pass the URL.
- The first transcription with a model downloads it once and can take minutes.
  Tell the user before starting a long wait.
- Everything runs locally; the YouTube request and cookies go only to YouTube.

## Model choice

For a first headless run, pass `-m small`: it is fast and does not download
1.6 GB. The app's own default is `large-v3-turbo`; use it when the user wants
the best accuracy and does not mind the wait. `y2obi_models` lists what is
already downloaded, and `y2obi_models` with `download=<name>` fetches one ahead
of time.
