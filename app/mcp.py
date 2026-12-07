"""MCP server over stdio: Y2obi for agents.

The protocol is small enough to implement here rather than take a dependency
for it. The official Python SDK brings pydantic, anyio, httpx and starlette into
the onefile payload -- ~20 MB, on an exe whose whole design is "no external
services, no runtime downloads" -- to parse a handful of JSON-RPC methods. This
file is the same protocol, one line per message, on the standard library.

Transport rules that matter:

  * one JSON object per line, no Content-Length framing;
  * stdout carries protocol only, so `serve` takes it away from Python and
    points sys.stdout at stderr before anything else runs. A library that prints
    a warning would otherwise corrupt the stream and the client would see a
    parse error on the next message, with nothing on screen to explain it.

Jobs are asynchronous by design. A download or a transcription takes minutes,
and an MCP call that blocks for minutes reads as a hung server: the client
times out and the agent retries, starting a second job that the first one's
lock then rejects. So the job tools return a task id immediately and
y2obi_wait is the one that watches it, bounded so it always answers.
"""
import json
import os
import sys

from app.client import BusyError, EngineError, SignInError
from app.version import VERSION

SERVER_NAME = "y2obi"
# Newest first. The client's requested version is echoed when we know it, which
# is what the spec asks for; an unknown one gets our newest and the client
# decides whether it can talk to us.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")

WAIT_DEFAULT = 55
WAIT_MAX = 600

INSTRUCTIONS = """\
Y2obi is a Windows app that downloads YouTube video/audio and transcribes speech
offline, on the user's machine. You are talking to its headless MCP server; the
window is optional, so do not ask the user to open the app.

The user will speak naturally: "download this video", "just the audio",
"transcribe this", "what is in this video", "convert this file". You already have
the tools; never ask the user to name one. Map the request:
- metadata / is there audio: y2obi_analyze (use it first when given a link)
- video or audio: y2obi_download (mp4 for video, mp3 for audio/music)
- text only: y2obi_transcribe, or y2obi_download with format=txt
- both media and a transcript: y2obi_download, then y2obi_transcribe (two jobs)
- local file conversion: y2obi_convert
- model catalogue / download: y2obi_models
- settings: y2obi_config
- a failure you cannot explain: y2obi_diagnostics

Every job returns a task_id immediately and the work continues in the
background; call y2obi_wait with that id (default 55s, max 600). If it answers
done=false, call it again. Only one media job runs at a time: a second one is
rejected with busy_task_id, so wait or cancel first.

Paths are absolute Windows paths, in Downloads\\Y2obi unless the user configured
another folder. Return the path(s) to the user. For a transcript, read the .txt
to answer questions about its content, then summarise; do not paste a whole
hour-long transcript into the conversation.

The first transcription with a model downloads it once: small ~488 MB,
large-v3-turbo ~1.6 GB (the default). Say so when the wait will be long. If a
tool returns needs_cookies, ask the user to run `Y2obi.exe --signin` once and retry;
do not bring up signing in before a tool asks for it.

Y2obi has no search tool on purpose: find the video with your own tools and
bring the URL here.
"""


# ---------------------------------------------------------------------------
# tool catalogue
# ---------------------------------------------------------------------------

def _schema(**props):
    return {"type": "object", "properties": props, "additionalProperties": False}


TOOLS = [
    {
        "name": "y2obi_analyze",
        "description": (
            "Read a YouTube video's metadata without downloading it: title, "
            "channel, duration, available qualities, and whether the video has "
            "an audio track (a video without one cannot be transcribed). Also "
            "works for playlist and channel URLs, which come back with a list "
            "of videos."),
        "inputSchema": _schema(
            url={"type": "string", "description": "Video, playlist or channel URL."},
        ) | {"required": ["url"]},
    },
    {
        "name": "y2obi_download",
        "description": (
            "Start downloading a YouTube video. Use this for \"download this "
            "video\" or \"get the audio\". Returns a task_id at once; the download "
            "runs in the background. format=mp4 (video+audio), mp3 (audio only), "
            "webm (VP9), or txt (transcribe instead of downloading). For both a "
            "media file and a transcript, call this and then y2obi_transcribe. "
            "Optionally trim with clip_start/clip_end."),
        "inputSchema": _schema(
            url={"type": "string"},
            format={"type": "string", "enum": ["mp4", "mp3", "webm", "txt"],
                    "default": "mp4"},
            quality={"type": "string",
                     "enum": ["Best", "2160p", "1440p", "1080p", "720p",
                              "480p", "360p"],
                     "default": "Best"},
            clip_start={"type": "string",
                        "description": "Timecode: 90, 1:30 or 1:02:03. Blank means the start."},
            clip_end={"type": "string",
                      "description": "Timecode; blank means to the end."},
            model={"type": "string", "description": "Speech model when format=txt."},
            lang={"type": "string", "description": "ISO-639-1 code or auto."},
        ) | {"required": ["url"]},
    },
    {
        "name": "y2obi_transcribe",
        "description": (
            "Transcribe speech to text. Use this for \"transcribe this\" or "
            "\"give me the text\", from a YouTube URL or a local audio/video file "
            "already on disk. Writes .txt and .srt next to the output folder and "
            "returns a task_id. Runs offline with whisper; the first use of a "
            "model downloads it once."),
        "inputSchema": _schema(
            target={"type": "string",
                    "description": "A YouTube URL or an absolute path to a local file."},
            model={"type": "string",
                   "description": "tiny, base, small, medium, large-v3 or large-v3-turbo."},
            lang={"type": "string", "description": "ISO-639-1 code or auto."},
            clip_start={"type": "string"},
            clip_end={"type": "string"},
        ) | {"required": ["target"]},
    },
    {
        "name": "y2obi_convert",
        "description": (
            "Convert a local audio or video file to mp3, or to mp4 (optionally "
            "downscaling it). No network. Returns a task_id."),
        "inputSchema": _schema(
            path={"type": "string", "description": "Absolute path to the file."},
            format={"type": "string", "enum": ["mp3", "mp4"], "default": "mp3"},
            height={"type": "integer",
                    "description": "Target height in pixels for mp4 (e.g. 720)."},
        ) | {"required": ["path"]},
    },
    {
        "name": "y2obi_task",
        "description": (
            "One snapshot of a job: percent, status, whether it is done, and the "
            "output path once it is. Does not block."),
        "inputSchema": _schema(
            task_id={"type": "string"},
        ) | {"required": ["task_id"]},
    },
    {
        "name": "y2obi_wait",
        "description": (
            "Follow a job until it finishes, or until timeout_seconds passes "
            "(default 55, max 600). Returns the final snapshot, or the latest "
            "one with done=false if the timeout hit first -- in that case call "
            "again to keep waiting."),
        "inputSchema": _schema(
            task_id={"type": "string"},
            timeout_seconds={"type": "integer", "minimum": 1,
                             "maximum": WAIT_MAX, "default": WAIT_DEFAULT},
        ) | {"required": ["task_id"]},
    },
    {
        "name": "y2obi_cancel",
        "description": "Stop a running job. The partial output is deleted.",
        "inputSchema": _schema(
            task_id={"type": "string"},
        ) | {"required": ["task_id"]},
    },
    {
        "name": "y2obi_models",
        "description": (
            "The speech model catalogue: which are downloaded, their sizes, the "
            "default, and which backends (CPU/GPU) this build has. With "
            "download=<name> it fetches one and returns a task_id; with "
            "delete=<name> it frees the disk space."),
        "inputSchema": _schema(
            download={"type": "string"},
            delete={"type": "string"},
        ),
    },
    {
        "name": "y2obi_config",
        "description": (
            "Read the saved preferences (default model, language, processing "
            "device, timestamp interval, where files go). Pass `set` to change "
            "them, e.g. {\"model\": \"small\", \"lang\": \"es\"}. Supported keys: "
            "model, lang, device, ts_interval, srt, ts_ranges, connections, "
            "mp3_tags, also_transcribe."),
        "inputSchema": _schema(
            set={"type": "object",
                 "description": "Keys to change: model, lang, device, ts_interval, "
                                "srt, ts_ranges, connections, mp3_tags, also_transcribe."},
        ),
    },
    {
        "name": "y2obi_diagnostics",
        "description": (
            "Build facts and the tail of the log, scrubbed. Use this when a "
            "download or transcription failed for a reason the error message "
            "does not explain."),
        "inputSchema": _schema(),
    },
]

RESOURCES = [
    {
        "uri": "y2obi://diagnostics",
        "name": "diagnostics",
        "mimeType": "text/plain",
        "description": "Build facts and the last 120 log lines.",
    },
]


# ---------------------------------------------------------------------------
# tool implementations
# ---------------------------------------------------------------------------

def _text(body, is_error=False, structured=None):
    result = {"content": [{"type": "text", "text": body}]}
    if is_error:
        result["isError"] = True
    if structured is not None:
        result["structuredContent"] = structured
    return result


def _snapshot_line(snapshot):
    bits = [f"{float(snapshot.get('percent') or 0):.1f}%"]
    if snapshot.get("status"):
        bits.append(str(snapshot["status"]))
    if snapshot.get("rate"):
        bits.append(str(snapshot["rate"]))
    elif snapshot.get("speed"):
        bits.append(f"{float(snapshot['speed']) / 1048576:.1f} MB/s")
    if snapshot.get("eta"):
        bits.append(f"ETA {int(snapshot['eta'])}s")
    return "  ".join(bits)


def _started(task_id, what):
    return _text(
        f"{what} started (task {task_id}).\n"
        f'Call y2obi_wait {{"task_id": "{task_id}"}} to follow it.',
        structured={"task_id": task_id, "status": "started"})


def _describe_finish(snapshot):
    if snapshot.get("cancelled"):
        return _text("Cancelled. Partial output was removed.",
                     structured=snapshot)
    if snapshot.get("error"):
        body = f"Failed: {snapshot['error']}"
        if snapshot.get("needs_cookies"):
            body += ("\n\nYouTube wants a signed-in session. Ask the user to "
                     "run `Y2obi.exe --signin` (or Settings -> YouTube sign-in in "
                     "the app window), then retry.")
        return _text(body, is_error=True, structured=snapshot)
    lines = []
    if snapshot.get("local_path"):
        lines.append(f"Done: {snapshot['local_path']}")
    if snapshot.get("folder"):
        lines.append(f"Folder: {snapshot['folder']}")
    for extra in snapshot.get("extra_filenames") or ():
        lines.append(f"Also wrote: {extra}")
    if snapshot.get("downgrade"):
        lines.append(f"Note: {snapshot['downgrade']}")
    if not lines:
        lines.append("Done.")
    return _text("\n".join(lines), structured=snapshot)


def _call_analyze(engine, args):
    info = engine.analyze(args["url"])
    if info.get("kind") == "playlist":
        rows = [f"{e['index']}. {e['title']} ({e['id']})"
                for e in (info.get("entries") or [])[:50]]
        body = (f"Playlist: {info.get('title')} -- {info.get('count')} videos, "
                f"{info.get('duration')}\n" + "\n".join(rows))
        return _text(body, structured=info)
    lines = [
        f"Title: {info.get('title')}",
        f"Channel: {info.get('channel')}",
        f"Duration: {info.get('duration')}",
        f"Audio track: {'yes' if info.get('has_audio') else 'no'}",
    ]
    if info.get("qualities"):
        lines.append("Video qualities: " + ", ".join(str(q) for q in info["qualities"]))
    return _text("\n".join(lines), structured=info)


def _call_download(engine, args):
    fmt = args.get("format", "mp4")
    clip = (args.get("clip_start"), args.get("clip_end")) \
        if (args.get("clip_start") or args.get("clip_end")) else None
    task_id = engine.download(args["url"], fmt, args.get("quality", "Best"),
                              clip, args.get("model"), args.get("lang"))
    return _started(task_id, f"{fmt} download")


def _call_transcribe(engine, args):
    clip = (args.get("clip_start"), args.get("clip_end")) \
        if (args.get("clip_start") or args.get("clip_end")) else None
    task_id = engine.transcribe(args["target"], args.get("model"),
                                args.get("lang"), clip)
    return _started(task_id, "Transcription")


def _call_convert(engine, args):
    task_id = engine.convert(args["path"], args.get("format", "mp3"),
                             args.get("height"))
    return _started(task_id, "Conversion")


def _call_task(engine, args):
    snapshot = engine.progress(args["task_id"])
    return _text(_snapshot_line(snapshot), structured=snapshot)


def _call_wait(engine, args):
    timeout = args.get("timeout_seconds") or WAIT_DEFAULT
    timeout = max(1, min(int(timeout), WAIT_MAX))
    snapshot = engine.wait(args["task_id"], timeout=timeout)
    if snapshot.get("done"):
        return _describe_finish(snapshot)
    return _text(
        f"Still running after {timeout}s: {_snapshot_line(snapshot)}\n"
        "Call y2obi_wait again to keep following it.",
        structured=snapshot)


def _call_cancel(engine, args):
    engine.cancel(args["task_id"])
    return _text(f"Cancel requested for {args['task_id']}.",
                 structured={"task_id": args["task_id"], "cancelled": True})


def _call_models(engine, args):
    if args.get("download"):
        task = engine.download_model(args["download"])
        return _started(task["task_id"], f"Model {args['download']} download")
    if args.get("delete"):
        engine.delete_model(args["delete"])
        return _text(f"Deleted {args['delete']}.",
                     structured={"deleted": args["delete"]})
    info = engine.models()
    if not info.get("available"):
        return _text("This build has no speech engine, so transcription is "
                     "unavailable.", is_error=True, structured=info)
    lines = []
    for m in info.get("models", []):
        state = f"{m['disk_mb']} MB" if m.get("installed") else "not downloaded"
        if m.get("partial_mb"):
            state = f"{m['partial_mb']} MB partial"
        mark = " (default)" if m["name"] == info.get("default") else ""
        lines.append(f"- {m['name']}: {state}, {m.get('size_mb')} MB total{mark}")
    lines.append(f"Device: {info.get('device')}")
    lines.append("Backends: " + ", ".join(
        b["name"] for b in (info.get("backends") or [])))
    lines.append(f"Folder: {info.get('dir')}")
    return _text("\n".join(lines), structured=info)


def _call_config(engine, args):
    changes = args.get("set") or {}
    if changes:
        if not isinstance(changes, dict):
            return _text("`set` must be an object of key/value pairs.", is_error=True)
        engine.set_config(**changes)
    info = engine.config()
    body = "\n".join(f"{k}: {v}" for k, v in info.items())
    return _text(body, structured=info)


def _call_diagnostics(engine, args):
    return _text(engine.diagnostics())


HANDLERS = {
    "y2obi_analyze": _call_analyze,
    "y2obi_download": _call_download,
    "y2obi_transcribe": _call_transcribe,
    "y2obi_convert": _call_convert,
    "y2obi_task": _call_task,
    "y2obi_wait": _call_wait,
    "y2obi_cancel": _call_cancel,
    "y2obi_models": _call_models,
    "y2obi_config": _call_config,
    "y2obi_diagnostics": _call_diagnostics,
}


# ---------------------------------------------------------------------------
# JSON-RPC
# ---------------------------------------------------------------------------

def _error(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id,
            "error": {"code": code, "message": message}}


def _ok(msg_id, result):
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _negotiate(requested):
    return requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]


def handle(engine, message):
    """One JSON-RPC message in, one response out (or None for a notification)."""
    if not isinstance(message, dict):
        return _error(None, -32600, "Invalid Request")

    method = message.get("method")
    msg_id = message.get("id")
    params = message.get("params") or {}

    # A message without an id is a notification and must not be answered.
    # `notifications/initialized` is the one every client sends; anything else
    # is acknowledged by silence, which is what the spec asks for.
    if "id" not in message:
        return None

    if method == "initialize":
        return _ok(msg_id, {
            "protocolVersion": _negotiate(params.get("protocolVersion")),
            "capabilities": {"tools": {"listChanged": False},
                             "resources": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": VERSION},
            "instructions": INSTRUCTIONS,
        })

    if method == "ping":
        return _ok(msg_id, {})

    if method == "tools/list":
        return _ok(msg_id, {"tools": TOOLS})

    if method == "tools/call":
        name = params.get("name")
        handler = HANDLERS.get(name)
        if not handler:
            return _error(msg_id, -32602, f"Unknown tool: {name}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _error(msg_id, -32602, "arguments must be an object")
        return _ok(msg_id, _dispatch(handler, engine, arguments))

    if method == "resources/list":
        return _ok(msg_id, {"resources": RESOURCES})

    if method == "resources/read":
        uri = params.get("uri")
        if uri != "y2obi://diagnostics":
            return _error(msg_id, -32602, f"Unknown resource: {uri}")
        return _ok(msg_id, {"contents": [{"uri": uri, "mimeType": "text/plain",
                                          "text": engine.diagnostics()}]})

    return _error(msg_id, -32601, f"Method not found: {method}")


def _dispatch(handler, engine, arguments):
    """Run a tool, turning the engine's refusals into readable answers.

    isError is for the model, not for the protocol: a busy engine or an expired
    session is something the agent can act on, and a JSON-RPC error would only
    tell it that something went wrong.
    """
    try:
        return handler(engine, arguments)
    except BusyError as e:
        body = f"Busy: {e}"
        if e.busy_task_id:
            body += (f"\nAnother job is running (task {e.busy_task_id}). Call "
                     f'y2obi_wait {{"task_id": "{e.busy_task_id}"}} or '
                     f'y2obi_cancel {{"task_id": "{e.busy_task_id}"}} first.')
        return _text(body, is_error=True)
    except SignInError as e:
        body = f"YouTube wants a signed-in session: {e}"
        for b in e.browsers:
            body += f"\n- {b.get('name')}: {b.get('note')}"
        body += "\nAsk the user to run `Y2obi.exe --signin`, then retry."
        return _text(body, is_error=True)
    except EngineError as e:
        return _text(f"Error: {e}", is_error=True)
    except KeyError as e:
        return _text(f"Missing argument: {e}", is_error=True)
    except Exception as e:  # noqa: BLE001 -- a tool must never kill the server
        return _text(f"Unexpected error: {type(e).__name__}: {e}", is_error=True)


# ---------------------------------------------------------------------------
# transport
# ---------------------------------------------------------------------------

def serve(engine, stdin=None, stdout=None):
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    if stdin is None or stdout is None:
        # No pipes and no console: there is no way to speak the protocol, and
        # pretending otherwise would hang the client instead of failing it.
        if sys.stderr is not None:
            sys.stderr.write("y2obi mcp: stdin/stdout are not available\n")
        return 1

    channel = stdout
    # Take stdout away from Python so a stray print cannot land in the middle
    # of a response. This is the whole reason the protocol survives contact
    # with third-party libraries.
    if stdout is sys.stdout:
        sys.stdout = sys.stderr if sys.stderr is not None else open(os.devnull, "w")

    def send(obj):
        channel.write(json.dumps(obj, ensure_ascii=False) + "\n")
        channel.flush()

    while True:
        line = stdin.readline()
        if not line:
            return 0
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            send(_error(None, -32700, "Parse error"))
            continue
        if isinstance(message, list):
            # The 2025-06-18 revision dropped batches; answering them as a
            # batch is still the kind thing to do for older clients.
            replies = [r for r in (handle(engine, m) for m in message) if r]
            if replies:
                send(replies)
            continue
        response = handle(engine, message)
        if response is not None:
            send(response)
