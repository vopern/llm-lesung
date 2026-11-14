"""Whether a parsed draft's structure holds: the Regelungstext and the Begründung
were found, the Artikel run did not stop early, a Vertragsgesetz's treaty did
not end up in the Begründung, and the Begründung did not end before its Teil B.

The Begründung names the Artikel a second time: a "Zu Artikel N+1" after a last
parsed Artikel N means the run lost its tail (pypdf broke a heading, and what
follows sits inside Artikel N). Only the first run of "Zu Artikel" entries
counts, up to the first repeated number: a Vertragsgesetz's Denkschrift explains
the treaty's Artikel with headings of its own.
"""

import re

from .parsed_document import ParsedDocument

_DENKSCHRIFT = re.compile(r"^[ \t]*Denkschrift\b", re.M)
_TEIL_B = re.compile(r"^[ \t]*B\.\s+Besonderer\s+Teil\b", re.M)


def _number(key: str) -> int:
    m = re.match(r"\d+", key)
    return int(m.group()) if m else 0


def _explained(draft: ParsedDocument) -> set[str]:
    """The Artikel numbers of Teil B's "Zu Artikel" entries, up to the first repeated one."""
    teil_b = draft.by_id.get(f"{draft.id}/begr/B")
    out: set[str] = set()
    for entry in teil_b.children if teil_b else []:
        key = entry.id.rsplit("/", 1)[1]
        if "~" in key:
            break
        if key.startswith("art"):
            out.add(key[3:])
    return out


def _treaty_in_begruendung(draft: ParsedDocument) -> bool:
    """Whether a "Denkschrift" heading stands inside the Begründung."""
    begr = [n for n in draft.entries if n.kind == "begruendung"]
    return any(n.start <= m.start() < n.end for m in _DENKSCHRIFT.finditer(draft.text) for n in begr)


def _teil_b_in_anlage(draft: ParsedDocument) -> str | None:
    """The Anlage after the Begründung holding its "B. Besonderer Teil" heading: one
    no Denkschrift heading precedes (a Denkschrift has a Teil B of its own)."""
    begr = next((n for n in draft.entries if n.kind == "begruendung"), None)
    if begr is None:
        return None
    denkschrift = [m.start() for m in _DENKSCHRIFT.finditer(draft.text, begr.start)]
    for node in draft.entries:
        if node.kind in ("anlage", "stellungnahme") and node.start >= begr.end:
            for m in _TEIL_B.finditer(draft.text, node.start, node.end):
                if not any(d < m.start() for d in denkschrift):
                    return node.id
    return None


def structure_check(draft: ParsedDocument) -> dict:
    """The check as data; ``ok`` decides, ``reason`` says why not."""
    artikel = draft.regelungstext()
    begruendung = any(n.kind == "begruendung" for n in draft.entries)
    last = artikel[-1].id.rsplit("/", 1)[1] if artikel else None
    lost_after = None
    if begruendung and last and last.startswith("art"):
        if str(_number(last[3:]) + 1) in _explained(draft):
            lost_after = last[3:]
    treaty = begruendung and _treaty_in_begruendung(draft)
    teil_b_in = _teil_b_in_anlage(draft)
    reason = ("no Regelungstext" if not artikel
              else "no Begründung" if not begruendung
              else f"Artikel run stops after Artikel {lost_after}, the Begründung explains "
                   f"Artikel {_number(lost_after) + 1}" if lost_after
              else "Vertragsgesetz: treaty and Denkschrift parsed as Begründung" if treaty
              else f"Begründung ends before its Teil B, which lies in {teil_b_in}" if teil_b_in
              else None)
    return {"ok": reason is None, "reason": reason, "artikel": len(artikel),
            "begruendung": begruendung, "lost_after": lost_after,
            "treaty_in_begruendung": treaty, "teil_b_in": teil_b_in}
