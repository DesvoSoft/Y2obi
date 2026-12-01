"""Tests for the terminal front end — argument handling, exit codes, output.

Nothing here starts an engine or touches the network: the commands are driven
with a fake Engine, so what is under test is the layer that decides what to
print and what to return, not yt-dlp.

Run: python -m unittest discover tests
"""
import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Must precede any app import: it redirects the data roots to a sandbox.
import tests  # noqa: E402,F401

from app import cli  # noqa: E402
from app.client import BusyError, EngineError, SignInError, parse_clip_arg  # noqa: E402
from app.downloader import QUALITY_MAP  # noqa: E402


class FakeEngine:
    """The subset of app.client.Engine the commands actually call."""

    def __init__(self, snapshot=None, info=None):
        self.snapshot = snapshot or {"percent": 100, "status": "Complete",
                                     "done": True, "cancelled": False,
                                     "local_path": r"C:\out\file.mp3"}
        self.info = info or {"title": "T", "channel": "C", "duration": "1m 00s",
                             "has_audio": True, "qualities": ["1080p", "720p"]}
        self.calls = []
        self.cancelled = []

    def download(self, url, fmt="mp4", quality="Best", clip=None, model=None, lang=None):
        self.calls.append(("download", url, fmt, quality, clip, model, lang))
        return "task123"

    def transcribe(self, target, model=None, lang=None, clip=None):
        self.calls.append(("transcribe", target, model, lang, clip))
        return "task123"

    def convert(self, path, fmt="mp3", height=None):
        self.calls.append(("convert", path, fmt, height))
        return "task123"

    def wait(self, task_id, on_progress=None, timeout=None, poll=0.4):
        if on_progress:
            on_progress(self.snapshot)
        return self.snapshot

    def cancel(self, task_id):
        self.cancelled.append(task_id)
        return {"ok": True}

    def progress(self, task_id):
        return self.snapshot

    def analyze(self, url):
        return self.info

    def batch(self, items, **kw):
        self.calls.append(("batch", [i["id"] for i in items], kw))
        return {"task_id": "batch1", "folder": r"C:\out\PL"}

    def models(self):
        return {"available": True, "models": [], "default": "small",
                "device": "cpu", "backends": [{"name": "CPU"}], "dir": r"C:\models"}

    def config(self):
        return {"model": "small", "lang": "auto"}

    def set_config(self, **values):
        self.calls.append(("set_config", values))
        # The real route drops keys it does not know and echoes back the config
        # it saved, which is how the CLI notices a typo. The fake keeps the same
        # whitelist so that behaviour is actually exercised.
        known = {"model", "lang", "device", "gpu_index", "ts_interval", "srt",
                 "ts_ranges", "update_check", "onboarded"}
        return {"ok": True,
                "config": {k: v for k, v in values.items() if k in known}}

    def download_model(self, name):
        return {"task_id": "m1"}

    def delete_model(self, name):
        return {"ok": True}

    def playlist(self, list_id):
        return {"title": "PL", "count": 2, "duration": "4m",
                "entries": [{"index": 1, "id": "aaaaaaaaaaa", "title": "one",
                             "available": True},
                            {"index": 2, "id": "bbbbbbbbbbb", "title": "two",
                             "available": False}]}


class CliHarness(unittest.TestCase):
    """Runs a command with a fake engine and captures both streams."""

    def run_cli(self, argv, engine=None, error=None):
        engine = engine or FakeEngine()
        stdout, stderr = io.StringIO(), io.StringIO()
        patcher = (mock.patch.object(cli, "get_engine", side_effect=error)
                   if error else
                   mock.patch.object(cli, "get_engine", return_value=engine))
        with patcher, \
                mock.patch.object(sys, "stdout", stdout), \
                mock.patch.object(sys, "stderr", stderr):
            code = cli.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()


class QualityChoices(unittest.TestCase):
    def test_matches_the_downloader(self):
        # The CLI keeps its own tuple so that `doctor` does not import yt-dlp.
        # That only works while the two agree, and this is the assertion that
        # makes it true rather than hopeful.
        self.assertEqual(list(cli.QUALITIES), list(QUALITY_MAP))


class ClipArgument(unittest.TestCase):
    def test_range(self):
        self.assertEqual(parse_clip_arg("1:30-4:00"), ("1:30", "4:00"))

    def test_open_end(self):
        self.assertEqual(parse_clip_arg("90-"), ("90", None))

    def test_open_start(self):
        self.assertEqual(parse_clip_arg("-120"), (None, "120"))

    def test_lone_value_is_a_start(self):
        self.assertEqual(parse_clip_arg("1:02:03"), ("1:02:03", None))

    def test_empty(self):
        self.assertIsNone(parse_clip_arg(""))
        self.assertIsNone(parse_clip_arg(None))


class Parser(unittest.TestCase):
    def test_no_verb_is_usage(self):
        with mock.patch.object(sys, "stdout", io.StringIO()):
            self.assertEqual(cli.main([]), cli.EXIT_USAGE)

    def test_download_requires_url(self):
        with mock.patch.object(sys, "stderr", io.StringIO()), \
                self.assertRaises(SystemExit) as ctx:
            cli.main(["download"])
        self.assertEqual(ctx.exception.code, 2)

    def test_bad_quality_is_refused_not_downgraded(self):
        # Silently downloading Best because "1080" was a typo is the failure
        # this choices list exists to prevent.
        with mock.patch.object(sys, "stderr", io.StringIO()), \
                self.assertRaises(SystemExit) as ctx:
            cli.main(["download", "https://x", "-q", "1080"])
        self.assertEqual(ctx.exception.code, 2)

    def test_convert_choices(self):
        with mock.patch.object(sys, "stderr", io.StringIO()), \
                self.assertRaises(SystemExit):
            cli.main(["convert", "a.mkv", "-f", "webm"])


class Download(CliHarness):
    def test_no_wait_prints_the_task_id(self):
        code, out, _ = self.run_cli(["download", "https://x", "--no-wait"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "task123")

    def test_wait_prints_the_path(self):
        code, out, err = self.run_cli(["download", "https://x"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), r"C:\out\file.mp3")
        self.assertIn("task123", err)

    def test_a_batch_reports_its_folder_once_without_a_size(self):
        # `os.path.getsize` on a directory is 0 on Windows, so the old code
        # printed the folder twice and then "Done: 0 B" for a whole playlist.
        engine = FakeEngine({"percent": 100, "status": "Complete", "done": True,
                             "cancelled": False, "folder": r"C:\out\PL",
                             "local_path": r"C:\out\PL"})
        code, out, err = self.run_cli(["playlist", "PL1234567890", "--transcribe",
                                       "--quiet"], engine)
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), r"C:\out\PL")
        self.assertNotIn("0 B", err)

    def test_json_goes_to_stdout_only(self):
        code, out, err = self.run_cli(["download", "https://x", "--json"])
        self.assertEqual(code, 0)
        self.assertIn('"local_path"', out)
        # Progress chatter must not contaminate the document.
        self.assertNotIn("local_path", err)

    def test_clip_reaches_the_engine(self):
        engine = FakeEngine()
        self.run_cli(["download", "https://x", "--clip", "1:30-4:00",
                      "--no-wait"], engine)
        self.assertEqual(engine.calls[0][4], ("1:30", "4:00"))

    def test_cancelled_exit_code(self):
        engine = FakeEngine({"percent": 10, "status": "Cancelled", "done": True,
                             "cancelled": True})
        code, _, _ = self.run_cli(["download", "https://x"], engine)
        self.assertEqual(code, cli.EXIT_CANCELLED)

    def test_failure_exit_code(self):
        engine = FakeEngine({"percent": 10, "status": "Error", "done": True,
                             "cancelled": False, "error": "boom"})
        code, _, err = self.run_cli(["download", "https://x"], engine)
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("boom", err)

    def test_needs_cookies_points_at_signin(self):
        engine = FakeEngine({"percent": 0, "status": "Error", "done": True,
                             "cancelled": False, "error": "bot check",
                             "needs_cookies": True})
        code, _, err = self.run_cli(["download", "https://x"], engine)
        self.assertEqual(code, cli.EXIT_SIGNIN)
        self.assertIn("--signin", err)


class Transcribe(CliHarness):
    def test_url(self):
        engine = FakeEngine()
        self.run_cli(["transcribe", "https://youtu.be/x", "--no-wait"], engine)
        self.assertEqual(engine.calls[0][0], "transcribe")

    def test_missing_file_is_usage(self):
        code, _, err = self.run_cli(["transcribe", r"C:\nope\missing.mp4"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("not a file", err)

    def test_existing_file_is_absolute(self):
        engine = FakeEngine()
        here = os.path.abspath(__file__)
        code, _, _ = self.run_cli(["transcribe", here, "--no-wait"], engine)
        self.assertEqual(code, 0)


class Analyze(CliHarness):
    def test_human_readable(self):
        code, out, _ = self.run_cli(["analyze", "https://x"])
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("T"))
        self.assertIn("C", out)
        self.assertIn("audio", out)
        self.assertIn("1080p", out)

    def test_json(self):
        code, out, _ = self.run_cli(["analyze", "https://x", "--json"])
        self.assertEqual(code, 0)
        self.assertIn('"has_audio"', out)


class Playlist(CliHarness):
    def test_lists_and_skips_unavailable_when_batching(self):
        engine = FakeEngine()
        code, out, _ = self.run_cli(
            ["playlist", "PL1234567890", "--transcribe", "--no-wait"], engine)
        self.assertEqual(code, 0)
        self.assertIn("unavailable", out)
        # Only the available entry is sent, and only its id.
        self.assertEqual(engine.calls[0][1], ["aaaaaaaaaaa"])

    def test_ids_filter(self):
        engine = FakeEngine()
        self.run_cli(["playlist", "PL1234567890", "--transcribe",
                      "--ids", "1", "--no-wait"], engine)
        self.assertEqual(engine.calls[0][1], ["aaaaaaaaaaa"])

    def test_ids_that_match_nothing(self):
        code, _, err = self.run_cli(["playlist", "PL1234567890",
                                     "--transcribe", "--ids", "9"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("No videos matched", err)


class StatusAndCancel(CliHarness):
    def test_status_requires_an_engine(self):
        code, _, err = self.run_cli(["status", "abc"],
                                    error=EngineError("No running engine"))
        self.assertEqual(code, cli.EXIT_ERROR)
        self.assertIn("No running engine", err)

    def test_status_prints_a_line(self):
        code, out, _ = self.run_cli(["status", "abc"])
        self.assertEqual(code, 0)
        self.assertIn("100.0%", out)

    def test_cancel(self):
        engine = FakeEngine()
        code, out, _ = self.run_cli(["cancel", "abc"], engine)
        self.assertEqual(code, 0)
        self.assertEqual(engine.cancelled, ["abc"])


class Config(CliHarness):
    def test_set_coerces_numbers_and_keeps_strings(self):
        engine = FakeEngine()
        self.run_cli(["config", "--set", "ts_interval=60", "--set", "lang=es"],
                     engine)
        self.assertEqual(engine.calls[0][1],
                         {"ts_interval": 60, "lang": "es"})

    def test_set_without_equals_is_usage(self):
        code, _, _ = self.run_cli(["config", "--set", "nonsense"])
        self.assertEqual(code, cli.EXIT_USAGE)

    def test_a_misspelled_key_is_not_silently_ignored(self):
        # The route drops unknown keys, so without this check `--set modell=x`
        # would report success and change nothing.
        code, _, err = self.run_cli(["config", "--set", "modell=small"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("modell", err)


class Refusals(CliHarness):
    def test_busy_exit_code_and_hint(self):
        engine = FakeEngine()
        engine.download = mock.Mock(side_effect=BusyError(
            "another job", 409, {"busy_task_id": "other"}))
        code, _, err = self.run_cli(["download", "https://x"], engine)
        self.assertEqual(code, cli.EXIT_BUSY)
        self.assertIn("status other", err)

    def test_signin_exit_code(self):
        engine = FakeEngine()
        engine.analyze = mock.Mock(side_effect=SignInError(
            "sign in", 400, {"browsers": [{"name": "Firefox", "note": "close it"}]}))
        code, _, err = self.run_cli(["analyze", "https://x"], engine)
        self.assertEqual(code, cli.EXIT_SIGNIN)
        self.assertIn("Firefox", err)


class Reporter(unittest.TestCase):
    def test_silent_when_not_a_terminal(self):
        stream = io.StringIO()
        r = cli.Reporter(stream)
        r.update({"percent": 5, "status": "Downloading"})
        self.assertEqual(stream.getvalue(), "")

    def test_draws_and_clears_on_a_terminal(self):
        stream = mock.MagicMock()
        stream.isatty.return_value = True
        r = cli.Reporter(stream)
        r.update({"percent": 5, "status": "Downloading"})
        r.clear()
        written = "".join(c.args[0] for c in stream.write.call_args_list)
        self.assertIn("5.0%", written)
        self.assertIn("\r", written)


class EngineResolution(unittest.TestCase):
    """Where a command sends its requests.

    These exist because a real bug lived here: `--url` (the engine to attach to)
    and the positional `url` (the video) shared a dest, so `analyze URL` handed
    the video's address to the HTTP client as the engine's base. Every call then
    went to youtube.com/api/analyze, which answered with an HTML page that read
    exactly like a bot check. The fake-engine tests could not see it, because
    they replace get_engine wholesale.
    """

    def test_a_video_url_is_not_an_engine(self):
        args = cli.build_parser().parse_args(["analyze", "https://youtu.be/x"])
        self.assertEqual(args.url, "https://youtu.be/x")
        self.assertIsNone(getattr(args, "engine_url", None))

    def test_the_engine_flag_is_a_separate_field(self):
        args = cli.build_parser().parse_args(
            ["analyze", "https://youtu.be/x", "--url", "http://127.0.0.1:9"])
        self.assertEqual(args.url, "https://youtu.be/x")
        self.assertEqual(args.engine_url, "http://127.0.0.1:9")

    def test_download_positional_does_not_become_an_engine(self):
        args = cli.build_parser().parse_args(["download", "https://youtu.be/x"])
        self.assertIsNone(getattr(args, "engine_url", None))

    def test_without_a_flag_the_engine_is_local(self):
        args = cli.build_parser().parse_args(["analyze", "https://youtu.be/x"])
        for key, value in cli.SHARED_DEFAULTS.items():
            if not hasattr(args, key):
                setattr(args, key, value)
        with mock.patch.object(cli, "_try_attach", return_value=None), \
                mock.patch.object(cli.Engine, "in_process", return_value="local") as local:
            self.assertEqual(cli.get_engine(args), "local")
        local.assert_called_once()

    def test_an_explicit_engine_is_used(self):
        args = cli.build_parser().parse_args(
            ["analyze", "https://youtu.be/x", "--url", "http://127.0.0.1:9",
             "--token", "t"])
        for key, value in cli.SHARED_DEFAULTS.items():
            if not hasattr(args, key):
                setattr(args, key, value)
        engine = cli.get_engine(args)
        self.assertEqual(engine.base_url, "http://127.0.0.1:9")
        self.assertEqual(engine.token, "t")


class MainDispatch(unittest.TestCase):
    def test_a_cli_verb_never_opens_a_window(self):
        # `Y2obi mcp` must not pay for tkinter, WebView2 or the splash screen.
        import main as entry
        with mock.patch("app.cli.main", return_value=7) as cli_main:
            self.assertEqual(entry.main(["mcp"]), 7)
        self.assertEqual(cli_main.call_args[0][0], ["mcp"])


if __name__ == "__main__":
    unittest.main()
