"""The batched pipeline: bills too long for one call, read in logical batches.

Parse each document → prepare batches with their existing §§ (every character
in a batch, none over the window, checked before any call) → one Lektor call
per batch → one combining call over all their findings. A failure at any step
fails the attempt with the step's ``phase``; the manifest — the batches, each
batch's outcome, the combination — is handed to ``on_manifest`` after every
step, also when one fails.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from backend import config
from backend.bill_inputs import BillInputs, ExistingBlock
from backend.tracelog import TraceSet

from ..output import AnalysisOutput
from . import processing, sizing
from .batch_preparation import (
    BatchLimits,
    IncompleteCoverage,
    PreparedBatches,
    build_batches,
    prepare_batches,
)
from .batch_preparation.batch_diagram import render
from .batch_preparation.batch_manifest import manifest as batch_manifest
from .batch_preparation.batch_manifest import summary_line
from .batch_preparation.batches.existing_sections import clip
from .combining import BatchFinding, BatchInfo, Combined, combine
from .document_parsing import ParsedDocument, get_parser, structure_check

__all__ = ["BatchFailed", "BatchFinding", "BatchInfo", "BatchPreparationFailed",
           "BatchedAnalysisFailed", "BatchedSettings", "Combined", "CombiningFailed",
           "ParsingFailed", "analyse", "batch_limits", "combine", "parse", "prepare",
           "summary_line", "write_manifest"]


@dataclass(frozen=True)
class BatchedSettings:
    """The batched pipeline's parameters; the defaults are the built-in ones of
    ``backend.config``, ``from_config`` reads what the environment sets."""

    batch_chars: int = config.DEFAULT_BATCH_CHARS  # focus text per batch
    window_tokens: int = config.DEFAULT_BATCH_WINDOW_TOKENS  # input window of one batch call
    existing_section_chars: int = config.DEFAULT_BATCH_EXISTING_SECTION_CHARS  # one existing §
    max_output_tokens: int = config.DEFAULT_BATCH_MAX_OUTPUT_TOKENS  # output cap per batch call
    concurrency: int = config.DEFAULT_BATCH_CONCURRENCY  # batch calls of one bill at a time
    version: str = config.BATCHED_VERSION  # batch preparation rules + combining prompt
    parser: str = config.DEFAULT_DOCUMENT_PARSER  # DocumentParser implementation
    max_findings: int = config.DEFAULT_COMBINING_MAX_FINDINGS  # kept by the combining call
    min_share: float = config.DEFAULT_COMBINING_MIN_SHARE  # kept at least, of the batch findings

    @classmethod
    def from_config(cls, **overrides) -> "BatchedSettings":
        """The settings in ``backend.config``, with ``overrides``."""
        return replace(cls(config.BATCH_CHARS, config.BATCH_WINDOW_TOKENS,
                           config.BATCH_EXISTING_SECTION_CHARS, config.BATCH_MAX_OUTPUT_TOKENS,
                           config.BATCH_CONCURRENCY, config.BATCHED_VERSION,
                           config.DOCUMENT_PARSER, config.COMBINING_MAX_FINDINGS,
                           config.COMBINING_MIN_SHARE), **overrides)


class BatchedAnalysisFailed(Exception):
    """A failed step of the batched pipeline; ``manifest`` as far as it got.

    A failed Claude call's ``session_id`` and ``attempts`` (answer text, rescue
    tool calls) are kept for the error log: of the first failed call, and per
    failed call under ``calls``.
    """

    phase = "batched"

    def __init__(self, message: str, manifest: dict | None = None,
                 calls: dict[str, dict] | None = None):
        super().__init__(message)
        self.manifest = manifest
        self.calls = calls or None
        first = next(iter(calls.values()), {}) if calls else {}
        self.session_id = first.get("session_id")
        self.attempts = first.get("attempts")


class ParsingFailed(BatchedAnalysisFailed):
    phase = "parsing"


class BatchPreparationFailed(BatchedAnalysisFailed):
    phase = "batch_preparation"


class BatchFailed(BatchedAnalysisFailed):
    phase = "batch"


class CombiningFailed(BatchedAnalysisFailed):
    phase = "combining"


def parse(inputs: BillInputs, settings: BatchedSettings) -> tuple[ParsedDocument, list[ParsedDocument]]:
    """The draft and each Bempf, parsed by ``settings.parser``; the Bempfs with the
    draft, which keys their synopses."""
    parser = get_parser(settings.parser)
    draft = parser.parse_draft(inputs.draft, inputs.dokumentnummer)
    return draft, [parser.parse_bempf(text, nummer, draft) for nummer, text in inputs.bempfs]


def batch_limits(inputs: BillInputs, settings: BatchedSettings) -> BatchLimits:
    """The batch size, the window ``sizing`` leaves for the bill, the per-§ limit."""
    return BatchLimits(settings.batch_chars, sizing.window_chars(inputs, settings.window_tokens),
                       settings.existing_section_chars)


def prepare(inputs: BillInputs, settings: BatchedSettings) -> PreparedBatches:
    """Parse and prepare the bill's batches; raises ``ParsingFailed`` (with the
    manifest of the batches the structure would give, when the draft's structure
    check fails) or ``BatchPreparationFailed`` (with the manifest of incomplete
    batches)."""
    try:
        draft, bempfs = parse(inputs, settings)
    except Exception as exc:
        raise ParsingFailed(f"parsing: {type(exc).__name__}: {exc}") from exc
    structure = structure_check(draft)
    if not structure["ok"]:
        try:
            rejected = _manifest(build_batches(draft, bempfs, inputs.existing,
                                               batch_limits(inputs, settings)), inputs, settings)
        except Exception:  # noqa: BLE001 — the rejection stands without its manifest
            rejected = None
        raise ParsingFailed(f"parsing: {structure['reason']}", rejected)
    try:
        return prepare_batches(draft, bempfs, inputs.existing, batch_limits(inputs, settings))
    except IncompleteCoverage as exc:
        raise BatchPreparationFailed(str(exc), _manifest(exc.prepared, inputs, settings)) from exc
    except Exception as exc:
        raise BatchPreparationFailed(f"batch preparation: {type(exc).__name__}: {exc}") from exc


def _manifest(prepared: PreparedBatches, inputs: BillInputs, settings: BatchedSettings,
              model: str | None = None, effort: str | None = None) -> dict:
    return {"pipeline": "batched", "batched_version": settings.version,
            "parser": settings.parser, "model": model, "effort": effort,
            "window_tokens": settings.window_tokens,
            "max_output_tokens": settings.max_output_tokens,
            "concurrency": settings.concurrency} | batch_manifest(prepared, inputs.titel)


def _fed(prepared: PreparedBatches) -> tuple[ExistingBlock, ...]:
    """The existing §§ fed in any batch, as fed, in order of first feeding."""
    sections = prepared.links.sections
    limit = prepared.limits.existing_section_chars
    ids = list(dict.fromkeys(i for b in prepared.batches for i in b.existing_fed))
    return tuple(ExistingBlock(s.id, "wortlaut", s.rolle, s.gesetz, s.enbez, s.stand or "",
                               clip(s, limit).text, (s,))
                 for s in (sections[i] for i in ids))


def _cost(calls) -> float:
    """What ``calls`` cost, as far as their streams reported it."""
    return round(sum(c.cost_usd or 0 for c in calls), 4)


def _error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


def analyse(
    inputs: BillInputs,
    *,
    settings: BatchedSettings,
    traces: TraceSet | None = None,
    header: dict | None = None,
    model: str | None = None,
    effort: str | None = None,
    on_manifest: Callable[[dict], None] | None = None,
) -> AnalysisOutput:
    """Analyse the bill in batches and combine their findings.

    ``inputs.existing`` are the existing §§ unfitted; each batch carries those
    its focus touches, in the room its text leaves. ``header`` joins every
    trace header (``<stem>.batch-<key>.jsonl``, ``<stem>.combining.jsonl``).
    Model and effort default to the Lektor's. ``record`` of the result is the
    manifest; ``trace`` is ``None`` — the caller names the manifest it writes.
    Raises a ``BatchedAnalysisFailed`` subclass naming the failed step.
    """
    model = model or config.ANALYSIS_MODEL
    effort = effort or config.ANALYSIS_EFFORT
    traces = traces or TraceSet(None, "")

    def emit(manifest: dict) -> None:
        if on_manifest is not None:
            on_manifest(manifest)

    try:
        prepared = prepare(inputs, settings)
    except BatchedAnalysisFailed as exc:
        if exc.manifest is not None:
            exc.manifest.update(model=model, effort=effort, status=f"{exc.phase} failed",
                                cost_usd=0)
            emit(exc.manifest)
        raise
    manifest = _manifest(prepared, inputs, settings, model, effort)
    emit(manifest)

    fields = (header or {}) | {"pipeline": "batched", "batched_version": settings.version}
    outcomes = processing.process(prepared, inputs.titel, inputs.dokumentnummer, traces=traces,
                                  header=fields, model=model, effort=effort,
                                  max_output_tokens=settings.max_output_tokens,
                                  concurrency=settings.concurrency)
    n = 0
    for entry, outcome in zip(manifest["batches"], outcomes):
        entry["outcome"] = outcome.record()
        for finding in entry["outcome"]["findings"]:
            n += 1
            finding["id"] = f"F{n}"
    calls = [o.call for o in outcomes]
    manifest["cost_usd"] = _cost(calls)
    failed = [o for o in outcomes if o.error is not None]
    if failed:
        manifest["status"] = "batch failed"
        emit(manifest)
        raise BatchFailed(f"{len(failed)} of {len(outcomes)} batch calls failed: "
                          + "; ".join(f"{o.batch.key}: {_error(o.error)}" for o in failed),
                          manifest,
                          {o.batch.key: {"session_id": o.call.session_id, "attempts": o.attempts,
                                         "error": _error(o.error)} for o in failed}
                          ) from failed[0].error

    findings = [f for o in outcomes for f in o.findings]
    batches = [BatchInfo(b["key"], b["description"]) for b in manifest["batches"]]
    try:
        combined = combine(inputs.titel, inputs.dokumentnummer, batches, findings,
                           traces=traces, header=fields, model=model, effort=effort,
                           max_findings=settings.max_findings, min_share=settings.min_share)
    except Exception as exc:
        trace = traces.path("combining")
        call = getattr(exc, "call", None)
        detail = {"session_id": getattr(exc, "session_id", None) or getattr(call, "session_id", None),
                  "attempts": getattr(exc, "attempts", None), "error": _error(exc)}
        manifest["combination"] = {"ok": False, **detail,
                                   "cost_usd": call.cost_usd if call is not None else None,
                                   "seconds": call.seconds if call is not None else None,
                                   "trace": trace.name if trace is not None else None}
        manifest["cost_usd"] = _cost(calls + ([call] if call is not None else []))
        manifest["status"] = "combining failed"
        emit(manifest)
        raise CombiningFailed(f"combining: {_error(exc)}", manifest, {"combining": detail}) from exc
    manifest["combination"] = combined.record(findings)
    calls.append(combined.call)
    manifest["cost_usd"] = _cost(calls)
    manifest["status"] = "ok"
    emit(manifest)
    return AnalysisOutput(combined.analysis, "batched", calls, manifest, None, _fed(prepared))


def quote_ranges(manifest: dict) -> list[list[tuple[str, int, int]]] | None:
    """Per finding the combination kept, in its order, the ``(Drucksache, start,
    end)`` ranges of the batch that reported it: its focus first, then what it read
    alongside — where its quote is to be located. None without a combination that
    ranks (one that does not keeps no batch per finding)."""
    combination = manifest.get("combination") or {}
    if not combination.get("ok") or "ranking" not in combination:
        return None
    drucksache = {d["id"]: d["drucksache"] for d in manifest["documents"]}
    spans = {b["key"]: sorted(b["spans"], key=lambda sp: not sp["focus"]) for b in manifest["batches"]}
    return [[(drucksache[sp["doc"]], sp["start"], sp["end"]) for sp in spans.get(r["batch"], [])
             if sp["doc"] in drucksache]
            for r in combination["ranking"] if r["kept"]]


def write_manifest(path: Path, manifest: dict) -> None:
    """``manifest`` as ``path`` (JSON) and its diagram beside it (``.html``)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1, default=str),
                    encoding="utf-8")
    path.with_suffix(".html").write_text(render(manifest), encoding="utf-8")
