"""What an analysis of one bill reads: the draft, its Bempfs and the existing §§.

Plain data, built by the pipeline and the eval harness and handed to the
analysis, which never imports the sources these come from. ``existing_blocks``
turns the existing §§ into the blocks a message carries — shared by the
analysis, which reads them, and ``bestandsrecht``, which logs them.
"""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Beleg:
    """One passage of the draft that amends or cites an existing §, as the
    selection quotes it."""

    rolle: str  # geaendert | verwiesen
    text: str
    von: str | None = None  # the new § whose wording cites it


@dataclass(frozen=True)
class CitedRange:
    """A cited range of more §§ than are read in full ("Die §§ 3 bis 50 gelten …"):
    read as the headings of its §§."""

    key: str  # "<slug>/<range as cited>"
    paragraph: str  # the range as cited
    ids: tuple[str, ...]  # its units, in the order cited


@dataclass(frozen=True)
class ExistingSection:
    """One § of the law in force."""

    id: str  # GII path, "wpflg/__3"
    gesetz: str  # the law's amtliche Abkürzung, else its slug
    enbez: str  # "§ 3"
    titel: str
    stand: str | None  # GII's "zuletzt geändert durch …"; a pinned excerpt's Fassung
    builddate: str | None  # GII's build of the law, YYYYMMDDhhmmss
    text: str
    rolle: str  # geaendert | verwiesen
    names: tuple[str, ...]  # the names and abbreviations its law is cited by
    belege: tuple[Beleg, ...]
    sha256: str
    url: str = ""  # its page on gesetze-im-internet.de
    in_full: bool = True  # its wording is read; else only its heading, in a cited range
    ranges: tuple[CitedRange, ...] = ()  # the cited ranges whose headings are read after it
    pinned: bool = False  # an excerpt pinned by hand: read as it stands, dated by ``stand``


@dataclass(frozen=True)
class ExistingBlock:
    """One ``<geltende-fassung>`` block: a § in full, or a cited range's headings."""

    key: str  # the §'s id, or the range's key
    form: str  # wortlaut | ueberschriften
    rolle: str
    gesetz: str
    paragraph: str
    stand: str
    text: str
    sections: tuple[ExistingSection, ...]  # the units it covers

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(s.id for s in self.sections)

    def message(self) -> tuple[str, str, str, str]:
        """``(gesetz, paragraph, stand, text)``, as ``document_blocks`` frames it."""
        return (self.gesetz, self.paragraph, self.stand, self.text)

    def document(self) -> dict:
        """Its ``analysis_documents`` entry."""
        first = self.sections[0]
        entry = {"document_id": self.key, "typ": "bestandsrecht", "form": self.form,
                 "dokumentnummer": f"{self.paragraph} {self.gesetz}", "gesetz": self.gesetz,
                 "rolle": self.rolle, "stand": first.stand, "builddate": first.builddate,
                 "pdf_url": first.url,
                 "pdf_hash": first.sha256 if self.form == "wortlaut" else _sha256(self.text),
                 "text_chars": len(self.text)}
        if self.form == "ueberschriften":
            entry["ids"] = list(self.ids)
        return entry


def existing_blocks(sections: Sequence[ExistingSection]) -> list[ExistingBlock]:
    """Every block, in the order of ``sections``: each § read in full, then the
    headings of the cited ranges placed after it."""
    by_id = {s.id: s for s in sections}
    out = []
    for s in sections:
        if s.pinned:
            out.append(ExistingBlock(s.id, "wortlaut", s.rolle, s.gesetz, s.enbez, s.stand or "",
                                     s.text, (s,)))
        elif s.in_full:
            out.append(ExistingBlock(s.id, "wortlaut", s.rolle, s.gesetz, s.enbez,
                                     _date(s.builddate),
                                     f"{s.enbez} {s.titel}".strip() + f"\n{s.text}", (s,)))
        for cited in s.ranges:
            out.append(_headings(cited, [by_id[i] for i in cited.ids if i in by_id]))
    return out


def _headings(cited: CitedRange, units: list[ExistingSection]) -> ExistingBlock:
    lines = [f"{u.enbez} {u.titel}".strip() for u in units]
    text = (f"{cited.paragraph}: nur die Überschriften, der Wortlaut ist nicht abgedruckt.\n"
            + "\n".join(lines))
    first = units[0]
    return ExistingBlock(cited.key, "ueberschriften", "verwiesen", first.gesetz, cited.paragraph,
                         _date(first.builddate), text, tuple(units))


def _date(builddate: str | None) -> str:
    b = builddate or ""
    return f"{b[:4]}-{b[4:6]}-{b[6:8]}" if len(b) >= 8 else ""


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class BillInputs:
    titel: str
    dokumentnummer: str
    draft: str
    bempfs: tuple[tuple[str, str], ...] = ()  # (dokumentnummer, text), by date
    existing: tuple[ExistingSection, ...] | None = None  # None: context off

    def document_chars(self) -> int:
        """Draft plus Bempfs: what the pipeline selection measures."""
        return len(self.draft) + sum(len(text) for _, text in self.bempfs)
