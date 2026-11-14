"""The committee's version of each draft Artikel: the Bempfs' synopsis slices,
or, from a Bempf without a synopsis, its Maßgaben to the Artikel; either way the
Bericht's explanation of them. An Artikel the committee inserted is read with
its Bericht entries in the Bempf's own batches. The Bundesrat's Ziffern on an
Artikel, each with the Gegenäußerung's answer, are read with that Artikel."""

import re
from collections.abc import Callable

from ..document_parsing import Node, ParsedDocument

_PARAGRAPH = re.compile(r"§\s*(\d+)")
_NUMMER = re.compile(r"\bNummer\s+(\d+)")
_QUOTED = re.compile(r"[„‚][^“‘]*[“‘]")
# An Inhaltsübersicht item names the § it lists, not one it changes.
_LISTING = re.compile(r"\bAngaben? zu\b")
_ARTIKEL = re.compile(r"\bArtikel\s+(\d+[a-z]?)\b")


def synopses(art: Node, bempfs: list[ParsedDocument]) -> list[tuple[ParsedDocument, Node]]:
    """Each Bempf's synopsis entry for draft Artikel ``art``, where it has one."""
    tail = art.id.split("/", 1)[1]
    return [(be, be.by_id[f"{be.id}/synopse/{tail}"]) for be in bempfs
            if f"{be.id}/synopse/{tail}" in be.by_id]


def amendments(art: Node, bempfs: list[ParsedDocument]) -> list[tuple[ParsedDocument, Node]]:
    """From each Bempf, the Bericht's entries explaining draft Artikel ``art``; from
    one without a synopsis, its Maßgaben to the Artikel before them."""
    key = art.id.rsplit("/", 1)[1]
    out = []
    for be in bempfs:
        parts = (("bericht/B",) if f"{be.id}/synopse" in be.by_id
                 else ("beschluss", "bericht", "bericht/B"))
        for part in parts:
            parent = be.by_id.get(f"{be.id}/{part}")
            out += [(be, c) for c in (parent.children if parent else [])
                    if c.id.rsplit("/", 1)[1].split("~")[0] == key]
    return out


def aligned(bempf: ParsedDocument, arts: list[Node]) -> set[str]:
    """The entries of ``bempf`` read with a draft Artikel: its synopsis entries, else
    its Maßgaben, and the Bericht's entries explaining them."""
    out = {n.id for art in arts for _, n in amendments(art, [bempf])}
    if f"{bempf.id}/synopse" in bempf.by_id:
        out |= {f"{bempf.id}/synopse/{art.id.split('/', 1)[1]}" for art in arts}
    return out


def inserted(bempf: ParsedDocument) -> dict[str, list[Node]]:
    """Per synopsis entry of an Artikel the committee inserted (``neu<n>``), the
    Bericht's entries explaining it."""
    synopse, teil_b = bempf.by_id.get(f"{bempf.id}/synopse"), bempf.by_id.get(f"{bempf.id}/bericht/B")
    if synopse is None or teil_b is None:
        return {}
    out: dict[str, list[Node]] = {}
    for entry in synopse.children:
        key = entry.id.rsplit("/", 1)[1]
        if key.startswith("neu") and "~" not in key:
            found = [b for b in teil_b.children if b.id.rsplit("/", 1)[1].split("~")[0] == key]
            if found:
                out[entry.id] = found
    return out


def remarks(draft: ParsedDocument) -> dict[str, list[tuple[Node, Node | None]]]:
    """Per draft Artikel key, the Bundesrat's Ziffern whose heading names it first,
    each with the Gegenäußerung's answer to it. A Ziffer on the draft as a whole
    names none and is read with the general parts."""
    br = draft.by_id.get(f"{draft.id}/br")
    if br is None:
        return {}
    answer = draft.by_id.get(f"{draft.id}/gegenaeusserung")
    answers = {c.id.rsplit("/", 1)[1]: c for c in (answer.children if answer else [])}
    keys = {n.id.rsplit("/", 1)[1] for n in draft.regelungstext()}
    out: dict[str, list[tuple[Node, Node | None]]] = {}
    for ziffer in br.children:
        m = _ARTIKEL.search(ziffer.label)
        if m and f"art{m.group(1)}" in keys:
            out.setdefault(f"art{m.group(1)}", []).append(
                (ziffer, answers.get(ziffer.id.rsplit("/", 1)[1])))
    return out


def remark_sizes(pairs: list[tuple[Node, Node | None]], what: str) -> Callable[[list[Node]], int]:
    """The characters of an Artikel's Ziffern (with their answers) a group of its
    entries is read with: those naming a § (Nummer) within the group's, and those
    naming none; all of them for the whole Artikel."""
    parts = [(named(z.label, what), (z.end - z.start) + ((a.end - a.start) if a else 0)) for z, a in pairs]

    def size(nodes: list[Node]) -> int:
        if any(n.kind == "artikel" for n in nodes):
            return sum(chars for _, chars in parts)
        values = [b for n in nodes if (b := _bound(n, what)) is not None]
        lo, hi = (min(values), max(values)) if values else (None, None)
        return sum(chars for value, chars in parts
                   if value is None or (lo is not None and lo <= value <= hi))
    return size


def remark_piece(ziffer: Node, firsts: list[Node], what: str) -> int:
    """The piece of a split Artikel a Ziffer is read with: the first piece of the
    highest § (Nummer) at or below the one its heading names; else the first."""
    value = named(ziffer.label, what)
    bounds = [_bound(n, what) for n in firsts]
    below = [b for b in bounds if b is not None and value is not None and b <= value]
    return bounds.index(max(below)) if below else 0


def cuts(draft: ParsedDocument, bempf: ParsedDocument, synopsis: Node,
         firsts: list[Node], art: Node) -> list[tuple[int, int] | None]:
    """A slice of ``synopsis`` per piece of draft Artikel ``art``: from where the
    piece's first line stands in it to where the next piece's does (its "Entwurf"
    column repeats the draft, line by line beside the committee's column). Where
    that line stands more than once (an Inhaltsübersicht lists each § with its
    title), the occurrence nearest the piece's share of the Artikel counts; a piece
    whose first line is not found, or too short to tell, shares the slice before it."""
    ratio = (synopsis.end - synopsis.start) / max(art.end - art.start, 1)
    anchors, pos = [], synopsis.start
    for i, node in enumerate(firsts):
        chunk = draft.text[node.start:node.end].split("\n", 3)
        line = chunk[0]
        for more in chunk[1:3]:  # "§ 25" alone is too short: add its title
            if len(line.strip()) >= 12:
                break
            line += "\n" + more
        if i == 0:
            at = synopsis.start
        elif len(line.strip()) >= 12:
            at = _nearest(bempf, line, pos, synopsis.end,
                          synopsis.start + (node.start - art.start) * ratio)
        else:
            at = None
        anchors.append(at)
        pos = at + 1 if at is not None else pos
    found = [a for a in anchors if a is not None] + [synopsis.end]
    return [(at, found[found.index(at) + 1]) if at is not None else None for at in anchors]


def _nearest(doc: ParsedDocument, line: str, start: int, end: int, expected: float) -> int | None:
    """The occurrence of ``line`` within ``[start, end)`` nearest ``expected``."""
    best = None
    while (hit := doc.find(line, start, end)) is not None:
        if best is None or abs(hit - expected) < abs(best - expected):
            best = hit
        elif hit > expected:
            break  # later ones are farther still
        start = hit + 1
    return best


def named(label: str, what: str) -> int | None:
    """The first § (``what`` "§") or Nummer (``what`` "nr") a heading or
    Änderungsbefehl names outside quotes; None in an Inhaltsübersicht item."""
    if _LISTING.search(label):
        return None
    bare = re.split(r"[„‚]", _QUOTED.sub("", label), maxsplit=1)[0]
    m = (_PARAGRAPH if what == "§" else _NUMMER).search(bare)
    return int(m.group(1)) if m else None


def unit_of(art: Node) -> str:
    """What the pieces of draft Artikel ``art`` are told apart by: its Nummern
    (an amending Artikel), else its §§."""
    return "nr" if any(c.kind == "nummer" for c in art.children) else "§"


def _bound(node: Node, what: str) -> int | None:
    """The § or Nummer a piece of a draft Artikel starts in: from its path, else
    (a § only) from its first line."""
    m = re.search(r"/§(\d+)" if what == "§" else r"/nr(\d+)", node.id)
    if m:
        return int(m.group(1))
    return named(node.label, what) if what == "§" else None


def _segments(amendment: Node, what: str) -> list[tuple[int, int | None]]:
    """``(start, § or Nummer)`` where each item naming one starts; the text before
    the first (None) leads."""
    out = [(amendment.start, None)]
    for node in amendment.walk():
        if node is not amendment and (value := named(node.label, what)) is not None:
            out.append((node.start, value))
    return out


def amendment_sizes(amendments: list[Node], what: str) -> Callable[[list[Node]], int]:
    """The characters of ``amendments`` that a group of an Artikel's entries is
    read with: the items naming a § (Nummer) within the group's, plus the text
    before the first item; all of it for the whole Artikel."""
    parts: list[tuple[int | None, int]] = []
    for a in amendments:
        segs = _segments(a, what)
        ends = [pos for pos, _ in segs[1:]] + [a.end]
        parts += [(value, end - pos) for (pos, value), end in zip(segs, ends)]
    total = sum(chars for _, chars in parts)
    lead = sum(chars for value, chars in parts if value is None)

    def size(nodes: list[Node]) -> int:
        if any(n.kind == "artikel" for n in nodes):
            return total
        values = [b for n in nodes if (b := _bound(n, what)) is not None]
        if not values:
            return lead
        lo, hi = min(values), max(values)
        return lead + sum(chars for value, chars in parts if value is not None and lo <= value <= hi)
    return size


def amendment_cuts(amendment: Node, firsts: list[Node], what: str) -> list[tuple[int, int] | None]:
    """A slice of a Maßgabe or Bericht entry per piece of its draft Artikel, by
    the §§ (``what`` "§") or Nummern ("nr") its items name: an item goes to the
    first piece of the highest § at or below its own, never back to an earlier
    piece; text before the first item, and items naming none, stay with the piece
    before. A piece whose start names none shares the slice before it."""
    bounds = [_bound(n, what) for n in firsts]
    starts, cur = {0: amendment.start}, 0
    for pos, value in _segments(amendment, what)[1:]:
        below = [b for b in bounds if b is not None and b <= value]
        if not below:
            continue
        target = bounds.index(max(below))
        if target > cur:
            starts[target], cur = pos, target
    keys = sorted(starts)
    out: list[tuple[int, int] | None] = [None] * len(firsts)
    for k, nxt in zip(keys, keys[1:] + [None]):
        out[k] = (starts[k], amendment.end if nxt is None else starts[nxt])
    return out
