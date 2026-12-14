from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from arcloom import Profile, RunControl
from arcloom.contracts import Task
from arcloom_artifacts import ArtifactStore, Conflict
from arcloom_artifacts.workspace import Draft, Manuscript


class ManuscriptTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = ArtifactStore(Path(tmp.name)/"db",tenant_id="a",actor="alice")
        self.original = self.store.create("report","# Intro\nstart\n")
        self.draft = Draft.start(self.store,self.original,"review")
        self.task = Task("review-1","prepare")
        self.index_calls = []
        def index(ref, key):
            self.index_calls.append((ref,key))
            if len(self.index_calls)==1:
                raise OSError("index unavailable")
        self.profile = Profile("work",strategy=Manuscript(
            self.draft, ("# Body\nfirst\n", "# End\nlast\n"),index,revision="1"))

    def event(self, ref, **data):
        return dict(kind="document.review",payload=dict(version=ref.version,sha256=ref.sha256,**data))

    def test_pause_review_correct_publish_then_repair_only_index(self):
        signal = RunControl()
        def pause(e):
            if e.kind=="draft_saved":
                signal.pause()
        saved = self.profile.build(pause).run(self.task,control=signal)
        self.assertEqual((saved.status,self.draft.head().version), ("paused",2))
        host = self.profile.build()
        waiting = host.run(self.task,resume=saved.checkpoint)
        first = waiting.checkpoint.stage.data
        self.assertEqual(first.version,3)
        revision = self.event(first,decision="edit",heading="# Body",paragraph="fixed")
        edited = host.run(self.task,resume=waiting.checkpoint,event=revision)
        self.assertEqual(self.store.head("report"),self.original)
        with self.assertRaises(Conflict):
            host.run(self.task,resume=edited.checkpoint,event=self.event(first,decision="approve"))
        approved = self.event(edited.checkpoint.stage.data,decision="approve")
        retry = host.run(self.task,resume=edited.checkpoint,event=approved)
        self.assertEqual(retry.checkpoint.stage.wait_for,"index.retry")
        published = self.store.head("report")
        self.assertIn("fixed", self.store.read_text(published))
        event = self.event(published)
        event["kind"]="index.retry"
        done = host.run(self.task,resume=retry.checkpoint,event=event)
        self.assertEqual((done.status, published.version), ("completed",5))
        self.assertEqual(len(self.store.history("report")),5)
        self.assertEqual(self.index_calls[0],self.index_calls[1])

    def test_reject_never_publishes(self):
        waiting = self.profile.build().run(self.task)
        event = self.event(waiting.checkpoint.stage.data,decision="reject")
        result = self.profile.build().run(self.task,resume=waiting.checkpoint,event=event)
        self.assertEqual(result.status,"failed")
        self.assertEqual(self.store.head("report"),self.original)
        self.assertFalse(self.index_calls)

    def test_prevent_racing_review_edit_after_initial_read(self):
        approved = self.draft.save(self.original, "ok", operation="first")
        commit = self.store._commit
        def inject_edit(*args,**kwargs):
            if kwargs.get("merged"):
                self.draft.save(approved,"later",operation="race")
            return commit(*args,**kwargs)
        with patch.object(self.store,"_commit",side_effect=inject_edit),self.assertRaises(Conflict):
            self.draft.publish(approved,operation="publish")
        self.assertEqual(self.store.head("report"),self.original)
