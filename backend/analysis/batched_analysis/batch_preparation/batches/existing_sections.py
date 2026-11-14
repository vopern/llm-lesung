"""The existing §§ a batch carries: those its focus in the draft amends or cites,
in the room its text leaves; what does not fit is listed as dropped."""

from collections.abc import Callable, Sequence
from dataclasses import replace

from backend.bill_inputs import ExistingSection

from ...document_parsing import Span
from ..existing_law_links import ExistingLawLinks

# Characters of frame around each § in a batch message (headings, block tags).
SECTION_FRAME = 70


def clip(section: ExistingSection, limit: int | None) -> ExistingSection:
    """An existing § as a batch carries it: its text cut at ``limit`` characters."""
    return section if limit is None or len(section.text) <= limit else replace(section, text=section.text[:limit])


def section_chars(sections: Sequence[ExistingSection], limit: int | None) -> int:
    """The characters ``sections`` take in a batch, with their frame."""
    return sum(len(clip(s, limit).text) + len(s.gesetz) + len(s.enbez) + len(s.stand or "") + SECTION_FRAME
               for s in sections)


def touched(links: ExistingLawLinks, spans: Sequence[Span]) -> list[str]:
    """The existing §§ amended or cited from inside the focus spans in the draft."""
    return links.cited([(sp.start, sp.end) for sp in spans if sp.focus and sp.doc == links.draft.id])


def fill(batches, links: ExistingLawLinks, room: Callable[..., float], limit: int | None) -> None:
    """Each batch's touched §§, in order, while they fit the room its text leaves."""
    for batch in batches:
        left = room(batch.spans) - batch.chars
        for sid in touched(links, batch.spans):
            n = section_chars([links.sections[sid]], limit)
            if n <= left:
                batch.existing_fed.append(sid)
                left -= n
            else:
                batch.existing_dropped.append(sid)
