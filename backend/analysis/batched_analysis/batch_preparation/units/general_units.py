"""The parts outside the Artikel: the draft's Vorblatt, general Begründung and
Anlagen (of the Bundesrat's statement and the Gegenäußerung, what is on no
Artikel), and each Bempf's own parts (Vorblatt, what no draft Artikel claims of
its Maßgaben, Bericht and synopsis — the Artikel it inserted with their Bericht
entries)."""

from ...document_parsing import Node, ParsedDocument
from .. import committee_alignment
from .artikel_units import Sizing
from .unit import Unit, label, pieces, span


def draft_general_units(sizing: Sizing,
                        remarks: dict[str, list[tuple[Node, Node | None]]] | None = None) -> list[Unit]:
    """The draft's parts no Artikel unit reads: everything but the Artikel, the
    Begründung written for one and the Bundesrat's Ziffern on one with their
    answers (``remarks``)."""
    draft = sizing.draft
    explained = {b.id for art in draft.regelungstext() if (b := draft.explanation_of(art.id))}
    claimed = {n.id for pairs in (remarks or {}).values() for z, a in pairs for n in (z, a) if n}
    general: list[Node] = []
    for node in draft.entries:
        if node.kind == "begruendung":
            general += [c for part in node.children
                        for c in ([part] if part.id != f"{draft.id}/begr/B" else part.children)
                        if c.id not in explained]
        elif node.kind != "artikel":
            general += _unclaimed(draft, node, claimed)
    fits = sizing.fits()
    return [Unit(label(g[0]), [span(draft, n) for n in g]) for node in general for g in pieces(node, fits)]


def bempf_units(sizing: Sizing, bempf: ParsedDocument) -> list[Unit]:
    """A Bempf's own parts: what no draft Artikel claims; an Artikel the committee
    inserted read with the Bericht's entries explaining it (beside its first piece)."""
    explained = committee_alignment.inserted(bempf)
    claimed = (committee_alignment.aligned(bempf, sizing.draft.regelungstext())
               | {n.id for entries in explained.values() for n in entries})
    own = [n for top in bempf.entries for n in _unclaimed(bempf, top, claimed)]
    fits = sizing.fits(law_aware=False)
    units = []
    for node in own:
        for i, g in enumerate(pieces(node, fits)):
            spans = [span(bempf, n) for n in g]
            spans += [span(bempf, b, False) for b in explained.get(node.id, [])] if i == 0 else []
            units.append(Unit(label(g[0]), spans))
    return units


def _unclaimed(doc: ParsedDocument, node: Node, claimed: set[str]) -> list[Node]:
    """``node`` whole if no Artikel claims anything in it, else its head and its
    unclaimed entries; a synopsis without its head (read by range)."""
    if node.id in claimed:
        return []
    if node.kind == "synopse":
        return [c for c in node.children if c.id not in claimed]
    if not any(n.id in claimed for n in node.walk()):
        return [node]
    out = []
    if doc.text[node.start:node.children[0].start].strip():
        out.append(Node(f"{node.id}/kopf", "Kopf", "section", node.start, node.children[0].start))
    for child in node.children:
        out += _unclaimed(doc, child, claimed)
    return out
