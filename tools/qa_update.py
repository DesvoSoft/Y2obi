"""Prove the updater in the built exe: persistence and a real self-replace.

    pyinstaller build.spec
    python tools/qa_update.py

`tools/qa_exe.py` drives the app, its binaries and its APIs. This is the other
half of the release gate: the one thing the unit tests cannot prove is that a
downloaded exe can replace the exe that is running.

It copies `dist/Y2obi.exe` to a throwaway folder under the image name
`Y2obiQa.exe` and works only on that copy, so a failure can never touch the
build in `dist`. The fake staged version is deliberately newer than the running
build; the helper does not inspect the file's own version, so this exercises
the exact copy/rename/wait/relaunch path a real release uses.

Requires network for the live release check (the first step). This is a release
gate, not part of the unit suite. Close any running Y2obi first: the
single-instance mutex is real and will make the copy bow out.

Exit code 0 means every check passed.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import tools.qa_exe as qa  # noqa: E402
from app.version import VERSION, is_newer  # noqa: E402

DIST_EXE = os.path.join(ROOT, "dist", "Y2obi.exe")
IMAGE = "Y2obiQa.exe"

_checks = 0
_failures = []


def check(name, ok, detail=""):
    global _checks
    _checks += 1
    print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        _failures.append(name)


def _read_session(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _api(app, path, method="GET", attempts=40):
    last = None
    for _ in range(attempts):
        try:
            return app.api(path, method=method)
        except Exception as e:  # Flask is still finishing its bind
            last = e
            time.sleep(0.25)
    raise last


def _wait_checked(app, timeout=30):
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        status, last = _api(app, "/api/update")
        if status == 200 and isinstance(last, dict) and last.get("checked"):
            return last
        time.sleep(0.5)
    return last


def _wait_session(path, predicate, timeout=60):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = _read_session(path)
        if last and predicate(last):
            return last
        time.sleep(0.25)
    return last


def _kill_copy():
    subprocess.run(["taskkill", "/IM", IMAGE, "/T", "/F"], capture_output=True)


def main():
    if not os.path.isfile(DIST_EXE):
        raise SystemExit(f"{DIST_EXE} is missing; run pyinstaller build.spec first")
    if qa._y2obi_already_running():
        raise SystemExit("close the running Y2obi first: the single-instance lock is real")
    running = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {IMAGE}"],
                             capture_output=True, text=True).stdout
    if IMAGE.lower() in running.lower():
        raise SystemExit(f"a previous {IMAGE} is still running; close it (or taskkill /IM {IMAGE} /F)")

    sandbox = tempfile.mkdtemp(prefix="y2obi_qa_update_")
    target = os.path.join(sandbox, "app", IMAGE)
    session = os.path.join(sandbox, "session.json")
    home = os.path.join(sandbox, "home")
    updates = os.path.join(home, "updates")
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copy2(DIST_EXE, target)
        qa.EXE = target
        # Keep the WebView2 profile, the onefile payload and the config inside
        # the sandbox so the real profile is never involved.
        os.environ["LOCALAPPDATA"] = os.path.join(sandbox, "localappdata")
        os.environ["TEMP"] = os.path.join(sandbox, "temp")
        os.environ["TMP"] = os.environ["TEMP"]
        os.makedirs(os.environ["TEMP"], exist_ok=True)

        def start():
            app = qa.App(sandbox)
            try:
                os.unlink(session)
            except OSError:
                pass
            app.start()
            return app

        print("\n-- 1. the check survives a restart --")
        app = start()
        first = _wait_checked(app)
        check("the first launch ran the check", bool(first.get("checked")),
              str(first.get("latest")))
        check("it recorded a release tag", bool(first.get("latest")),
              str(first.get("latest")))
        latest = first.get("latest") or ""
        check("availability matches the version comparison",
              first.get("available") == is_newer(latest, VERSION),
              f"{latest} vs {VERSION}")
        checked_at = first.get("checked_at")
        app.stop()
        time.sleep(1.0)

        app = start()
        # Deliberately before the background check has had time to run: this
        # is the exact moment the old build answered "nothing".
        status, second = _api(app, "/api/update")
        check("the route answers immediately after restart", status == 200)
        check("the checked flag survived the restart", second.get("checked") is True)
        check("the release survived the restart",
              second.get("latest") == latest, f"{second.get('latest')} vs {latest}")
        check("the timestamp survived the restart",
              second.get("checked_at") == checked_at,
              f"{second.get('checked_at')} vs {checked_at}")
        app.stop()
        time.sleep(1.0)

        print("\n-- 2. the downloaded exe replaces the running one --")
        os.makedirs(updates, exist_ok=True)
        staged = os.path.join(updates, "Y2obiQa-99.0.0.exe")
        shutil.copyfile(target, staged)
        with open(staged, "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        staged_mtime = os.path.getmtime(staged)
        target_mtime = os.path.getmtime(target)

        cfg_path = os.path.join(home, "config.json")
        try:
            with open(cfg_path, encoding="utf-8") as f:
                cfg = json.load(f)
        except (OSError, ValueError):
            cfg = {}
        cfg["update_check"] = True
        cfg["update_state"] = {
            "checked_at": time.time(),
            "latest": "99.0.0",
            "url": "https://github.com/DesvoSoft/Y2obi/releases/tag/v99.0.0",
            "notes": "qa_update staged copy",
            "published_at": None,
            "asset": None,
            "staged": {"version": "99.0.0", "path": staged,
                       "sha256": sha, "size": os.path.getsize(staged)},
            "skipped": None,
        }
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)

        app = start()
        status, ready = _api(app, "/api/update")
        check("the staged update is visible after startup",
              status == 200 and isinstance(ready.get("staged"), dict)
              and ready["staged"].get("version") == "99.0.0",
              str(ready.get("staged")))
        check("the phase is ready", ready.get("phase") == "ready",
              str(ready.get("phase")))
        old_port, old_token = app.port, app.token

        status, install = _api(app, "/api/update/install", method="POST")
        check("install accepts the verified exe",
              status == 200 and install.get("restarting") is True,
              f"{status} {install}")

        # No page is calling Api.quit here, so this exercises the 5 s os._exit
        # fallback and then the helper's wait-for-pid.
        deadline = time.time() + 30
        while time.time() < deadline and app.proc.poll() is None:
            time.sleep(0.5)
        check("the old process exits on its own", app.proc.poll() is not None,
              f"code {app.proc.poll()}")

        fresh = _wait_session(
            session,
            lambda s: s.get("port") != old_port or s.get("token") != old_token,
            timeout=60)
        check("the new process publishes a new session", bool(fresh)
              and (fresh.get("port") != old_port or fresh.get("token") != old_token),
              str(fresh))
        check("the target file was replaced",
              os.path.getmtime(target) != target_mtime,
              f"{target_mtime} -> {os.path.getmtime(target)}")
        check("the swapped file is the staged copy",
              abs(os.path.getmtime(target) - staged_mtime) < 2,
              f"target {os.path.getmtime(target)} vs staged {staged_mtime}")

        if fresh:
            new_app = qa.App(sandbox)
            new_app.port = fresh["port"]
            new_app.token = fresh["token"]
            status, alive = _api(new_app, "/api/update")
            check("the relaunched app serves its API",
                  status == 200 and isinstance(alive, dict), str(status))
            check("the relaunched app is the running build",
                  alive.get("current") == VERSION, str(alive.get("current")))
    finally:
        _kill_copy()
        time.sleep(0.5)
        shutil.rmtree(sandbox, ignore_errors=True)

    print(f"\n{_checks - len(_failures)}/{_checks} checks passed")
    if _failures:
        print("FAILED: " + ", ".join(_failures))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
