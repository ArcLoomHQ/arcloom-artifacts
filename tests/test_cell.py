import tempfile
from pathlib import Path
from unittest import TestCase

from arcloom_artifacts import ArtifactStore, Conflict
from arcloom_artifacts.workspace import Draft


class Table(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = ArtifactStore(Path(tmp.name) / "db", tenant_id="a", actor="editor")
        self.text = ("# Cost\r\n| id | amount | ref |\r\n|---|---:|---|\r\n"
                     "| A | 10 | [1] |\r\n| B | 10 | [2] |\r\n# Notes\r\n[1]: url\r\n")
        self.base = self.store.create("test", self.text)
        self.draft = Draft.start(self.store, self.base, "work")

    def test_exact_change_and_conflict_location(self):
        updated = self.draft.edit_cell(self.base, "# Cost", "B", "amount", "12", operation="a")
        self.assertEqual(self.store.read_text(updated), self.text.replace("B | 10", "B | 12"))
        with self.assertRaisesRegex(Conflict, "Cost / B / amount"):
            self.draft.edit_cell(self.base, "# Cost", "B", "amount", "13", operation="b")
        self.assertEqual(self.store.read_text(self.base), self.text)

    def test_reject_structure_and_duplicate_row(self):
        for value in ("x|y", "x\ny", "   "):
            with self.assertRaises(ValueError):
                self.draft.edit_cell(self.base, "# Cost", "B", "amount", value, operation="c")
        updated = self.draft.save(self.base, self.text.replace("B |", "A |"), operation="duplicate")
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            self.draft.edit_cell(updated, "# Cost", "A", "amount", "12", operation="d")
