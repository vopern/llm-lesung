"""Parsed draft, parsed Bempfs and existing §§ into batches that each fit one call.

Units (each Artikel with its Begründung, committee version and, law-aware, the
existing §§ it touches and the Bundesrat's Ziffern on it, every other Artikel
with the Inkrafttreten Artikel; the general parts) → grouping up to the batch size →
full coverage → window fit → existing §§ into the remaining room → coverage
check. Every character of every document lands in a batch.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cached_property

from backend.bill_inputs import ExistingSection

from ..document_parsing import ParsedDocument, Span
from . import committee_alignment, coverage_check
from .batches import existing_sections
from .batches.batch import Batch, BatchTexts
from .batches.full_coverage import attach_leftovers, rest
from .batches.grouping import group
from .batches.window_fit import fit_window
from .coverage_check import IncompleteCoverage
from .existing_law_links import ExistingLawLinks
from .units.artikel_units import Sizing, artikel_units, inkrafttreten
from .units.general_units import bempf_units, draft_general_units

__all__ = ["Batch", "BatchLimits", "BatchTexts", "ExistingLawLinks", "IncompleteCoverage",
           "PreparedBatches", "build_batches", "prepare_batches"]


@dataclass(frozen=True)
class BatchLimits:
    batch_chars: int = 120_000  # focus text per batch; a single unit may be larger
    window_chars: int | None = None  # text and existing §§ one call may carry; None: no window
    existing_section_chars: int = 12_000  # characters of one existing § in a batch


@dataclass
class PreparedBatches:
    draft: ParsedDocument
    bempfs: list[ParsedDocument]
    existing: tuple[ExistingSection, ...]
    limits: BatchLimits
    links: ExistingLawLinks
    batches: list[Batch] = field(default_factory=list)

    @property
    def documents(self) -> list[ParsedDocument]:
        return [self.draft, *self.bempfs]

    @cached_property
    def check(self) -> dict:
        return coverage_check.check(self)

    def texts(self, batch: Batch) -> BatchTexts:
        return batch.texts(self.draft, self.bempfs, self.existing)


def prepare_batches(draft: ParsedDocument, bempfs: Sequence[ParsedDocument],
                    existing: Sequence[ExistingSection] | None, limits: BatchLimits) -> PreparedBatches:
    """The batches of one bill; raises ``IncompleteCoverage`` (carrying them) when
    text is in no batch or a batch exceeds the window."""
    prepared = build_batches(draft, bempfs, existing, limits)
    coverage_check.ensure(prepared)
    return prepared


def build_batches(draft: ParsedDocument, bempfs: Sequence[ParsedDocument],
                  existing: Sequence[ExistingSection] | None, limits: BatchLimits) -> PreparedBatches:
    """``prepare_batches`` without the check's verdict."""
    bempfs = list(bempfs)
    existing = tuple(existing or ())
    links = ExistingLawLinks(draft, existing)
    window = limits.window_chars
    section_limit = limits.existing_section_chars

    def room(spans: list[Span], more: int = 0) -> float:
        """The text and existing §§ a batch of ``spans`` (and ``more`` spans to
        come) may hold: the window, less the line joining each span."""
        return float("inf") if window is None else window - len(spans) - more

    # A part is split only where it exceeds the window (without one, the batch size).
    sizing = Sizing(draft, links, window or limits.batch_chars, section_limit, window is not None)
    documents = [draft, *bempfs]
    shared = inkrafttreten(draft, bempfs)
    remarks = committee_alignment.remarks(draft)
    batches = group([u for art in draft.regelungstext()
                     for u in artikel_units(sizing, art, bempfs, shared, remarks)], limits.batch_chars)
    batches += group(draft_general_units(sizing, remarks), limits.batch_chars, f"{draft.id}-allgemein")
    for be in bempfs:
        batches += group(bempf_units(sizing, be), limits.batch_chars, f"{be.id}-")
    attach_leftovers(draft, documents, batches, room)
    if window is not None:
        batches = fit_window(documents, batches, room)
    batches += rest(documents, batches, limits.batch_chars, room)
    for batch in batches:
        batch.section_limit = section_limit
    existing_sections.fill(batches, links, room, section_limit)
    return PreparedBatches(draft, bempfs, existing, limits, links, [b for b in batches if b.chars])
