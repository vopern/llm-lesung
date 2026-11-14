"""The rule-based parser: regular expressions over pypdf text."""

from ..parsed_document import ParsedDocument
from .bempf import parse_bempf
from .draft import parse_draft


class RuleBasedParser:
    name = "rule_based"

    def parse_draft(self, text: str, drucksache: str = "") -> ParsedDocument:
        return parse_draft(text, drucksache)

    def parse_bempf(self, text: str, drucksache: str,
                    draft: ParsedDocument | None = None) -> ParsedDocument:
        return parse_bempf(text, drucksache, draft=draft)
