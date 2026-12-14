"""Versioned UTF-8 workspaces. Publication and compensation always create revisions."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .merge import Conflict
from .store import ArtifactRef


def sections(text):
    """Return unique Markdown heading keys with exact source offsets outside code fences."""
    result = {}
    start, key, offset, fence = 0, None, 0, None
    for line in text.splitlines(keepends=True):
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            token = marker[1]
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence):
                fence = None
        if fence is None and re.match(r"^#{1,6} +", line):
            if key is not None:
                result[key] = (start, offset)
            key = line.strip()
            if key in result:
                raise ValueError("Ambiguous heading")
            start = offset + len(line)
        offset += len(line)
    if key is not None:
        result[key] = (start, offset)
    return result


@dataclass(frozen=True)
class Draft:
    store: object
    base: ArtifactRef
    branch: str

    @classmethod
    def start(cls, store, base, branch):
        if not branch or branch == "main":
            raise ValueError("Draft must have its own branch")
        store.fork(base, branch)
        return cls(store, base, branch)

    def head(self):
        return self.store.head(self.base.artifact_id, self.branch)

    def save(self, expected, text, *, operation):
        if expected.artifact_id != self.base.artifact_id:
            raise ValueError("Unexpected document")
        return self.store.update(expected, text, branch=self.branch, source="autosave", operation_id=operation)

    def edit(self, expected, heading, paragraph, *, operation):
        text = self.store.read_text(expected)
        start, end = sections(text)[heading]
        if sections(paragraph):
            raise ValueError("Replacement would change document structure")
        sep = "\r\n" if "\r\n" in text else "\n"
        replacement = paragraph.rstrip("\r\n") + sep
        return self.save(expected, text[:start] + replacement + text[end:], operation=operation)

    def publish(self, approved, *, operation):
        if approved.artifact_id != self.base.artifact_id or self.head() != approved:
            raise Conflict("Review the current draft before publishing")
        return self.store.merge(self.base, approved, resolved=self.store.read(approved), operation_id=operation)

    def compensate(self, published, *, operation):
        if published.artifact_id != self.base.artifact_id:
            raise ValueError("Unexpected document")
        return self.store.rollback(published, self.base, operation_id=operation)
