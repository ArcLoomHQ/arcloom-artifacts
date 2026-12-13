import tempfile
import unittest
from pathlib import Path

from arcloom import Profile
from arcloom.contracts import Reply, Task, ToolCall
from arcloom_artifacts import ArtifactRef, ArtifactStore, store_plugin, writer


class Save:
    name = "save@1"

    def __init__(self, version):
        self.version = version

    def step(self, session, stage):
        entry = session.call_tool(ToolCall("save_markdown", {
            "artifact_id": "doc", "base_version": self.version, "content": "private draft content",
        }))
        if entry.failure:
            return Reply(entry.failure.code, "failed")
        return Reply(str(entry.result["version"]))


class PluginTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "documents.sqlite"
        self.store = ArtifactStore(self.path, tenant_id="team", actor="writer")
        self.task = Task("one", "save")

    def test_dependency_and_reference_only_observation(self):
        with self.assertRaisesRegex(ValueError, "artifacts.store@1"):
            Profile("save", strategy=Save(0), plugins=(writer,)).build()
        events = []
        profile = Profile("save", strategy=Save(0), plugins=(writer, store_plugin(self.store)))
        result = profile.build(events.append).run(self.task)
        ref = ArtifactRef(**result.state.history[0].result)
        self.assertEqual(self.store.read_text(ref), "private draft content")
        self.assertEqual(self.store.history("doc")[0].run_id, result.run_id)
        self.assertNotIn("private draft content", repr(events))
        self.assertNotIn("private draft content", repr(result.state.history))

    def test_stale_writes_and_access_denials_are_observations(self):
        base = self.store.create("doc", "start", media_type="text/markdown")
        self.store.update(base, "manual edit")
        profile = Profile("save", strategy=Save(1), plugins=(writer, store_plugin(self.store)))
        result = profile.build().run(self.task)
        self.assertEqual(result.answer, "artifact_conflict")
        guest = ArtifactStore(self.path, tenant_id="team", actor="other")
        denied = Profile("save", strategy=Save(2), plugins=(store_plugin(guest), writer))
        self.assertEqual(denied.build().run(self.task).answer, "artifact_unavailable")
        self.assertEqual(len(self.store.history("doc")), 2)

    def test_markdown_writer_protects_binary_documents(self):
        original = self.store.create("doc", b"binary")
        host = Profile("save", strategy=Save(1), plugins=(writer, store_plugin(self.store))).build()
        self.assertEqual(host.run(self.task).answer, "artifact_type_mismatch")
        self.assertEqual(self.store.head("doc"), original)
