"""Before any call: every character of every document in a batch, no batch over
the window, every touched existing § fed or dropped."""

from collections import defaultdict

from ..document_parsing import ParsedDocument
from .batches.batch import Batch
from .batches.existing_sections import section_chars, touched


class IncompleteCoverage(Exception):
    """The batches leave text unread or overflow the window; ``prepared`` holds
    them and their check, for the manifest."""

    def __init__(self, prepared):
        self.prepared = prepared
        c = prepared.check
        super().__init__(f"batches incomplete: uncovered {c['uncovered_chars']} chars, "
                         f"over window {c['over_window']}, "
                         f"existing bookkeeping {'ok' if c['existing_bookkeeping_ok'] else 'broken'}")


def uncovered(documents: list[ParsedDocument], batches: list[Batch]) -> dict[str, list[tuple[int, int]]]:
    """Per document, the ranges with text in no span of any batch."""
    out = {}
    for doc in documents:
        gaps, pos = [], 0
        for a, b in sorted((sp.start, sp.end) for bt in batches for sp in bt.spans if sp.doc == doc.id):
            if a > pos:
                gaps.append((pos, a))
            pos = max(pos, b)
        gaps.append((pos, len(doc.text)))
        out[doc.id] = [(a, b) for a, b in gaps if doc.text[a:b].strip()]
    return out


def focus_overlaps(batches: list[Batch]) -> dict[str, list[list]]:
    """Per document, the ranges that are focus in more than one batch, with their keys."""
    events: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    for bt in batches:
        for sp in bt.spans:
            if sp.focus and sp.end > sp.start:
                events[sp.doc] += [(sp.start, 1, bt.key), (sp.end, -1, bt.key)]
    out: dict[str, list[list]] = {}
    for doc, evs in events.items():
        evs.sort(key=lambda e: (e[0], e[1]))
        active: dict[str, int] = defaultdict(int)
        ranges, prev = [], None
        for pos, delta, key in evs:
            live = sorted(k for k, n in active.items() if n)
            if prev is not None and pos > prev and len(live) > 1:
                if ranges and ranges[-1][1] == prev and ranges[-1][2] == live:
                    ranges[-1][1] = pos
                else:
                    ranges.append([prev, pos, live])
            active[key] += delta
            prev = pos
        if ranges:
            out[doc] = ranges
    return out


def total_chars(batch: Batch, prepared) -> int:
    """A batch's text, its fed §§ and the line joining each span."""
    sections = [prepared.links.sections[i] for i in batch.existing_fed]
    return batch.chars + section_chars(sections, prepared.limits.existing_section_chars) + len(batch.spans)


def check(prepared) -> dict:
    """The check of ``prepared`` (a ``PreparedBatches``) as data; ``ok`` decides."""
    documents, batches, window = prepared.documents, prepared.batches, prepared.limits.window_chars
    gaps = {d: [list(r) for r in rs] for d, rs in uncovered(documents, batches).items() if rs}
    overlaps = focus_overlaps(batches)
    doc_chars = sum(len(d.text) for d in documents)
    sent = sum(bt.chars for bt in batches)
    sections = prepared.links.sections
    fed = {i for bt in batches for i in bt.existing_fed}
    placed = fed | {i for bt in batches for i in bt.existing_dropped}
    limit = prepared.limits.existing_section_chars
    out = {
        "uncovered": gaps,
        "uncovered_chars": sum(b - a for rs in gaps.values() for a, b in rs),
        "focus_overlaps": overlaps,
        "focus_overlap_chars": sum(r[1] - r[0] for rs in overlaps.values() for r in rs),
        "doc_chars": doc_chars, "sent_chars": sent,
        "redundancy": round(sent / doc_chars, 3) if doc_chars else None,
        "over_window": [bt.key for bt in batches
                        if window is not None and total_chars(bt, prepared) > window],
        "existing": len(sections),
        "existing_unassigned": [i for i in sections if i not in placed],
        "existing_never_fed": [i for i in sections if i not in fed],
        "existing_truncated": [i for i, s in sections.items() if limit is not None and len(s.text) > limit],
        # every § a focus touches is fed or dropped; a mismatch is a bug in the preparation
        "existing_bookkeeping_ok": all(
            sorted(bt.existing_fed + bt.existing_dropped) == sorted(touched(prepared.links, bt.spans))
            for bt in batches),
    }
    out["ok"] = not gaps and not out["over_window"] and out["existing_bookkeeping_ok"]
    return out


def ensure(prepared) -> None:
    """Raise ``IncompleteCoverage`` when ``prepared`` fails its check."""
    if not prepared.check["ok"]:
        raise IncompleteCoverage(prepared)
