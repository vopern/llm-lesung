"""A unit: the spans one part of the bill is read with, under a label."""

from collections.abc import Callable
from dataclasses import dataclass

from ...document_parsing import Node, ParsedDocument, Span

# Whether a group of consecutive entries fits a unit.
Fits = Callable[[list[Node]], bool]


@dataclass(frozen=True)
class Unit:
    label: str  # "art1_nr1-nr9", "vorblatt"
    spans: list[Span]
    shared: tuple[Span, ...] = ()  # read alongside every unit of its kind, once per batch, last

    @property
    def chars(self) -> int:
        return sum(sp.end - sp.start for sp in self.spans)


def span(doc: ParsedDocument, node: Node, focus: bool = True) -> Span:
    return Span(doc.id, node.start, node.end, focus)


def head(doc: ParsedDocument, node: Node) -> Span:
    """An entry's own text before its first child, read alongside; the whole entry
    if it has none."""
    return Span(doc.id, node.start, node.children[0].start if node.children else node.end, False)


def label(node: Node) -> str:
    return node.id.split("/", 1)[1].replace("/", "_").replace("§", "p")


def pieces(node: Node, fits: Fits) -> list[list[Node]]:
    """Groups of consecutive entries, as shallow as possible, each one that
    ``fits``: the entry itself if it fits, else its children grouped, splitting
    further down where one child alone is too large. A leaf stays whole."""
    if fits([node]) or not node.children:
        return [[node]]
    groups, cur = [], []
    for child in node.children:
        if not fits([child]):
            groups += [cur] if cur else []
            cur = []
            groups += pieces(child, fits)
            continue
        if cur and not fits(cur + [child]):
            groups.append(cur)
            cur = []
        cur.append(child)
    return groups + ([cur] if cur else [])
