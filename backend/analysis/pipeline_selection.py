"""Which pipeline analyses a bill.

``global`` reads the whole bill in one call, ``batched`` in logical batches,
``red_team`` is the Angreifer over the draft; ``too_long`` is skipped and
logged. Only the documents count — draft plus Bempfs, for the red team the
draft — never the existing §§.
"""

from dataclasses import dataclass
from typing import Literal

from backend.bill_inputs import BillInputs

Pipeline = Literal["global", "batched", "red_team", "too_long"]
Pass = Literal["lektor", "red_team"]
Mode = Literal["auto", "global", "batched"]


@dataclass(frozen=True)
class Settings:
    max_input_chars: int  # the one-call limit of the global and the red-team pipeline
    mode: Mode = "auto"  # auto, or a forced Lektor pipeline
    batched: bool = False  # whether auto may pick batched
    batched_above: int | None = None  # auto batches above it; None: max_input_chars
    batched_max: int | None = None  # above it auto gives too_long; None: no upper cut-off


def select(inputs: BillInputs, pass_: Pass, settings: Settings) -> Pipeline:
    """The pipeline for ``inputs`` under ``settings``.

    The red team reads the draft within ``max_input_chars``. A forced Lektor
    pipeline is used as is, the global one only within ``max_input_chars``.
    ``auto`` batches documents over ``batched_above`` when batched analysis is
    on, up to ``batched_max``; everything else goes global within
    ``max_input_chars``.
    """
    if pass_ == "red_team":
        return "red_team" if len(inputs.draft) <= settings.max_input_chars else "too_long"
    if pass_ != "lektor":
        raise ValueError(f"pass {pass_!r}: lektor or red_team")
    chars = inputs.document_chars()
    mode = settings.mode
    if mode == "auto":
        above = settings.max_input_chars if settings.batched_above is None else settings.batched_above
        if settings.batched and chars > above:
            within = settings.batched_max is None or chars <= settings.batched_max
            return "batched" if within else "too_long"
        mode = "global"
    if mode == "global":
        return "global" if chars <= settings.max_input_chars else "too_long"
    if mode == "batched":
        return "batched"
    raise ValueError(f"Lektor pipeline {mode!r}: auto, global or batched")
