import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from arcloom_artifacts import ArtifactStore, FileBackend, S3Backend


class BackendTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def open(self, backend, actor="author"):
        return ArtifactStore(self.folder / "index.sqlite", tenant_id="team", actor=actor, backend=backend)

    def test_file_roundtrip_and_backend_binding(self):
        backend = FileBackend(self.folder / "files")
        store = self.open(backend)
        first = store.create("../user-name", b"pdf")
        second = store.update(first, b"pdf")
        self.assertEqual(first.sha256, second.sha256)
        self.assertEqual(self.open(backend).read(first), b"pdf")
        self.assertEqual(len([path for path in backend.directory.rglob("*") if path.is_file()]), 1)
        with self.assertRaises(ValueError):
            self.open(None)
        with self.assertRaises(ValueError):
            backend.get("../outside")

    def test_gc_only_removes_abandoned_objects(self):
        backend = FileBackend(self.folder / "files")
        store = self.open(backend)
        first = store.create("main", b"before")
        put = backend.put

        def interrupted(key, content):
            put(key, content)
            raise OSError("lost connection")

        backend.put = interrupted
        with self.assertRaises(OSError):
            store.update(first, b"abandoned")
        self.assertEqual(store.head("main"), first)
        self.assertEqual(len(store.collect_garbage(min_age_seconds=0)), 1)
        self.assertEqual(self.open(backend, "other").collect_garbage(min_age_seconds=0), [])
        self.assertEqual(store.collect_garbage(), [])
        self.assertEqual(len(store.collect_garbage(min_age_seconds=0, dry_run=False)), 1)
        self.assertEqual(store.read(first), b"before")
        backend.put = put
        second = store.update(first, b"abandoned")
        self.assertEqual(store.collect_garbage(min_age_seconds=0, dry_run=False), [])
        self.assertEqual(store.read(second), b"abandoned")

    def test_s3_client_contract_and_integrity(self):
        client = Mock()
        backend = S3Backend(client, "bucket")
        store = self.open(backend)
        ref = store.create("image", b"sample")
        key = client.put_object.call_args.kwargs["Key"]
        self.assertTrue(key.startswith("arcloom/"))
        client.get_object.return_value = {"Body": io.BytesIO(b"sample")}
        self.assertEqual(store.read(ref), b"sample")
        client.get_object.assert_called_once_with(Bucket="bucket", Key=key)
        client.get_object.return_value = {"Body": io.BytesIO(b"damaged")}
        with self.assertRaises(OSError):
            store.read(ref)
