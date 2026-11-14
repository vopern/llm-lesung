"""A batch: the spans one Lektor call reads, and the existing §§ it carries."""

from collections.abc import Sequence
from dataclasses import dataclass, field

from backend.bill_inputs import ExistingSection

from ...document_parsing import ParsedDocument, Span
from .existing_sections import clip


@dataclass(frozen=True)
class BatchTexts:
    """What one batch call reads: the draft parts as the Entwurf, each Bempf's
    parts as that Bempf, the existing §§ clipped to the per-§ limit."""

    draft: str
    bempfs: list[tuple[str, str]]  # (dokumentnummer, text), in order of first span
    existing: list[ExistingSection]


@dataclass
class Batch:
    key: str  # "art1_nr1-nr9", "art2-art4", "E-allgemein1", "BE90101-1", "E-rest3"
    spans: list[Span]
    existing_fed: list[str] = field(default_factory=list)  # existing § ids, as fed
    existing_dropped: list[str] = field(default_factory=list)  # touched, but no room
    section_limit: int | None = None  # characters of one existing § as fed

    @property
    def chars(self) -> int:
        return sum(sp.end - sp.start for sp in self.spans)

    def texts(self, draft: ParsedDocument, bempfs: Sequence[ParsedDocument],
              existing: Sequence[ExistingSection]) -> BatchTexts:
        """The batch's spans joined per document (by a line break, in span order)
        and its fed §§."""
        docs = {d.id: d for d in [draft, *bempfs]}
        parts: dict[str, list[Span]] = {}
        for sp in self.spans:
            parts.setdefault(sp.doc, []).append(sp)

        def joined(doc_id: str) -> str:
            text = docs[doc_id].text
            return "\n".join(text[sp.start:sp.end] for sp in parts.get(doc_id, []))
        sections = {s.id: s for s in existing}
        return BatchTexts(joined(draft.id),
                          [(docs[d].drucksache, joined(d)) for d in parts if d != draft.id],
                          [clip(sections[i], self.section_limit) for i in self.existing_fed])
