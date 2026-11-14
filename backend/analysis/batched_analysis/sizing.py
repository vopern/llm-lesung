"""How much text one batch call may carry: the model window, less the output
reserve, the call overhead, the system prompt as sent and the message frame."""

from backend.bill_inputs import BillInputs

from ..document_blocks import document_blocks
from .processing import MESSAGE_HEAD, system_prompt

# Output tokens kept free in the window.
OUTPUT_RESERVE_TOKENS = 4_000
# Tokens the CLI adds to every call beyond system prompt and message.
CALL_OVERHEAD_TOKENS = 2_200
# Characters per token of Drucksache text, measured on the synthetic drafts.
CHARS_PER_TOKEN = 1.85
# Characters kept free beyond the measured frame.
MARGIN_CHARS = 100


def frame_chars(inputs: BillInputs) -> int:
    """The characters of a batch message without any document text: the head,
    the bill's tags and the frame of every Bempf and of the existing law."""
    bempfs = [(nummer, "") for nummer, _ in inputs.bempfs]
    return len(MESSAGE_HEAD) + len(document_blocks(
        inputs.titel, inputs.dokumentnummer, "", bempfs or None,
        [("", "", "", "")] if inputs.existing else None))


def window_chars(inputs: BillInputs, window_tokens: int) -> int:
    """The characters of document text and existing §§ one batch message may carry
    within a window of ``window_tokens``."""
    tokens = window_tokens - OUTPUT_RESERVE_TOKENS - CALL_OVERHEAD_TOKENS
    return (int(tokens * CHARS_PER_TOKEN) - len(system_prompt()) - frame_chars(inputs)
            - MARGIN_CHARS)
