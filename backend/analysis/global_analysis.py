"""The global pipeline: the whole bill in one Lektor call.

One single-turn Claude Agent SDK call per bill (``structured.run``) returns a
``BillAnalysis`` written as plain-text JSON and validated locally, rescued when
it does not validate. The SDK drives the bundled Claude Code CLI, so
authentication uses whatever Claude Code is logged in with (a claude.ai
subscription via ``claude login``, or ``ANTHROPIC_API_KEY`` if set). The message
carries the draft, its Beschlussempfehlungen and the existing §§ that fit into
what the documents leave of ``MAX_INPUT_CHARS`` (``fit``).
"""

import asyncio
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

from claude_agent_sdk import ClaudeAgentOptions

from backend import config
from backend.bill_inputs import BillInputs, ExistingBlock, ExistingSection, existing_blocks
from backend.llm import structured
from backend.tracelog import TraceSet

from .document_blocks import document_blocks
from .lektor_prompt import lektor_options, output_schema
from .output import AnalysisOutput, CallRecord
from .schema import BillAnalysis

# Upper bound on the summed characters of all input documents (Gesetzentwurf
# plus Beschlussempfehlungen): 500k tokens of Drucksache text at the measured
# 2.0 chars/token, leaving the rest of the 1M window for prompt, thinking and
# output. Inputs over it are skipped by the pipeline, never truncated — a cut
# document yields confident false negatives on the missing part.
MAX_INPUT_CHARS = 1_000_000

MAX_TURNS = structured.MAX_TURNS

Decision = Literal["vollstaendig", "nur_geaendert", "entfallen", "keine"]


@dataclass(frozen=True)
class Fit:
    """Which existing-law blocks the call reads, under its size budget.

    ``vollstaendig``: all of them fit. ``nur_geaendert``: only the blocks of
    units a Befehl amends fit, the cited ones are left out. ``entfallen``: not
    even those fit, nothing is fed. ``keine``: there are none. Sizes are the
    characters of the blocks' texts, like the documents' ``text_chars``; ``fed``
    and ``left_out`` are block keys.
    """

    decision: Decision
    budget: int
    chars_all: int
    chars_geaendert: int
    chars_fed: int
    fed: list[str]
    left_out: list[str]

    def summary(self) -> dict:
        """The decision without the key lists, for log lines and trace headers."""
        return {k: v for k, v in asdict(self).items() if k not in ("fed", "left_out")} | {
            "fed_count": len(self.fed), "left_out_count": len(self.left_out)}


def fit(blocks: Sequence[ExistingBlock], budget: int) -> Fit:
    """All blocks if they fit ``budget``, else those of amended units, else none."""
    sizes = {b.key: len(b.text) for b in blocks}
    geaendert = [b.key for b in blocks if b.rolle == "geaendert"]
    chars_all = sum(sizes.values())
    chars_geaendert = sum(sizes[k] for k in geaendert)
    if not sizes:
        decision, fed = "keine", []
    elif chars_all <= budget:
        decision, fed = "vollstaendig", list(sizes)
    elif geaendert and chars_geaendert <= budget:
        decision, fed = "nur_geaendert", geaendert
    else:
        decision, fed = "entfallen", []
    return Fit(decision, budget, chars_all, chars_geaendert, sum(sizes[k] for k in fed), fed,
               [k for k in sizes if k not in fed])


@dataclass(frozen=True)
class Fitted:
    """The existing §§ of one call: every block, and the fit that picks those it reads."""

    blocks: list[ExistingBlock]
    fit: Fit

    @property
    def fed(self) -> list[ExistingBlock]:
        keys = set(self.fit.fed)
        return [b for b in self.blocks if b.key in keys]


def fit_existing(existing: Sequence[ExistingSection], budget: int) -> Fitted:
    """The blocks of ``existing``, fitted into ``budget`` characters."""
    blocks = existing_blocks(existing)
    return Fitted(blocks, fit(blocks, budget))


def global_options(model: str | None = None, effort: str | None = None,
                   max_turns: int = MAX_TURNS) -> ClaudeAgentOptions:
    """The Lektor's options without the prompt cache."""
    options = lektor_options(model, effort, max_turns)
    return replace(options, env={**options.env, **structured.NO_PROMPT_CACHE_ENV})


async def run_query(
    user_message: str,
    model: str | None = None,
    on_message: Callable[[Any], None] | None = None,
    effort: str | None = None,
    max_turns: int = MAX_TURNS,
) -> structured.StructuredRun:
    """Run one analysis call (``structured.run``); ``.output`` is the ``BillAnalysis``.

    ``on_message`` sees every streamed message as it arrives, so a caller can
    keep a trace of a call that never returns a result.
    """
    return await structured.run(user_message, global_options(model, effort, max_turns),
                                BillAnalysis, output_schema(), on_message)


def build_message(
    titel: str,
    dokumentnummer: str,
    text: str,
    context_docs: list[tuple[str, str]] | None = None,
    bestandsrecht: list[tuple[str, str, str, str]] | None = None,
) -> str:
    """The user message: the task line, then ``document_blocks``."""
    return (
        "Analysiere den folgenden Gesetzentwurf des Deutschen Bundestags.\n\n"
        + document_blocks(titel, dokumentnummer, text, context_docs, bestandsrecht)
    )


def analyse(
    inputs: BillInputs,
    *,
    traces: TraceSet | None = None,
    header: Callable[[Fitted | None], dict] | None = None,
    model: str | None = None,
    effort: str | None = None,
    max_turns: int = MAX_TURNS,
    max_input_chars: int | None = None,
) -> AnalysisOutput:
    """Analyse the bill in one call and return the validated result.

    The existing §§ (``inputs.existing``; ``None``: context off) are fitted into
    what the documents leave of ``max_input_chars`` (default
    ``MAX_INPUT_CHARS``); documents are sent whole, the caller keeps them within
    it. ``header`` receives the fit (``None`` without context) before the call
    and returns the trace header's fields. Model and effort default to
    ``config.ANALYSIS_MODEL`` and ``config.ANALYSIS_EFFORT``.
    """
    budget = (max_input_chars or MAX_INPUT_CHARS) - inputs.document_chars()
    fitted = None if inputs.existing is None else fit_existing(inputs.existing, budget)
    fed = fitted.fed if fitted is not None else []
    message = build_message(inputs.titel, inputs.dokumentnummer, inputs.draft,
                            list(inputs.bempfs), [b.message() for b in fed])
    traces = traces or TraceSet(None, "")
    fields = (header(fitted) if header is not None else {}) | {"pipeline": "global"}
    started = time.time()
    with traces.call(fields=fields) as on_message:
        run = asyncio.run(run_query(message, model=model, on_message=on_message,
                                    effort=effort, max_turns=max_turns))
    call = CallRecord.of("global", None, model or config.ANALYSIS_MODEL,
                         effort or config.ANALYSIS_EFFORT, run, round(time.time() - started, 1))
    return AnalysisOutput(run.output, "global", [call], None, traces.path(), tuple(fed))
