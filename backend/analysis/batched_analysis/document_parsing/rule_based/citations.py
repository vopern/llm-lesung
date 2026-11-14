"""Citations of §§, Artikel and relative Absätze, with the law they name."""

import re

from ..parsed_document import Citation

_LAW_NAME = (r"(?:des|der|dieses|dieser)\s+(?:[A-ZÄÖÜ][\wäöüßÄÖÜ-]*\s+)?"
             r"[A-ZÄÖÜ][\wäöüßÄÖÜ-]*(?:gesetz(?:es|buch(?:es)?)?|verordnung|ordnung|"
             r"Gesetzes|Gesetzbuch(?:es)?|Grundgesetzes)(?:/EU)?")
_LAW_ABK = r"[A-ZÄÖÜ][\wäöüÄÖÜ]*?(?:G|V|O|B|GB|VG|DV|DVO)(?:/EU)?(?:-E)?\b"
CITE = re.compile(
    r"(?P<what>§§?\s*(?P<para>\d+[a-z]?)|Artikel\s+(?P<art>\d+[a-z]?))"
    r"(?P<parts>(?:\s+(?:Absatz|Abs\.)\s*(?P<abs>\d+[a-z]?))?"
    r"(?:\s+(?:Satz|S\.)\s*\d+)?(?:\s+(?:Nummer|Nr\.)\s*\d+[a-z]?)?"
    r"(?:\s+Buchstabe\s+[a-z]+)?)"
    r"(?:\s+(?P<law>" + _LAW_NAME + r"|" + _LAW_ABK + r"))?")
# "Absatz 3 Satz 2" without a § before it: relative to the § it stands in.
RELATIVE = re.compile(r"(?<![\w.] )(?<!Abs\. )\b(?:Absatz|Abs\.)\s*(?P<abs>\d+[a-z]?)"
                      r"(?:\s+(?:Satz|S\.)\s*\d+)?(?:\s+(?:Nummer|Nr\.)\s*\d+[a-z]?)?")


def citations(text: str, start: int = 0, end: int | None = None) -> list[Citation]:
    """The citations in ``text[start:end]``, in order; relative Absatz citations
    only where no § citation covers them."""
    end = len(text) if end is None else end
    out: list[Citation] = []
    covered: list[tuple[int, int]] = []
    for m in CITE.finditer(text, start, end):
        flat = " ".join(m.group(0).split())
        out.append(Citation(m.start(), m.end(), flat, m.group("para"), m.group("art"),
                            m.group("abs"), " ".join(m.group("law").split()) if m.group("law") else None))
        covered.append((m.start(), m.end()))
    for m in RELATIVE.finditer(text, start, end):
        if any(a <= m.start() < b for a, b in covered):
            continue
        out.append(Citation(m.start(), m.end(), " ".join(m.group(0).split()), None, None,
                            m.group("abs"), None))
    return sorted(out, key=lambda c: c.start)
