"""Y2obi from a terminal, and from an agent.

Every command here is a thin layer over app/server.py's routes through
app/client.py. Nothing reimplements a download, a conversion or a transcription:
those exist once, in the routes the window already drives, and the CLI is the
second caller rather than the second implementation.

Two output streams, on purpose:

    stdout   the product -- a path, a JSON document, a table
    stderr   progress, warnings, the "waiting..." chatter

That split is what makes `Y2obi download URL --json | jq .path` work while a
progress bar is still drawing, and it is why the reporter writes to stderr even
when it looks like decoration.

Exit codes are a contract too:

    0  ok            3  another job owns the machine (409)
    1  error         4  YouTube wants a signed-in session
    2  usage         130 cancelled (Ctrl+C or cancel)
"""
import argparse
import json
import os
import sys
import time

from app.client import (BusyError, Engine, EngineError, SignInError,
                        desktop_dir, parse_clip_arg, silence_server_noise)

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_BUSY = 3
EXIT_SIGNIN = 4
EXIT_CANCELLED = 130

# Kept here rather than imported from app.downloader, because importing that
# pulls in yt-dlp and every verb -- `doctor` included -- would pay ~300 ms for a
# list it does not use. tests/test_cli.py asserts this equals QUALITY_MAP's keys,
# so the two cannot drift apart silently.
QUALITIES = ("Best", "2160p", "1440p", "1080p", "720p", "480p", "360p")


# ---------------------------------------------------------------------------
# terminal plumbing
# ---------------------------------------------------------------------------

def attach_parent_console():
    """Give a windowed build the streams a CLI needs.

    dist/Y2obi.exe is built with console=False, so Windows hands it no console
    and PyInstaller leaves sys.stdout and sys.stderr as None. That is fine for
    the window and fatal for `Y2obi download ...`: the command would run and
    report nothing.

    Three cases, and the order between them is the whole point:

      a pipe                 -- launched by an MCP client, or by
                                `subprocess.run(capture_output=True)`. The parent
                                passed real handles, so GetFileType says
                                FILE_TYPE_PIPE and that wins over everything. It
                                has to be checked first: when the launcher also
                                owns a console, AttachConsole would succeed and
                                send the protocol into that console instead of
                                the pipe, and the client would see silence.

      a console              -- launched from cmd or PowerShell. AttachConsole(-1)
                                gets the parent's console, and CONOUT$ is how a
                                GUI-subsystem process writes to it.

      neither                -- /dev/null, so a stray print cannot raise.

    Anything unexpected leaves the stream alone: a CLI that cannot print is a
    bad CLI, but one that crashes while trying is worse.
    """
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return
    if sys.stdout is not None and sys.stderr is not None:
        return

    FILE_TYPE_PIPE = 3

    def _inherited(handle):
        """The inherited handle, if the parent gave us a pipe or a file."""
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.GetStdHandle(handle)
        if not h or h == -1:  # INVALID_HANDLE_VALUE
            return None
        kind = k32.GetFileType(h)
        if kind not in (FILE_TYPE_PIPE, 1):  # 1 == FILE_TYPE_DISK
            return None
        return h

    def _bind(name, handle):
        try:
            import msvcrt
            fd = msvcrt.open_osfhandle(handle, os.O_WRONLY)
            setattr(sys, name, open(fd, "w", encoding="utf-8", errors="replace",
                                    buffering=1))
            return True
        except Exception:
            return False

    for name, handle in (("stdout", -11), ("stderr", -12)):  # STD_*_HANDLE
        if getattr(sys, name) is not None:
            continue
        try:
            h = _inherited(handle)
        except Exception:
            h = None
        if h and _bind(name, h):
            continue
        try:
            import ctypes
            ctypes.windll.kernel32.AttachConsole(-1)  # ATTACH_PARENT_PROCESS
            setattr(sys, name, open("CONOUT$", "w", encoding="utf-8",
                                    errors="replace", buffering=1))
            continue
        except Exception:
            pass
        try:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
        except Exception:
            pass


def _utf8(stream):
    """cp1252 mangles anything that is not Latin-1, and titles are not."""
    try:
        stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    return stream


def out(text=""):
    if sys.stdout is not None:
        sys.stdout.write(str(text) + "\n")
        sys.stdout.flush()


def err(text=""):
    if sys.stderr is not None:
        sys.stderr.write(str(text) + "\n")
        sys.stderr.flush()


def _hms(seconds):
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _mb(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return ""


def _progress_line(snapshot):
    bits = [f"{float(snapshot.get('percent') or 0):5.1f}%"]
    if snapshot.get("rate"):
        # ffmpeg's own speed= figure. Bytes/s says nothing useful about a
        # conversion, which is why the server sends both.
        bits.append(str(snapshot["rate"]))
    elif snapshot.get("speed"):
        bits.append(_mb(snapshot["speed"]) + "/s")
    if snapshot.get("eta"):
        bits.append("ETA " + _hms(snapshot["eta"]))
    status = str(snapshot.get("status") or "").strip()
    if status:
        bits.append(status[:52])
    return "  ".join(b for b in bits if b)


class Reporter:
    """Progress on stderr, one redrawn line, only when someone is watching.

    A pipe is not a terminal: writing carriage returns into a log or an agent's
    buffer turns one job into thousands of lines that all say the same thing. So
    a non-tty gets nothing until the job is over.
    """

    WIDTH = 78

    def __init__(self, stream=None):
        self._stream = stream or sys.stderr
        self._live = bool(getattr(self._stream, "isatty", lambda: False)())
        self._last = 0.0
        self._drawn = False

    def update(self, snapshot):
        if not self._live:
            return
        now = time.time()
        if not snapshot.get("done") and now - self._last < 0.1:
            return
        self._last = now
        line = _progress_line(snapshot)[:self.WIDTH]
        self._stream.write("\r" + line.ljust(self.WIDTH))
        self._stream.flush()
        self._drawn = True

    def clear(self):
        if self._live and self._drawn:
            self._stream.write("\r" + " " * self.WIDTH + "\r")
            self._stream.flush()
            self._drawn = False


# ---------------------------------------------------------------------------
# engine resolution
# ---------------------------------------------------------------------------

def default_session_file():
    """Where `serve` leaves its port and token.

    Same directory the rest of the app's state lives in, resolved the same way,
    so Y2OBI_HOME moves it for a test run exactly as it moves config.json.
    """
    from app.server import CONFIG_PATH
    return os.path.join(os.path.dirname(CONFIG_PATH), "session.json")


def _try_attach(path):
    """Attach if that session file points at a live engine, else None.

    A stale file is normal -- `serve` removes its own on exit, but a killed one
    cannot -- and it must not turn every later command into "cannot reach the
    engine". Only the implicit default path is allowed to fall through; an
    explicitly named one is an instruction and reports its failure.
    """
    if not path or not os.path.isfile(path):
        return None
    try:
        engine = Engine.from_session_file(path)
        engine.config()
        return engine
    except (OSError, ValueError, KeyError, EngineError):
        return None


def get_engine(args, require_attach=False):
    if getattr(args, "engine_url", None):
        return Engine.attach(args.engine_url, getattr(args, "token", None))
    explicit = getattr(args, "session_file", None)
    if explicit:
        engine = _try_attach(explicit)
        if not engine:
            raise EngineError(f"No engine answering from {explicit}")
        return engine
    engine = _try_attach(default_session_file())
    if engine:
        return engine
    if require_attach:
        raise EngineError(
            "No running engine. Start one with `Y2obi serve`, or point at it "
            "with --session-file / --url.")
    return Engine.in_process()


# ---------------------------------------------------------------------------
# job handling
# ---------------------------------------------------------------------------

def _payload(snapshot):
    """The parts of a finished task worth printing, in a stable order."""
    keep = ("percent", "status", "done", "cancelled", "error", "needs_cookies",
            "filename", "local_path", "folder", "extra_filenames", "downgrade",
            "already_exists")
    return {k: snapshot[k] for k in keep if snapshot.get(k) is not None}


def report_result(snapshot, as_json=False):
    if as_json:
        out(json.dumps(_payload(snapshot), indent=2, ensure_ascii=False))
        return
    if snapshot.get("cancelled"):
        err("Cancelled.")
        return
    if snapshot.get("error"):
        err(f"Error: {snapshot['error']}")
        if snapshot.get("needs_cookies"):
            err("YouTube wants a signed-in session. Run `Y2obi --signin` "
                "(or Settings -> YouTube sign-in in the window), then retry.")
        return
    if snapshot.get("folder"):
        out(snapshot["folder"])
    path = snapshot.get("local_path")
    if path and path != snapshot.get("folder"):
        out(path)
        try:
            # A batch reports its folder here, and getsize on a directory is 0
            # on Windows -- printing "Done: 0 B" for a playlist of twenty
            # transcripts is worse than printing nothing.
            if os.path.isfile(path):
                err(f"Done: {_mb(os.path.getsize(path))}")
        except OSError:
            pass
    for extra in snapshot.get("extra_filenames") or ():
        err(f"Also wrote: {extra}")
    note = snapshot.get("downgrade")
    if note:
        # Two different stories with one field: a taller stream that was cut off
        # mid-download, and a video that never had what was asked for.
        if note.get("rename", True):
            err(f"Note: saved at {note['got']}p. YouTube cut the "
                f"{note['wanted']}p stream off; signing in usually avoids it.")
        else:
            err(f"Note: saved at {note['got']}p. This video does not offer "
                f"{note['wanted']}p.")


def run_job(engine, task_id, args, label="Working"):
    reporter = Reporter()
    err(f"{label} (task {task_id})")
    try:
        snapshot = engine.wait(task_id, on_progress=reporter.update)
    except KeyboardInterrupt:
        # Ctrl+C is a cancel, not an abandoned job: leaving a whisper run
        # burning cores with nothing left to stop it is the worse outcome.
        reporter.clear()
        err("Cancelling...")
        try:
            engine.cancel(task_id)
            snapshot = engine.wait(task_id, timeout=30)
        except (EngineError, KeyboardInterrupt):
            err("Cancel requested; the job may still be finishing.")
            return EXIT_CANCELLED
        return EXIT_CANCELLED
    finally:
        reporter.clear()

    if getattr(args, "json", False):
        out(json.dumps(_payload(snapshot), indent=2, ensure_ascii=False))
    else:
        report_result(snapshot)
    if snapshot.get("cancelled"):
        return EXIT_CANCELLED
    if snapshot.get("error"):
        return EXIT_SIGNIN if snapshot.get("needs_cookies") else EXIT_ERROR
    return EXIT_OK


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def cmd_download(args):
    engine = get_engine(args)
    task_id = engine.download(args.url, args.format, args.quality,
                              parse_clip_arg(args.clip), args.model, args.lang)
    if args.no_wait:
        out(task_id)
        return EXIT_OK
    return run_job(engine, task_id, args, "Downloading")


def cmd_transcribe(args):
    target = args.target
    if not target.startswith(("http://", "https://")) and not os.path.isfile(target):
        err(f"Not a URL and not a file: {target}")
        return EXIT_USAGE
    engine = get_engine(args)
    task_id = engine.transcribe(target, args.model, args.lang,
                                parse_clip_arg(args.clip))
    if args.no_wait:
        out(task_id)
        return EXIT_OK
    return run_job(engine, task_id, args, "Transcribing")


def cmd_convert(args):
    if not os.path.isfile(args.path):
        err(f"Not a file: {args.path}")
        return EXIT_USAGE
    engine = get_engine(args)
    task_id = engine.convert(args.path, args.format, args.height)
    if args.no_wait:
        out(task_id)
        return EXIT_OK
    return run_job(engine, task_id, args, "Converting")


def cmd_analyze(args):
    engine = get_engine(args)
    info = engine.analyze(args.url)
    if args.json:
        out(json.dumps(info, indent=2, ensure_ascii=False))
        return EXIT_OK
    out(info.get("title", ""))
    if info.get("kind") == "playlist":
        out(f"{info.get('count')} videos  {info.get('duration', '')}")
        for e in (info.get("entries") or [])[:args.limit]:
            out(f"{e['index']:>4}  {e['id']}  {e.get('title', '')}")
        return EXIT_OK
    out(f"{info.get('channel', '')}  {info.get('duration', '')}")
    if info.get("has_audio"):
        out("audio: yes")
    else:
        out("audio: no")
    if info.get("qualities"):
        out("video: " + ", ".join(str(q) for q in info["qualities"]))
    return EXIT_OK


def cmd_playlist(args):
    """List a playlist, and optionally hand the chosen videos to /api/batch.

    The batch route only accepts video ids and rebuilds every URL itself, which
    is why this command sends ids and never the URLs it just read.
    """
    engine = get_engine(args)
    from app.downloader import playlist_ref
    target = args.target.strip()
    # A full URL carries the id in ?list=; a bare id is passed through and the
    # server is the one that decides whether it is well formed.
    list_id = playlist_ref(target)[0] if target.startswith(("http://", "https://")) \
        else target
    if not list_id:
        err(f"No playlist id in {target!r}")
        return EXIT_USAGE
    pl = engine.playlist(list_id)

    entries = pl.get("entries") or []
    if not args.quiet:
        out(f"{pl.get('title')}  ({pl.get('count')} videos, {pl.get('duration')})")
        for e in entries:
            mark = "" if e.get("available") else "  [unavailable]"
            out(f"{e['index']:>4}  {e['id']}  {e.get('title', '')}{mark}")

    if not args.transcribe and not args.download:
        return EXIT_OK

    chosen = entries
    if args.ids:
        wanted = {int(x) for x in args.ids.replace(",", " ").split() if x.strip()}
        chosen = [e for e in entries if e["index"] in wanted]
        if not chosen:
            err(f"No videos matched --ids {args.ids}")
            return EXIT_USAGE
    chosen = [e for e in chosen if e.get("available")]
    if not chosen:
        err("Every selected video is unavailable.")
        return EXIT_ERROR

    fmt = "txt" if args.transcribe else args.download
    started = engine.batch(chosen, fmt=fmt, quality=args.quality,
                           model=args.model, lang=args.lang,
                           total=pl.get("count"), playlist_title=pl.get("title"))
    task_id = started["task_id"]
    if args.no_wait:
        out(task_id)
        return EXIT_OK
    return run_job(engine, task_id, args, f"Batch ({len(chosen)} videos)")


def cmd_status(args):
    engine = get_engine(args, require_attach=True)
    snapshot = engine.progress(args.task_id)
    if args.wait:
        return run_job(engine, args.task_id, args, "Waiting")
    if args.json:
        out(json.dumps(snapshot, indent=2, ensure_ascii=False))
    else:
        out(_progress_line(snapshot))
    return EXIT_OK


def cmd_cancel(args):
    engine = get_engine(args, require_attach=True)
    engine.cancel(args.task_id)
    if args.json:
        out(json.dumps({"task_id": args.task_id, "cancel_requested": True}))
    else:
        out(f"Cancel requested for {args.task_id}")
    return EXIT_OK


def cmd_models(args):
    engine = get_engine(args)
    if args.download:
        task = engine.download_model(args.download)
        err(f"Downloading model {args.download} (task {task['task_id']})")
        return run_job(engine, task["task_id"], args, "Downloading model")
    if args.delete:
        engine.delete_model(args.delete)
        if args.json:
            out(json.dumps({"deleted": args.delete}))
        else:
            out(f"Deleted {args.delete}")
        return EXIT_OK

    info = engine.models()
    if args.json:
        out(json.dumps(info, indent=2, ensure_ascii=False))
        return EXIT_OK
    if not info.get("available"):
        err("This build has no speech engine (core/whisper is missing).")
        return EXIT_ERROR
    default = info.get("default")
    out(f"{'':2} {'model':<16} {'size':>8}  note")
    for m in info["models"]:
        mark = "*" if m["name"] == default else " "
        state = f"{m['disk_mb']} MB" if m["installed"] else "not downloaded"
        if m.get("partial_mb"):
            state = f"{m['partial_mb']} MB partial"
        out(f"{mark:2} {m['name']:<16} {state:<16} {m.get('label', '')}")
    backends = ", ".join(b["name"] for b in (info.get("backends") or []))
    out(f"\ndevice: {info.get('device')}   backends: {backends or 'none'}")
    out(f"dir: {info.get('dir')}")
    return EXIT_OK


def cmd_config(args):
    engine = get_engine(args)
    if not args.set:
        info = engine.config()
        if args.json:
            out(json.dumps(info, indent=2, ensure_ascii=False))
        else:
            for k, v in info.items():
                out(f"{k}: {v}")
        return EXIT_OK
    values = {}
    for pair in args.set:
        if "=" not in pair:
            err(f"Expected key=value, got {pair!r}")
            return EXIT_USAGE
        key, raw = pair.split("=", 1)
        values[key.strip()] = _coerce(raw)
    result = engine.set_config(**values)
    # The route ignores keys it does not know, which would turn a typo into a
    # silent no-op that reports success. It echoes back the config it saved, so
    # a missing key is the one honest signal available here.
    saved = result.get("config") or {}
    unknown = [k for k in values if k not in saved]
    if unknown:
        err("Unknown setting: " + ", ".join(unknown)
            + "  (try: model, lang, device, ts_interval, srt, ts_ranges)")
        return EXIT_USAGE
    if args.json:
        out(json.dumps({"ok": True, "config": saved}, ensure_ascii=False))
    else:
        out("ok")
    return EXIT_OK


def _coerce(raw):
    """JSON for anything that parses, the raw string otherwise.

    `ts_interval=60` has to arrive as a number and `lang=es` as a string, and
    the server validates both. Guessing here would be a second validator.
    """
    try:
        return json.loads(raw)
    except ValueError:
        return raw


def cmd_serve(args):
    from app import diagnostics, server
    from app.version import VERSION

    diagnostics.start()
    diagnostics.banner(VERSION)
    if args.cpu:
        os.environ["Y2OBI_FORCE_CPU"] = "1"
    session = args.session_file or default_session_file()
    os.environ["Y2OBI_SESSION_FILE"] = session
    from app.binaries import ensure_ffmpeg
    silence_server_noise()
    port, token = server.start_server(ensure_ffmpeg(), desktop_dir())
    err(f"Y2obi serving on http://127.0.0.1:{port}")
    err(f"session file: {session}")
    err("Ctrl+C to stop.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        err("")
        return EXIT_OK
    finally:
        try:
            os.unlink(session)
        except OSError:
            pass


def cmd_mcp(args):
    from app import mcp
    return mcp.serve(get_engine(args))


def cmd_doctor(args):
    """What is actually installed, without opening a window or a port.

    The first question behind every "it does not work" is which binary resolved,
    and the app already answers it in the log -- but only after a run. This asks
    the same functions the app asks, and prints the answer.
    """
    from app import diagnostics, transcriber
    from app.binaries import get_deno, get_whisper_cli, ensure_ffmpeg
    from app.downloader import has_session_cookies
    from app.server import COOKIES_PATH
    from app.version import VERSION

    try:
        ffmpeg = ensure_ffmpeg()
    except Exception as e:
        ffmpeg = f"UNRESOLVED ({e})"
    whisper = get_whisper_cli()
    deno = get_deno()

    rows = [
        ("version", VERSION),
        ("frozen", bool(getattr(sys, "frozen", False))),
        ("python", sys.version.split()[0]),
        ("ffmpeg", ffmpeg),
        ("whisper", whisper or "not in this build"),
        ("deno", deno or "not in this build"),
        ("youtube session", "connected" if has_session_cookies(COOKIES_PATH)
         else "not connected"),
        ("config", os.path.dirname(COOKIES_PATH)),
        ("log", diagnostics.log_path()),
        ("log dir", diagnostics.log_dir()),
    ]
    if whisper:
        try:
            # probe_backends returns [{"name": "CPU"}, {"name": "VULKAN", ...}];
            # the names come from the engine, not from the hardware.
            backends = ", ".join(b["name"] for b in transcriber.probe_backends(whisper))
        except Exception as e:
            backends = f"probe failed: {e}"
        rows.append(("backends", backends or "none"))
    for key, value in rows:
        out(f"{key + ':':<18}{value}")
    return EXIT_OK


# ---------------------------------------------------------------------------
# argument parsing
# ---------------------------------------------------------------------------

def _quality_choices():
    return list(QUALITIES)


def build_parser():
    # Shared flags live on the parent so `--json` works after the verb, which is
    # where anyone actually types it.
    #
    # default=SUPPRESS on all of them, and the real defaults are filled in after
    # parsing. argparse parses a subcommand into its own namespace and copies
    # every attribute back, so a plain default=False here would overwrite a
    # `--json` given before the verb -- `Y2obi --json config` would silently
    # print the human form. SUPPRESS leaves the attribute unset, so the earlier
    # value survives and a later one still wins.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="print the result as JSON on stdout")
    # dest is engine_url, not url, and that is not cosmetic: `analyze URL` and
    # `download URL` take a positional called url, and two actions sharing a
    # dest mean the positional overwrites the flag. get_engine then read the
    # video's address as the engine's, attached to youtube.com and sent
    # /api/analyze there -- which came back as YouTube's HTML "Oops" page and
    # looked exactly like a bot check.
    common.add_argument("--url", dest="engine_url", metavar="BASE",
                        default=argparse.SUPPRESS,
                        help="drive an engine that is already running")
    common.add_argument("--token", metavar="TOKEN", default=argparse.SUPPRESS,
                        help="session token for --url")
    common.add_argument("--session-file", metavar="FILE", default=argparse.SUPPRESS,
                        help="read the port and token from FILE")
    common.add_argument("--cpu", action="store_true", default=argparse.SUPPRESS,
                        help="force CPU transcription for this run")

    ap = argparse.ArgumentParser(
        prog="Y2obi",
        description="YouTube downloader and offline transcriber, from a terminal.",
        parents=[common],
        epilog="Every command that starts a job prints a task id; pass it to "
               "`status --wait` or `cancel`.")
    sub = ap.add_subparsers(dest="verb", metavar="COMMAND")

    p = sub.add_parser("download", parents=[common],
                       help="download a video or its audio")
    p.add_argument("url")
    p.add_argument("-f", "--format", default="mp4",
                   choices=("mp4", "mp3", "webm", "txt"))
    p.add_argument("-q", "--quality", default="Best", choices=_quality_choices())
    p.add_argument("--clip", metavar="START-END",
                   help="timecodes, e.g. 1:30-4:00 (blank end means the rest)")
    p.add_argument("-m", "--model", help="speech model for --format txt")
    p.add_argument("-l", "--lang", help="language code for --format txt")
    p.add_argument("--no-wait", action="store_true", help="print the task id and exit")
    p.set_defaults(func=cmd_download)

    p = sub.add_parser("transcribe", parents=[common],
                       help="transcribe a URL or a local media file")
    p.add_argument("target")
    p.add_argument("-m", "--model")
    p.add_argument("-l", "--lang")
    p.add_argument("--clip", metavar="START-END")
    p.add_argument("--no-wait", action="store_true")
    p.set_defaults(func=cmd_transcribe)

    p = sub.add_parser("convert", parents=[common],
                       help="convert a local file to mp3 or mp4")
    p.add_argument("path")
    p.add_argument("-f", "--format", default="mp3", choices=("mp3", "mp4"))
    p.add_argument("--height", type=int, help="downscale height for mp4")
    p.add_argument("--no-wait", action="store_true")
    p.set_defaults(func=cmd_convert)

    p = sub.add_parser("analyze", parents=[common],
                       help="title, duration, qualities, and whether there is audio")
    p.add_argument("url")
    p.add_argument("--limit", type=int, default=30,
                   help="rows to print for a playlist (default 30)")
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser("playlist", parents=[common],
                       help="list a playlist, and optionally transcribe or download it")
    p.add_argument("target", help="playlist URL or id")
    p.add_argument("--ids", metavar="1,3,5", help="only these positions")
    p.add_argument("--transcribe", action="store_true")
    p.add_argument("--download", choices=("mp3", "mp4", "webm"),
                   help="download instead of transcribing")
    p.add_argument("-q", "--quality", default="Best", choices=_quality_choices())
    p.add_argument("-m", "--model")
    p.add_argument("-l", "--lang")
    p.add_argument("--no-wait", action="store_true")
    p.add_argument("--quiet", action="store_true", help="do not list the videos")
    p.set_defaults(func=cmd_playlist)

    p = sub.add_parser("status", parents=[common], help="progress of a running job")
    p.add_argument("task_id")
    p.add_argument("--wait", action="store_true", help="block until it finishes")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("cancel", parents=[common], help="stop a running job")
    p.add_argument("task_id")
    p.set_defaults(func=cmd_cancel)

    p = sub.add_parser("models", parents=[common], help="speech models: list, fetch, delete")
    p.add_argument("--download", metavar="NAME")
    p.add_argument("--delete", metavar="NAME")
    p.set_defaults(func=cmd_models)

    p = sub.add_parser("config", parents=[common], help="read or change preferences")
    p.add_argument("--set", metavar="KEY=VALUE", action="append",
                   help="repeatable, e.g. --set model=small --set lang=es")
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("serve", parents=[common],
                       help="run the engine headless and stay up")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("mcp", parents=[common],
                       help="MCP server over stdio, for agents")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("doctor", parents=[common],
                       help="which binaries resolved, and where the state lives")
    p.set_defaults(func=cmd_doctor)

    return ap


VERBS = ("download", "transcribe", "convert", "analyze", "playlist",
         "status", "cancel", "models", "config", "serve", "mcp", "doctor")

# Filled in when the flag was not given at all; see the SUPPRESS comment in
# build_parser.
SHARED_DEFAULTS = {"json": False, "engine_url": None, "token": None,
                   "session_file": None, "cpu": False}


def main(argv=None):
    attach_parent_console()
    _utf8(sys.stdout)
    _utf8(sys.stderr)
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "verb", None):
        parser.print_help()
        return EXIT_USAGE
    for key, value in SHARED_DEFAULTS.items():
        if not hasattr(args, key):
            setattr(args, key, value)

    # The log is written on every run, and a terminal command is a run: the one
    # that failed at 3am is exactly the one nobody thought to enable logging
    # for. `mcp` is the exception -- start() tees stdout, and stdout is the
    # protocol stream there, so the JSON-RPC conversation would end up in the
    # log and the log would be the thing that corrupted it.
    if args.verb != "mcp":
        from app import diagnostics
        diagnostics.start()

    if args.cpu:
        # Read by app/server.py when it resolves the processing device, and it
        # has to be set before the engine starts.
        os.environ["Y2OBI_FORCE_CPU"] = "1"

    try:
        return args.func(args)
    except BusyError as e:
        err(f"Busy: {e}")
        if e.busy_task_id:
            err(f"Running task: {e.busy_task_id}  "
                f"(wait with `Y2obi status {e.busy_task_id} --wait`)")
        return EXIT_BUSY
    except SignInError as e:
        err(f"YouTube needs a session: {e}")
        for b in e.browsers:
            err(f"  {b.get('name')}: {b.get('note')}")
        err("Run `Y2obi --signin`, then retry.")
        return EXIT_SIGNIN
    except EngineError as e:
        err(f"Error: {e}")
        return EXIT_ERROR
    except BrokenPipeError:
        # `Y2obi models | head` closes the pipe mid-write. That is the reader's
        # decision, not a failure, and Python's own shutdown message about it
        # would be the last thing the user sees.
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except OSError:
            pass
        return EXIT_OK
    except KeyboardInterrupt:
        err("")
        return EXIT_CANCELLED
