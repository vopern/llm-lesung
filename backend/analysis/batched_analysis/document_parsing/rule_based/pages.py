"""Page headers of pypdf text: page numbers, and the lines that are layout."""

import re

from ..parsed_document import Pages

# A page header: "Drucksache 21/90003 – 2 – Deutscher Bundestag – 21. Wahlperiode" or
# the mirrored form on odd pages. Group ``n`` or ``m`` is the page number.
PAGE_HEADER = re.compile(
    r"^[ \t]*(?:Drucksache \d+/\d+ *[–-] *(?P<n>\d+) *[–-] *Deutscher Bundestag *[–-] *\d+\. *Wahlperiode"
    r"|Deutscher Bundestag *[–-] *\d+\. *Wahlperiode *[–-] *(?P<m>\d+) *[–-] *Drucksache \d+/\d+)"
    r"[ \t]*$", re.MULTILINE)
# Other lines that are layout, not text.
FURNITURE = re.compile(
    r"^[ \t]*(?:Vorabfassung - wird durch die lektorierte Fassung ersetzt\.)[ \t]*$",
    re.MULTILINE)


def pages(text: str) -> Pages:
    """Page numbers from the page headers; before the first header, the page before it."""
    starts, numbers = [], []
    for m in PAGE_HEADER.finditer(text):
        starts.append(m.start())
        numbers.append(int(m.group("n") or m.group("m")))
    return Pages(tuple(starts), tuple(numbers), max(1, numbers[0] - 1) if numbers else 1)


def strip_furniture(text: str) -> str:
    """``text`` with page headers replaced by a page marker and layout lines removed."""
    text = PAGE_HEADER.sub(lambda m: f"[Seite {m.group('n') or m.group('m')}]", text)
    return FURNITURE.sub("", text)
