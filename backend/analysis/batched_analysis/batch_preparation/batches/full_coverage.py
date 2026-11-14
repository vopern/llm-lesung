"""Every character in a batch: draft text the structure did not attach goes
beside the provision it explains, the rest into remainder batches read by range."""

from collections.abc import Callable
from itertools import pairwise

from ...document_parsing import ParsedDocument, Span
from ..coverage_check import uncovered
from .batch import Batch
from .window_fit import break_range

# A gap shorter than this joins the batch beside it.
SHORT_GAP = 3000


def owner(draft: ParsedDocument, batches: list[Batch], offset: int) -> Batch | None:
    """The batch whose focus holds the provision the Begründung at ``offset``
    explains: the deepest entry there that explains one."""
    target_id = draft.explains(n.id) if (n := draft.deepest(offset)) else None
    if target_id is None:
        return None
    t = draft.by_id[target_id]
    focus = [(bt, sp) for bt in batches for sp in bt.spans if sp.doc == draft.id and sp.focus]
    return (next((bt for bt, sp in focus if sp.start <= t.start < sp.end), None)
            or next((bt for bt, sp in focus if t.start <= sp.start < t.end), None))


def attach_leftovers(draft: ParsedDocument, documents: list[ParsedDocument], batches: list[Batch],
                     room: Callable[..., float]) -> None:
    """Draft text in no batch, read alongside the provision it explains where it fits."""
    for a, b in uncovered(documents, batches)[draft.id]:
        cuts = sorted({n.start for n in draft.ordered if a < n.start < b} | {a, b})
        for x, y in pairwise(cuts):
            bt = owner(draft, batches, x)
            if bt is None or bt.chars + (y - x) > room(bt.spans, 1):
                continue
            last = bt.spans[-1]
            if (last.doc, last.end, last.focus) == (draft.id, x, False):
                bt.spans[-1] = Span(draft.id, last.start, y, False)
            else:
                bt.spans.append(Span(draft.id, x, y, False))


def rest(documents: list[ParsedDocument], batches: list[Batch], batch_chars: int,
         room: Callable[..., float]) -> list[Batch]:
    """Text still in no batch: a short range joins a batch beside it with room for
    it, the rest goes into batches of its own, read by range."""
    texts = {d.id: d.text for d in documents}
    new: list[Batch] = []
    for doc_id, gaps in uncovered(documents, batches).items():
        limit = min(batch_chars, room([Span(doc_id, 0, 0)]))
        ranges = []
        for a, b in gaps:
            near = next((bt for bt in batches if b - a < SHORT_GAP and any(
                sp.doc == doc_id and (sp.end == a or sp.start == b) for sp in bt.spans)
                and bt.chars + (b - a) <= room(bt.spans, 1)), None)
            if near is not None:
                near.spans.append(Span(doc_id, a, b))
            else:
                ranges += break_range(texts[doc_id], a, b, limit)
        cur: list[Span] = []
        for a, b in ranges:
            if cur and sum(sp.end - sp.start for sp in cur) + (b - a) + len(cur) + 1 > limit:
                new.append(Batch(f"{doc_id}-rest{len(new) + 1}", cur))
                cur = []
            cur.append(Span(doc_id, a, b))
        if cur:
            new.append(Batch(f"{doc_id}-rest{len(new) + 1}", cur))
    return new
