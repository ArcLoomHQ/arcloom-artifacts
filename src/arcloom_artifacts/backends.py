"""Blob backends use catalog-generated keys only."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Protocol


class BlobBackend(Protocol):
    """A stable identity and idempotent put/delete operations on opaque keys."""

    identity: str

    def put(self, key: str, content: bytes) -> None:
        ...

    def get(self, key: str) -> bytes:
        ...

    def delete(self, key: str) -> None:
        ...


class FileBackend:
    def __init__(self, directory: Path):
        self.directory = Path(directory).resolve()
        self.identity = "files:" + str(self.directory)

    def _path(self, key):
        path = (self.directory / key).resolve()
        if self.directory not in path.parents:
            raise ValueError("Invalid storage path")
        return path

    def put(self, key, content):
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        pending = path.with_suffix(".pending")
        with pending.open("wb") as output:
            output.write(content)
            output.flush()
            os.fsync(output.fileno())
        pending.replace(path)

    def get(self, key):
        return self._path(key).read_bytes()

    def delete(self, key):
        path = self._path(key)
        path.with_suffix(".pending").unlink(missing_ok=True)
        path.unlink(missing_ok=True)


class S3Backend:
    """Use a caller-provided S3 client. Credentials stay on the client."""

    def __init__(self, client, bucket: str, prefix: str = "arcloom"):
        self.client = client
        self.bucket = bucket
        self.prefix = prefix.strip("/") + "/" if prefix.strip("/") else ""
        self.identity = f"s3:{bucket}/{self.prefix}"

    def put(self, key, content):
        self.client.put_object(Bucket=self.bucket, Key=self.prefix + key, Body=content)

    def get(self, key):
        body = self.client.get_object(Bucket=self.bucket, Key=self.prefix + key)["Body"]
        try:
            return body.read()
        finally:
            body.close()

    def delete(self, key):
        self.client.delete_object(Bucket=self.bucket, Key=self.prefix + key)
