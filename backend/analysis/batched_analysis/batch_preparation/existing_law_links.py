"""Which draft entries amend or cite each existing §: the selection's belege
located in the draft, plus the draft's own citations matched by law and §."""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from backend.bill_inputs import ExistingSection
from backend.text import squash

from ..document_parsing import Citation, Node, ParsedDocument


@dataclass(frozen=True)
class Link:
    """One place the draft amends or cites an existing §."""

    rolle: str  # geaendert | verwiesen
    entry: str | None  # draft entry of the passage; None: not found in the draft
    beleg: str  # the passage as the selection quotes it, or the citation
    von: str | None = None  # the new § whose wording cites it
    quelle: str = "abruf"  # abruf: the selection's beleg; zitat: the draft's own citation


@dataclass(frozen=True)
class Target:
    """What a citation points at: a draft entry, an existing §, or neither."""

    node: str | None = None
    law: str | None = None
    note: str | None = None  # why unresolved, or which law it names


# "Luftverkehrsgesetzes (LuftVG)", "Personalausweisgesetzes (P AuswG)"
_NAMED_ABK = re.compile(
    r"([A-ZÄÖÜ][\wäöüß-]*(?:gesetz(?:es)?|gesetzbuch(?:es)?|verordnung|ordnung)(?:/EU)?)"
    r"\s*\(\s*([A-ZÄÖÜ][\w /äöü]{1,14}?)\s*\)")
_AMENDS = re.compile(r"Änderung (?:des|der) (.+)$")


def law_key(name: str) -> str:
    """``des Passgesetzes`` / ``Passgesetz`` → ``passgesetz``; ``PassG-E`` → ``passg``."""
    name = re.sub(r"^(?:des|der|dieses|dieser)\s+", "", name.strip())
    key = squash(re.sub(r"-E$", "", name))
    return re.sub(r"(gesetz|buch|ordnung)(es|s)(?=/|$)", r"\1", key)


class ExistingLawLinks:
    """The existing §§ of one bill, each with the draft entries that touch it."""

    def __init__(self, draft: ParsedDocument, existing: Sequence[ExistingSection]):
        self.draft = draft
        self.sections: dict[str, ExistingSection] = {s.id: s for s in existing}
        self.links: dict[str, list[Link]] = {s.id: [] for s in existing}
        self._aliases: dict[str, str] = {}  # law key -> GII slug
        # "Luftverkehrsgesetz (LuftVG)" in the draft: abbreviation key -> name key
        self._abk = {law_key(m.group(2)): law_key(m.group(1))
                     for m in _NAMED_ABK.finditer(draft.text)}
        # law key -> the Artikel that amends it
        self._artikel_by_law: dict[str, Node] = {}
        for node in draft.entries:
            if node.kind == "artikel" and (m := _AMENDS.search(node.label)):
                self._artikel_by_law.setdefault(self.law_key(m.group(1).split("(")[0]), node)
        for section in existing:
            slug = section.id.split("/", 1)[0]
            for name in section.names:
                self._aliases.setdefault(self.law_key(name), slug)
            for beleg in section.belege:
                self.links[section.id].append(
                    Link(beleg.rolle, self._locate(beleg.text), beleg.text, beleg.von))
        self.citations: list[tuple[Citation, str, Target]] = []
        self._index_citations()

    def _locate(self, passage: str) -> str | None:
        squashed, index = self.draft.squashed
        needle = squash(passage)
        if len(needle) < 8:
            return None
        pos = squashed.find(needle)
        if pos < 0 and len(needle) > 60:
            pos = squashed.find(needle[:60])
        if pos < 0:
            return None
        node = self.draft.deepest(index[pos])
        return node.id if node else None

    def law_key(self, name: str) -> str:
        key = law_key(name)
        return self._abk.get(key, key)

    def section(self, slug: str, paragraph: str) -> ExistingSection | None:
        for s in self.sections.values():
            if s.id.startswith(slug + "/") and s.enbez.replace(" ", "") == f"§{paragraph}":
                return s
        return None

    def cited(self, ranges: list[tuple[int, int]]) -> list[str]:
        """The existing §§ amended or cited from inside ``ranges`` of the draft, in
        the order of ``existing``."""
        by_id = self.draft.by_id

        def inside(entry: str | None) -> bool:
            node = by_id.get(entry) if entry else None
            return node is not None and any(a <= node.start < b for a, b in ranges)
        return [sid for sid, links in self.links.items() if any(inside(k.entry) for k in links)]

    # --- citations --------------------------------------------------------------

    def _up(self, node: Node | None, kind: str) -> Node | None:
        while node is not None and node.kind != kind:
            node = self.draft.parent(node)
        return node

    def _new_paragraph(self, art: Node, cite: Citation) -> Target | None:
        """A § the Artikel itself writes (quoted, or of a new law)."""
        for node in art.walk():
            if node.kind == "paragraph" and node.id.endswith(f"/§{cite.paragraph}"):
                if cite.absatz and (sub := self.draft.by_id.get(f"{node.id}/abs{cite.absatz}")):
                    return Target(node=sub.id)
                return Target(node=node.id)
        return None

    def _in_law(self, key: str, name: str, cite: Citation) -> Target:
        """§ ``cite.paragraph`` of the law ``key``: as the draft writes it, else the
        existing §."""
        art = self._artikel_by_law.get(key)
        if art is not None and (t := self._new_paragraph(art, cite)):
            return t
        if art is not None and cite.law and cite.law.endswith("-E"):
            # "-E": the law as the draft words it — the Artikel that amends it
            return Target(node=art.id)
        slug = self._aliases.get(key)
        if slug and (s := self.section(slug, cite.paragraph)):
            return Target(law=s.id)
        where = f", geändert durch {art.id}" if art is not None else ""
        return Target(note=f"{name} § {cite.paragraph}: nicht abgerufen{where}")

    def resolve(self, cite: Citation, at: Node | None) -> Target:
        """The target of a citation in the draft standing in entry ``at``."""
        draft = self.draft
        if cite.paragraph is None and cite.artikel is None:
            # relative Absatz: a sibling Absatz under the same §
            node = self._up(at, "paragraph")
            if node is not None and cite.absatz and (t := draft.by_id.get(f"{node.id}/abs{cite.absatz}")):
                return Target(node=t.id)
            return Target(note="Absatz ohne Paragraf")
        if cite.artikel is not None:
            if cite.internal:
                t = draft.by_id.get(f"{draft.id}/art{cite.artikel}")
                return Target(node=t.id) if t else Target(note="Artikel nicht gefunden")
            return Target(note=cite.law)
        if not cite.internal:
            return self._in_law(self.law_key(cite.law), cite.law, cite)
        art = self._up(at, "artikel")
        if art is None:
            return Target(note="Gesetz nicht genannt")
        if t := self._new_paragraph(art, cite):
            return t
        if art.id.startswith(f"{draft.id}/§") and (part := draft.by_id.get(f"{draft.id}/§{cite.paragraph}")):
            # a law without Artikel: its §§ are the parts
            sub = draft.by_id.get(f"{part.id}/abs{cite.absatz}") if cite.absatz else None
            return Target(node=(sub or part).id)
        m = _AMENDS.search(art.label)
        if m is None:
            return Target(note="nicht aufgelöst")
        name = m.group(1).split("(")[0].strip()
        return self._in_law(self.law_key(name), name, cite)

    def _index_citations(self) -> None:
        draft = self.draft
        for cite in draft.citations:
            at = draft.deepest(cite.start)
            target = self.resolve(cite, at)
            source = at.id if at else draft.id
            self.citations.append((cite, source, target))
            if target.law and source.startswith(f"{draft.id}/art"):
                links = self.links[target.law]
                if not any(k.entry == source for k in links):
                    links.append(Link("verwiesen", source, cite.text, quelle="zitat"))
