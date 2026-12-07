# CLI and MCP

The same engine behind the window is available to a terminal and to AI agents.
Both are callers of the local API, not a second implementation.

## Terminal

```powershell
Y2obi analyze "https://youtu.be/..." --json
Y2obi download "https://youtu.be/..." -f mp4 -q 1080p
Y2obi download "https://youtu.be/..." -f mp3
Y2obi transcribe "https://youtu.be/..." -m small -l es
Y2obi transcribe .\meeting.mkv
Y2obi convert .\video.mkv -f mp4 --height 720
Y2obi playlist "https://youtube.com/playlist?list=..." --transcribe --ids 1,3,5
Y2obi status <task_id> --wait
Y2obi cancel <task_id>
Y2obi models --download small
Y2obi config --set model=small --set lang=es
Y2obi doctor
```

`--json` puts the result on stdout and progress on stderr, so this works while
the job is running:

```powershell
Y2obi download "https://youtu.be/..." -f mp3 --json | ConvertFrom-Json
```

Exit codes are a contract:

| Code | Meaning |
|---|---|
| 0 | ok |
| 1 | error |
| 2 | usage |
| 3 | busy: another job owns the engine |
| 4 | YouTube wants a signed-in session |
| 130 | cancelled (Ctrl+C cancels the job) |

`--no-wait` prints the task id and returns. `--session-file` attaches to a
specific engine; `--url` / `--token` do the same over HTTP.

### The windowed-exe quirk

`Y2obi.exe` is built as a GUI subsystem so the window has no console. cmd and
PowerShell therefore do not wait for it: the prompt comes back immediately and
a `>` redirect can lose the output. When a script needs stdout or the exit code,
launch it with explicit handles:

```python
subprocess.run([exe, "download", url, "-f", "mp3", "--json"],
               capture_output=True, text=True)
```

or `Start-Process -Wait -RedirectStandardOutput`. MCP is a pipe conversation
and is unaffected.

## MCP

`Y2obi.exe mcp` is a headless MCP server over stdio. It starts no window, no
splash and no WebView2.

For **opencode**:

```powershell
opencode mcp add y2obi -- "C:\path\to\Y2obi.exe" mcp
# add --global to make it available in every project
```

For Claude Desktop, Cursor or any host using `mcpServers`:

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

Tools:

| Tool | Use it for |
|---|---|
| `y2obi_analyze` | metadata, available qualities, whether there is audio |
| `y2obi_download` | download MP4/WebM/MP3, or `format=txt` for text only |
| `y2obi_transcribe` | text from a YouTube URL or a local media file |
| `y2obi_convert` | local file to MP3/MP4 |
| `y2obi_wait` | follow a job; 55 s default, 600 s max |
| `y2obi_task` | one non-blocking snapshot |
| `y2obi_cancel` | stop a job |
| `y2obi_models` | list, download or delete speech models |
| `y2obi_config` | read or change saved preferences |
| `y2obi_diagnostics` | build facts and the scrubbed log tail |

Jobs return a `task_id` immediately. A blocking call would read as a hung
server, so the agent follows with `y2obi_wait` and repeats if it answers
`done=false`. Only one media job runs per engine; a second returns
`busy_task_id`.

The user does not need to name tools. The server publishes instructions at
`initialize` and the repo ships [`SKILL.md`](../SKILL.md), so:

> Bajate este video en MP3 y pasalo a texto: https://youtu.be/...

is enough. There is no search tool on purpose: the agent finds the URL with its
own tools. Signing in is only requested when a tool returns `needs_cookies`, and
then the user runs `Y2obi.exe --signin` once.

The first transcription with a model downloads it once: `small` is ~488 MB,
`large-v3-turbo` ~1.6 GB. `y2obi_models` shows what is already on disk.

## One engine, several faces

`Y2obi serve` runs a headless engine and leaves `{port, token}` in
`%APPDATA%\Y2obi\session.json`. CLI commands and a subsequent `Y2obi mcp`
attach to it and share the one-job lock:

```powershell
Y2obi serve                 # terminal 1
Y2obi status <task_id> --wait
opencode                    # its y2obi MCP server attaches too
```

Without a session file, a one-shot command starts its own temporary engine and
exits. The GUI starts its own engine as well, so `serve` + MCP is the shared
path for agents and terminals.

## Config keys

`Y2obi config --set key=value`, or the `y2obi_config` tool:

| Key | Values |
|---|---|
| `model` | `tiny`, `base`, `small`, `medium`, `large-v3`, `large-v3-turbo` |
| `lang` | `auto` or an ISO-639-1 code |
| `device` | `cpu` or `gpu` (GPU only when the build has a backend) |
| `ts_interval` | `0`, `30`, `60`, `120`, `300`, `600` seconds |
| `srt` | `true` / `false` |
| `ts_ranges` | `true` / `false` |
| `connections` | `1`, `4` or `8` |
| `mp3_tags` | `true` / `false` |
| `also_transcribe` | `true` / `false` (saved default for the window) |
