"""The batches of one bill as logged: every document's parsed entries, each
batch's spans and existing §§, the existing §§ with where they went, the check.

A plain JSON-ready dict; later steps add their own keys (per-batch outcomes,
the combination).
"""

from collections import defaultdict

from ..document_parsing import DRAFT, Node, structure_check
from . import PreparedBatches
from .batch_diagram import describe
from .batches.existing_sections import section_chars
from .coverage_check import total_chars

LABEL_CHARS = 80


def _entry(node: Node) -> dict:
    return {"id": node.id, "label": node.label[:LABEL_CHARS], "kind": node.kind,
            "start": node.start, "end": node.end, "children": [_entry(c) for c in node.children]}


def description(documents: list[dict], batch) -> str:
    """What ``batch`` reads, in one line: the parts of each document, then its
    existing §§ ("Art. 1 – Art. 2, Begründung › …; Beschlussempfehlung 21/1300: …")."""
    parts = []
    for d in documents:
        lines = describe(d, [(sp.start, sp.end) for sp in batch.spans if sp.doc == d["id"]])
        if lines:
            text = ", ".join(lines)
            parts.append(text if d["typ"] == DRAFT else f"Beschlussempfehlung {d['drucksache']}: {text}")
    if batch.existing_fed:
        parts.append(f"{len(batch.existing_fed)} geltende §§")
    return "; ".join(parts)


def manifest(prepared: PreparedBatches, titel: str = "") -> dict:
    limits = prepared.limits
    links = prepared.links
    documents = [{"id": d.id, "typ": d.typ, "drucksache": d.drucksache, "chars": len(d.text),
                  "entries": [_entry(n) for n in d.entries]} for d in prepared.documents]
    batches = []
    for bt in prepared.batches:
        batches.append({
            "key": bt.key, "description": description(documents, bt), "chars": bt.chars,
            "focus_chars": sum(sp.end - sp.start for sp in bt.spans if sp.focus),
            "existing_chars": section_chars([links.sections[i] for i in bt.existing_fed],
                                            limits.existing_section_chars),
            "total_chars": total_chars(bt, prepared),
            "spans": [{"doc": sp.doc, "start": sp.start, "end": sp.end, "focus": sp.focus} for sp in bt.spans],
            "existing_fed": list(bt.existing_fed), "existing_dropped": list(bt.existing_dropped)})
    fed: dict[str, list[str]] = defaultdict(list)
    dropped: dict[str, list[str]] = defaultdict(list)
    for bt in prepared.batches:
        for sid in bt.existing_fed:
            fed[sid].append(bt.key)
        for sid in bt.existing_dropped:
            dropped[sid].append(bt.key)
    limit = limits.existing_section_chars
    existing = [{"id": s.id, "gesetz": s.gesetz, "enbez": s.enbez, "rolle": s.rolle, "chars": len(s.text),
                 "truncated": limit is not None and len(s.text) > limit,
                 "cited_from": sorted({k.entry for k in links.links[s.id] if k.entry}),
                 "unlocated": sum(1 for k in links.links[s.id] if not k.entry),
                 "fed_in": fed.get(s.id, []), "dropped_in": dropped.get(s.id, [])}
                for s in links.sections.values()]
    return {"doc": prepared.draft.drucksache, "titel": titel,
            "batch_chars": limits.batch_chars, "window_chars": limits.window_chars,
            "existing_section_chars": limit,
            "documents": documents, "batches": batches, "existing": existing,
            "structure": structure_check(prepared.draft), "check": prepared.check}


def summary_line(m: dict) -> str:
    c = m["check"]
    return (f"{m['doc']}: {len(m['batches'])} batches, {'ok' if c['ok'] else 'NOT OK'}; "
            f"uncovered {c['uncovered_chars']} chars, focus overlap {c['focus_overlap_chars']} chars, "
            f"sent {c['sent_chars']}/{c['doc_chars']} (×{c['redundancy']}), over window {len(c['over_window'])}; "
            f"existing §§ {c['existing']}: never fed {len(c['existing_never_fed'])} "
            f"(unassigned {len(c['existing_unassigned'])}), truncated {len(c['existing_truncated'])}"
            + ("" if m.get("structure", {}).get("ok", True)
               else f"; structure REJECTED: {m['structure']['reason']}"))
