"""The parser interface and its implementations, picked by name."""

from typing import Protocol

from .parsed_document import ParsedDocument
from .rule_based import RuleBasedParser


class DocumentParser(Protocol):
    name: str

    def parse_draft(self, text: str, drucksache: str = "") -> ParsedDocument:
        """The draft, as document ``E``."""

    def parse_bempf(self, text: str, drucksache: str,
                    draft: ParsedDocument | None = None) -> ParsedDocument:
        """A Bempf, as document ``BE<number>``; ``draft``, the parsed Gesetzentwurf,
        keys its synopsis by the draft's Artikel."""


PARSERS: dict[str, type] = {"rule_based": RuleBasedParser}


def get_parser(name: str = "rule_based") -> DocumentParser:
    if name not in PARSERS:
        raise ValueError(f"document parser {name!r}: one of {', '.join(PARSERS)}")
    return PARSERS[name]()
