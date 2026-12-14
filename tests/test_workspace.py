import tempfile
from pathlib import Path
import unittest
from arcloom_artifacts import ArtifactStore, Conflict
from arcloom_artifacts.workspace import Draft, sections


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = ArtifactStore(Path(temp.name) / "draft.sqlite", tenant_id="a", actor="alice")
        self.initial = self.store.create("paper", "# Intro\nkeep\n# Body\nold\n# Ref\n[ref1]\n")
        self.draft = Draft.start(self.store, self.initial, "work")

    def test_review_reopen_publish_and_compensate(self):
        new = self.draft.edit(self.initial, "# Body", "revised", operation="a")
        self.assertEqual(self.store.head("paper"), self.initial)
        reopened = Draft(self.store, self.initial, "work")
        self.assertEqual(reopened.head(), new)
        self.assertEqual(self.store.read_text(new), "# Intro\nkeep\n# Body\nrevised\n# Ref\n[ref1]\n")
        with self.assertRaises(Conflict):
            reopened.publish(self.initial, operation="outdated")
        published = reopened.publish(new, operation="publish-1")
        self.assertEqual(published, reopened.publish(new, operation="publish-1"))
        undo = reopened.compensate(published, operation="undo-1")
        self.assertEqual(undo, reopened.compensate(published, operation="undo-1"))
        self.assertEqual(undo.sha256, self.initial.sha256)
        self.assertEqual(published.sha256, new.sha256)

    def test_stale_publish_and_duplicate_heading(self):
        draft = self.draft.save(self.initial, "edited", operation="b")
        self.store.update(self.initial, "human edit")
        with self.assertRaises(Conflict):
            self.draft.publish(draft, operation="conflict")
        with self.assertRaises(ValueError):
            sections("# twice\n# twice\n")
        self.assertNotIn("# sample", sections("~~~\n# sample\n~~~"))
