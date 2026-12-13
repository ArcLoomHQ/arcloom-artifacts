import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from importlib.util import find_spec
from pathlib import Path

from arcloom_artifacts import ArtifactStore


@unittest.skipUnless(find_spec("arcloom_durable"), "Install the durable extra")
class DocumentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.example = Path(__file__).resolve().parents[1] / "examples" / "document_agent.py"

    def run_event(self, action):
        result = subprocess.run(
            [sys.executable, "-B", str(self.example), action, "--directory", str(self.folder)],
            env=dict(os.environ, PYTHONUTF8="1"), capture_output=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_restart_and_completion_keep_all_drafts(self):
        for number, action in enumerate(("start", "data", "conclusion"), 1):
            self.assertEqual(self.run_event(action), f"waiting {number} {number}")
        self.assertEqual(self.run_event("data"), "idle")
        with closing(sqlite3.connect(self.folder / "workflow.sqlite")) as db:
            snapshot = db.execute("SELECT checkpoint FROM jobs").fetchone()[0]
            self.assertIn("ArtifactRef", snapshot)
            self.assertNotIn("共执行", snapshot)
            self.assertNotIn("所有查询", snapshot)
        self.assertTrue(self.run_event("approve").startswith("completed report v3 "))
        with closing(sqlite3.connect(self.folder / "workflow.sqlite")) as db:
            self.assertIsNone(db.execute("SELECT checkpoint FROM jobs").fetchone()[0])
        history = self.run_event("history").splitlines()
        self.assertEqual(len(history), 3)
        self.assertNotIn("共执行", history[0])
        self.assertIn("共执行", history[1])
        self.assertNotIn("所有查询", history[1])
        self.assertIn("所有查询", history[2])

    def test_manual_edit_cannot_be_overwritten_by_a_stale_checkpoint(self):
        self.run_event("start")
        store = ArtifactStore(self.folder / "artifacts.sqlite", tenant_id="lab", actor="writer")
        store.update(store.head("report"), "手动保存")
        self.assertEqual(self.run_event("data"), "failed artifact_conflict")
        self.assertEqual(store.read_text(store.head("report")), "手动保存")

    def test_lost_acknowledgement_reuses_committed_version(self):
        from unittest.mock import patch

        from arcloom import Profile
        from arcloom.contracts import Reply, Task, ToolCall
        from arcloom_artifacts import store_plugin, writer
        from arcloom_durable import Event, Store, Worker, Workflow

        class SaveOnce:
            name = "save-once@1"

            def step(self, session, stage):
                record = session.call_tool(ToolCall("save_markdown", {
                    "artifact_id": "report", "base_version": 0, "content": "only once",
                }))
                return Reply(str(record.result["version"]))

        artifacts = ArtifactStore(self.folder / "draft.sqlite", tenant_id="lab", actor="writer")
        profile = Profile("test", strategy=SaveOnce(), plugins=(store_plugin(artifacts), writer))
        workflow = Workflow(
            profile, "1", "start", lambda event: Task("report", "write"),
            repeatable_tools=("save_markdown",),
        )
        now = 1
        queue = Store(self.folder / "queue.sqlite", "lab", "editor", workflow, clock=lambda: now)
        queue.submit(Event("lab", "editor", "one", "start", "2026-01-01T00:00:00Z", "report"))
        create = artifacts.create

        def lost_receipt(*args, **kwargs):
            create(*args, **kwargs)
            raise ConnectionError("lost receipt")

        with patch.object(artifacts, "create", side_effect=lost_receipt):
            with self.assertRaises(ConnectionError):
                Worker(queue).run_once()
        now += 2
        result = Worker(queue).run_once()
        self.assertEqual(result.answer, "1")
        self.assertEqual(len(artifacts.history("report")), 1)
        self.assertEqual(len(queue.status("report")["runs"]), 2)
