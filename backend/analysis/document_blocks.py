"""How the documents of a bill are framed in a Lektor or reviewer message."""

from .lektor_prompt import BESCHLUSSEMPFEHLUNG_NOTICE, BESTANDSRECHT_NOTICE


def document_blocks(
    titel: str,
    dokumentnummer: str,
    text: str,
    context_docs: list[tuple[str, str]] | None = None,
    bestandsrecht: list[tuple[str, str, str, str]] | None = None,
) -> str:
    """The Entwurf, each Beschlussempfehlung, then existing law, verbatim.

    ``context_docs`` is a list of ``(dokumentnummer, text)`` in the order the
    Beschlussempfehlungen were issued; ``bestandsrecht`` a list of
    ``(gesetz, paragraph, stand, text)`` blocks (``ExistingBlock.message``).
    Without either, the documents are the Entwurf alone.
    """
    message = (
        f"<dokumentnummer>{dokumentnummer}</dokumentnummer>\n"
        f"<titel>{titel}</titel>\n"
        "<entwurfstext>\n"
        f"{text}\n"
        "</entwurfstext>"
    )
    if context_docs:
        blocks = "".join(
            f'\n\n<beschlussempfehlung nummer="{nummer}">\n{be_text}\n</beschlussempfehlung>'
            for nummer, be_text in context_docs
        )
        message = f"{message}\n\n{BESCHLUSSEMPFEHLUNG_NOTICE}{blocks}"
    if bestandsrecht:
        blocks = "".join(
            f'\n\n<geltende-fassung gesetz="{gesetz}" paragraph="{paragraph}" stand="{stand}">'
            f"\n{paragraph_text}\n</geltende-fassung>"
            for gesetz, paragraph, stand, paragraph_text in bestandsrecht
        )
        message = f"{message}\n\n{BESTANDSRECHT_NOTICE}{blocks}"
    return message
