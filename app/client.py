"""The one HTTP client for everything that is not the window.

The page, the CLI and the MCP server all drive the same routes in
app/server.py, on purpose. A second implementation of "start a download and
watch it" would drift from the first one inside a release, and the frozen exe is
where that drift would only show up.

Two ways to get an engine:

    Engine.in_process()   boots start_server() in this process on a random
                          loopback port. This is what `Y2obi download ...` and
                          `Y2obi mcp` use. Nothing is left behind on exit.

    Engine.attach(...)    talks to an engine that is already running. The
                          session file start_server writes when
                          Y2OBI_SESSION_FILE is set carries the pair; the CLI
                          reads it with Engine.from_session_file().

The token is not optional politeness. Loopback is not a security boundary: any
process on the machine can scan the random port, which is why _require_token
gates every /api/ route and why this client sends the header on every call.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request


class EngineError(RuntimeError):
    """A call the server answered with something other than 200."""

    def __init__(self, message, status=None, payload=None):
        super().__init__(message)
        self.status = status
        self.payload = payload or {}


class BusyError(EngineError):
    """409: one media job at a time, and another one owns the machine."""

    @property
    def busy_task_id(self):
        return self.payload.get("busy_task_id")


class SignInError(EngineError):
    """400 with needs_cookies: YouTube wants a session, not a retry."""

    @property
    def browsers(self):
        return self.payload.get("browsers") or []


def _tidy(message):
    """One readable sentence instead of a forwarded HTML page.

    YouTube answers a blocked request with a 400 "Oops" page and yt-dlp passes
    it through verbatim, so the CLI printed a couple of kilobytes of markup and
    an agent received a document where a reason belongs. The message is not
    wrong, it is just not an error message.
    """
    text = str(message or "").strip()
    if text.startswith("<"):
        return ("YouTube answered with an HTML error page instead of video data. "
                "That is usually a bot check: run `Y2obi --signin` to connect a "
                "session, then try again.")
    return text


def _say(message):
    """One line to stderr, if there is a stderr to write to.

    A windowed build can have none, and a CLI that raises while trying to
    explain itself is worse than a quiet one.
    """
    if sys.stderr is None:
        return
    try:
        sys.stderr.write(str(message) + "\n")
        sys.stderr.flush()
    except (OSError, ValueError):
        pass


def desktop_dir():
    """Where index.html lives, frozen or not.

    PyInstaller puts it inside the onefile payload, which is what __file__
    resolves to there; from source it is the repo's desktop/ folder.
    """
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "desktop")


def silence_server_noise():
    """Quiet everything Werkzeug and Flask say on stderr when they boot.

    Three different channels, all of them noise for a CLI:

      "* Serving Flask app ..."  flask.cli.show_server_banner, printed directly
      "WARNING: This is a development server..."  werkzeug's logger
      "127.0.0.1 - - [...] GET /api/... 200 -"    werkzeug's request log

    The last one is the worst for `serve`: it writes a line per poll, and every
    poll is 400 ms. Patching one function and raising one logger level is less
    fragile than redirecting stderr around a call that keeps logging from a
    thread for the life of the process.
    """
    try:
        import logging
        logging.getLogger("werkzeug").setLevel(logging.ERROR)
    except Exception:
        pass
    try:
        import flask.cli
        flask.cli.show_server_banner = lambda *a, **k: None
    except Exception:
        pass


class Engine:
    def __init__(self, base_url, token=None, owned=False):
        self.base_url = base_url.rstrip("/")
        self.token = token
        # True when this object started the server, which is the only case where
        # nobody else can be driving the same tasks.
        self.owned = owned

    # -- construction ----------------------------------------------------

    @classmethod
    def in_process(cls, ffmpeg_path=None, static_dir=None):
        """Boot the real server on a loopback port in this process.

        start_server is the same function the window calls, so the CLI inherits
        the single-job lock, the task reaper, the cookie self-heal and the
        progress shape without reimplementing any of it.
        """
        from app import server
        from app.binaries import ensure_ffmpeg

        if ffmpeg_path is None:
            # The callback only fires when ffmpeg has to be fetched, which is
            # ~97 MB from gyan.dev. Silently downloading that on the first
            # `Y2obi transcribe` would look like a hang.
            ffmpeg_path = ensure_ffmpeg(progress_cb=_say)
        # Werkzeug announces itself on stderr on every boot, and logs a line per
        # request after that. Harmless for a terminal, fatal for an MCP client
        # that reads our stderr as diagnostics, and useless for either.
        silence_server_noise()
        port, token = server.start_server(ffmpeg_path, static_dir or desktop_dir())
        return cls(f"http://127.0.0.1:{port}", token, owned=True)

    @classmethod
    def attach(cls, base_url, token=None):
        return cls(base_url, token, owned=False)

    @classmethod
    def from_session_file(cls, path):
        """Read {port, token} written by start_server under Y2OBI_SESSION_FILE."""
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return cls(f"http://127.0.0.1:{int(data['port'])}", data.get("token"))

    # -- plumbing --------------------------------------------------------

    def call(self, method, path, body=None, timeout=30.0):
        """Return (status, payload). Never raises for an HTTP error code.

        Status codes are the contract here: 409 and the needs_cookies 400 are
        answers, not failures, and the caller has to be able to tell them apart
        to say anything useful.
        """
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base_url + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("X-Y2obi-Token", self.token)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                payload = json.loads(raw) if raw else {}
            except ValueError:
                # Flask's own 500 page is HTML. Keep a line of it: it is the only
                # thing that says what broke.
                payload = {"error": raw.decode("utf-8", "replace").strip()[:400]}
            return e.code, payload
        except urllib.error.URLError as e:
            raise EngineError(f"Cannot reach the engine at {self.base_url}: {e.reason}")

    def call_ok(self, method, path, body=None, timeout=30.0):
        status, payload = self.call(method, path, body, timeout)
        if status == 200:
            return payload
        message = _tidy(payload.get("error") or f"HTTP {status}")
        if status == 409:
            raise BusyError(message, status, payload)
        if payload.get("needs_cookies"):
            raise SignInError(message, status, payload)
        raise EngineError(message, status, payload)

    # -- jobs ------------------------------------------------------------

    def download(self, url, fmt="mp4", quality="Best", clip=None,
                 model=None, lang=None):
        body = {"url": url, "format": fmt, "quality": quality}
        body.update(_clip_body(clip))
        if model:
            body["model"] = model
        if lang:
            body["lang"] = lang
        return self.call_ok("POST", "/api/download", body, timeout=60)["task_id"]

    def convert(self, path, fmt="mp3", height=None):
        body = {"source": "file", "path": path, "format": fmt}
        if height:
            body["height"] = int(height)
        return self.call_ok("POST", "/api/download", body, timeout=60)["task_id"]

    def transcribe(self, target, model=None, lang=None, clip=None):
        """A URL or a local file; the server decides which, by `source`."""
        is_file = os.path.isfile(target)
        body = {"format": "txt"}
        if is_file:
            body.update({"source": "file", "path": os.path.abspath(target)})
        else:
            body["url"] = target
        if model:
            body["model"] = model
        if lang:
            body["lang"] = lang
        body.update(_clip_body(clip))
        return self.call_ok("POST", "/api/download", body, timeout=60)["task_id"]

    def batch(self, items, fmt="txt", quality="Best", model=None, lang=None,
              total=0, playlist_title=None):
        body = {
            "items": [{"id": i["id"], "title": i.get("title"), "index": i.get("index", 0)}
                      for i in items],
            "format": fmt,
            "quality": quality,
            "total": total,
        }
        if playlist_title:
            body["playlist_title"] = playlist_title
        if model:
            body["model"] = model
        if lang:
            body["lang"] = lang
        return self.call_ok("POST", "/api/batch", body, timeout=60)

    def progress(self, task_id, rev=None):
        path = f"/api/progress/{task_id}"
        if rev:
            path += f"?rev={rev}"
        return self.call_ok("GET", path, timeout=20)

    def wait(self, task_id, on_progress=None, timeout=None, poll=0.4):
        """Block until the task is done, or until `timeout` seconds pass.

        A timeout returns the last snapshot with done=False rather than raising:
        the caller is the one that knows whether "still working" is an answer
        (MCP) or a failure (CLI).
        """
        started = time.time()
        while True:
            snapshot = self.progress(task_id)
            if on_progress:
                on_progress(snapshot)
            if snapshot.get("done"):
                return snapshot
            if timeout is not None and time.time() - started >= timeout:
                return snapshot
            time.sleep(poll)

    def cancel(self, task_id):
        return self.call_ok("POST", f"/api/cancel/{task_id}", timeout=20)

    # -- read-only -------------------------------------------------------

    def analyze(self, url):
        return self.call_ok("POST", "/api/analyze", {"url": url}, timeout=120)

    def playlist(self, list_id):
        return self.call_ok("POST", "/api/playlist", {"list_id": list_id}, timeout=120)

    def models(self):
        return self.call_ok("GET", "/api/transcribe/models", timeout=30)

    def download_model(self, name):
        return self.call_ok("POST", f"/api/models/{name}/download", {}, timeout=30)

    def delete_model(self, name):
        return self.call_ok("DELETE", f"/api/models/{name}", timeout=30)

    def config(self):
        return self.call_ok("GET", "/api/config", timeout=30)

    def set_config(self, **values):
        return self.call_ok("POST", "/api/config", values, timeout=30)

    def diagnostics(self):
        """Build facts plus the tail of the log, already scrubbed."""
        return self.call_ok("GET", "/api/diagnostics", timeout=30).get("text", "")


def _clip_body(clip):
    if not clip:
        return {}
    start, end = clip
    body = {}
    if start:
        body["clip_start"] = start
    if end:
        body["clip_end"] = end
    return body


def parse_clip_arg(text):
    """'1:30-4:00' -> ('1:30', '4:00'). A lone value is a start time.

    Only the split lives here. The server's parse_clip is what decides whether
    "1:75" is a typo, and it has to stay that way: a second validator in the CLI
    is a second opinion, and they would disagree eventually.
    """
    if not text:
        return None
    text = text.strip()
    if "-" in text:
        start, end = text.split("-", 1)
        return (start.strip() or None, end.strip() or None)
    return (text or None, None)
