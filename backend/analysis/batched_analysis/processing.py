"""One Lektor call per batch: the message, the call options, concurrency, traces.

Every batch call runs with the Lektor's system prompt unchanged; its message
says that it reads an excerpt and frames the batch's texts like the global
pipeline's documents. Calls run ``concurrency`` at a time; each is traced as
``<stem>.batch-<key>.jsonl``. A failed call is recorded in its outcome, never
raised: the caller decides once every batch has finished.
"""

import asyncio
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions

from backend.llm import structured
from backend.tracelog import TraceSet

from ..document_blocks import document_blocks
from ..lektor_prompt import SYSTEM_PROMPT, lektor_options, output_schema
from ..output import CallRecord, CostWatch
from ..schema import BillAnalysis
from .batch_preparation import Batch, BatchTexts, PreparedBatches
from .combining import BatchFinding
from .document_parsing import locate

log = logging.getLogger("llm_lesung.batched")

EXCERPT_NOTE = (
    "Der folgende Text ist ein Ausschnitt aus der Vorlage: einige Artikel des Regelungstextes "
    "mit ihrer Begründung oder andere Teile; die übrigen Teile werden getrennt geprüft. "
    "Prüfe den Ausschnitt vollständig; melde nur, "
    "was sich im Ausschnitt belegen lässt, und nichts, was nur daraus folgt, dass ein anderer "
    "Teil fehlt.")

MESSAGE_HEAD = ("Analysiere den folgenden Ausschnitt eines Gesetzentwurfs des Deutschen "
                f"Bundestags.\n\n{EXCERPT_NOTE}\n\n")

# Batch calls read the system prompt back from a 5-minute cache: every batch of a
# bill shares it, and the CLI's default 1-hour write costs twice the input price.
CACHE_ENV = {"FORCE_PROMPT_CACHING_5M": "1"}


def system_prompt() -> str:
    """The batch calls' system prompt as sent, the format section included."""
    return SYSTEM_PROMPT + structured.format_section(output_schema())


def batch_message(titel: str, dokumentnummer: str, texts: BatchTexts) -> str:
    """The user message of one batch: the head, then its draft parts as the
    Entwurf, its Bempf parts as each Bempf and its existing §§ as fed."""
    existing = [(s.gesetz, s.enbez, s.stand or "", s.text) for s in texts.existing]
    return MESSAGE_HEAD + document_blocks(titel, dokumentnummer, texts.draft, texts.bempfs,
                                          existing or None)


def batch_options(model: str, effort: str, max_output_tokens: int) -> ClaudeAgentOptions:
    """The Lektor's options with the batch output cap and the 5-minute cache."""
    options = lektor_options(model, effort)
    return replace(options, env={**options.env, **CACHE_ENV,
                                 "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(max_output_tokens)})


@dataclass(frozen=True)
class BatchOutcome:
    """One batch call: its findings and summary, or the error it ended with."""

    batch: Batch
    message_chars: int
    call: CallRecord
    trace: Path | None
    findings: tuple[BatchFinding, ...] = ()
    summary: str | None = None
    error: BaseException | None = None
    # A failed call's answer text and rescue tool calls; a rescued call's tool calls.
    attempts: list | None = None

    def record(self) -> dict:
        """The outcome as the manifest logs it."""
        return {"ok": self.error is None, "message_chars": self.message_chars,
                "findings": [f.record() for f in self.findings], "summary": self.summary,
                "cost_usd": self.call.cost_usd, "seconds": self.call.seconds,
                "session_id": self.call.session_id, "rescued_by": self.call.rescued_by,
                "usage": self.call.usage,
                "trace": self.trace.name if self.trace is not None else None,
                "attempts": self.attempts,
                "error": None if self.error is None
                else f"{type(self.error).__name__}: {self.error}"}


def batch_fields(batch: Batch) -> dict:
    """A batch's trace header fields: its key, spans and existing §§."""
    return {"batch": batch.key, "chars": batch.chars,
            "spans": [[sp.doc, sp.start, sp.end, sp.focus] for sp in batch.spans],
            "existing_fed": list(batch.existing_fed),
            "existing_dropped": list(batch.existing_dropped)}


def process(prepared: PreparedBatches, titel: str, dokumentnummer: str, *, traces: TraceSet,
            header: dict, model: str, effort: str, max_output_tokens: int,
            concurrency: int) -> list[BatchOutcome]:
    """Call the Lektor on every batch, ``concurrency`` at a time; the outcomes in
    batch order. Each finding is located in the parsed documents."""
    options = batch_options(model, effort, max_output_tokens)
    documents = prepared.documents

    def one(batch: Batch) -> BatchOutcome:
        message = batch_message(titel, dokumentnummer, prepared.texts(batch))
        fields = header | batch_fields(batch) | {"message_chars": len(message),
                                                 "max_output_tokens": max_output_tokens}
        trace = traces.path("batch", batch.key)
        started = time.time()
        watch = CostWatch()
        try:
            with traces.call("batch", batch.key, fields) as on_message:
                watch.forward = on_message
                run = asyncio.run(structured.run(message, options, BillAnalysis,
                                                 output_schema(), watch))
        except Exception as exc:  # noqa: BLE001 — recorded; the caller fails the attempt
            call = CallRecord("batch", batch.key, model, effort, watch.usage, watch.cost_usd,
                              round(time.time() - started, 1),
                              getattr(exc, "session_id", None), None)
            log.warning("[%s] batch %s failed after %.0fs: %s: %s", dokumentnummer, batch.key,
                        call.seconds, type(exc).__name__, exc)
            return BatchOutcome(batch, len(message), call, trace, error=exc,
                                attempts=getattr(exc, "attempts", None))
        call = CallRecord.of("batch", batch.key, model, effort, run,
                             round(time.time() - started, 1))
        own = sorted(batch.spans, key=lambda sp: not sp.focus)
        findings = tuple(
            BatchFinding(f, batch.key, locate(documents, f.quote, own) if f.quote else None)
            for f in run.output.findings)
        log.info("[%s] batch %s: %d finding(s), $%.2f, %.0fs", dokumentnummer, batch.key,
                 len(findings), call.cost_usd or 0, call.seconds)
        return BatchOutcome(batch, len(message), call, trace, findings, run.output.summary,
                            attempts=run.attempts or None)

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        return list(pool.map(one, prepared.batches))
