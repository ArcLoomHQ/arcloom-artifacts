"""Transactional, tenant-scoped revision catalog."""

from __future__ import annotations

import difflib
import json
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Optional, Union
from uuid import uuid4

from .backends import BlobBackend
from .merge import Conflict, combine, common_parent


Content = Union[str, bytes]


@dataclass(frozen=True)
class ArtifactRef:
    tenant_id: str
    artifact_id: str
    version: int
    sha256: str


@dataclass(frozen=True)
class Revision:
    ref: ArtifactRef
    branch: str
    parent: Optional[int]
    merged_from: Optional[int]
    restored_from: Optional[int]
    author: str
    created_at: str
    source: str
    run_id: Optional[str]
    media_type: str
    size: int


SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    tenant TEXT NOT NULL, doc TEXT NOT NULL, owner TEXT NOT NULL, media_type TEXT NOT NULL,
    PRIMARY KEY (tenant,doc)
);
CREATE TABLE IF NOT EXISTS permissions (
    tenant TEXT NOT NULL, doc TEXT NOT NULL, actor TEXT NOT NULL, role TEXT NOT NULL,
    PRIMARY KEY (tenant,doc,actor)
);
CREATE TABLE IF NOT EXISTS branches (
    tenant TEXT NOT NULL, doc TEXT NOT NULL, name TEXT NOT NULL, head INTEGER NOT NULL,
    PRIMARY KEY (tenant,doc,name)
);
CREATE TABLE IF NOT EXISTS catalog (id INTEGER PRIMARY KEY, backend TEXT NOT NULL, namespace TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS uploads (
    tenant TEXT NOT NULL, digest TEXT NOT NULL, actor TEXT NOT NULL, created REAL NOT NULL,
    PRIMARY KEY (tenant,digest)
);
CREATE TABLE IF NOT EXISTS objects (
    tenant TEXT NOT NULL, digest TEXT NOT NULL, body BLOB,
    PRIMARY KEY (tenant,digest)
);
CREATE TABLE IF NOT EXISTS revisions (
    tenant TEXT NOT NULL, doc TEXT NOT NULL, version INTEGER NOT NULL, digest TEXT NOT NULL,
    branch TEXT NOT NULL, parent INTEGER, merged_from INTEGER, restored_from INTEGER,
    author TEXT NOT NULL, created_at TEXT NOT NULL, source TEXT NOT NULL, run_id TEXT,
    size INTEGER NOT NULL, operation TEXT, signature TEXT NOT NULL,
    PRIMARY KEY (tenant,doc,version), UNIQUE (tenant,author,operation)
);
"""


def _require_names(*names: str) -> None:
    if any(not isinstance(name, str) or not name.strip() for name in names):
        raise ValueError("Expected non-empty string identifiers")


def _bytes(content: Content) -> bytes:
    if isinstance(content, str):
        return content.encode("utf-8")
    if not isinstance(content, bytes):
        raise TypeError("Content must be text or bytes")
    return content


def _ref(row: sqlite3.Row) -> ArtifactRef:
    return ArtifactRef(row["tenant"], row["doc"], row["version"], row["digest"])


class ArtifactStore:
    """Bind a catalog to an application-authenticated tenant and actor."""

    def __init__(self, path: Path, *, tenant_id: str, actor: str, backend: Optional[BlobBackend] = None):
        _require_names(tenant_id, actor)
        self.backend = backend
        self.tenant_id = tenant_id
        self.actor = actor
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=10)) as db:
            db.executescript(SCHEMA)
        backend_id = backend.identity if backend is not None else "sqlite"
        _require_names(backend_id)
        with self._transaction(write=True) as db:
            if db.execute("SELECT 1 FROM objects LIMIT 1").fetchone() and not db.execute("SELECT 1 FROM catalog").fetchone():
                db.execute("INSERT INTO catalog VALUES (1, 'sqlite', ?)", (uuid4().hex,))
            db.execute("INSERT OR IGNORE INTO catalog VALUES (1,?,?)", (backend_id, uuid4().hex))
            row = db.execute("SELECT * FROM catalog WHERE id=1").fetchone()
            if row["backend"] != backend_id:
                raise ValueError("This catalog belongs to another storage backend")
            scope = (row["namespace"] + tenant_id).encode("utf-8")
            self._prefix = sha256(scope).hexdigest()[:32] + "/"

    @contextmanager
    def _transaction(self, *, write=False):
        with closing(sqlite3.connect(self.path, isolation_level=None, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()

    def _access(self, db, doc, required="read"):
        row = db.execute(
            """SELECT d.owner, d.media_type, p.role FROM documents d LEFT JOIN permissions p
               ON p.tenant=d.tenant AND p.doc=d.doc AND p.actor=?
               WHERE d.tenant=? AND d.doc=?""",
            (self.actor, self.tenant_id, doc),
        ).fetchone()
        if row is None:
            raise KeyError(doc)
        if self.actor != row["owner"] and (required == "owner" or row["role"] not in (required, "write")):
            raise PermissionError(doc)
        return row["media_type"]

    def grant(self, artifact_id: str, actor: str, role: str) -> None:
        """Owner-only grant. Writes also allow reading the full revision history."""
        _require_names(actor)
        if role not in ("read", "write"):
            raise ValueError("Expected read or write")
        with self._transaction(write=True) as db:
            self._access(db, artifact_id, "owner")
            db.execute("INSERT OR REPLACE INTO permissions VALUES (?,?,?,?)",
                       (self.tenant_id, artifact_id, actor, role))

    def revoke(self, artifact_id: str, actor: str) -> None:
        with self._transaction(write=True) as db:
            self._access(db, artifact_id, "owner")
            db.execute("DELETE FROM permissions WHERE tenant=? AND doc=? AND actor=?",
                       (self.tenant_id, artifact_id, actor))

    def _get(self, db, doc, version):
        if type(version) is not int or version < 1:
            raise ValueError("Expected a positive version")
        row = db.execute("SELECT * FROM revisions WHERE tenant=? AND doc=? AND version=?",
                         (self.tenant_id, doc, version)).fetchone()
        if row is None:
            raise KeyError((doc, version))
        return _ref(row)

    def _check(self, db, ref, doc):
        if ref.tenant_id != self.tenant_id or ref.artifact_id != doc:
            raise PermissionError("Reference outside this document")
        if self._get(db, doc, ref.version) != ref:
            raise Conflict("Reference digest mismatch")

    def _head(self, db, doc, branch):
        row = db.execute("SELECT head FROM branches WHERE tenant=? AND doc=? AND name=?",
                         (self.tenant_id, doc, branch)).fetchone()
        if row is None:
            raise KeyError(branch)
        return self._get(db, doc, row["head"])

    def head(self, artifact_id: str, branch: str = "main") -> ArtifactRef:
        with self._transaction() as db:
            self._access(db, artifact_id)
            return self._head(db, artifact_id, branch)

    def ref(self, artifact_id: str, version: int) -> ArtifactRef:
        with self._transaction() as db:
            self._access(db, artifact_id)
            return self._get(db, artifact_id, version)

    def _reserve(self, digest):
        if self.backend is None:
            return
        with self._transaction(write=True) as db:
            if not db.execute("SELECT 1 FROM objects WHERE tenant=? AND digest=?",
                              (self.tenant_id, digest)).fetchone():
                db.execute("INSERT OR IGNORE INTO uploads VALUES (?,?,?,?)",
                           (self.tenant_id, digest, self.actor, time.time()))

    def _store(self, db, digest, data):
        key = (self.tenant_id, digest)
        if self.backend is None:
            db.execute("INSERT OR IGNORE INTO objects VALUES (?,?,?)", (*key, data))
            return
        if db.execute("SELECT 1 FROM objects WHERE tenant=? AND digest=?", key).fetchone():
            return
        if not db.execute("SELECT 1 FROM uploads WHERE tenant=? AND digest=?", key).fetchone():
            raise Conflict("Upload reservation expired; retry the save")
        self.backend.put(self._prefix + digest, data)
        db.execute("INSERT INTO objects VALUES (?,?,NULL)", key)
        db.execute("DELETE FROM uploads WHERE tenant=? AND digest=?", key)

    def collect_garbage(self, *, min_age_seconds: int = 86400, dry_run: bool = True) -> list[str]:
        """List or remove this actor's abandoned external uploads. Keep every committed revision."""
        if type(min_age_seconds) is not int or min_age_seconds < 0:
            raise ValueError("Expected a nonnegative retention period")
        if self.backend is None:
            return []
        with self._transaction(write=not dry_run) as db:
            rows = db.execute(
                """SELECT digest FROM uploads u WHERE tenant=? AND actor=? AND created<=?
                   AND NOT EXISTS (SELECT 1 FROM objects o WHERE o.tenant=u.tenant AND o.digest=u.digest)
                   ORDER BY digest""",
                (self.tenant_id, self.actor, time.time() - min_age_seconds),
            )
            digests = [row["digest"] for row in rows]
            if not dry_run:
                for digest in digests:
                    self.backend.delete(self._prefix + digest)
                    db.execute("DELETE FROM uploads WHERE tenant=? AND digest=?", (self.tenant_id, digest))
            return digests

    def _load(self, db, ref):
        if self.backend is None:
            data = db.execute("SELECT body FROM objects WHERE tenant=? AND digest=?",
                              (self.tenant_id, ref.sha256)).fetchone()[0]
        else:
            data = self.backend.get(self._prefix + ref.sha256)
        if sha256(data).hexdigest() != ref.sha256:
            raise OSError("Artifact integrity check failed")
        return data

    def read(self, ref: ArtifactRef) -> bytes:
        """Read an exact revision, verifying access and the content digest."""
        with self._transaction() as db:
            self._access(db, ref.artifact_id)
            self._check(db, ref, ref.artifact_id)
            return self._load(db, ref)

    def read_text(self, ref: ArtifactRef) -> str:
        return self.read(ref).decode("utf-8")

    def media_type(self, artifact_id: str) -> str:
        with self._transaction() as db:
            return self._access(db, artifact_id)

    def history(self, artifact_id: str) -> list[Revision]:
        with self._transaction() as db:
            media_type = self._access(db, artifact_id)
            rows = db.execute("SELECT * FROM revisions WHERE tenant=? AND doc=? ORDER BY version",
                              (self.tenant_id, artifact_id))
            return [
                Revision(_ref(row), row["branch"], row["parent"], row["merged_from"], row["restored_from"],
                         row["author"], row["created_at"], row["source"], row["run_id"], media_type, row["size"])
                for row in rows
            ]

    def diff(self, before: ArtifactRef, after: ArtifactRef) -> str:
        """Compare two UTF-8 versions of one document as a unified diff."""
        if before.artifact_id != after.artifact_id:
            raise ValueError("Expected versions of one document")
        lines = difflib.unified_diff(
            self.read_text(before).splitlines(keepends=True),
            self.read_text(after).splitlines(keepends=True),
            fromfile=f"v{before.version}", tofile=f"v{after.version}",
        )
        return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)

    def create(self, artifact_id: str, content: Content, *, media_type: Optional[str] = None,
               source: str = "create", run_id: Optional[str] = None, operation_id: Optional[str] = None) -> ArtifactRef:
        if media_type is None:
            media_type = "text/plain" if isinstance(content, str) else "application/octet-stream"
        _require_names(media_type)
        return self._commit(artifact_id, None, content, "main", source, run_id, operation_id, media_type=media_type)

    def update(self, base: ArtifactRef, content: Content, *, branch: str = "main", source: str = "edit",
               run_id: Optional[str] = None, operation_id: Optional[str] = None) -> ArtifactRef:
        """Append if base is still the branch head. A stale writer gets Conflict."""
        return self._commit(base.artifact_id, base, content, branch, source, run_id, operation_id)

    def rollback(self, base: ArtifactRef, target: ArtifactRef, *, branch: str = "main",
                 run_id: Optional[str] = None, operation_id: Optional[str] = None) -> ArtifactRef:
        """Restore the target content as a new revision on the chosen branch."""
        return self._commit(base.artifact_id, base, self.read(target), branch, "rollback",
                            run_id, operation_id, restored=target)

    def fork(self, base: ArtifactRef, name: str) -> ArtifactRef:
        """Point a new branch at an existing version without copying the content."""
        _require_names(name)
        with self._transaction(write=True) as db:
            self._access(db, base.artifact_id, "write")
            self._check(db, base, base.artifact_id)
            inserted = db.execute("INSERT OR IGNORE INTO branches VALUES (?,?,?,?)",
                                  (self.tenant_id, base.artifact_id, name, base.version))
            if not inserted.rowcount and self._head(db, base.artifact_id, name) != base:
                raise Conflict("Branch name already points to a different version")
        return base

    def merge(self, base: ArtifactRef, other: ArtifactRef, *, branch: str = "main",
              resolved: Optional[Content] = None, run_id: Optional[str] = None,
              operation_id: Optional[str] = None, source_branch: Optional[str] = None) -> ArtifactRef:
        """Merge two exact revisions. Provide resolved content for conflicts and binary files."""
        doc = base.artifact_id
        with self._transaction() as db:
            media_type = self._access(db, doc, "write")
            self._check(db, base, doc)
            self._check(db, other, doc)
            if resolved is None:
                rows = db.execute(
                    "SELECT version,parent,merged_from FROM revisions WHERE tenant=? AND doc=?",
                    (self.tenant_id, doc),
                )
                graph = {row["version"]: (row["parent"], row["merged_from"]) for row in rows}
                ancestor = common_parent(graph, base.version, other.version)
                original = self._get(db, doc, ancestor)
                resolved = combine(
                    self._load(db, original), self._load(db, base), self._load(db, other), media_type,
                )
        return self._commit(doc, base, resolved, branch, "merge", run_id, operation_id, merged=other,
                            source_branch=source_branch)

    def _commit(self, doc, base, content, branch, source, run_id, operation_id, *,
                media_type=None, restored=None, merged=None, source_branch=None):
        _require_names(doc, branch, source)
        if operation_id is not None:
            _require_names(operation_id)
        if run_id is not None:
            _require_names(run_id)
        data = _bytes(content)
        digest = sha256(data).hexdigest()
        parent = base.version if base else None
        rollback = restored.version if restored else None
        other = merged.version if merged else None
        signature = json.dumps([doc, branch, parent, digest, source, media_type, rollback, other])
        self._reserve(digest)
        with self._transaction(write=True) as db:
            if base:
                self._access(db, doc, "write")
                self._check(db, base, doc)
                for linked in (restored, merged):
                    if linked:
                        self._check(db, linked, doc)
            if operation_id is not None:
                prior = db.execute(
                    "SELECT * FROM revisions WHERE tenant=? AND author=? AND operation=?",
                    (self.tenant_id, self.actor, operation_id),
                ).fetchone()
                if prior:
                    if prior["signature"] != signature:
                        raise Conflict("Operation already used with different input")
                    return _ref(prior)
            if source_branch is not None and self._head(db, doc, source_branch) != merged:
                raise Conflict("Review branch advanced before publication")
            if base is None:
                if db.execute("SELECT 1 FROM documents WHERE tenant=? AND doc=?", (self.tenant_id, doc)).fetchone():
                    raise Conflict("Artifact already exists")
                db.execute("INSERT INTO documents VALUES (?,?,?,?)", (self.tenant_id, doc, self.actor, media_type))
            elif self._head(db, doc, branch) != base:
                raise Conflict("Branch advanced; reload the latest version or fork the original")
            version = db.execute(
                "SELECT COALESCE(MAX(version),0)+1 FROM revisions WHERE tenant=? AND doc=?",
                (self.tenant_id, doc),
            ).fetchone()[0]
            self._store(db, digest, data)
            db.execute(
                """INSERT INTO revisions(tenant,doc,version,digest,branch,parent,merged_from,restored_from,
                   author,created_at,source,run_id,size,operation,signature) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (self.tenant_id, doc, version, digest, branch, parent, other, rollback, self.actor,
                 datetime.now(timezone.utc).isoformat(), source, run_id, len(data), operation_id, signature),
            )
            db.execute("INSERT OR REPLACE INTO branches VALUES (?,?,?,?)", (self.tenant_id, doc, branch, version))
            return ArtifactRef(self.tenant_id, doc, version, digest)
