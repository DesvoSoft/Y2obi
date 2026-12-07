"""Tests for the MCP server — protocol shapes, not the network.

The tools are driven with a fake Engine, so this covers what an agent actually
sees: which methods are answered, what a busy engine looks like, and that a
notification never gets a reply.

Run: python -m unittest discover tests
"""
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Must precede any app import: it redirects the data roots to a sandbox.
import tests  # noqa: E402,F401

from app import mcp  # noqa: E402
from app.client import BusyError, SignInError  # noqa: E402


class FakeEngine:
    def __init__(self):
        self.calls = []

    def analyze(self, url):
        return {"title": "T", "channel": "C", "duration": "1m 00s",
                "has_audio": True, "qualities": ["1080p"]}

    def batch(self, items, **kw):
        self.calls.append(("batch", [i["id"] for i in items], kw))
        return {"task_id": "batch1", "folder": r"C:\out\Search"}

    def download(self, url, fmt="mp4", quality="Best", clip=None, model=None, lang=None):
        self.calls.append(("download", fmt, clip))
        return "task123"

    def transcribe(self, target, model=None, lang=None, clip=None):
        return "task456"

    def convert(self, path, fmt="mp3", height=None):
        return "task789"

    def progress(self, task_id):
        return {"percent": 42.5, "status": "Downloading", "done": False,
                "cancelled": False}

    def wait(self, task_id, timeout=None, on_progress=None):
        return {"percent": 100, "status": "Complete", "done": True,
                "cancelled": False, "local_path": r"C:\out\a.mp3"}

    def cancel(self, task_id):
        return {"ok": True}

    def models(self):
        return {"available": True, "default": "small",
                "models": [{"name": "small", "installed": True, "disk_mb": 466,
                            "size_mb": 466, "partial_mb": 0}],
                "device": "cpu", "backends": [{"name": "CPU"}], "dir": r"C:\m"}

    def download_model(self, name):
        return {"task_id": "m1"}

    def delete_model(self, name):
        return {"ok": True}

    def config(self):
        return {"model": "small", "lang": "auto"}

    def set_config(self, **values):
        self.calls.append(("set_config", values))
        return {"ok": True}

    def diagnostics(self):
        return "Y2obi 1.5.0\nfrozen: False"


def call(engine, name, arguments=None, msg_id=1):
    return mcp.handle(engine, {
        "jsonrpc": "2.0", "id": msg_id, "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}}})


def text_of(response):
    return response["result"]["content"][0]["text"]


class Handshake(unittest.TestCase):
    def test_initialize_echoes_a_known_version(self):
        r = mcp.handle(FakeEngine(), {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"}})
        self.assertEqual(r["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("tools", r["result"]["capabilities"])
        self.assertEqual(r["result"]["serverInfo"]["name"], "y2obi")

    def test_initialize_falls_back_for_an_unknown_version(self):
        r = mcp.handle(FakeEngine(), {
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "1999-01-01"}})
        self.assertEqual(r["result"]["protocolVersion"], mcp.PROTOCOL_VERSIONS[0])

    def test_instructions_mention_the_async_contract(self):
        # The single most likely way an agent gets this wrong is treating a
        # download as synchronous, so the handshake has to say so.
        r = mcp.handle(FakeEngine(), {
            "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertIn("y2obi_wait", r["result"]["instructions"])

    def test_instructions_map_natural_language_and_forbid_tool_name_questions(self):
        # The user says "download this video", not "call y2obi_download". The
        # handshake is the skill the agent sees before any prompt.
        r = mcp.handle(FakeEngine(), {
            "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        text = r["result"]["instructions"].lower()
        self.assertIn("never ask the user to name", text)
        self.assertIn("download", text)
        self.assertIn("transcribe", text)
        self.assertIn("needs_cookies", text)


class Protocol(unittest.TestCase):
    def test_notification_gets_no_reply(self):
        self.assertIsNone(mcp.handle(FakeEngine(), {
            "jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_unknown_method(self):
        r = mcp.handle(FakeEngine(), {"jsonrpc": "2.0", "id": 1,
                                      "method": "nope"})
        self.assertEqual(r["error"]["code"], -32601)

    def test_unknown_tool(self):
        r = call(FakeEngine(), "y2obi_nope")
        self.assertEqual(r["error"]["code"], -32602)

    def test_ping(self):
        r = mcp.handle(FakeEngine(), {"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(r["result"], {})

    def test_resources(self):
        r = mcp.handle(FakeEngine(), {"jsonrpc": "2.0", "id": 1,
                                      "method": "resources/read",
                                      "params": {"uri": "y2obi://diagnostics"}})
        self.assertIn("Y2obi", r["result"]["contents"][0]["text"])

    def test_every_advertised_tool_has_a_handler(self):
        # A tool listed but not dispatched is an agent calling a dead end.
        listed = {t["name"] for t in mcp.TOOLS}
        self.assertEqual(listed, set(mcp.HANDLERS))
        for tool in mcp.TOOLS:
            self.assertTrue(tool["description"])
            self.assertEqual(tool["inputSchema"]["type"], "object")


class Tools(unittest.TestCase):
    def test_download_returns_a_task_id_and_says_how_to_follow_it(self):
        r = call(FakeEngine(), "y2obi_download", {"url": "https://x"})
        self.assertIn("task123", text_of(r))
        self.assertIn("y2obi_wait", text_of(r))
        self.assertEqual(r["result"]["structuredContent"]["task_id"], "task123")

    def test_download_clip(self):
        engine = FakeEngine()
        call(engine, "y2obi_download",
             {"url": "https://x", "clip_start": "90", "clip_end": "120"})
        self.assertEqual(engine.calls[0][2], ("90", "120"))

    def test_task_is_a_snapshot(self):
        r = call(FakeEngine(), "y2obi_task", {"task_id": "abc"})
        self.assertIn("42.5%", text_of(r))
        self.assertFalse(r["result"]["structuredContent"]["done"])

    def test_wait_reports_the_finished_path(self):
        r = call(FakeEngine(), "y2obi_wait", {"task_id": "abc"})
        self.assertIn(r"C:\out\a.mp3", text_of(r))
        self.assertNotIn("isError", r["result"])

    def test_wait_that_times_out_says_to_keep_waiting(self):
        engine = FakeEngine()
        engine.wait = lambda task_id, timeout=None, on_progress=None: {
            "percent": 10, "status": "Downloading", "done": False,
            "cancelled": False}
        r = call(engine, "y2obi_wait", {"task_id": "abc", "timeout_seconds": 5})
        self.assertIn("Still running", text_of(r))
        self.assertIn("again", text_of(r))

    def test_wait_clamps_the_timeout(self):
        seen = {}

        def fake_wait(task_id, timeout=None, on_progress=None):
            seen["timeout"] = timeout
            return {"done": True, "status": "Complete", "cancelled": False}

        engine = FakeEngine()
        engine.wait = fake_wait
        call(engine, "y2obi_wait", {"task_id": "abc", "timeout_seconds": 99999})
        self.assertEqual(seen["timeout"], mcp.WAIT_MAX)

    def test_failure_is_an_error_result_not_a_crash(self):
        engine = FakeEngine()
        engine.wait = lambda task_id, timeout=None, on_progress=None: {
            "percent": 0, "status": "Error", "done": True, "cancelled": False,
            "error": "HTTP 403"}
        r = call(engine, "y2obi_wait", {"task_id": "abc"})
        self.assertTrue(r["result"]["isError"])
        self.assertIn("403", text_of(r))

    def test_needs_cookies_is_actionable(self):
        engine = FakeEngine()
        engine.wait = lambda task_id, timeout=None, on_progress=None: {
            "percent": 0, "status": "Error", "done": True, "cancelled": False,
            "error": "bot check", "needs_cookies": True}
        r = call(engine, "y2obi_wait", {"task_id": "abc"})
        self.assertIn("--signin", text_of(r))

    def test_cancelled_is_not_an_error(self):
        engine = FakeEngine()
        engine.wait = lambda task_id, timeout=None, on_progress=None: {
            "percent": 5, "status": "Cancelled", "done": True,
            "cancelled": True}
        r = call(engine, "y2obi_wait", {"task_id": "abc"})
        self.assertNotIn("isError", r["result"])

    def test_busy_carries_the_other_task_id(self):
        engine = FakeEngine()
        engine.download = lambda *a, **k: (_ for _ in ()).throw(
            BusyError("another job", 409, {"busy_task_id": "other"}))
        r = call(engine, "y2obi_download", {"url": "https://x"})
        self.assertTrue(r["result"]["isError"])
        self.assertIn("other", text_of(r))

    def test_signin_lists_browsers(self):
        engine = FakeEngine()
        engine.analyze = lambda url: (_ for _ in ()).throw(
            SignInError("sign in", 400,
                        {"browsers": [{"name": "Firefox", "note": "close it"}]}))
        r = call(engine, "y2obi_analyze", {"url": "https://x"})
        self.assertIn("Firefox", text_of(r))

    def test_missing_argument_is_reported(self):
        r = call(FakeEngine(), "y2obi_download", {})
        self.assertTrue(r["result"]["isError"])
        self.assertIn("Missing argument", text_of(r))

    def test_config_set(self):
        engine = FakeEngine()
        call(engine, "y2obi_config", {"set": {"lang": "es"}})
        self.assertEqual(engine.calls[0], ("set_config", {"lang": "es"}))

    def test_models_lists_the_default(self):
        r = call(FakeEngine(), "y2obi_models", {})
        self.assertIn("small", text_of(r))
        self.assertIn("default", text_of(r))


class Transport(unittest.TestCase):
    def test_one_json_object_per_line(self):
        stdin = io.StringIO(
            '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}\n'
            '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
            '{"jsonrpc":"2.0","id":2,"method":"tools/list"}\n')
        stdout = io.StringIO()
        self.assertEqual(mcp.serve(FakeEngine(), stdin=stdin, stdout=stdout), 0)
        lines = stdout.getvalue().splitlines()
        # The notification produced no line: three messages, two replies.
        self.assertEqual(len(lines), 2)
        self.assertEqual([json.loads(x)["id"] for x in lines], [1, 2])

    def test_parse_error_is_answered_and_the_stream_survives(self):
        stdin = io.StringIO('not json\n{"jsonrpc":"2.0","id":9,"method":"ping"}\n')
        stdout = io.StringIO()
        mcp.serve(FakeEngine(), stdin=stdin, stdout=stdout)
        replies = [json.loads(x) for x in stdout.getvalue().splitlines()]
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[1]["id"], 9)

    def test_batch_is_answered_for_older_clients(self):
        stdin = io.StringIO(
            '[{"jsonrpc":"2.0","id":1,"method":"ping"},'
            '{"jsonrpc":"2.0","id":2,"method":"ping"}]\n')
        stdout = io.StringIO()
        mcp.serve(FakeEngine(), stdin=stdin, stdout=stdout)
        replies = json.loads(stdout.getvalue())
        self.assertEqual([r["id"] for r in replies], [1, 2])

    def test_eof_exits_cleanly(self):
        self.assertEqual(mcp.serve(FakeEngine(), stdin=io.StringIO(""),
                                   stdout=io.StringIO()), 0)


if __name__ == "__main__":
    unittest.main()
