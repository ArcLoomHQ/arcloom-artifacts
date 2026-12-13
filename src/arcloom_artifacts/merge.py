"""Conservative three-way merges on exact UTF-8 lines."""

from difflib import SequenceMatcher


class Conflict(ValueError):
    """The caller's revision or operation key conflicts with committed data."""


def _ancestors(graph, start):
    seen = set()
    pending = [start]
    while pending:
        version = pending.pop()
        if version not in seen:
            seen.add(version)
            pending.extend(parent for parent in graph[version] if parent is not None)
    return seen


def common_parent(graph, left, right):
    shared = _ancestors(graph, left) & _ancestors(graph, right)
    newest = max(shared)
    if shared - _ancestors(graph, newest):
        raise Conflict("Multiple merge bases; provide resolved content")
    return newest


def _edits(original, changed):
    matcher = SequenceMatcher(None, original, changed, autojunk=False)
    for tag, start, end, first, last in matcher.get_opcodes():
        if tag != "equal":
            yield start, end, tuple(changed[first:last])


def combine(original: bytes, left: bytes, right: bytes, media_type: str) -> bytes:
    if left == right or right == original:
        return left
    if left == original:
        return right
    if not media_type.startswith("text/"):
        raise Conflict("Both binary versions changed; provide resolved content")
    lines = original.decode("utf-8").splitlines(keepends=True)
    changes = set(_edits(lines, left.decode("utf-8").splitlines(keepends=True)))
    changes.update(_edits(lines, right.decode("utf-8").splitlines(keepends=True)))
    result = []
    cursor = 0
    previous_start = -1
    for start, end, replacement in sorted(changes):
        if start < cursor or start == previous_start:
            raise Conflict("Overlapping edits; provide resolved content")
        result.extend(lines[cursor:start])
        result.extend(replacement)
        cursor = end
        previous_start = start
    result.extend(lines[cursor:])
    return "".join(result).encode("utf-8")
