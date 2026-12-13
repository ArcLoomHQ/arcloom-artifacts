import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from arcloom_artifacts import ArtifactStore, Conflict


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "artifacts.sqlite"
        self.author = self.store("author")
        self.first = self.author.create("report", "# 初稿\n", media_type="text/markdown", operation_id="init")

    def store(self, actor, tenant="team"):
        return ArtifactStore(self.db, tenant_id=tenant, actor=actor)

    def test_history_and_rollback_preserve_each_revision(self):
        second = self.author.update(self.first, "# 新稿\n", run_id="run-2", source="review")
        restored = self.store("author").rollback(second, self.first)
        self.assertEqual(self.author.head("report"), restored)
        self.assertEqual(restored.sha256, self.first.sha256)
        self.assertEqual(self.author.read_text(second), "# 新稿\n")
        history = self.author.history("report")
        self.assertEqual([entry.ref.version for entry in history], [1, 2, 3])
        self.assertEqual((history[-1].parent, history[-1].restored_from), (2, 1))
        self.assertEqual((history[1].source, history[1].run_id, history[1].media_type),
                         ("review", "run-2", "text/markdown"))
        self.assertIn("-# 初稿\n+# 新稿", self.author.diff(self.first, second))
        self.assertEqual(self.author.diff(self.first, restored), "")

    def test_operation_is_idempotent_even_after_later_edits(self):
        second = self.author.update(self.first, "text", run_id="one", operation_id="write")
        third = self.author.update(second, "later")
        retry = self.author.update(self.first, "text", run_id="two", operation_id="write")
        self.assertEqual(second, retry)
        self.assertEqual(self.author.head("report"), third)
        with self.assertRaises(Conflict):
            self.author.update(self.first, "different", operation_id="write")
        with self.assertRaises(Conflict):
            self.author.create("report", "another")

    def test_concurrent_updates_accept_exactly_one_writer(self):
        def save(value):
            try:
                return self.author.update(self.first, value)
            except Conflict:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(save, ["one", "two"]))
        self.assertEqual(results.count(None), 1)
        self.assertEqual(len(self.author.history("report")), 2)
        self.assertIn(self.author.head("report"), results)

    def test_access_is_scoped_and_checked_again_on_retry(self):
        guest = self.store("guest")
        other = self.store("author", "other")
        other.create("report", "team B")
        with self.assertRaises(PermissionError):
            other.read(self.first)
        with self.assertRaises(PermissionError):
            guest.history("report")
        self.author.grant("report", "guest", "read")
        self.assertEqual(guest.read_text(self.first), "# 初稿\n")
        with self.assertRaises(PermissionError):
            guest.update(self.first, "new")
        self.author.grant("report", "guest", "write")
        with self.assertRaises(PermissionError):
            guest.grant("report", "third", "write")
        guest.update(self.first, "new", operation_id="guest")
        self.author.revoke("report", "guest")
        with self.assertRaises(PermissionError):
            guest.update(self.first, "new", operation_id="guest")

    def test_binary_round_trip_and_integrity(self):
        content = bytes(range(256))
        photo = self.author.create("photo", content)
        self.assertEqual(self.author.read(photo), content)
        with self.assertRaises(Conflict):
            self.author.read(replace(photo, sha256="invalid"))
        with sqlite3.connect(self.db) as db:
            db.execute("UPDATE objects SET body=? WHERE digest=?", (b"changed", photo.sha256))
        db.close()
        with self.assertRaises(OSError):
            self.author.read(photo)
