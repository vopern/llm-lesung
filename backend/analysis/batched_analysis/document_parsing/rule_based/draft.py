"""A Gesetzentwurf: Vorblatt, Regelungstext with its Artikel and Änderungsbefehle
(and the EU acts it implements, listed after them), Begründung with its "Zu
Artikel" headings, and the Anlagen after it."""

import re

from ..parsed_document import DRAFT, Node, ParsedDocument
from .citations import citations
from .pages import PAGE_HEADER, pages
from .structure import (
    ROMAN,
    Head,
    children,
    first,
    first_line,
    heads,
    ascending,
    lines,
    next_line,
    number,
    sequential,
    top,
)

DRAFT_ID = "E"

_ENACTING = re.compile(r"das\s+folgende\s+Gesetz\s+beschlossen[^:]{0,80}:")
# "Artikel 3" on a line of its own; pypdf may break the word ("A\nrtikel 3",
# "Ar\ntikel 3") and a footnote mark may follow ("Artikel 1*").
_ARTIKEL = re.compile(r"^[ \t]*A[ \t]*(?:\n[ \t]*)?r[ \t]*(?:\n[ \t]*)?tikel[ \t]+(\d+[a-z]?)[ \t]*\**[ \t]*$",
                      re.MULTILINE)
# A Vertragsgesetz heads it "Begründung zum Vertragsgesetz"; the treaty and its
# Denkschrift follow it.
_BEGRUENDUNG = re.compile(r"^\s*Begründung(\s+zum\s+Vertragsgesetz)?\s*$")
# A Vertragsgesetz's title names the treaty: "zu dem Fortgeschrittenen
# Rahmenabkommen vom …"; one of its words heads the treaty's title line.
_TREATY_TITLE = re.compile(r"Entwurf\s+eines\s+Gesetzes\s+(?:zu\s+(?:dem|der|den)|zum|zur)\s+(.{3,200}?)\s+"
                           r"(?:vom|zwischen|über|zur|zum|im|in)\b", re.S)
_DENKSCHRIFT = re.compile(r"^\s*Denkschrift\b")
# Page furniture a heading on a new page follows: header line, page number.
_PAGE_LINE = re.compile(r"^\s*(?:[–-]\s*\d+\s*[–-]|\d{1,3}|.*Drucksache\s+\d+/\d+.*Wahlperiode.*"
                        r"|.*Wahlperiode.*Drucksache\s+\d+/\d+.*)\s*$")
_KAPITEL = re.compile(r"^\s*(?:Kapitel|KAPITEL)\s+(\d+)\s*$")
_TREATY_ARTIKEL = re.compile(r"^\s*(?:Artikel|ARTIKEL)\s+(\d+(?:\.\d+)?[a-z]?)\s*$")
_ANLAGE = re.compile(r"^\s*Anlage\s+(\d+)\s*$")
_TABLE_CELL = re.compile(r"(?:Nr\.|Nummer)\s*\d")
_TAIL_HEADING = re.compile(r"^\s*(Stellungnahme des Bundesrates|Gegenäußerung der Bundesregierung)\s*$")
_ANSCHREIBEN = re.compile(r"^\s*BUNDESREPUBLIK DEUTSCHLAND\s*$")
# The list of EU acts a draft implements, after its last Artikel.
_EU_RECHTSAKTE = re.compile(r"^\s*EU-Rechtsakte:")
NUMMER = re.compile(r"^\s*(\d+[a-z]?)\.\s+\S")
_BUCHSTABE = re.compile(r"^\s*([a-z])\)\s+\S")
_DOPPEL = re.compile(r"^\s*([a-z])\1\)\s+\S")
_QUOTED_PARAGRAPH = re.compile(r"^\s*[„‚]*\s*§\s*(\d+[a-z]*)\s*[„‚]?\s*$")
_PARAGRAPH = re.compile(r"^\s*§\s*(\d+[a-z]*)\s*$")
_ABSATZ = re.compile(r"^\s*[„‚]?\((\d+[a-z]?)\)\s*\S")
_VORBLATT = re.compile(r"^([A-F])\.\s+\S")
_VORBLATT_SUB = re.compile(r"^([A-F])\.(\d+)\s+\S")
_TEIL_A = re.compile(r"^\s*A\.\s+Allgemein(?:er\s+Teil|es)\b")
_TEIL_B = re.compile(r"^\s*B\.\s+(?:Besonderer\s+Teil|Zu\s+den\s+einzelnen\s+(?:Vorschriften|Bestimmungen|Artikeln)"
                     r"|Einzelbegründung|Im\s+Einzelnen|Zu\s+den\s+Einzelvorschriften|Einzelne\s+Vorschriften)")
# Where a Teil B without its own heading starts.
_ZU_ANY = re.compile(r"^\s*Zu\s+(?:Artikel\s+\d|§\s*\d)")
_ROMAN_HEAD = re.compile(r"^\s*([IVX]+)\.\s+\S")
_ZU_ARTIKEL = re.compile(r"^\s*Zu Artikel\s+(\d+[a-z]?)\b")
_ZU_NUMMER = re.compile(r"^\s*Zu Nummer\s+(\d+[a-z]?)\b")
_ZU_BUCHSTABE = re.compile(r"^\s*Zu Buchstabe\s+([a-z]+)\b")
_ZU_ABSATZ = re.compile(r"^\s*Zu Absatz\s+(\d+[a-z]?)\b")
_ZU_PARAGRAPH = re.compile(r"^\s*Zu §\s*(\d+[a-z]*)(?:\s+Absatz\s+(\d+[a-z]?))?")
# A Ziffer of the Bundesrat's statement: "5. Zu Artikel 1 Nummer 3 (…)", "3. Artikel 1 …".
_BR_ITEM = re.compile(r"^\s*(\d+)\.\s+(?:Zu[mr]?\s|Artikel\s+\d)")
# The Gegenäußerung's answer to Ziffer N: "Zu Ziffer 5 (…)" or "Zu Nummer 5 (…)".
_ANSWER = re.compile(r"^\s*Zu\s+(Ziffer|Nummer)\s+(\d+)\b")
# A Bericht's heading naming a provision inside an Artikel: "Zu Artikel 1 Nummer 3 (§ 5)".
_ZU_ARTIKEL_TEIL = re.compile(r"^\s*Zu Artikel\s+\d+[a-z]?\s+(?:Nummer|Nr\.|Absatz|Buchstabe|§)")
_TEIL = re.compile(r"\b(?:Nummer|Nr\.)\s*(\d+[a-z]?)|§\s*(\d+[a-z]*)|\bAbsatz\s+(\d+[a-z]?)")
_ZU_ANLAGE = re.compile(r"^\s*Zu Anlage\s+(\d+[a-z]?)\b")


def parse_draft(text: str, drucksache: str = "", doc_id: str = DRAFT_ID) -> ParsedDocument:
    entries = parse_entries(doc_id, text)
    doc = ParsedDocument(doc_id, DRAFT, drucksache, text, entries, pages(text),
                         citations(text), {})
    doc.explanations = explanations(doc)
    return doc


def explanations(doc: ParsedDocument) -> dict[str, str]:
    """Each "Zu" entry of Teil B whose path names a provision of the draft, mapped
    to it: ``E/begr/B/art1/nr3`` explains ``E/art1/nr3``."""
    prefix = f"{doc.id}/begr/B/"
    by_id = doc.by_id
    return {node_id: f"{doc.id}/{node_id[len(prefix):]}" for node_id in by_id
            if node_id.startswith(prefix) and f"{doc.id}/{node_id[len(prefix):]}" in by_id}


def _artikel_heads(text: str, start: int, end: int) -> list[Head]:
    """The Artikel headings in ``[start, end)``, numbered 1, 2, 3 …: a match may span
    the line break pypdf puts inside the word."""
    ends = {}
    cands = []
    for m in _ARTIKEL.finditer(text, start, end):
        cands.append((m.start(), m.group(1), ""))
        ends[m.start()] = m.end()
    return [Head(pos, "art" + key, f"Artikel {key} {next_line(text, ends[pos])}"[:90], "artikel")
            for pos, key, _ in sequential(cands)]


def _absaetze(text: str, node: Node) -> None:
    found = heads(text, node.start, node.end, _ABSATZ, depth=None, kind="absatz", prefix="abs")
    if len(found) >= 2:
        node.children = children(node, found)


def quoted_paragraphs(text: str, node: Node) -> None:
    """New §§ quoted inside an Änderungsbefehl, each with its Absätze."""
    found = heads(text, node.start, node.end, _QUOTED_PARAGRAPH, depth=None,
                  kind="paragraph", prefix="§", seq=None,
                  label=lambda pos, line: f"{line.strip().lstrip('„‚ ')} {next_line(text, pos)}"[:90])
    node.children = children(node, found)
    for child in node.children:
        _absaetze(text, child)


def befehle(text: str, node: Node, pattern: re.Pattern, kind: str, seq: str,
            deeper: list[tuple[re.Pattern, str, str]]) -> None:
    """Änderungsbefehle as ``node``'s children, down the levels of ``deeper``; at
    the bottom the §§ they quote."""
    found = heads(text, node.start, node.end, pattern, kind=kind, seq=seq)
    if not found:
        quoted_paragraphs(text, node)
        return
    node.children = children(node, found)
    for child in node.children:
        if deeper:
            (pat, k, s), rest = deeper[0], deeper[1:]
            befehle(text, child, pat, k, s, rest)
        else:
            quoted_paragraphs(text, child)


def _artikel(text: str, node: Node) -> None:
    """The §§ of a new law with their Absätze, or an Artikel's Änderungsbefehle
    (Nummer → Buchstabe → Doppelbuchstabe → quoted §§ → Absätze), or its Absätze."""
    paras = heads(text, node.start, node.end, _PARAGRAPH, kind="paragraph", prefix="§",
                  seq=None, label=lambda pos, line: f"{line.strip()} {next_line(text, pos)}"[:90])
    if len(paras) >= 2:
        node.children = children(node, paras)
        for child in node.children:
            _absaetze(text, child)
    elif heads(text, node.start, node.end, NUMMER, kind="nummer"):
        befehle(text, node, NUMMER, "nummer", "numbers",
                [(_BUCHSTABE, "buchstabe", "letters"), (_DOPPEL, "buchstabe", "letters")])
        fix_ids(node)
    else:
        quoted_paragraphs(text, node)
        if not node.children:
            _absaetze(text, node)


def fix_ids(node: Node) -> None:
    """Rebuild descendant ids from their parent and their last segment."""
    for child in node.children:
        segment = child.id.rsplit("/", 1)[1]
        if child.kind == "nummer" and not segment.startswith("nr"):
            segment = "nr" + segment
        child.id = f"{node.id}/{segment}"
        fix_ids(child)


def parse_entries(doc_id: str, text: str) -> list[Node]:
    """Top-level entries of a Gesetzentwurf, covering ``text`` without gaps."""
    enacting = _ENACTING.search(text)
    regel = enacting.start() if enacting else 0
    # The Regelungstext starts at its title line, just before the enacting clause.
    eingang = regel
    for pos, line in lines(text, max(0, regel - 1500), regel):
        if line.strip().startswith("Entwurf eines"):
            eingang = pos
    begr = first(text, regel, len(text), _BEGRUENDUNG)
    begr_end = len(text) if begr is None else begr
    vertrag = begr is not None and bool(_BEGRUENDUNG.match(first_line(text, begr, 200)).group(1))
    anschreiben = first(text, 0, eingang, _ANSCHREIBEN)

    found = [Head(0, "vorblatt", "Vorblatt", "vorblatt")]
    if anschreiben is not None:
        found.append(Head(anschreiben, "anschreiben", "Anschreiben", "section"))
    found.append(Head(eingang, "eingang", "Eingang des Regelungstextes", "section"))
    artikel = _artikel_heads(text, regel, begr_end)
    if not artikel:  # a law without Artikel: its §§ are the parts
        paras = heads(text, regel, begr_end, _PARAGRAPH, kind="artikel", prefix="§",
                      label=lambda pos, line: f"{line.strip()} {next_line(text, pos)}"[:90])
        artikel = paras if len(paras) >= 2 else []
    found += artikel
    if artikel and (eu := first(text, artikel[-1].pos, begr_end, _EU_RECHTSAKTE)) is not None:
        found.append(Head(eu, "eu_rechtsakte", "EU-Rechtsakte", "section"))
    if begr is not None:
        found.append(Head(begr, "begr", "Begründung", "begruendung"))
        treaty = _treaty(text, begr, artikel) if vertrag else []
        found += treaty
        found += _tail(text, treaty[-1].pos if treaty else begr if vertrag
                       else first(text, begr, len(text), _TEIL_B) or begr)
    nodes = top(doc_id, text, found)
    # what each part's first level is ("paragraph", "nummer", …): the Begründung follows it
    kinds: dict[str, str] = {}
    for node in nodes:
        if node.kind == "vorblatt":
            node.children = children(node, heads(text, node.start, node.end, _VORBLATT,
                                                 depth=None, kind="section", seq=None))
            for child in node.children:
                sub = heads(text, child.start, child.end, _VORBLATT_SUB, depth=None,
                            kind="section", seq=None)
                child.children = children(child, [Head(h.pos, h.label.split()[0].replace(".", ""),
                                                       h.label, h.kind) for h in sub])
        elif node.kind == "artikel":
            key = node.id.rsplit("/", 1)[1]
            if key.startswith("§"):
                _absaetze(text, node)
            else:
                _artikel(text, node)
            kinds[key] = node.children[0].kind if node.children else "none"
        elif node.id.endswith("/br"):
            node.children = children(node, heads(text, node.start, node.end, _BR_ITEM, depth=None,
                                                 kind="ziffer", prefix="z", seq="ascending"))
        elif node.id.endswith("/gegenaeusserung"):
            node.children = children(node, _answers(text, node))
        elif node.id.endswith("/vertrag"):
            _treaty_parts(text, node)
    for node in nodes:
        if node.kind == "begruendung":
            begruendung(text, node, kinds, vertrag)
    return nodes


def _treaty(text: str, begr: int, artikel: list[Head]) -> list[Head]:
    """A Vertragsgesetz's treaty and Denkschrift after its Begründung, or none.

    The treaty starts after the Begründung's "Zu Artikel" for the last Artikel, at
    the first short line after a finished sentence that starts with a word of the
    treaty's name in the title ("Vertrag zwischen …"), or holds one in its first
    three words at the top of a page ("Fortgeschrittenes Rahmenabkommen").
    """
    title = _TREATY_TITLE.search(text, 0, begr)
    if not title or not artikel:
        return []
    names = {w for w in re.findall(r"\w+", title.group(1)) if len(w) >= 5 and w[0].isupper()}
    last = re.compile(rf"^\s*Zu Artikel\s+{re.escape(artikel[-1].key[3:])}\b")
    after = first(text, begr, len(text), last)
    if after is None:
        return []
    content, page_top = "", False  # the last line that is not page furniture; a page began since
    for pos, line in lines(text, after, len(text)):
        stripped = line.strip()
        if not stripped:
            continue
        if _PAGE_LINE.match(line) or PAGE_HEADER.match(line):
            page_top = True
            continue
        if _DENKSCHRIFT.match(line):
            return []
        words = re.findall(r"\w+", stripped)[:3]
        if (stripped[0].isalpha() and len(stripped) <= 100 and not stripped.endswith(".")
                and content.endswith((".", ":"))
                and (words[0] in names or page_top and names.intersection(words))):
            found = [Head(pos, "vertrag", f"{stripped} {next_line(text, pos)}"[:90], "anlage")]
            denk = first(text, pos, len(text), _DENKSCHRIFT)
            return found + ([Head(denk, "denkschrift", "Denkschrift", "anlage")] if denk else [])
        content, page_top = stripped, False
    return []


def _treaty_parts(text: str, node: Node) -> None:
    """A treaty's Kapitel with their Artikel, else its Artikel ("Artikel 16.10")."""
    kapitel = heads(text, node.start + 1, node.end, _KAPITEL, depth=None, kind="kapitel",
                    prefix="kap", label=lambda pos, line: f"{line.strip()} {next_line(text, pos)}"[:90])
    if not kapitel:
        node.children = children(node, _treaty_artikel(text, node))
        return
    node.children = children(node, kapitel)
    for kap in node.children:
        kap.children = children(kap, _treaty_artikel(text, kap))


def _treaty_artikel(text: str, node: Node) -> list[Head]:
    return heads(text, node.start + 1, node.end, _TREATY_ARTIKEL, depth=None, kind="artikel",
                 prefix="art", seq=None,
                 label=lambda pos, line: f"{line.strip()} {next_line(text, pos)}"[:90])


def _tail(text: str, start: int) -> list[Head]:
    """The Anlagen from ``start`` on: Normenkontrollrat, Bundesrat, Gegenäußerung.

    They follow the Begründung's Teil B (a Vertragsgesetz's Denkschrift), so the
    search starts there: Teil A's cost tables cite "Anlage 1 Nr. 14.7 UVPG" in
    cells pypdf breaks into lines. An "Anlage N" followed by "Nr." is such a cell.
    """
    tail: list[Head] = []
    for pos, line in lines(text, start, len(text)):
        m, t = _ANLAGE.match(line), _TAIL_HEADING.match(line)
        if m:
            nxt = next_line(text, pos)
            if _TABLE_CELL.match(nxt):
                continue
            key = ("nkr" if nxt.startswith("Stellungnahme des Nationalen Normenkontrollrat")
                   else "br" if nxt.startswith("Stellungnahme des Bundesrates")
                   else "gegenaeusserung" if nxt.startswith("Gegenäußerung")
                   else f"anlage{m.group(1)}")
            tail.append(Head(pos, key, f"{line.strip()}: {nxt}"[:90], "anlage"))
        elif t:
            key = "br" if t.group(1).startswith("Stellungnahme") else "gegenaeusserung"
            if not (tail and tail[-1].key == key and pos - tail[-1].pos < 200):
                tail.append(Head(pos, key, t.group(1), "stellungnahme"))
    return tail


def _answers(text: str, node: Node) -> list[Head]:
    """The Gegenäußerung's answers, one per Ziffer of the Bundesrat it takes up (in
    rising order), keyed like the Ziffer; by "Ziffer", or "Nummer" where it never
    says "Ziffer"."""
    found = [(pos, m.group(1), m.group(2), line) for pos, line in lines(text, node.start, node.end)
             if (m := _ANSWER.match(line))]
    word = "Ziffer" if any(w == "Ziffer" for _, w, _, _ in found) else "Nummer"
    run = ascending([(pos, num, line) for pos, w, num, line in found if w == word])
    return [Head(pos, f"z{num}", line.strip()[:90], "ziffer") for pos, num, line in run]


def begruendung(text: str, node: Node, kinds: dict[str, str] | None = None,
                vertrag: bool = False, bericht: bool = False) -> None:
    """Teil A with its roman sections, Teil B with its "Zu" headings. A Teil B
    without a heading of its own starts at the first "Zu Artikel" or "Zu §". A
    Vertragsgesetz's Begründung has no Teil A: its Teil B starts at the first "Zu
    Artikel", and the Denkschrift's "B." heading further on is not it. A
    committee's ``bericht`` numbers its sections I, II, III … (a roman heading out
    of turn is quoted, e.g. from an Änderungsantrag) and may head its entries "Zu
    Artikel 1 Nummer 3"."""
    found = []
    a, b = first(text, node.start, node.end, _TEIL_A), first(text, node.start, node.end, _TEIL_B)
    if vertrag:
        a, b = None, None
    if b is None:
        b = first(text, a if a is not None else node.start, node.end, _ZU_ANY)
    if a is not None and (b is None or a < b):
        found.append(Head(a, "A", "A. Allgemeiner Teil", "teil"))
    if b is not None:
        found.append(Head(b, "B", "B. Besonderer Teil", "teil"))
    node.children = children(node, found)
    for teil in node.children:
        if teil.id.endswith("/A"):
            sections = [h for h in heads(text, teil.start, teil.end, _ROMAN_HEAD, depth=None,
                                         kind="section", seq=None) if h.key in ROMAN]
            teil.children = children(teil, _roman_run(sections) if bericht else sections)
        else:
            _zu_artikel(text, teil, kinds or {}, bericht)


def _roman_run(sections: list[Head]) -> list[Head]:
    """The sections numbered I, II, III … in turn; others dropped."""
    out = []
    for h in sections:
        if ROMAN[h.key] == len(out) + 1:
            out.append(h)
    return out


def _zu_absaetze(text: str, node: Node) -> list[Node]:
    return children(node, heads(text, node.start + 1, node.end, _ZU_ABSATZ, depth=None,
                                kind="zu", prefix="abs", seq=None))


def _zu_paragraphs(text: str, node: Node, start: int, bericht: bool = False) -> None:
    """"Zu §" headings as ``node``'s children, each with its "Zu Absatz" headings.
    "Zu § 6 Absatz 1" heads a § only where no "Zu § 6" came before it. In a
    ``bericht``, "Zu Anlage" headings stand beside them, and "Zu § 6 Absatz 2"
    right after "Zu § 6 Absatz 1" stays in its entry."""
    found, plain = [], set()
    for pos, line in lines(text, start, node.end):
        if m := _ZU_PARAGRAPH.match(line):
            key = f"§{m.group(1)}"
            if m.group(2) and (m.group(1) in plain or bericht and found and found[-1].key == key):
                continue
            if not m.group(2):
                plain.add(m.group(1))
            found.append(Head(pos, key, line.strip()[:90], "zu"))
        elif bericht and (m := _ZU_ANLAGE.match(line)):
            found.append(Head(pos, f"anlage{m.group(1)}", line.strip()[:90], "zu"))
    node.children = children(node, found)
    for child in node.children:
        child.children = _zu_absaetze(text, child)


def _bericht_artikel(text: str, node: Node) -> tuple[list[Head], dict[int, list[Head]]]:
    """A Bericht's "Zu Artikel" headings, and, per Artikel heading's offset, the
    parts its "Zu Artikel N Nummer M" / "§ X" / "Absatz K" headings name. Such a
    heading opens Artikel N where N follows the current Artikel, adds a part where
    N is the current one, and stays inside the current entry where N comes before
    it (an Inkrafttreten listing what starts when, or an inserted Artikel's own
    provisions)."""
    found: list[Head] = []
    parts: dict[int, list[Head]] = {}
    current = None
    for pos, line in lines(text, node.start, node.end):
        if not (m := _ZU_ARTIKEL.match(line)):
            continue
        num, label = number(m.group(1)), line.strip()[:90]
        if not _ZU_ARTIKEL_TEIL.match(line):
            found.append(Head(pos, f"art{m.group(1)}", label, "zu"))
            current = num
            continue
        if current is not None and num < current:
            continue
        if current is None or num > current:
            found.append(Head(pos, f"art{m.group(1)}", label, "zu"))
            current = num
        t = _TEIL.search(line, m.end())
        key = (f"nr{t.group(1)}" if t.group(1) else f"§{t.group(2)}" if t.group(2)
               else f"abs{t.group(3)}") if t else "teil"
        parts.setdefault(found[-1].pos, []).append(Head(pos, key, label, "zu"))
    return found, parts


def _zu_artikel(text: str, node: Node, kinds: dict[str, str], bericht: bool = False) -> None:
    """"Zu Artikel" → "Zu Nummer" → "Zu Buchstabe" / "Zu §" headings; for an Artikel
    that writes a new law ("Zu §" first) and for a law without Artikel, "Zu §" →
    "Zu Absatz"; in a ``bericht``, also "Zu Anlage" beside the "Zu §", and "Zu
    Artikel 1 Nummer 3" headings → their parts."""
    if bericht:
        arts, parts = _bericht_artikel(text, node)
    else:
        arts, parts = heads(text, node.start, node.end, _ZU_ARTIKEL, depth=None, kind="zu",
                            prefix="art", seq=None), {}
    node.children = children(node, arts)
    if not node.children and any(k.startswith("§") for k in kinds):
        _zu_paragraphs(text, node, node.start, bericht)
        return
    for art in node.children:
        key = art.id.rsplit("/", 1)[1]
        if art.start in parts:
            art.children = children(art, parts[art.start])
            for part in art.children:
                zu_details(text, part)
            continue
        if kinds.get(key.split("~")[0] if bericht else key) == "paragraph":
            _zu_paragraphs(text, art, art.start + 1, bericht)
            if art.children:
                continue
        nummern = heads(text, art.start, art.end, _ZU_NUMMER, depth=None, kind="zu",
                        prefix="nr", seq="ascending")
        art.children = children(art, nummern)
        for parent in art.children or [art]:
            zu_details(text, parent)


def zu_details(text: str, node: Node) -> None:
    """"Zu Buchstabe" and "Zu §" headings, each "Zu §" with its "Zu Absatz"
    headings; "Zu Absatz" alone where there is neither."""
    found = []
    for pos, line in lines(text, node.start, node.end):
        if pos == node.start:
            continue
        if m := _ZU_BUCHSTABE.match(line):
            found.append(Head(pos, m.group(1), line.strip()[:90], "zu"))
        elif m := _ZU_PARAGRAPH.match(line):
            key = f"§{m.group(1)}" + (f"_abs{m.group(2)}" if m.group(2) else "")
            found.append(Head(pos, key, line.strip()[:90], "zu"))
    if not found:
        node.children = _zu_absaetze(text, node)
        return
    node.children = children(node, found)
    for child in node.children:
        if "/§" in child.id:
            child.children = _zu_absaetze(text, child)
