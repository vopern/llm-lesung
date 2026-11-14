"""What any parser delivers for one document: its entries, pages, citations and
which Begründung entry explains which provision.

Entries are a tree of ``Node``s over ``text``: the top level covers the text
without gaps; at every level a node's children are contiguous and end where the
node ends; the text before its first child belongs to the node alone. Entry ids
are paths under the document id (``E/art1/nr2/§19e/abs3``).
"""

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cached_property

from backend.text import squash, squash_with_index

# Squashed characters below which a quote is not located: as in ``analysis.quotes``,
# a short quote ("Artikel 1") stands in too many places.
MIN_QUOTE_CHARS = 12


@dataclass
class Node:
    id: str  # "E/art1/nr2/§19e/abs3"
    label: str
    kind: str  # vorblatt, artikel, nummer, buchstabe, paragraph, absatz, begruendung, teil, zu, …
    start: int
    end: int
    children: list["Node"] = field(default_factory=list)
    rough: bool = False  # the inner structure is unreliable (an interleaved synopsis)

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


@dataclass(frozen=True)
class Span:
    """A character range of one document; ``focus``: checked in full, else read
    alongside (Begründung, committee version, heads)."""

    doc: str
    start: int
    end: int
    focus: bool = True


@dataclass(frozen=True)
class Citation:
    start: int
    end: int
    text: str
    paragraph: str | None  # "19e"
    artikel: str | None  # "4"
    absatz: str | None
    law: str | None  # the law as written ("des Passgesetzes", "PassG"), None: none named

    @property
    def internal(self) -> bool:
        return self.law is None or self.law.startswith(("dieses", "dieser"))


@dataclass(frozen=True)
class Pages:
    """Page number of an offset: ``starts[i]`` begins page ``numbers[i]``; before
    the first start, page ``first``."""

    starts: tuple[int, ...] = ()
    numbers: tuple[int, ...] = ()
    first: int = 1

    def page(self, offset: int) -> int:
        i = bisect_right(self.starts, offset)
        return self.numbers[i - 1] if i else self.first


DRAFT = "gesetzentwurf"
BEMPF = "beschlussempfehlung"


@dataclass
class ParsedDocument:
    id: str  # "E" for the draft, "BE90101" for Bempf 21/90101
    typ: str  # gesetzentwurf | beschlussempfehlung
    drucksache: str
    text: str
    entries: list[Node]
    pages: Pages
    citations: list[Citation]
    # Begründung entry -> the provision written for exactly it ("Zu Artikel 1 Nummer 3")
    explanations: dict[str, str]

    @cached_property
    def by_id(self) -> dict[str, Node]:
        return {n.id: n for top in self.entries for n in top.walk()}

    @cached_property
    def ordered(self) -> list[Node]:
        """Every entry, by start, the enclosing one first."""
        return sorted(self.by_id.values(), key=lambda n: (n.start, -n.end))

    @cached_property
    def _starts(self) -> list[int]:
        return [n.start for n in self.ordered]

    @cached_property
    def _explanation_of(self) -> dict[str, str]:
        return {provision: begr for begr, provision in self.explanations.items()}

    @cached_property
    def squashed(self) -> tuple[str, list[int]]:
        """``squash_with_index(text)``: the text as quotes are matched against it."""
        return squash_with_index(self.text)

    def deepest(self, offset: int) -> Node | None:
        """The deepest entry containing ``offset``."""
        best = None
        for node in self.ordered[:bisect_right(self._starts, offset)]:
            if node.start <= offset < node.end and (best is None or node.id.count("/") >= best.id.count("/")):
                best = node
        return best

    def parent(self, node: Node) -> Node | None:
        return self.by_id.get(node.id.rsplit("/", 1)[0]) if "/" in node.id else None

    def regelungstext(self) -> list[Node]:
        """The Artikel (or, in a law without Artikel, the §§): what is checked."""
        return [n for n in self.entries if n.kind == "artikel"]

    def explanation_of(self, entry_id: str) -> Node | None:
        """The Begründung entry written for exactly this provision."""
        found = self._explanation_of.get(entry_id)
        return self.by_id[found] if found else None

    def explains(self, entry_id: str) -> str | None:
        """The provision a Begründung entry explains: its own, else its nearest
        enclosing entry's."""
        node = self.by_id.get(entry_id)
        while node is not None:
            if node.id in self.explanations:
                return self.explanations[node.id]
            node = self.parent(node)
        return None

    def find(self, text: str, start: int, end: int) -> int | None:
        """Where ``text`` (squashed) first stands within ``[start, end)``."""
        squashed, index = self.squashed
        pos = squashed.find(squash(text), bisect_left(index, start), bisect_left(index, end))
        return index[pos] if pos >= 0 else None

    def quote_range(self, quote: str, prefix: bool = True, start: int = 0,
                    end: int | None = None) -> tuple[int, int] | None:
        """Where ``quote`` stands within ``[start, end)``: the whole quote, else (with
        ``prefix``, from 80 characters) its first 60, matched as ``quotes.locate``
        matches."""
        squashed, index = self.squashed
        lo = bisect_left(index, start)
        hi = len(squashed) if end is None else bisect_left(index, end)
        for candidate in _candidates(quote, prefix):
            pos = squashed.find(candidate, lo, hi)
            if pos >= 0:
                return index[pos], index[pos + len(candidate) - 1] + 1
        return None

    def locate(self, quote: str) -> tuple[str, int] | None:
        """``(entry id, page)`` of ``quote``; the document id where no entry holds it."""
        found = self.quote_range(quote)
        if found is None:
            return None
        node = self.deepest(found[0])
        return (node.id if node else self.id), self.pages.page(found[0])


def _candidates(quote: str, prefix: bool = True) -> list[str]:
    needle = squash(quote)
    if len(needle) < MIN_QUOTE_CHARS:
        return []
    return [needle] + ([needle[:60]] if prefix and len(needle) >= 80 else [])


def locate(documents: list[ParsedDocument], quote: str,
           within: Sequence[Span] = ()) -> tuple[str, str, int] | None:
    """``(document id, entry id, page)`` of ``quote``: inside ``within`` (the spans
    the finding was written on, in order of preference) before anywhere else, in
    the first document holding it whole, else its first 60 characters."""
    by_id = {doc.id: doc for doc in documents}
    for prefix in (False, True):
        if prefix and len(_candidates(quote)) < 2:
            break
        places = [(by_id[sp.doc], sp.start, sp.end) for sp in within if sp.doc in by_id]
        for doc, start, end in places + [(doc, 0, None) for doc in documents]:
            found = doc.quote_range(quote, prefix, start, end)
            if found is not None:
                node = doc.deepest(found[0])
                return doc.id, (node.id if node else doc.id), doc.pages.page(found[0])
    return None
