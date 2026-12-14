"""Streaming S3 multipart transfer for a versioned backend. Tickets stay with the trusted caller."""

from dataclasses import dataclass
from hashlib import md5, sha256
from pathlib import Path


def _digest(stream):
    checksum = sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        checksum.update(chunk)
    return checksum.hexdigest()


@dataclass(frozen=True)
class Ticket:
    namespace: str
    key: str
    upload: str
    digest: str
    size: int
    part_size: int


def begin(backend, key, file, *, part_size=5 * 1024 * 1024):
    """Create a session for a caller-controlled, unique object key."""
    path = Path(file)
    size = path.stat().st_size
    if (type(part_size) is not int or not 5 * 1024 * 1024 <= part_size <= 512 * 1024 * 1024
            or not 0 < size <= part_size * 10000 or not key):
        raise ValueError("Unsupported object or part size")
    with path.open("rb") as reader:
        digest = _digest(reader)
    name = backend.prefix + key
    opened = backend.client.create_multipart_upload(Bucket=backend.bucket, Key=name,
                                                    Metadata={"sha256":digest})
    return Ticket(backend.identity, key, opened["UploadId"], digest, size, part_size)


def _target(backend, ticket):
    if ticket.namespace != backend.identity:
        raise PermissionError("Unrelated bucket or prefix")
    return dict(Bucket=backend.bucket, Key=backend.prefix + ticket.key, UploadId=ticket.upload)


def abort(backend, ticket):
    backend.client.abort_multipart_upload(**_target(backend,ticket))


def resume(backend, ticket, file, *, progress=None):
    """Validate the local file, reuse matching remote parts and verify the completed object."""
    path = Path(file)
    client = backend.client
    target = _target(backend, ticket)
    with path.open("rb") as stream:
        if _digest(stream) != ticket.digest:
            raise ValueError("Input changed after upload started")
        stream.seek(0)
        known = {}
        cursor = 0
        while True:
            response = client.list_parts(**target, PartNumberMarker=cursor)
            for part in response.get("Parts", ()):
                known[part["PartNumber"]] = part["ETag"]
            if not response.get("IsTruncated"):
                break
            position = int(response["NextPartNumberMarker"])
            if position <= cursor:
                raise ValueError("Non-advancing part cursor")
            cursor = position
        sent = []
        digest = sha256()
        for number, body in enumerate(iter(lambda: stream.read(ticket.part_size), b""), 1):
            digest.update(body)
            tag = known.get(number)
            matched = tag is not None and tag.strip('"') == md5(body, usedforsecurity=False).hexdigest()
            if not matched:
                tag = client.upload_part(**target, PartNumber=number, Body=body)["ETag"]
            sent.append({"PartNumber":number, "ETag":tag})
            if progress is not None:
                progress(number, matched)
        if digest.hexdigest() != ticket.digest:
            raise ValueError("Input changed while uploading")
    client.complete_multipart_upload(**target, MultipartUpload={"Parts":sent})
    verify(backend, ticket)
    return ticket.digest


def verify(backend, ticket):
    """Use this read-only operation when completion may have succeeded but its receipt was lost."""
    target = _target(backend,ticket)
    target.pop("UploadId")
    body = backend.client.get_object(**target)["Body"]
    try:
        if _digest(body) != ticket.digest:
            raise ValueError("Unexpected object content")
    finally:
        body.close()
