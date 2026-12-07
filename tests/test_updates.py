"""Tests for app.version and app.updates. No network is touched.

What matters here is what the user is told. Announcing an update that does not
exist, or one they cannot act on, is worse than saying nothing -- so the
comparison is tested harder than the fetching is.

Run: python -m unittest discover tests
"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tests  # noqa: E402,F401

from app import updates, version  # noqa: E402


class Parsing(unittest.TestCase):
    def test_plain_and_tagged_forms_agree(self):
        for text in ("1.4.1", "v1.4.1", "V1.4.1"):
            self.assertEqual(version.as_tuple(text), (1, 4, 1))

    def test_short_versions_are_padded(self):
        self.assertEqual(version.as_tuple("2"), (2, 0, 0))
        self.assertEqual(version.as_tuple("2.1"), (2, 1, 0))

    def test_a_suffix_is_tolerated(self):
        """Tags are written by hand, so 1.5.0-beta must not crash the check."""
        self.assertEqual(version.as_tuple("v1.5.0-beta"), (1, 5, 0))

    def test_nonsense_is_none_rather_than_an_exception(self):
        for text in ("", "latest", "vNext", "..", "v.1"):
            self.assertIsNone(version.as_tuple(text), text)

    def test_our_own_constant_parses(self):
        self.assertIsNotNone(version.as_tuple())


class WindowsMetadata(unittest.TestCase):
    """version_info.txt spells the version a fourth time.

    PyInstaller reads it at build time and cannot read it from Python, so it can
    only be kept in step by checking. A mismatch is invisible until someone opens
    the properties of a shipped exe and sees the wrong number.
    """

    def setUp(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "version_info.txt"), encoding="utf-8") as f:
            self.text = f.read()

    def test_the_resource_matches_the_module(self):
        major, minor, patch = version.as_tuple()
        self.assertIn(f"filevers=({major}, {minor}, {patch}, 0)", self.text)
        self.assertIn(f"prodvers=({major}, {minor}, {patch}, 0)", self.text)
        self.assertIn(f'"FileVersion", "{major}.{minor}.{patch}.0"', self.text)
        self.assertIn(f'"ProductVersion", "{major}.{minor}.{patch}.0"', self.text)


class Comparison(unittest.TestCase):
    def test_a_later_version_is_newer(self):
        for candidate in ("1.4.2", "1.5.0", "2.0.0", "v1.10.0"):
            self.assertTrue(version.is_newer(candidate, "1.4.1"), candidate)

    def test_the_same_version_is_not_newer(self):
        self.assertFalse(version.is_newer("1.4.1", "1.4.1"))
        self.assertFalse(version.is_newer("v1.4.1", "1.4.1"))

    def test_an_older_version_is_not_newer(self):
        for candidate in ("1.4.0", "1.3.9", "0.9.9"):
            self.assertFalse(version.is_newer(candidate, "1.4.1"), candidate)

    def test_ten_beats_nine(self):
        """String comparison would get this wrong, and eventually it will matter."""
        self.assertTrue(version.is_newer("1.10.0", "1.9.0"))

    def test_an_unparseable_tag_is_never_newer(self):
        """Better silent than pointing at a release nobody can identify."""
        self.assertFalse(version.is_newer("latest", "1.4.1"))
        self.assertFalse(version.is_newer("1.5.0", "garbage"))


class Checking(unittest.TestCase):
    def setUp(self):
        updates._result.clear()
        updates._result.update(updates._empty())

    def _fetch(self, payload):
        return mock.patch.object(updates, "_fetch", return_value=payload)

    def test_a_newer_release_is_reported(self):
        with self._fetch({"tag_name": "v1.5.0",
                          "html_url": "https://github.com/DesvoSoft/Y2obi/releases/tag/v1.5.0"}):
            r = updates.check(current="1.4.1", force=True)
        self.assertTrue(r["available"])
        self.assertEqual(r["latest"], "1.5.0")
        self.assertEqual(r["url"],
                         "https://github.com/DesvoSoft/Y2obi/releases/tag/v1.5.0")

    def test_the_current_release_is_not_reported(self):
        with self._fetch({"tag_name": "v1.4.1"}):
            self.assertFalse(updates.check(current="1.4.1", force=True)["available"])

    def test_a_prerelease_is_ignored(self):
        """Not something to point an ordinary user at."""
        with self._fetch({"tag_name": "v2.0.0", "prerelease": True}):
            self.assertFalse(updates.check(current="1.4.1", force=True)["available"])

    def test_a_draft_is_ignored(self):
        with self._fetch({"tag_name": "v2.0.0", "draft": True}):
            self.assertFalse(updates.check(current="1.4.1", force=True)["available"])

    def test_being_offline_is_not_an_error(self):
        with mock.patch.object(updates, "_fetch", side_effect=OSError("no network")):
            r = updates.check(current="1.4.1", force=True)
        self.assertFalse(r["available"])
        self.assertFalse(r["checked"])

    def test_a_recent_check_is_not_repeated(self):
        """One request a day. The thing being watched moves every few weeks."""
        import time
        with mock.patch.object(updates, "_fetch") as fetch:
            updates.check(current="1.4.1", last_checked=time.time())
        fetch.assert_not_called()

    def test_a_stale_check_is_repeated(self):
        import time
        with self._fetch({"tag_name": "v1.5.0"}) as fetch:
            updates.check(current="1.4.1",
                          last_checked=time.time() - updates.CHECK_INTERVAL - 1)
        fetch.assert_called_once()

    def test_the_timestamp_is_handed_back_for_persisting(self):
        seen = []
        with self._fetch({"tag_name": "v1.4.1"}):
            updates.check(current="1.4.1", force=True, save_cb=seen.append)
        self.assertEqual(len(seen), 1)

    def test_a_failing_save_does_not_break_the_check(self):
        def boom(_ts):
            raise OSError("read-only disk")
        with self._fetch({"tag_name": "v1.5.0"}):
            self.assertTrue(
                updates.check(current="1.4.1", force=True, save_cb=boom)["available"])


class Route(unittest.TestCase):
    def setUp(self):
        from app import server as srv
        self.srv = srv
        self.c = srv.app.test_client()
        updates._result.clear()
        updates._result.update(updates._empty())
        if os.path.exists(srv.CONFIG_PATH):
            os.unlink(srv.CONFIG_PATH)

    def test_the_route_answers_without_checking(self):
        with mock.patch.object(updates, "_fetch") as fetch:
            r = self.c.get("/api/update")
        self.assertEqual(r.status_code, 200)
        fetch.assert_not_called()

    def test_turning_it_off_is_honoured_by_the_route(self):
        self.c.post("/api/config", json={"update_check": False})
        body = self.c.get("/api/update").get_json()
        self.assertTrue(body["disabled"])
        self.assertFalse(body["available"])

    def test_it_is_on_unless_turned_off(self):
        self.assertTrue(self.c.get("/api/config").get_json()["update_check"])


class State(unittest.TestCase):
    """The answer has to outlive the process, not just the thread."""

    def test_seed_restores_the_persisted_answer(self):
        cfg = {"update_check": True, "update_state": {
            "checked_at": 123, "latest": "9.9.9",
            "url": "https://github.com/DesvoSoft/Y2obi/releases/tag/v9.9.9",
            "notes": "notes", "asset": None, "staged": None, "skipped": None,
        }}
        r = updates.seed(cfg)
        self.assertTrue(r["checked"])
        self.assertTrue(r["available"])
        self.assertEqual(r["latest"], "9.9.9")
        self.assertEqual(r["checked_at"], 123)

    def test_a_skipped_version_is_not_available(self):
        cfg = {"update_state": {"latest": "9.9.9", "skipped": "9.9.9"}}
        self.assertFalse(updates.seed(cfg)["available"])

    def test_seed_marks_the_automatic_check_as_off(self):
        cfg = {"update_check": False, "update_state": {"latest": "9.9.9"}}
        self.assertTrue(updates.seed(cfg)["disabled"])

    def test_seed_reads_the_old_timestamp(self):
        self.assertEqual(updates.seed({"update_checked_at": 42})["checked_at"], 42)


class Assets(unittest.TestCase):
    def test_the_exe_and_its_checksum_are_picked(self):
        release = {"assets": [
            {"name": "Y2obi.exe",
             "browser_download_url": "https://github.com/x/Y2obi.exe", "size": 123},
            {"name": "Y2obi.exe.sha256",
             "browser_download_url": "https://github.com/x/Y2obi.exe.sha256"},
        ]}
        asset = updates._pick_asset(release)
        self.assertEqual(asset["size"], 123)
        self.assertEqual(asset["sha256_url"],
                         "https://github.com/x/Y2obi.exe.sha256")

    def test_an_untrusted_download_host_is_refused(self):
        release = {"assets": [{
            "name": "Y2obi.exe",
            "browser_download_url": "https://evil.example/Y2obi.exe",
            "size": 123,
        }]}
        self.assertIsNone(updates._pick_asset(release))

    def test_a_release_without_the_exe_has_no_asset(self):
        self.assertIsNone(updates._pick_asset({"assets": []}))


class Checksums(unittest.TestCase):
    H = "a" * 64

    def test_sha256sum_forms(self):
        self.assertEqual(updates.parse_checksum(f"{self.H}  Y2obi.exe"), self.H)
        self.assertEqual(updates.parse_checksum(f"SHA256  {self.H}  Y2obi.exe"), self.H)
        self.assertEqual(updates.parse_checksum(f"{self.H} *Y2obi.exe"), self.H)

    def test_a_bare_hash_is_accepted(self):
        self.assertEqual(updates.parse_checksum(self.H), self.H)

    def test_another_file_is_not_matched(self):
        self.assertIsNone(updates.parse_checksum(f"{self.H}  other.exe"))

    def test_a_byte_order_mark_is_ignored(self):
        self.assertEqual(updates.parse_checksum(f"\ufeff{self.H}  Y2obi.exe"), self.H)

    def test_no_checksum_is_an_error(self):
        with self.assertRaises(updates.UpdateError):
            updates._fetch_expected({"name": "Y2obi.exe"})


class Staging(unittest.TestCase):
    def test_the_path_lives_under_the_sandbox(self):
        with mock.patch.dict(os.environ, {"Y2OBI_HOME": r"C:\tmp\y2obi"}, clear=False):
            self.assertEqual(updates.staging_dir(), r"C:\tmp\y2obi\updates")
            self.assertTrue(updates.staged_path("1.8.0").endswith("Y2obi-1.8.0.exe"))


class Swap(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix="y2obi_swap_")
        self.target = os.path.join(self.dir, "Y2obi.exe")
        self.staged = os.path.join(self.dir, "Y2obi-1.8.0.exe")
        with open(self.target, "wb") as f:
            f.write(b"old")
        with open(self.staged, "wb") as f:
            f.write(b"new")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_the_new_file_replaces_the_old_one(self):
        sha = updates.sha256_file(self.staged)
        old = updates._swap(self.staged, self.target, sha)
        with open(self.target, "rb") as f:
            self.assertEqual(f.read(), b"new")
        with open(old, "rb") as f:
            self.assertEqual(f.read(), b"old")

    def test_a_bad_checksum_leaves_the_target_alone(self):
        with self.assertRaises(updates.UpdateError):
            updates._swap(self.staged, self.target, "0" * 64)
        with open(self.target, "rb") as f:
            self.assertEqual(f.read(), b"old")

    def test_reconcile_drops_a_staged_version_that_is_not_newer(self):
        staged = updates.staged_path(version.VERSION)
        os.makedirs(os.path.dirname(staged), exist_ok=True)
        with open(staged, "wb") as f:
            f.write(b"already running")
        cleaned = updates.reconcile({"update_state": {
            "staged": {"version": version.VERSION, "path": staged}}})
        self.assertIsNotNone(cleaned)
        self.assertIsNone(cleaned["staged"])
        self.assertFalse(os.path.exists(staged))


class Routes(unittest.TestCase):
    def setUp(self):
        from app import server as srv
        self.srv = srv
        self.c = srv.app.test_client()
        updates._result.clear()
        updates._result.update(updates._empty())
        if os.path.exists(srv.CONFIG_PATH):
            os.unlink(srv.CONFIG_PATH)

    def _seed(self, latest="99.0.0", skipped=None):
        self.srv._save_config_patch({
            "update_check": True,
            "update_state": {"checked_at": 1, "latest": latest,
                             "url": "https://github.com/DesvoSoft/Y2obi",
                             "asset": {"name": "Y2obi.exe",
                                       "url": "https://github.com/x/Y2obi.exe",
                                       "size": 1,
                                       "sha256_url": "https://github.com/x/Y2obi.exe.sha256"},
                             "staged": None, "skipped": skipped},
        })
        updates.seed(self.srv._config())

    def test_the_persisted_answer_reaches_the_route(self):
        self._seed()
        body = self.c.get("/api/update").get_json()
        self.assertTrue(body["available"])
        self.assertEqual(body["latest"], "99.0.0")

    def test_a_manual_check_reports_a_new_release(self):
        with mock.patch.object(updates, "_fetch",
                               return_value={"tag_name": "v99.0.0",
                                             "html_url": "https://github.com/x"}):
            r = self.c.post("/api/update/check")
        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertTrue(body["ok"])
        self.assertTrue(body["update"]["available"])

    def test_skip_hides_and_clear_brings_it_back(self):
        self._seed()
        self.c.post("/api/update/skip", json={"version": "99.0.0"})
        self.assertFalse(self.c.get("/api/update").get_json()["available"])
        self.c.post("/api/update/skip", json={"clear": True})
        self.assertTrue(self.c.get("/api/update").get_json()["available"])

    def test_a_successful_download_stages_the_update(self):
        import time
        self._seed()
        fake = {"path": os.path.join(updates.staging_dir(), "Y2obi-99.0.0.exe"),
                "sha256": "a" * 64, "size": 1}
        with mock.patch.object(self.srv.sys, "frozen", True, create=True), \
             mock.patch.object(self.srv.updates, "can_write_dir", return_value=True), \
             mock.patch.object(updates, "download", return_value=fake):
            r = self.c.post("/api/update/download")
        self.assertEqual(r.status_code, 200)
        for _ in range(40):
            body = self.c.get("/api/update").get_json()
            if body["phase"] == "ready":
                break
            time.sleep(0.05)
        self.assertEqual(body["phase"], "ready")
        self.assertEqual(body["staged"]["version"], "99.0.0")
        self.assertEqual(body["staged"]["sha256"], "a" * 64)

    def test_config_patches_do_not_lose_each_other(self):
        self.srv._save_config_patch({"first": 1})
        self.srv._save_config_patch({"second": 2})
        cfg = self.srv._config()
        self.assertEqual(cfg["first"], 1)
        self.assertEqual(cfg["second"], 2)

    def test_install_spawns_the_downloaded_exe_and_restarts(self):
        import tempfile
        folder = tempfile.mkdtemp(prefix="y2obi_route_install_")
        try:
            target = os.path.join(folder, "Y2obi.exe")
            staged = os.path.join(folder, "Y2obi-99.0.0.exe")
            with open(target, "wb") as f:
                f.write(b"old")
            with open(staged, "wb") as f:
                f.write(b"new")
            sha = updates.sha256_file(staged)
            self.srv._save_config_patch({
                "update_check": True,
                "update_state": {
                    "checked_at": 1, "latest": "99.0.0",
                    "url": "https://github.com/DesvoSoft/Y2obi",
                    "asset": None,
                    "staged": {"version": "99.0.0", "path": staged,
                               "sha256": sha, "size": 3},
                    "skipped": None,
                },
            })
            updates.seed(self.srv._config())
            ready = os.path.join(folder, "install.ready")

            def fake_prepare(_staged, _sha, _target, _pid):
                with open(ready, "w", encoding="utf-8") as f:
                    f.write("ok")
                return os.path.join(folder, "install.json"), ready

            with mock.patch.object(self.srv.sys, "frozen", True, create=True), \
                 mock.patch.object(self.srv.sys, "executable", target), \
                 mock.patch.object(self.srv.updates, "can_write_dir", return_value=True), \
                 mock.patch.object(self.srv.updates, "prepare_install", side_effect=fake_prepare), \
                 mock.patch.object(self.srv.subprocess, "Popen") as popen, \
                 mock.patch.object(self.srv.threading, "Timer") as timer:
                popen.return_value.poll.return_value = None
                r = self.c.post("/api/update/install")
            self.assertEqual(r.status_code, 200, r.get_json())
            self.assertTrue(r.get_json()["restarting"])
            self.assertEqual(popen.call_args.args[0][0], staged)
            self.assertEqual(popen.call_args.args[0][1], "--finish-update")
            timer.return_value.start.assert_called_once()
        finally:
            import shutil
            shutil.rmtree(folder, ignore_errors=True)

    def test_download_without_an_update_is_rejected(self):
        r = self.c.post("/api/update/download")
        self.assertEqual(r.status_code, 400)

    def test_install_outside_the_frozen_app_is_rejected(self):
        self._seed()
        r = self.c.post("/api/update/install")
        self.assertEqual(r.status_code, 400)
        self.assertIn("release page", r.get_json()["error"].lower())


class Download(unittest.TestCase):
    PAYLOAD = b"new build" * 1000

    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp(prefix="y2obi_dl_")
        self.dest = os.path.join(self.dir, "Y2obi-9.9.9.exe")

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def _asset(self):
        import hashlib
        return {"name": "Y2obi.exe",
                "url": "https://github.com/x/Y2obi.exe",
                "size": len(self.PAYLOAD),
                "sha256_url": "https://github.com/x/Y2obi.exe.sha256"}, \
               hashlib.sha256(self.PAYLOAD).hexdigest()

    def test_a_good_download_lands_and_reports_progress(self):
        import io
        asset, sha = self._asset()

        class Fake:
            status = 200
            headers = {"Content-Length": str(len(Download.PAYLOAD))}

            def __init__(self):
                self.buf = io.BytesIO(Download.PAYLOAD)

            def read(self, n):
                return self.buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        seen = []
        with mock.patch.object(updates, "_fetch_expected", return_value=sha), \
             mock.patch.object(updates.urllib.request, "urlopen", return_value=Fake()):
            info = updates.download(asset, self.dest,
                                    progress=lambda g, t, n: seen.append((g, t)))
        with open(self.dest, "rb") as f:
            self.assertEqual(f.read(), self.PAYLOAD)
        self.assertEqual(info["sha256"], sha)
        self.assertTrue(seen)
        self.assertFalse(os.path.exists(self.dest + ".part"))

    def test_a_bad_checksum_deletes_the_partial(self):
        import io
        asset, _sha = self._asset()

        class Fake:
            status = 200
            headers = {"Content-Length": str(len(Download.PAYLOAD))}

            def __init__(self):
                self.buf = io.BytesIO(Download.PAYLOAD)

            def read(self, n):
                return self.buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(updates, "_fetch_expected", return_value="0" * 64), \
             mock.patch.object(updates.urllib.request, "urlopen", return_value=Fake()):
            with self.assertRaises(updates.UpdateError):
                updates.download(asset, self.dest)
        self.assertFalse(os.path.exists(self.dest))
        self.assertFalse(os.path.exists(self.dest + ".part"))


class Install(unittest.TestCase):
    def test_the_new_exe_installs_itself_and_relaunches(self):
        import tempfile
        folder = tempfile.mkdtemp(prefix="y2obi_install_")
        try:
            target = os.path.join(folder, "Y2obi.exe")
            staged = os.path.join(folder, "Y2obi-9.9.9.exe")
            with open(target, "wb") as f:
                f.write(b"old")
            with open(staged, "wb") as f:
                f.write(b"new")
            sha = updates.sha256_file(staged)
            state_file, ready = updates.prepare_install(staged, sha, target, 123)
            with mock.patch.object(updates, "wait_for_pid"), \
                 mock.patch.object(updates.time, "sleep"), \
                 mock.patch.object(updates, "_launch") as launch:
                self.assertEqual(updates.finish_update(state_file), 0)
            with open(target, "rb") as f:
                self.assertEqual(f.read(), b"new")
            self.assertTrue(os.path.isfile(ready))
            launch.assert_called_once_with(target)
        finally:
            import shutil
            shutil.rmtree(folder, ignore_errors=True)


class Deep(unittest.TestCase):
    """Cases that are easy to miss until a user on a strange machine hits them."""

    def setUp(self):
        from app import server as srv
        self.srv = srv
        if os.path.exists(srv.CONFIG_PATH):
            os.unlink(srv.CONFIG_PATH)
        updates._result.clear()
        updates._result.update(updates._empty())

    def tearDown(self):
        if os.path.exists(self.srv.CONFIG_PATH):
            os.unlink(self.srv.CONFIG_PATH)

    def test_corrupt_update_state_does_not_crash_seed(self):
        r = updates.seed({"update_state": {
            "checked_at": "yesterday", "latest": ["not", "a", "version"],
            "asset": "not-a-dict", "staged": "not-a-dict",
            "skipped": {"also": "wrong"},
        }})
        self.assertFalse(r["available"])
        self.assertIsNone(r["asset"])
        self.assertIsNone(r["staged"])

    def test_reconcile_clears_a_record_whose_file_is_gone(self):
        cleaned = updates.reconcile({"update_state": {
            "staged": {"version": "99.0.0", "path": r"C:\does\not\exist.exe"}}})
        self.assertIsNotNone(cleaned)
        self.assertIsNone(cleaned["staged"])

    def test_reconcile_clears_a_non_dict_staged_record(self):
        cleaned = updates.reconcile({"update_state": {"staged": "junk"}})
        self.assertIsNotNone(cleaned)
        self.assertIsNone(cleaned["staged"])

    def test_parallel_config_patches_keep_every_key(self):
        from concurrent.futures import ThreadPoolExecutor

        def write(i):
            self.srv._save_config_patch({f"k{i}": i})

        with ThreadPoolExecutor(max_workers=16) as pool:
            list(pool.map(write, range(100)))
        cfg = self.srv._config()
        self.assertEqual([cfg.get(f"k{i}") for i in range(100)], list(range(100)))

    def test_a_list_body_is_a_400_not_a_500(self):
        c = self.srv.app.test_client()
        for path in ("/api/analyze", "/api/download", "/api/config", "/api/update/skip"):
            r = c.post(path, json=[])
            self.assertNotEqual(r.status_code, 500, path)

    def test_a_string_body_is_a_400_not_a_500(self):
        c = self.srv.app.test_client()
        r = c.post("/api/analyze", data="not json",
                   content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_a_wait_for_a_live_process_can_time_out(self):
        import subprocess
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        try:
            self.assertFalse(updates.wait_for_pid(proc.pid, 0.2))
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    def test_a_dead_pid_does_not_block(self):
        self.assertTrue(updates.wait_for_pid(999999, 0.2))

    def test_cleanup_old_exe_removes_only_its_own_backups(self):
        import tempfile
        folder = tempfile.mkdtemp(prefix="y2obi_old_")
        try:
            target = os.path.join(folder, "Y2obi.exe")
            open(target, "wb").close()
            for name in ("Y2obi.exe.old", "Y2obi.exe.old-123", "something.txt"):
                open(os.path.join(folder, name), "wb").close()
            removed = updates.cleanup_old_exe(target)
            self.assertEqual(removed, 2)
            self.assertTrue(os.path.exists(os.path.join(folder, "something.txt")))
            self.assertFalse(os.path.exists(os.path.join(folder, "Y2obi.exe.old")))
        finally:
            import shutil
            shutil.rmtree(folder, ignore_errors=True)

    def test_prepare_install_writes_an_absolute_state(self):
        import tempfile
        folder = tempfile.mkdtemp(prefix="y2obi_prep_")
        try:
            target = os.path.join(folder, "Y2obi.exe")
            staged = os.path.join(folder, "staged.exe")
            for path in (target, staged):
                open(path, "wb").close()
            state_file, ready = updates.prepare_install(staged, "a" * 64, target, 1234)
            with open(state_file, encoding="utf-8") as f:
                state = json.load(f)
            self.assertEqual(state["old_pid"], 1234)
            self.assertTrue(os.path.isabs(state["target"]))
            self.assertTrue(os.path.isabs(state["staged"]))
            self.assertEqual(state["sha256"], "a" * 64)
            self.assertEqual(state["ready"], ready)
        finally:
            import shutil
            shutil.rmtree(folder, ignore_errors=True)

    def test_finish_update_refuses_a_malformed_state_without_closing_the_app(self):
        import tempfile
        folder = tempfile.mkdtemp(prefix="y2obi_badstate_")
        try:
            state_file = os.path.join(folder, "install.json")
            with open(state_file, "w", encoding="utf-8") as f:
                json.dump({"target": "", "staged": "", "old_pid": 0}, f)
            ready = os.path.join(folder, "ready")
            self.assertEqual(updates.finish_update(state_file), 1)
            self.assertFalse(os.path.exists(ready))
        finally:
            import shutil
            shutil.rmtree(folder, ignore_errors=True)

    def test_a_check_hands_the_durable_state_to_the_caller(self):
        seen = []
        with mock.patch.object(updates, "_fetch",
                               return_value={"tag_name": "v1.5.0",
                                             "html_url": "https://github.com/x/y"}):
            updates.check(current="1.4.1", force=True, save_cb=seen.append)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["latest"], "1.5.0")
        self.assertGreater(seen[0]["checked_at"], 0)


class DownloadResume(Download):
    def test_a_partial_file_resumes_with_range(self):
        import io
        import hashlib
        half = len(self.PAYLOAD) // 2
        with open(self.dest + ".part", "wb") as f:
            f.write(self.PAYLOAD[:half])

        class Fake:
            status = 206
            headers = {"Content-Length": str(len(Download.PAYLOAD) - half)}

            def __init__(self):
                self.buf = io.BytesIO(Download.PAYLOAD[half:])

            def read(self, n):
                return self.buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        asset = {"name": "Y2obi.exe", "url": "https://github.com/x/Y2obi.exe",
                 "size": len(self.PAYLOAD),
                 "sha256_url": "https://github.com/x/Y2obi.exe.sha256"}
        seen = []
        with mock.patch.object(updates, "_fetch_expected",
                               return_value=hashlib.sha256(self.PAYLOAD).hexdigest()), \
             mock.patch.object(updates.urllib.request, "urlopen", return_value=Fake()):
            updates.download(asset, self.dest,
                             progress=lambda g, t, n: seen.append(g))
        with open(self.dest, "rb") as f:
            self.assertEqual(f.read(), self.PAYLOAD)
        self.assertTrue(seen)
        self.assertGreaterEqual(seen[0], half)


if __name__ == "__main__":
    unittest.main()
