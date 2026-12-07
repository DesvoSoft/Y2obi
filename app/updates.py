"""Know when a newer Y2obi exists, and install it when the user asks.

yt-dlp ages inside the exe. YouTube changes something every few weeks, yt-dlp
fixes it within days, and the copy frozen into a shipped binary stays broken
until a new build goes out -- so a user whose app stopped working has no way to
learn that the fix already exists.

The first version of this module only *reported* a new release. It kept the
answer in memory, so the notice survived exactly one launch and disappeared on
the next one, even though the daily-check timestamp said there was nothing new
to ask about. That is why the state is now persisted with the rest of the
config and restored before the first paint.

Two rules the updater must keep:

* **Nothing happens by itself.** A check runs on a daemon thread; downloading
  and replacing the exe only start from a click. The exe is unsigned and
  portable, so a silent install is exactly the pattern this project avoids.
* **A download is verified or it is thrown away.** The release publishes
  ``Y2obi.exe.sha256``; without a checksum the app offers the release page
  instead of running an unverified binary.

The replacement itself is done by the *new* exe: the running app spawns it with
``--finish-update <state.json>``, that process waits for the old pid to exit,
copies itself next to the old exe, swaps the files and relaunches. No .cmd, no
PowerShell, no installer -- only code that is already in the binary the user
just downloaded and verified.

Windows allows renaming a running executable, which is what makes the swap
possible without an external helper. It does *not* allow deleting one, so the
old copy is left as ``Y2obi.exe.old`` and swept on a later launch.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from app import diagnostics
from app.version import VERSION, is_newer

RELEASES_API = "https://api.github.com/repos/DesvoSoft/Y2obi/releases/latest"
RELEASES_PAGE = "https://github.com/DesvoSoft/Y2obi/releases/latest"

# Once a day. The thing being watched moves every few weeks at best, so anything
# more often is noise on someone else's server.
CHECK_INTERVAL = 24 * 60 * 60
# While the window stays open, look again this often. `check` still refuses to
# touch the network inside CHECK_INTERVAL, so a long session costs one request
# a day, not one every six hours.
PERIODIC_INTERVAL = 6 * 60 * 60
TIMEOUT = 8
MAX_METADATA_BYTES = 2 << 20
MAX_CHECKSUM_BYTES = 1 << 20

EXE_ASSET = "Y2obi.exe"
SHA_ASSET = "Y2obi.exe.sha256"
ZIP_ASSET = "Y2obi-win.zip"
CHECKSUM_ASSET = "checksum.txt"

# Only these hosts are allowed to hand us a binary or a checksum. The release
# JSON comes from GitHub over TLS, but validating the URL as well means a
# tampered response cannot point the updater at an arbitrary server.
_SAFE_HOSTS = ("github.com", "objects.githubusercontent.com")

_lock = threading.RLock()


class UpdateError(Exception):
    """A download or install that cannot continue."""


class UpdateCancelled(Exception):
    """The user asked to stop a download."""


def _empty():
    return {
        "checked": False,
        "available": False,
        "latest": None,
        "url": RELEASES_PAGE,
        "current": VERSION,
        "notes": "",
        "published_at": None,
        "asset": None,
        "staged": None,
        "skipped": None,
        "checked_at": 0,
        "error": None,
        "disabled": False,
    }


_result = _empty()


def _copy(value):
    if isinstance(value, dict):
        return {k: _copy(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_copy(v) for v in value]
    return value


def cached():
    """What the last check found. Never blocks, never raises."""
    with _lock:
        return _copy(_result)


def state():
    """The durable part of the answer, ready to be written to config.json."""
    now = cached()
    return {
        "checked_at": now["checked_at"],
        "latest": now["latest"],
        "url": now["url"],
        "notes": now["notes"],
        "published_at": now["published_at"],
        "asset": now["asset"],
        "staged": now["staged"],
        "skipped": now["skipped"],
    }


def checked_at():
    with _lock:
        return _result["checked_at"]


def seed(cfg):
    """Restore the last answer before anything asks for it.

    Without this, a launch inside the 24-hour window returns an empty result
    and the footer/badge says nothing even though a version was found moments
    earlier. That was the original bug.
    """
    stored = cfg.get("update_state")
    if not isinstance(stored, dict):
        stored = {}
    latest = str(stored.get("latest") or "").strip().lstrip("vV") or None
    skipped = str(stored.get("skipped") or "").strip().lstrip("vV") or None
    try:
        checked_at = float(stored.get("checked_at")
                           or cfg.get("update_checked_at") or 0)
    except (TypeError, ValueError):
        checked_at = 0.0
    with _lock:
        _result.update(_empty())
        _result.update({
            "checked": bool(latest) or bool(checked_at),
            "latest": latest,
            "url": _safe_url(stored.get("url"), ("github.com",)) or RELEASES_PAGE,
            "notes": str(stored.get("notes") or ""),
            "published_at": stored.get("published_at"),
            "asset": _copy(stored.get("asset")) if isinstance(stored.get("asset"), dict) else None,
            "staged": _copy(stored.get("staged")) if isinstance(stored.get("staged"), dict) else None,
            "skipped": skipped,
            # The old key is still read so an upgrade from 1.7.0 keeps the
            # "last checked" date instead of asking GitHub again immediately.
            "checked_at": checked_at,
            "disabled": not bool(cfg.get("update_check", True)),
        })
        _result["available"] = _is_available(latest, skipped)
        return cached()


def _is_available(latest, skipped=None, current=None):
    return (bool(latest)
            and is_newer(latest, current or VERSION)
            and latest != skipped)


def set_staged(staged):
    with _lock:
        _result["staged"] = _copy(staged) if staged else None
        if staged and staged.get("version"):
            _result["checked"] = True
            _result["available"] = False
        elif _result.get("latest"):
            _result["available"] = _is_available(_result["latest"], _result.get("skipped"))


def drop_staged(staged):
    """Delete the file behind a staged record. Best effort."""
    if not staged or not staged.get("path"):
        return
    try:
        os.unlink(staged["path"])
    except OSError:
        pass


def set_skipped(version):
    version = str(version or "").strip().lstrip("vV") or None
    with _lock:
        _result["skipped"] = version
        _result["available"] = _is_available(_result.get("latest"), version)
    return cached()


def _safe_url(url, hosts=_SAFE_HOSTS):
    try:
        parts = urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return ""
    if parts.scheme != "https" or parts.hostname not in hosts:
        return ""
    return parts.geturl()


def _fetch():
    req = urllib.request.Request(RELEASES_API, headers={
        "Accept": "application/vnd.github+json",
        # GitHub rejects requests with no User-Agent outright.
        "User-Agent": f"Y2obi/{VERSION}",
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        data = r.read(MAX_METADATA_BYTES + 1)
    if len(data) > MAX_METADATA_BYTES:
        raise ValueError("release metadata is larger than expected")
    parsed = json.loads(data.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("release metadata is not an object")
    return parsed


def _fetch_text(url):
    url = _safe_url(url)
    if not url:
        raise UpdateError("The release checksum is not on a trusted host.")
    req = urllib.request.Request(url, headers={"User-Agent": f"Y2obi/{VERSION}"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        data = r.read(MAX_CHECKSUM_BYTES + 1)
    if len(data) > MAX_CHECKSUM_BYTES:
        raise UpdateError("The release checksum is larger than expected.")
    return data.decode("utf-8-sig", errors="replace")


def _pick_asset(release):
    """The raw exe and the checksum that goes with it, or None.

    The workflow publishes both. A release that only has the zip is still
    announced, but the dialog sends the user to the release page rather than
    pretending it can install something it cannot verify.
    """
    assets = [a for a in (release.get("assets") or []) if isinstance(a, dict)]
    by_name = {a.get("name"): a for a in assets}
    exe = by_name.get(EXE_ASSET)
    if not exe:
        return None
    url = _safe_url(exe.get("browser_download_url"))
    if not url:
        return None
    checksum = by_name.get(SHA_ASSET) or by_name.get(CHECKSUM_ASSET)
    try:
        size = int(exe.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return {
        "name": EXE_ASSET,
        "url": url,
        "size": size,
        "sha256_name": (checksum or {}).get("name") or "",
        "sha256_url": _safe_url((checksum or {}).get("browser_download_url")),
    }


def _log(message):
    try:
        folder = diagnostics.log_dir()
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "update.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(message) + "\n")
    except OSError:
        pass


def check(current=None, force=False, save_cb=None, last_checked=0, disabled=False):
    """Ask GitHub at most once a day. Returns the same shape as cached().

    ``last_checked`` is a unix timestamp the caller persists, so closing and
    reopening the app ten times in an afternoon still makes one request.
    ``save_cb`` receives the durable state, not a bare timestamp: the answer
    has to outlive the process too.
    """
    current = current or VERSION
    if disabled and not force:
        with _lock:
            _result["disabled"] = True
        return cached()
    if not force and last_checked and time.time() - last_checked < CHECK_INTERVAL:
        return cached()

    try:
        data = _fetch()
    except (urllib.error.URLError, OSError, ValueError, TimeoutError) as e:
        # Offline, rate-limited, or GitHub having a bad day. No timestamp is
        # written, so the next launch tries again instead of pretending the
        # failed check was a successful one.
        with _lock:
            _result["error"] = str(e)
            _result["disabled"] = bool(disabled)
        _log(f"update check skipped: {e}")
        return cached()

    tag = str(data.get("tag_name") or "").strip()
    # A draft or prerelease is not something to point a user at. `/releases/latest`
    # already filters both, but a hand-made release can still name them.
    if data.get("draft") or data.get("prerelease"):
        tag = ""
    latest = tag.lstrip("vV") or None

    with _lock:
        skipped = _result.get("skipped")
        staged = _result.get("staged")
        # A newer release makes the copy waiting to install obsolete. Keeping
        # it would leave the badge saying "Restart" for a version the user no
        # longer wants; the file is only deleted when the release is newer.
        if (staged and latest and staged.get("version") != latest
                and is_newer(latest, staged.get("version"))):
            drop_staged(staged)
            staged = None
        _result.update({
            "checked": True,
            "latest": latest,
            "url": _safe_url(data.get("html_url"), ("github.com",)) or RELEASES_PAGE,
            "notes": str(data.get("body") or "")[:12000],
            "published_at": data.get("published_at"),
            "asset": _pick_asset(data),
            "staged": staged,
            "checked_at": time.time(),
            "error": None,
            "disabled": bool(disabled),
        })
        _result["available"] = _is_available(latest, skipped, current)
        result = cached()

    if save_cb:
        try:
            save_cb(state())
        except Exception:
            # A read-only config directory must not break the update check.
            pass
    if result["available"]:
        _log(f"version {result['latest']} is available (running {current})")
    return result


def check_in_background(current=None, save_cb=None, last_checked=0, disabled=False):
    """Fire the check off and return immediately."""
    t = threading.Thread(
        target=check,
        kwargs=dict(current=current, save_cb=save_cb,
                    last_checked=last_checked, disabled=disabled),
        daemon=True, name="update-check")
    t.start()
    return t


def start_periodic(enabled_cb, save_cb):
    """Keep a long-running window current without blocking anything.

    A desktop app can stay open for days. The startup check alone would leave
    it convinced it is up to date until the next launch; this wakes every six
    hours, and `check` itself still respects the 24-hour interval.
    """
    def loop():
        while True:
            time.sleep(PERIODIC_INTERVAL)
            try:
                if not enabled_cb():
                    continue
                check(current=VERSION, save_cb=save_cb,
                      last_checked=checked_at(), disabled=False)
            except Exception as e:  # pragma: no cover - defensive daemon
                _log(f"periodic update check failed: {e}")

    t = threading.Thread(target=loop, daemon=True, name="update-timer")
    t.start()
    return t


def parse_checksum(text, filename=EXE_ASSET):
    """The sha256 for ``filename`` from a sha256sum/checksum file.

    Handles the three shapes seen in the wild: ``<hash>  Y2obi.exe``,
    ``<hash> *Y2obi.exe`` and a file that contains nothing but the hash.
    """
    bare = None
    for line in str(text or "").splitlines():
        line = line.strip().lstrip("\ufeff")
        if not line:
            continue
        match = re.match(r"^(?:SHA256\s+)?([0-9a-fA-F]{64})(?:\s+\*?(.+))?$", line)
        if not match:
            continue
        name = (match.group(2) or "").strip()
        if not name:
            bare = match.group(1).lower()
            continue
        if os.path.basename(name.replace("\\", "/")) == filename:
            return match.group(1).lower()
    return bare


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fetch_expected(asset):
    if not asset.get("sha256_url"):
        raise UpdateError(
            "This release does not publish a checksum, so Y2obi will not "
            "install it automatically. Use the release page instead.")
    text = _fetch_text(asset["sha256_url"])
    expected = parse_checksum(text, asset.get("name") or EXE_ASSET)
    if not expected:
        raise UpdateError(
            "The release checksum does not name Y2obi.exe. Use the release "
            "page instead.")
    return expected


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise UpdateCancelled()


def download(asset, dest, cancel=None, progress=None):
    """Download ``asset`` to ``dest``, resuming and verifying it.

    ``progress`` is called as ``(got, total, note)``; total may be 0 when the
    server does not say. The file only appears at ``dest`` after its sha256
    matches the release's checksum.
    """
    if not asset or not _safe_url(asset.get("url")):
        raise UpdateError("The update does not have a trusted download address.")
    expected = _fetch_expected(asset)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    # An abandoned .part from a different version is 100+ MB of nothing. Only
    # one update downloads at a time, so every other partial here is stale.
    try:
        for name in os.listdir(os.path.dirname(part)):
            if name.endswith(".part") and name != os.path.basename(part):
                os.unlink(os.path.join(os.path.dirname(part), name))
    except OSError:
        pass
    got = os.path.getsize(part) if os.path.exists(part) else 0
    total = int(asset.get("size") or 0)
    last_err = None

    for attempt in range(4):
        _check_cancel(cancel)
        try:
            req = urllib.request.Request(
                asset["url"], headers={"User-Agent": f"Y2obi/{VERSION}"})
            if got:
                req.add_header("Range", f"bytes={got}-")
            with urllib.request.urlopen(req, timeout=30) as r:
                resuming = got > 0 and getattr(r, "status", 200) == 206
                if not resuming:
                    got = 0
                length = int(r.headers.get("Content-Length") or 0)
                if length:
                    total = got + length
                with open(part, "ab" if resuming else "wb") as f:
                    while True:
                        _check_cancel(cancel)
                        buf = r.read(1 << 20)
                        if not buf:
                            break
                        f.write(buf)
                        got += len(buf)
                        if progress:
                            progress(got, total, None)
            last_err = None
            break
        except UpdateCancelled:
            raise
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            last_err = e
            got = os.path.getsize(part) if os.path.exists(part) else 0
            if attempt < 3:
                if progress:
                    progress(got, total,
                             f"Interrupted, retrying ({attempt + 1}/3)...")
                time.sleep(2 * (attempt + 1))

    if last_err is not None:
        raise UpdateError(f"Download failed: {last_err}")
    if not os.path.isfile(part):
        raise UpdateError("The download produced no file.")

    actual = sha256_file(part)
    if actual != expected:
        try:
            os.unlink(part)
        except OSError:
            pass
        raise UpdateError(
            "The downloaded update failed its checksum and was deleted. "
            "Try again, or download it from the release page.")

    os.replace(part, dest)
    return {"path": dest, "sha256": actual, "size": os.path.getsize(dest)}


def staging_dir():
    """Where a downloaded update waits. Machine-local, never roaming.

    ``Y2OBI_HOME`` redirects it in tests and in the dev harness, so a test can
    never download over a real installation.
    """
    home = os.environ.get("Y2OBI_HOME")
    if home:
        base = home
    else:
        base = os.path.join(
            os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), "Y2obi")
    return os.path.join(base, "updates")


def staged_path(version):
    safe = re.sub(r"[^0-9A-Za-z._-]+", "-", str(version or "")).strip("-._")
    return os.path.join(staging_dir(), f"Y2obi-{safe or 'new'}.exe")


def can_write_dir(folder):
    """True if we can create a file beside the exe.

    A portable app can live in Program Files, on a read-only share or on a
    memory stick; the install must fail before the user waits for a download.
    """
    try:
        os.makedirs(folder, exist_ok=True)
        fd, path = tempfile.mkstemp(prefix=".y2obi-write-", dir=folder)
        os.close(fd)
        os.unlink(path)
        return True
    except OSError:
        return False


def reconcile(cfg):
    """Drop a staged update that is not newer than the running build.

    After a successful install the staged copy is already in use. Leaving it
    in config would make the new version offer to install itself forever.
    Returns the cleaned state, or None when there was nothing to clean.
    """
    stored = cfg.get("update_state")
    if not isinstance(stored, dict) or not stored.get("staged"):
        return None
    staged = stored["staged"]
    if not isinstance(staged, dict):
        cleaned = dict(stored)
        cleaned["staged"] = None
        return cleaned
    version = str(staged.get("version") or "").lstrip("vV")
    path = staged.get("path")
    stale = not version or not is_newer(version, VERSION)
    if not path or not os.path.isfile(path):
        # The staged file was moved by hand or deleted. Keeping the record
        # would make the app offer a restart that cannot work.
        stale = True
    elif stale:
        try:
            os.unlink(path)
        except OSError:
            pass
    else:
        return None
    if not stale:
        return None
    cleaned = dict(stored)
    cleaned["staged"] = None
    return cleaned


def discard_staged(version=None):
    """Delete a staged download (and its partial), optionally for one version."""
    state_now = cached()
    staged = state_now.get("staged")
    paths = []
    if staged and staged.get("path"):
        if version is None or str(version).lstrip("vV") == str(staged.get("version") or "").lstrip("vV"):
            paths.append(staged["path"])
    if version:
        paths.append(staged_path(version))
    for path in paths:
        for candidate in (path, path + ".part"):
            try:
                os.unlink(candidate)
            except OSError:
                pass
    if staged and (version is None or str(version).lstrip("vV") == str(staged.get("version") or "").lstrip("vV")):
        set_staged(None)


def _swap(staged, target, expected_sha=None):
    """Put ``staged`` at ``target``, keeping a restorable old copy.

    The running process is the old exe; Windows lets it be renamed but not
    deleted, hence the .old file. Copying first into the target directory also
    makes the move atomic when the download lives on another volume.
    """
    target = os.path.abspath(target)
    if not os.path.isfile(staged):
        raise UpdateError("The downloaded update is missing.")
    if not os.path.isfile(target):
        raise UpdateError("The running Y2obi could not be found to replace.")
    folder = os.path.dirname(target)
    if not can_write_dir(folder):
        raise UpdateError(
            "Y2obi is in a folder it cannot write to. Download the new "
            "version and replace the file manually.")

    tmp = target + ".new"
    old = target + ".old"
    try:
        os.unlink(tmp)
    except OSError:
        pass
    # A previous .old may belong to a still-running copy. A timestamped name
    # keeps this attempt possible; the next launch sweeps it.
    try:
        os.unlink(old)
    except FileNotFoundError:
        pass
    except OSError:
        old = target + f".old-{int(time.time())}"

    try:
        shutil.copy2(staged, tmp)
        actual = sha256_file(tmp)
        if expected_sha and actual != expected_sha:
            raise UpdateError("The downloaded update failed its checksum.")
        os.replace(target, old)
        try:
            os.replace(tmp, target)
        except Exception:
            os.replace(old, target)
            raise
    finally:
        try:
            if os.path.exists(tmp) and os.path.exists(target):
                os.unlink(tmp)
        except OSError:
            pass
    return old


def cleanup_old_exe(target=None):
    """Remove ``Y2obi.exe.old*`` left by an earlier update. Best effort."""
    target = target or sys_executable()
    if not target:
        return 0
    target = os.path.abspath(target)
    folder = os.path.dirname(target)
    base = os.path.basename(target) + ".old"
    try:
        names = os.listdir(folder)
    except OSError:
        return 0
    removed = 0
    for name in names:
        if name == base or name.startswith(base + "-"):
            try:
                os.unlink(os.path.join(folder, name))
                removed += 1
            except OSError:
                pass
    return removed


def sys_executable():
    import sys
    return getattr(sys, "executable", "") if getattr(sys, "frozen", False) else ""


def wait_for_pid(pid, timeout=30):
    """Block until ``pid`` exits. Returns False on timeout.

    The old window has to release its WebView2 profile and its single-instance
    mutex before the new one starts; waiting on the process handle is the
    reliable signal, polling `tasklist` is not. A timeout is reported rather
    than ignored: swapping under a process that never exited would replace the
    exe while its mutex still blocks the relaunch.
    """
    if os.name != "nt":
        return True
    import ctypes
    SYNCHRONIZE = 0x00100000
    WAIT_OBJECT_0 = 0
    handle = ctypes.windll.kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
    if not handle:
        # Already gone (or not ours to open); either way there is nothing to
        # wait for.
        return True
    try:
        return ctypes.windll.kernel32.WaitForSingleObject(
            handle, int(timeout * 1000)) == WAIT_OBJECT_0
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def prepare_install(staged, expected_sha, target, old_pid):
    """Write the little state file the new exe needs, and return its paths."""
    folder = staging_dir()
    os.makedirs(folder, exist_ok=True)
    ready = os.path.join(folder, "install.ready")
    state_file = os.path.join(folder, "install.json")
    try:
        os.unlink(ready)
    except OSError:
        pass
    payload = {
        "old_pid": int(old_pid),
        "target": os.path.abspath(target),
        "staged": os.path.abspath(staged),
        "sha256": expected_sha or "",
        "ready": ready,
    }
    tmp = state_file + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp, state_file)
    return state_file, ready


def finish_update(state_file):
    """Run inside the downloaded exe; install it and relaunch Y2obi.

    Writes the ready marker first so the old window knows the new process
    actually started before it closes. A SmartScreen block therefore leaves
    the old app open instead of closing it into nothing.
    """
    try:
        with open(state_file, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError) as e:
        _log(f"could not read install state: {e}")
        return 1

    target = st.get("target") or ""
    staged = st.get("staged") or ""
    try:
        old_pid = int(st.get("old_pid") or 0)
    except (TypeError, ValueError):
        old_pid = 0
    if not target or not staged or old_pid <= 0:
        # Write no ready marker: a malformed handoff must leave the old app
        # running, not close it into a failed install.
        _log("install state is missing target, staged or old_pid")
        return 1

    ready = st.get("ready")
    try:
        if ready:
            with open(ready, "w", encoding="utf-8") as f:
                f.write("ok")
    except OSError as e:
        _log(f"could not write ready marker: {e}")

    if not wait_for_pid(old_pid, 30):
        _log("the old Y2obi did not exit; not installing")
        return 1
    # WebView2's child processes outlive the main process for a moment and
    # hold the profile. A short pause is the difference between a clean start
    # and a window that opens with no page.
    time.sleep(2.0)

    try:
        _swap(staged, target, st.get("sha256") or None)
        _log(f"installed {os.path.basename(staged)} over {target}")
    except Exception as e:
        _log(f"install failed: {e}")
        _launch(target)
        return 1

    _launch(target)
    return 0


def _launch(target):
    try:
        subprocess.Popen([target], cwd=os.path.dirname(target) or None,
                         close_fds=True,
                         stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except OSError as e:
        _log(f"could not relaunch {target}: {e}")
        return False
    return True
