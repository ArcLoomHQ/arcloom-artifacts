import tempfile
import unittest
from pathlib import Path

from arcloom_artifacts import ArtifactStore, Conflict


class BranchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = ArtifactStore(Path(folder.name) / "docs.sqlite", tenant_id="one", actor="writer")
        self.base = self.store.create("report", "title\nbody\nend\n")
        self.store.fork(self.base, "review")

    def test_separate_lines_merge_with_two_parents(self):
        left = self.store.update(self.base, "Title\nbody\nend\n")
        right = self.store.update(self.base, "title\nbody\nEnd\n", branch="review")
        self.assertEqual(self.store.head("report"), left)
        merged = self.store.merge(left, right, operation_id="one")
        self.assertEqual(self.store.merge(left, right, operation_id="one"), merged)
        self.assertEqual(self.store.read_text(merged), "Title\nbody\nEnd\n")
        self.assertEqual(self.store.head("report", "review"), right)
        info = self.store.history("report")[-1]
        self.assertEqual((info.parent, info.merged_from), (left.version, right.version))
        changed = self.store.update(right, "title\nbody\nRevised\n", branch="review")
        self.assertEqual(self.store.read_text(self.store.merge(merged, changed)), "Title\nbody\nRevised\n")

    def test_conflicts_leave_both_heads_unchanged_until_resolved(self):
        left = self.store.update(self.base, "left")
        right = self.store.update(self.base, "right", branch="review")
        with self.assertRaises(Conflict):
            self.store.merge(left, right)
        self.assertEqual(len(self.store.history("report")), 3)
        self.assertEqual(self.store.head("report"), left)
        self.assertEqual(self.store.head("report", "review"), right)
        merged = self.store.merge(left, right, resolved="left + right")
        self.assertEqual(self.store.read_text(merged), "left + right")
        with self.assertRaises(Conflict):
            self.store.merge(left, right, resolved="stale")

    def test_binary_merge_needs_explicit_resolution_if_both_changed(self):
        root = self.store.create("file", b"\x00")
        self.store.fork(root, "edit")
        left = self.store.update(root, b"\x01")
        right = self.store.update(root, b"\x02", branch="edit")
        with self.assertRaises(Conflict):
            self.store.merge(left, right)
        self.assertEqual(self.store.read(self.store.merge(left, right, resolved=b"\x03")), b"\x03")

    def test_cross_document_links_are_rejected(self):
        wrong = self.store.create("other", "unrelated")
        with self.assertRaises(PermissionError):
            self.store.merge(self.base, wrong)
        with self.assertRaises(PermissionError):
            self.store.rollback(self.base, wrong)
        self.assertEqual(self.store.head("report"), self.base)
