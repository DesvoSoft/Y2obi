"""A small, local record of what Y2obi produced.

The task dictionary is deliberately short-lived: it is swept 15 minutes after a
job finishes, and it exists to drive one progress bar. That is the right shape
for a running job and the wrong shape for "where did that transcript go?".

This file is the other half: one compact JSON array in the app data directory,
capped at 100 entries, written atomically. It stores paths and titles, not file
contents, and never leaves the machine. The Settings panel can clear it.

The module has no Flask imports and no knowledge of tasks, so the recording
policy can be tested on its own and the history can outlive any server change.
"""

import copy
import json
import os
import tempfile
import threading
import time
import uuid

MAX_ENTRIES = 100

_lock = threading.RLock()


def _root():
    home = os.environ.get("Y2OBI_HOME")
    if home:
        return home
    return os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"), "Y2obi")


def path():
    return os.path.join(_root(), "history.json")


def _read():
    try:
        with open(path(), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [e for e in data if isinstance(e, dict)][:MAX_ENTRIES]


def _write(items):
    os.makedirs(os.path.dirname(path()), exist_ok=True)
    tmp = f"{path()}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items[:MAX_ENTRIES], f, indent=2)
    os.replace(tmp, path())


def all():
    """Newest first. A copy, so a caller cannot mutate the cache by accident."""
    with _lock:
        return copy.deepcopy(_read())


def get(entry_id):
    with _lock:
        for entry in _read():
            if entry.get("id") == entry_id:
                return copy.deepcopy(entry)
    return None


def add(entry):
    """Record one produced file or folder. Replaces an entry for the same task.

    Returns the stored entry, including the generated id and timestamp.
    """
    if not isinstance(entry, dict):
        raise TypeError("history entry must be a dict")
    with _lock:
        items = _read()
        stored = copy.deepcopy(entry)
        stored.setdefault("id", uuid.uuid4().hex)
        stored.setdefault("at", time.time())
        task = stored.get("task")
        if task:
            items = [e for e in items if e.get("task") != task]
        items.insert(0, stored)
        _write(items)
        return copy.deepcopy(stored)


def remove(entry_id):
    with _lock:
        items = _read()
        kept = [e for e in items if e.get("id") != entry_id]
        changed = len(kept) != len(items)
        if changed:
            _write(kept)
        return changed


def clear():
    with _lock:
        _write([])
