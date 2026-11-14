"""A Beschlussempfehlung und Bericht: Vorblatt, the committee's Maßgaben, the
synopsis (draft and committee columns interleaved), the Bericht.

Maßgaben and the Bericht's explanation of them are keyed by the draft Artikel
they change (``beschluss/art2``, ``bericht/art2`` or ``bericht/B/art2``); below
an Artikel, the Bericht's entries are keyed as it numbers them (``nr12a``,
``§44``, ``anlage1``) — the committee's numbering, which may differ from the
draft's."""

import re
from collections.abc import Callable

from ..parsed_document import BEMPF, Node, ParsedDocument
from .citations import citations
from .draft import NUMMER, befehle, begruendung, fix_ids, quoted_paragraphs, zu_details
from .pages import pages
from .structure import (
    Head,
    children,
    first,
    first_line,
    heads,
    lines,
    next_line,
    sequential,
    top,
)

_BESCHLUSS = re.compile(r"^\s*Beschlussempfehlung\s*$")
_SYNOPSE = re.compile(r"^\s*Zusammenstellung\s*$")
_BERICHT = re.compile(r"^\s*Bericht de[rs] Abgeordnete")
_VORBLATT = re.compile(r"^([A-D])\.\s+\S")
# A Maßgabe: "2. Artikel 2 wird wie folgt geändert:", "7. In Artikel 15 wird …" (its
# verb on the next line), unnumbered only with its verb on the line.
_MASSGABE_ARTIKEL = re.compile(
    r"^\s*(?=\d+[a-z]?\.\s|.*\b(?:geändert|ersetzt|eingefügt|gestrichen|aufgehoben))"
    r"(?:\d+[a-z]?\.\s+)?(?:(?:In|Nach|Vor|Die)\s+)?Artikel\s+(\d+[a-z]?)\b")
_NUMBERED = re.compile(r"^\s*(\d+[a-z]?)\.\s")
# The items of a numbered Maßgabe: a) … z), then aa) … zz).
_ITEM = re.compile(r"^\s*((?P<letter>[a-z])(?P=letter)?)\)\s+\S")
_ITEM_RUN = [chr(c) for c in range(ord("a"), ord("z") + 1)] + [chr(c) * 2 for c in range(ord("a"), ord("z") + 1)]
# What the Bundestag is to resolve beside the Maßgaben: an Entschließung, other Vorlagen.
_BESCHLUSS_WEITERE = re.compile(
    r"^\s*[b-z]\)\s+(?:die\s+|den\s+|der\s+|das\s+)?(?:folgende\s+Entschließung|Entschließung|Antrag|Anträge"
    r"|Gesetzentw|Unterrichtung|Entschließungsantr)")
# The Bericht's explanation of Maßgabe N: "Zu Nummer 2 (Änderungen des Artikels 2 – BND-Gesetz)".
_ZU_MASSGABE = re.compile(r"^\s*Zu Nummer\s+(\d+[a-z]?)\b")
_ARTIKEL_NAMED = re.compile(r"\(.*?\bArtikels?\s+(\d+[a-z]?)\b")
_BERICHT_BEGRUENDUNG = re.compile(r"^\s*(?:[IVX]+|\d+)\.\s+Begründung\b")
_BERICHT_WEITERE = re.compile(r"^\s*(?:\d+\.\s+Begründung|[IVX]+\.\s+\S|Berlin, den\b)")
# A Bericht heading naming the draft's number: "Zu Artikel 17 a. F.", "Zu Artikel 7 (alt – …)".
_DRAFT_NUMBER = re.compile(r"\s*Zu Artikel\s+\d+[a-z]?\s*\(?\s*(?:a\.\s*F\.|alt\b)")
_INSERTED = re.compile(r"\s*Zu Artikel\s+\d+[a-z]?\s*\(?\s*(?:–\s*)?(?:neu\b|n\.\s*F\.)")
_SYNOPSE_ARTIKEL = re.compile(
    r"^\s*Artikel\s+(\d+[a-z]?)\**(?:\s*(?:–\s*neu\s*–|a\.\s*F\.|n\.\s*F\.))?"
    r"(?:\s+Artikel\s+(\d+[a-z]?)\**(?:\s*(?:–\s*neu\s*–|a\.\s*F\.|n\.\s*F\.))?)?\s*$")


def bempf_id(drucksache: str) -> str:
    """``BE90101`` for Bempf 21/90101."""
    return "BE" + drucksache.split("/")[-1]


def parse_bempf(text: str, drucksache: str, doc_id: str | None = None,
                draft: ParsedDocument | None = None) -> ParsedDocument:
    """``draft``, the parsed Gesetzentwurf, tells the synopsis' inserted Artikel
    from the draft's own."""
    doc_id = doc_id or bempf_id(drucksache)
    return ParsedDocument(doc_id, BEMPF, drucksache, text,
                          parse_entries(doc_id, text, draft_artikel(draft), draft_kinds(draft)),
                          pages(text), citations(text), {})


def draft_artikel(draft: ParsedDocument | None) -> set[str] | None:
    """The numbers of the draft's Artikel; None without a draft or Artikel."""
    if draft is None:
        return None
    keys = [n.id.rsplit("/", 1)[1] for n in draft.regelungstext()]
    return {k[3:] for k in keys if k.startswith("art")} or None


def draft_kinds(draft: ParsedDocument | None) -> dict[str, str]:
    """What each draft Artikel (or §, in a law without Artikel) is made of: the kind
    of its first child ("paragraph" for an Artikel writing a new law, "nummer" …)."""
    if draft is None:
        return {}
    return {n.id.rsplit("/", 1)[1]: n.children[0].kind if n.children else "none"
            for n in draft.regelungstext()}


def _synopse_artikel(text: str, node: Node) -> list[tuple[int, str, str | None, str]]:
    """``(offset, first number, second number or None, line)`` of every Artikel
    heading of the synopsis: both columns give the draft's and the committee's number."""
    return [(pos, m.group(1), m.group(2), line) for pos, line in lines(text, node.start, node.end)
            if (m := _SYNOPSE_ARTIKEL.match(line))]


def _synopse_key(found: list[tuple[int, str, str | None, str]],
                 artikel: set[str] | None) -> Callable[[str, bool], str]:
    claimed = {num for _, num, second, _ in found if second is not None}

    def key(num: str, both: bool) -> str:
        inserted = not both and (num in claimed or (artikel is not None and num not in artikel))
        return f"neu{num}" if inserted else f"art{num}"
    return key


def synopse_heads(text: str, node: Node, artikel: set[str] | None = None) -> list[Head]:
    """The synopsis' Artikel headings, keyed by the draft's number. Both columns:
    "Artikel 3 Artikel 9" is draft Artikel 3, renumbered. One column: "Artikel 3"
    is draft Artikel 3, unless a two-column heading claims draft Artikel 3 or the
    draft's Artikel (``artikel``, where known) have no Artikel 3 — then it is an
    Artikel the committee inserted (``neu3``)."""
    found = _synopse_artikel(text, node)
    key = _synopse_key(found, artikel)
    return [Head(pos, key(num, second is not None), f"{line.strip()} {next_line(text, pos)}"[:90], "artikel")
            for pos, num, second, line in found]


def committee_keys(text: str, node: Node,
                   artikel: set[str] | None = None) -> Callable[[str, bool], str]:
    """The synopsis key of the Artikel the committee numbers ``num``: "Artikel 3
    Artikel 9" makes committee Artikel 9 ``art3``, an inserted one stays ``neu<num>``;
    ``new`` (the Bericht marks it "neu") takes the inserted one where both stand.
    A number no heading gives is the draft's own, unless the draft's Artikel of that
    number was renumbered — then the committee inserted it."""
    found = _synopse_artikel(text, node)
    key = _synopse_key(found, artikel)
    keys: dict[str, str] = {}
    moved = set()
    for _, num, second, _ in found:
        if second is not None:
            keys[second] = f"art{num}"
            if second != num:
                moved.add(num)
    one_column = [(num, key(num, False)) for _, num, second, _ in found if second is None]
    for num, k in sorted(one_column, key=lambda nk: not nk[1].startswith("neu")):
        keys.setdefault(num, k)  # an inserted one before a draft Artikel the committee deleted
    inserted = {k for _, k in one_column if k.startswith("neu")}

    def committee_key(num: str, new: bool = False) -> str:
        if new and f"neu{num}" in inserted:
            return f"neu{num}"
        return keys.get(num, f"neu{num}" if num in moved else f"art{num}")
    return committee_key


def parse_entries(doc_id: str, text: str, artikel: set[str] | None = None,
                  kinds: dict[str, str] | None = None) -> list[Node]:
    """Top-level entries of a Beschlussempfehlung und Bericht; ``kinds``, from the
    draft, tell how the Bericht explains each Artikel ("Zu §" for a new law)."""
    beschluss = first(text, 0, len(text), _BESCHLUSS)
    after = beschluss or 0
    synopse = first(text, after, len(text), _SYNOPSE)
    bericht = first(text, synopse or after, len(text), _BERICHT)
    found = [Head(0, "vorblatt", "Vorblatt", "vorblatt")]
    if beschluss is not None:
        found.append(Head(beschluss, "beschluss", "Beschlussempfehlung (Maßgaben)", "beschluss"))
    if synopse is not None:
        found.append(Head(synopse, "synopse", "Zusammenstellung (Entwurf / Beschlüsse des "
                          "Ausschusses, Spalten verschränkt)", "synopse"))
    if bericht is not None:
        found.append(Head(bericht, "bericht", first_line(text, bericht), "bericht"))
    nodes = top(doc_id, text, found)
    massgaben: dict[str, str] = {}  # Maßgabe number -> the draft Artikel it changes
    for node in nodes:
        if node.kind == "vorblatt":
            node.children = children(node, heads(text, node.start, node.end, _VORBLATT,
                                                 depth=None, kind="section", seq=None))
        elif node.kind == "beschluss":
            arts = heads(text, node.start, node.end, _MASSGABE_ARTIKEL, kind="massgabe",
                         prefix="art", seq=None)
            if arts:
                weitere = first(text, arts[0].pos + 1, node.end, _BESCHLUSS_WEITERE)
                tail = [Head(weitere, "weitere", first_line(text, weitere), "section")] if weitere else []
                node.children = children(node, arts + tail)
                for art in node.children:
                    if art.kind != "massgabe":
                        continue
                    if m := _NUMBERED.match(art.label):
                        massgaben[m.group(1)] = art.id.rsplit("/", 1)[1].split("~")[0]
                        _items(text, art)
                    else:
                        befehle(text, art, NUMMER, "nummer", "numbers", [])
                        fix_ids(art)
            else:
                befehle(text, node, NUMMER, "nummer", "numbers", [])
                fix_ids(node)
        elif node.kind == "synopse":
            node.rough = True
            node.children = children(node, synopse_heads(text, node, artikel))
        elif node.kind == "bericht":
            begruendung(text, node, kinds, bericht=True)
            teil_b = next((c for c in node.children if c.id.endswith("/B")), None)
            if not (teil_b and teil_b.children):
                _zu_massgaben(text, node, massgaben)
            elif synopse := next((n for n in nodes if n.kind == "synopse"), None):
                _rekey(text, teil_b, committee_keys(text, synopse, artikel))
    return nodes


def _rekey(text: str, teil_b: Node, keys: Callable[[str, bool], str]) -> None:
    """The Bericht's Artikel entries under the synopsis' keys: the Bericht numbers
    Artikel as the committee does, unless it marks the draft's ("a. F.", "alt")."""
    seen: dict[str, int] = {}
    for child in teil_b.children:
        base = child.id.rsplit("/", 1)[1].split("~")[0]
        if not base.startswith("art"):
            continue
        new = (base if _DRAFT_NUMBER.match(text, child.start)
               else keys(base[3:], bool(_INSERTED.match(text, child.start))))
        n = seen[new] = seen.get(new, 0) + 1
        child.id = f"{teil_b.id}/{new if n == 1 else f'{new}~{n}'}"
        fix_ids(child)


def _items(text: str, massgabe: Node) -> None:
    """A numbered Maßgabe's items (a) … z), aa) …), each with the §§ it quotes."""
    found, at = [], 0
    for h in heads(text, massgabe.start, massgabe.end, _ITEM, kind="buchstabe", seq=None):
        if at < len(_ITEM_RUN) and h.key == _ITEM_RUN[at]:
            found.append(h)
            at += 1
    massgabe.children = children(massgabe, found)
    for item in massgabe.children:
        quoted_paragraphs(text, item)


def _zu_massgaben(text: str, bericht: Node, massgaben: dict[str, str]) -> None:
    """A Bericht explaining the Maßgaben by number ("Zu Nummer 2 (… Artikels 2 …)"):
    one entry per Maßgabe, keyed by the Artikel its heading names, else by the
    Artikel Maßgabe N changes; what follows the last one apart. Left as it is
    where it has no such headings."""
    begr = first(text, bericht.start, bericht.end, _BERICHT_BEGRUENDUNG)
    cands = [(pos, m.group(1), line) for pos, line in lines(text, begr or bericht.start, bericht.end)
             if (m := _ZU_MASSGABE.match(line))]
    run = sequential(cands)
    if not run:
        return
    found = []
    for pos, num, line in run:
        named = _ARTIKEL_NAMED.search(line)
        key = f"art{named.group(1)}" if named else massgaben.get(num, f"nr{num}")
        found.append(Head(pos, key, line.strip()[:90], "zu"))
    weitere = first(text, run[-1][0] + 1, bericht.end, _BERICHT_WEITERE)
    if weitere is not None:
        found.append(Head(weitere, "weitere", first_line(text, weitere), "section"))
    bericht.children = children(bericht, found)
    for entry in bericht.children:
        if entry.kind == "zu":
            zu_details(text, entry)
