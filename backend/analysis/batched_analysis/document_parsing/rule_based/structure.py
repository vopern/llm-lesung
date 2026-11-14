"""Building blocks of the rule-based parser: lines, quote depth, numbered runs,
and nodes from the lines that head them."""

import re
from dataclasses import dataclass

from ..parsed_document import Node
from .pages import PAGE_HEADER


@dataclass(frozen=True)
class Head:
    """Where a child starts, and what it is."""

    pos: int
    key: str  # last id segment
    label: str
    kind: str


def children(parent: Node, heads: list[Head]) -> list[Node]:
    """Children from sorted ``heads``: each runs to the next head, the last to the
    parent's end; a head the next one shares its position with is dropped.
    Duplicate keys get ``~2``, ``~3``."""
    seen: dict[str, int] = {}
    out = []
    for i, head in enumerate(heads):
        end = heads[i + 1].pos if i + 1 < len(heads) else parent.end
        if end <= head.pos:
            continue
        n = seen[head.key] = seen.get(head.key, 0) + 1
        key = head.key if n == 1 else f"{head.key}~{n}"
        out.append(Node(f"{parent.id}/{key}", head.label, head.kind, head.pos, end))
    return out


def top(doc_id: str, text: str, heads: list[Head]) -> list[Node]:
    """The top-level nodes from ``heads``; text before the first is the ``kopf``."""
    root = Node(doc_id, doc_id, "document", 0, len(text))
    nodes = children(root, heads)
    if nodes and nodes[0].start > 0:
        nodes.insert(0, Node(f"{doc_id}/kopf", "Kopf", "section", 0, nodes[0].start))
    return nodes


def lines(text: str, start: int = 0, end: int | None = None):
    """``(offset, line)`` for every line starting in ``[start, end)``."""
    end = len(text) if end is None else end
    pos = start
    while pos < end:
        nl = text.find("\n", pos)
        stop = len(text) if nl == -1 else nl
        yield pos, text[pos:stop]
        pos = stop + 1


_OPEN, _CLOSE = "„‚", "“‘"
# An Änderungsbefehl ("3. § 8c wird wie folgt geändert:", "b) Absatz 2 wird aufgehoben.")
# never stands inside a quote: a stray „ before it does not carry on.
_BEFEHL = re.compile(r"^\s*(?:\d+[a-z]?\.|[a-z]{1,2}\))\s+(?![„‚]).*\b(?:wird|werden)\b.*"
                     r"(?:geändert|gefasst|eingefügt|angefügt|gestrichen|ersetzt|aufgehoben|vorangestellt)")


def depths(text: str, start: int, end: int) -> dict[int, int]:
    """Quote depth at the start of every line in ``[start, end)``, counted from 0
    at ``start``: „ and ‚ open, “ and ‘ close, never below 0; an Änderungsbefehl
    line starts at depth 0."""
    out = {}
    depth = 0
    for pos, line in lines(text, start, end):
        if depth and _BEFEHL.match(line):
            depth = 0
        out[pos] = depth
        for ch in line:
            if ch in _OPEN:
                depth += 1
            elif ch in _CLOSE:
                depth = max(0, depth - 1)
    return out


def first_line(text: str, pos: int, limit: int = 90) -> str:
    line = text[pos:text.find("\n", pos) if "\n" in text[pos:] else len(text)].strip()
    return line[:limit]


def next_line(text: str, pos: int) -> str:
    """The first non-empty line after the line at ``pos``, without page headers."""
    for _, line in lines(text, text.find("\n", pos) + 1 if "\n" in text[pos:] else len(text)):
        if line.strip() and not PAGE_HEADER.match(line):
            return line.strip()
    return ""


def first(text: str, start: int, end: int, pattern: re.Pattern) -> int | None:
    """The offset of the first line in ``[start, end)`` matching ``pattern``."""
    for pos, line in lines(text, start, end):
        if pattern.match(line):
            return pos
    return None


ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9,
         "X": 10, "XI": 11, "XII": 12, "XIII": 13, "XIV": 14, "XV": 15}


def number(key: str) -> tuple[int, str]:
    """``(12, "a")`` for "12a": a number key's order."""
    m = re.match(r"(\d+)([a-z]*)", key)
    return (int(m.group(1)), m.group(2)) if m else (0, key)


def sequential(cands: list[tuple[int, str, str]], start: int = 1) -> list[tuple[int, str, str]]:
    """Candidates ``(pos, key, line)`` forming a run 1, 2, 3 … (``1a`` after ``1``
    allowed); others dropped."""
    out = []
    last: tuple[int, str] | None = None
    for pos, key, line in cands:
        n, suffix = number(key)
        if last is None:
            ok = n == start and not suffix
        else:
            ok = (n == last[0] + 1 and not suffix) or (n == last[0] and suffix > last[1])
        if ok:
            out.append((pos, key, line))
            last = (n, suffix)
    return out


def ascending(cands: list[tuple[int, str, str]]) -> list[tuple[int, str, str]]:
    """The longest run of candidates whose keys rise (gaps allowed): a Begründung
    skips the entries it does not explain, and a heading out of order belongs
    inside the entry before it ("Zu Nummer 4" between 74 and 75, or a run from 1
    after "Zu Nummer 2", explaining a numbered text that Nummer inserts). Between
    runs of equal length the one broken least often wins (a nested run is one
    break), then the earlier."""
    keys = [number(key) for _, key, _ in cands]
    n = len(cands)
    best: list[tuple[int, int]] = []  # per candidate: (length, -breaks) of the best run ending there
    before = [-1] * n
    for i in range(n):
        best.append((1, -1 if i else 0))  # a run starting late skips what precedes it
        for j in range(i):
            if keys[j] < keys[i]:
                score = (best[j][0] + 1, best[j][1] - (1 if i > j + 1 else 0))
                if score > best[i]:
                    best[i], before[i] = score, j
    if not n:
        return []
    final = [(length, breaks - (1 if i < n - 1 else 0)) for i, (length, breaks) in enumerate(best)]
    i = final.index(max(final))
    out = []
    while i >= 0:
        out.append(cands[i])
        i = before[i]
    return out[::-1]


def letters(cands: list[tuple[int, str, str]]) -> list[tuple[int, str, str]]:
    """Candidates whose key runs a, b, c … (or aa, bb, cc …)."""
    out = []
    expect = 0
    for pos, key, line in cands:
        if ord(key[0]) - ord("a") == expect:
            out.append((pos, key, line))
            expect += 1
    return out


def heads(text: str, start: int, end: int, pattern: re.Pattern, *,
          depth: int | None = 0, kind: str, prefix: str = "",
          seq: str | None = "numbers", label=None) -> list[Head]:
    """Heads of the lines in ``[start, end)`` matching ``pattern`` (group 1 is the
    key) at quote ``depth`` (``None``: any), filtered to a run (``numbers``,
    ``ascending``, ``letters``) or not (``None``)."""
    at = depths(text, start, end) if depth is not None else None
    cands = []
    for pos, line in lines(text, start, end):
        m = pattern.match(line)
        if m and (at is None or at[pos] == depth):
            cands.append((pos, m.group(1), line))
    if seq == "numbers":
        cands = sequential(cands)
    elif seq == "ascending":
        cands = ascending(cands)
    elif seq == "letters":
        cands = letters(cands)
    return [Head(pos, prefix + key, label(pos, line) if label else line.strip()[:90], kind)
            for pos, key, line in cands]
