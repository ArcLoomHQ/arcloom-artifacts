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

    def edit_cell(self, expected, heading, row, column, value, *, operation):
        """Edit one simple Markdown pipe table by first-column key and header."""
        if not all(isinstance(item, str) and item.strip() for item in (row, column, value)):
            raise ValueError("Expected nonempty table address and content")
        if any(ch in value for ch in "|\r\n`") or value != value.strip():
            raise ValueError("Expected a single cell")
        text = self.store.read_text(expected)
        start, end = sections(text)[heading]
        lines = text[start:end].splitlines(keepends=True)
        table = []
        fence = None
        for n, line in enumerate(lines):
            marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
            if marker:
                token = marker[1]
                if fence is None:
                    fence = token
                elif token[0] == fence[0] and len(token) >= len(fence):
                    fence = None
            stripped = line.strip()
            if fence or not (stripped.startswith("|") and stripped.endswith("|")):
                continue
            if "\\|" in stripped or "`" in stripped or (table and table[-1][0] != n - 1):
                raise ValueError("Expected one contiguous plain text table")
            table.append((n, [cell.strip() for cell in stripped[1:-1].split("|")]))
        if len(table) < 3 or any(len(fields) != len(table[0][1]) for _, fields in table):
            raise ValueError("Malformed table")
        headers = table[0][1]
        if (len(set(headers)) != len(headers) or column not in headers[1:] or
                any(not re.fullmatch(":?-{3,}:?", item) for item in table[1][1])):
            raise ValueError("Invalid table header")
        matches = [n for n, cells in table[2:] if cells[0] == row]
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous row")
        n = matches[0]
        parts = lines[n].split("|")
        index = headers.index(column) + 1
        old = parts[index]
        left = len(old) - len(old.lstrip())
        right = len(old.rstrip()) if old.strip() else len(old)
        parts[index] = old[:left] + value + old[right:]
        lines[n] = "|".join(parts)
        try:
            return self.save(expected, text[:start] + "".join(lines) + text[end:], operation=operation)
        except Conflict as error:
            raise Conflict(f"Review cell {heading} / {row} / {column} before saving") from error

    def publish(self, approved, *, operation):
        if approved.artifact_id != self.base.artifact_id or self.head() != approved:
            raise Conflict("Review the current draft before publishing")
        return self.store.merge(self.base, approved, resolved=self.store.read(approved),
                                source_branch=self.branch, operation_id=operation)

    def compensate(self, published, *, operation):
        if published.artifact_id != self.base.artifact_id:
            raise ValueError("Unexpected document")
        return self.store.rollback(published, self.base, operation_id=operation)


class Manuscript:
    """One durable draft per task. Review and repair events must come from an authorized caller."""

    def __init__(self, draft, pages, build_index, *, revision):
        from hashlib import sha256
        import json
        self.draft = draft
        self.pages = tuple(pages)
        self.build_index = build_index
        if not self.pages or not all(isinstance(p,str) and p for p in self.pages):
            raise ValueError("Provide nonempty page text")
        manifest = [revision, draft.branch, draft.base.tenant_id, draft.base.artifact_id,
                    draft.base.version, draft.base.sha256, self.pages]
        self.name = "manuscript@1/" + sha256(json.dumps(manifest).encode()).hexdigest()

    def step(self, run, stage):
        from arcloom import Stage
        from arcloom.contracts import Reply

        draft = self.draft
        suffix = run.task.task_id + "/" + self.name
        if stage.name in ("start", "append"):
            number, base = (0, draft.base) if stage.name == "start" else stage.data
            text = draft.store.read_text(base) + self.pages[number]
            saved = draft.save(base, text, operation=f"{suffix}/page/{number}")
            run.emit("draft_saved", page=number+1, version=saved.version)
            if number+1 < len(self.pages):
                return Stage("append", (number+1, saved))
            return Stage("review", saved, wait_for="document.review")
        payload = run.event["payload"]
        head = stage.data
        if payload.get("version") != head.version or payload.get("sha256") != head.sha256:
            raise Conflict("Decision does not match this revision")
        if stage.name == "review":
            decision = payload.get("decision")
            if decision == "reject":
                return Reply("rejected", "failed")
            if decision == "edit":
                saved = draft.edit(head, payload["heading"], payload["paragraph"],
                                   operation=f"{suffix}/edit/{head.version}")
                return Stage("review", saved, wait_for="document.review")
            if decision != "approve":
                raise ValueError("Unknown decision")
            head = draft.publish(head, operation=f"{suffix}/publish/{head.version}")
            run.emit("document_published", version=head.version)
        elif stage.name != "repair":
            raise ValueError("Unexpected manuscript stage")
        try:
            self.build_index(head, f"{suffix}/index/{head.version}")
        except OSError:
            run.emit("index_pending", version=head.version)
            return Stage("repair", head, wait_for="index.retry")
        return Reply(f"published v{head.version}")
