import io
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from arcloom_artifacts import S3Backend
from arcloom_artifacts.multipart import begin, resume, verify


class Multipart(TestCase):
    def test_reject_wrong_source_before_sending(self):
        client = Mock()
        client.create_multipart_upload.return_value = {"UploadId":"demo"}
        backend = S3Backend(client,"lab")
        with TemporaryDirectory() as folder:
            path = Path(folder)/"file"
            path.write_bytes(b"source")
            ticket = begin(backend,"immutable",path)
            path.write_bytes(b"changed")
            with self.assertRaises(ValueError):
                resume(backend,ticket,path)
            with self.assertRaises(PermissionError):
                resume(S3Backend(client,"other"),ticket,path)
            client.upload_part.assert_not_called()
            body = io.BytesIO(b"unexpected")
            client.get_object.return_value = {"Body":body}
            with self.assertRaises(ValueError):
                verify(backend,ticket)
            self.assertTrue(body.closed)
