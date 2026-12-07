"""Tests for app.history — the durable record behind the History panel.

Run: python -m unittest discover tests
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tests  # noqa: E402,F401

from app import history  # noqa: E402


class History(unittest.TestCase):
    def setUp(self):
        self._saved = os.environ.get("Y2OBI_HOME")
        self.root = tempfile.mkdtemp(prefix="y2obi_history_")
        os.environ["Y2OBI_HOME"] = self.root
        try:
            os.unlink(history.path())
        except OSError:
            pass

    def tearDown(self):
        try:
            os.unlink(history.path())
        except OSError:
            pass
        if self._saved is None:
            os.environ.pop("Y2OBI_HOME", None)
        else:
            os.environ["Y2OBI_HOME"] = self._saved
        import shutil
        shutil.rmtree(self.root, ignore_errors=True)

    def test_entries_are_newest_first_and_have_ids(self):
        a = history.add({"title": "first", "path": "a"})
        b = history.add({"title": "second", "path": "b"})
        items = history.all()
        self.assertEqual([e["title"] for e in items], ["second", "first"])
        self.assertTrue(a["id"] and b["id"])
        self.assertNotEqual(a["id"], b["id"])
        self.assertGreater(a["at"], 0)

    def test_the_same_task_replaces_its_entry(self):
        history.add({"task": "t1", "title": "old", "path": "a"})
        history.add({"task": "t1", "title": "new", "path": "b"})
        items = history.all()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["title"], "new")

    def test_the_file_is_capped(self):
        for i in range(history.MAX_ENTRIES + 5):
            history.add({"title": str(i), "path": str(i)})
        self.assertEqual(len(history.all()), history.MAX_ENTRIES)

    def test_remove_and_clear(self):
        entry = history.add({"title": "one", "path": "a"})
        history.add({"title": "two", "path": "b"})
        self.assertTrue(history.remove(entry["id"]))
        self.assertEqual([e["title"] for e in history.all()], ["two"])
        self.assertFalse(history.remove("nope"))
        history.clear()
        self.assertEqual(history.all(), [])

    def test_a_corrupt_file_is_empty_not_fatal(self):
        with open(history.path(), "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(history.all(), [])

    def test_a_non_list_file_is_empty(self):
        with open(history.path(), "w", encoding="utf-8") as f:
            json.dump({"not": "a list"}, f)
        self.assertEqual(history.all(), [])

    def test_get_returns_a_copy(self):
        entry = history.add({"title": "one", "path": "a"})
        fetched = history.get(entry["id"])
        fetched["title"] = "mutated"
        self.assertEqual(history.get(entry["id"])["title"], "one")


if __name__ == "__main__":
    unittest.main()
