"""The draft's Artikel as units: each whole if it fits, else split down its
structure; every piece carries its heads, its own Begründung and its slice of
the committee's version, and every other Artikel's pieces the Inkrafttreten
Artikel with its own. Law-aware: with a window, the existing §§ a piece amends
or cites count toward its size."""

import re
from collections.abc import Callable
from dataclasses import dataclass

from ...document_parsing import Node, ParsedDocument, Span
from .. import committee_alignment
from ..batches.existing_sections import section_chars
from ..existing_law_links import ExistingLawLinks
from .unit import Fits, Unit, head, label, pieces, span

# Characters of each part of the Inkrafttreten Artikel read beside the others.
SHARED_PART_CHARS = 12_000
_INKRAFTTRETEN = re.compile(r"Inkrafttreten")


@dataclass(frozen=True)
class Sizing:
    """How large a group of entries is, measured against ``limit``."""

    draft: ParsedDocument
    links: ExistingLawLinks
    limit: float
    section_limit: int | None  # characters of one existing §
    law_aware: bool  # count the existing §§ the draft entries touch

    def size(self, node: Node, synopsis: float) -> int:
        """An entry's text with its own Begründung and its share of the committee
        versions (``synopsis``: their length per character of the Artikel)."""
        begr = self.draft.explanation_of(node.id)
        return int((node.end - node.start) * (1 + synopsis)) + (begr.end - begr.start if begr else 0)

    def heads(self, nodes: list[Node]) -> list[Span]:
        """The heads a piece of an Artikel is read with: those of the Artikel and of
        the entries above the piece, and of their Begründung; none for a whole Artikel."""
        parts = nodes[0].id.split("/")
        above = [self.draft.by_id["/".join(parts[:k])] for k in range(2, len(parts))]
        explained = [b for b in (self.draft.explanation_of(a.id) for a in above) if b]
        return [head(self.draft, n) for n in above + explained]

    def fits(self, synopsis: float = 0.0, law_aware: bool | None = None,
             slices: int = 0, framed: bool = False,
             amendments: Callable[[list[Node]], int] | None = None, shared: int = 0) -> Fits:
        """Whether a group of entries fits: their text, Begründung and synopsis
        share, the Maßgaben and Bericht they are read with (``amendments``), the
        existing §§ they touch, one joining character per span, and, ``framed``
        (an Artikel's pieces), the heads they are read with, their ``slices``
        of committee versions and the ``shared`` text read beside every piece. Heads over half the limit (a Begründung whose
        structure was not recognised) are not counted: no split makes room beside
        them, so they are clipped instead."""
        aware = self.law_aware if law_aware is None else law_aware

        def fits(nodes: list[Node]) -> bool:
            ids = (self.links.cited([(n.start, n.end) for n in nodes])
                   if aware and nodes[0].id.startswith(f"{self.draft.id}/") else [])
            existing = section_chars([self.links.sections[i] for i in ids], self.section_limit)
            heads = self.heads(nodes) if framed else []
            head_chars = sum(sp.end - sp.start for sp in heads)
            spans = (len(heads) + len(nodes) + slices
                     + sum(1 for n in nodes if self.draft.explanation_of(n.id)))
            return (sum(self.size(n, synopsis) for n in nodes) + existing + spans + shared
                    + (amendments(nodes) if amendments else 0)
                    + (head_chars if head_chars <= self.limit / 2 else 0) <= self.limit)
        return fits


def inkrafttreten(draft: ParsedDocument, bempfs: list[ParsedDocument]) -> tuple[str | None, tuple[Span, ...]]:
    """The draft's Inkrafttreten Artikel (the last Artikel its heading names so) and
    what every other Artikel reads beside it: the Artikel, its committee version
    and Bericht entries, each clipped to ``SHARED_PART_CHARS`` — when a provision
    applies decides much of what a piece says."""
    art = next((a for a in reversed(draft.regelungstext()) if a.id.startswith(f"{draft.id}/art")
                and _INKRAFTTRETEN.search(a.label)), None)
    if art is None:
        return None, ()
    parts = [(draft, art)] + committee_alignment.synopses(art, bempfs) + committee_alignment.amendments(art, bempfs)
    return art.id, tuple(Span(doc.id, n.start, min(n.end, n.start + SHARED_PART_CHARS), False)
                         for doc, n in parts)


def artikel_units(sizing: Sizing, art: Node, bempfs: list[ParsedDocument],
                  shared: tuple[str | None, tuple[Span, ...]] = (None, ()),
                  remarks: dict[str, list[tuple[Node, Node | None]]] | None = None) -> list[Unit]:
    """One Artikel as units: whole with its Begründung and committee version if it
    fits, else its pieces, each with the Artikel's head, its own Begründung, its
    slice of the committee version (synopsis, or Maßgaben and Bericht) and the
    Bundesrat's Ziffern on it with their answers (``remarks``); beside them, unless
    ``art`` is it, the Inkrafttreten Artikel's ``shared`` spans."""
    draft = sizing.draft
    extra = () if shared[0] in (None, art.id) else shared[1]
    notes = (remarks or {}).get(art.id.rsplit("/", 1)[1], [])

    def note_spans(pairs: list[tuple[Node, Node | None]]) -> list[Span]:
        """Ziffer by Ziffer with its answer, the statement's and the Gegenäußerung's
        opening lines before their first, which say who speaks."""
        out: list[Span] = []
        for z, a in pairs:
            out += [head(draft, draft.parent(z))] if not out else []
            out.append(span(draft, z, False))
            if a is not None:
                if not any(sp.start == draft.parent(a).start for sp in out):
                    out.append(head(draft, draft.parent(a)))
                out.append(span(draft, a, False))
        return out
    synopses = committee_alignment.synopses(art, bempfs)
    amendments = committee_alignment.amendments(art, bempfs)
    committee = synopses + amendments
    synopsis = sum(syn.end - syn.start for _, syn in synopses) / (art.end - art.start)
    what = committee_alignment.unit_of(art)
    sizes = committee_alignment.amendment_sizes([n for _, n in amendments], what) if amendments else None
    note_sizes = committee_alignment.remark_sizes(notes, what) if notes else None

    documents = {draft.parent(n).id: draft.parent(n) for z, a in notes for n in (z, a) if n is not None}
    openings = sum(sp.end - sp.start for sp in (head(draft, d) for d in documents.values()))

    def read_with(nodes: list[Node]) -> int:
        noted = note_sizes(nodes) if note_sizes else 0
        return (sizes(nodes) if sizes else 0) + noted + (openings if noted else 0)
    groups = pieces(art, sizing.fits(synopsis, slices=len(committee) + len(extra) + 2 * len(notes),
                                     framed=True, amendments=read_with,
                                     shared=sum(sp.end - sp.start for sp in extra)))
    if groups == [[art]]:
        begr = draft.explanation_of(art.id)
        return [Unit(label(art), [span(draft, art)] + ([span(draft, begr, False)] if begr else [])
                     + [span(be, n, False) for be, n in committee] + note_spans(notes), extra)]
    firsts = [g[0] for g in groups]
    placed = [committee_alignment.remark_piece(z, firsts, what) for z, _ in notes]
    cuts = ([committee_alignment.cuts(draft, be, syn, firsts, art) for be, syn in synopses]
            + [committee_alignment.amendment_cuts(n, firsts, what) for _, n in amendments])
    units = []
    for i, group in enumerate(groups):
        spans = sizing.heads(group)  # first "Das …gesetz wird wie folgt geändert:"
        spans += [span(draft, n) for n in group]
        spans += [span(draft, b, False) for b in (draft.explanation_of(n.id) for n in group) if b]
        spans += [Span(be.id, *cut[i], False) for (be, _), cut in zip(committee, cuts) if cut[i]]
        spans += note_spans([pair for pair, at in zip(notes, placed) if at == i])
        last = group[-1].id.rsplit("/", 1)[1].replace("§", "p")
        units.append(Unit(label(group[0]) + ("" if len(group) == 1 else f"-{last}"), spans, extra))
    return units
