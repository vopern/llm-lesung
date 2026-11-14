"""No batch over the window: context clipped first, then the focus split by range."""

from collections.abc import Callable

from ...document_parsing import ParsedDocument, Span
from .batch import Batch


def break_range(text: str, a: int, b: int, limit: float) -> list[tuple[int, int]]:
    """``[a, b)`` in ranges of at most ``limit`` (at least 1000), cut at a blank
    line, else a line end."""
    limit = max(int(limit), 1000)
    out = []
    while b - a > limit:
        cut = text.rfind("\n\n", a + limit // 2, a + limit)
        if cut < 0:
            cut = text.rfind("\n", a + limit // 2, a + limit)
        cut = cut + 1 if cut >= 0 else a + limit
        out.append((a, cut))
        a = cut
    return out + [(a, b)]


def fit_window(documents: list[ParsedDocument], batches: list[Batch],
               room: Callable[..., float]) -> list[Batch]:
    """Batches within ``room``: context kept smallest first (heads, own Begründung)
    and the last one clipped; a focus over the room split by range, each range
    with the small heads. What is cut off comes back through ``full_coverage.rest``."""
    texts = {d.id: d.text for d in documents}
    out = []
    for batch in batches:
        limit = room(batch.spans)
        if batch.chars <= limit:
            out.append(batch)
            continue
        focus = [sp for sp in batch.spans if sp.focus]
        size = sum(sp.end - sp.start for sp in focus)
        kept: dict[Span, Span] = {}
        for sp in sorted((sp for sp in batch.spans if not sp.focus), key=lambda sp: sp.end - sp.start):
            left = limit - size
            if sp.end - sp.start <= left:
                kept[sp] = sp
                size += sp.end - sp.start
            elif left > 2000:
                kept[sp] = Span(sp.doc, sp.start, sp.start + int(left), False)
                size = limit
        if sum(sp.end - sp.start for sp in focus) <= limit:
            batch.spans = [kept.get(sp, sp) if not sp.focus else sp for sp in batch.spans
                           if sp.focus or sp in kept]
            out.append(batch)
            continue
        heads = [sp for sp in batch.spans if sp in kept and sp.end - sp.start <= 5000][:6]
        left = limit - sum(sp.end - sp.start for sp in heads) - len(heads)
        k = 0
        for sp in focus:
            for a, b in break_range(texts[sp.doc], sp.start, sp.end, left):
                k += 1
                out.append(Batch(f"{batch.key}.r{k}", heads + [Span(sp.doc, a, b)]))
    return out
