"""Analysis pipeline CLI — the composition root (D6).

Wires the DIP client, PDF text extraction, the analysis pipelines and the
SQLite store into one batch job:

    uv run python -m backend.pipeline [--limit N] [--force] [--outdated-prompt]
                                      [--skip-analysis]
                                      [--concurrency N] [--max-attempts N]
                                      [--bestandsrecht | --no-bestandsrecht]
                                      [--pipeline auto|global|batched]
                                      [--batched | --no-batched]
                                      [--bill 21/1234 ...]

Only this module imports all three detail layers; none of them import it. The
web server (``backend/server.py``) is untouched — serving and data production
share only the database file.

Per bill the job is:

1. Fetch Gesetzentwurf metadata from DIP, refresh the Vorgang's ``status`` and
   ``vorgang_datum`` and upsert it into the DB. There is one Gesetzentwurf per
   lawmaking Vorgang; both come from one sweep over the Vorgänge per run, and a
   bill the sweep does not cover (or every bill, when it fails) fetches its own.
   The Beschlussempfehlungen DIP lists for that Vorgang (one sweep per run) are
   catalogued in ``bill_documents``; when the sweep fails, the stored catalog
   stands in.
2. Decide whether (re-)analysis is needed — see :func:`needs_analysis`. The
   input set is the Gesetzentwurf plus its Beschlussempfehlungen; the decision
   compares its document versions against the ones the stored analysis read
   (``analysis_documents``), not against the bill's metadata columns, which
   every upsert overwrites — even after a failed analysis. A changed
   ``config.PROMPT_VERSION`` makes a bill due only with ``--outdated-prompt``.
3. When needed: download the PDFs, extract text and let
   ``pipeline_selection.select`` pick the pipeline (``selection_settings``): up
   to ``global_analysis.MAX_INPUT_CHARS`` of summed text the global pipeline
   analyzes the bill in one Claude call; above it, up to
   ``config.BATCHED_MAX_CHARS``, the batched pipeline in logical batches plus
   a combining call; anything else is skipped (``too_long``). Then derive the
   overall risk and persist findings + analysis metadata, including the list of
   documents the analysis read.

``--limit N`` caps the bills that reach the Claude call: a worker claims one of
N slots after the size check, so a bill skipped as unchanged or too long
never counts. Bills are submitted newest first and claim in the order they get
there; a due bill that finds no slot left is not written and stays due.

``--bill`` (shared with the other passes, see :func:`add_bill_argument`)
keeps only the named Drucksachen: the others are neither stored nor analyzed,
the due check still applies (``--force`` overrides it), and a number DIP does
not list stops the run before anything is done.

With the Bestandsrecht context on (``config.BESTANDSRECHT_CONTEXT``,
``--bestandsrecht``), step 3 also selects, resolves and fetches the existing §§
the draft amends or cites (``backend.bestandsrecht.provide``) and feeds them
after the draft and the Beschlussempfehlungen. In the global pipeline they get
the characters ``global_analysis.MAX_INPUT_CHARS`` leaves
(``global_analysis.fit``): over that, only the amended §§ are fed, and if those
do not fit either, none — the bill is analyzed without them. In the batched
pipeline each batch carries the §§ its part amends or cites, in the room its
text leaves. The fed §§
enter ``analysis_documents`` as ``bestandsrecht`` entries but never decide
whether a bill is re-analyzed; neither does the switch (``--force`` does).

Bills are processed by a thread pool (``config.PIPELINE_CONCURRENCY`` workers,
``--concurrency`` to override): workers do the slow, thread-safe parts (DIP
status fetch, PDF download + extraction, the Claude call), while every SQLite
read and write stays serial on the main thread.

Per-bill errors are isolated: a failing bill is retried up to
``config.PIPELINE_MAX_ATTEMPTS`` times (``--max-attempts``, default 2), every
failed attempt — retried or final — is appended to the run's error log, and
the run continues. The process exits non-zero only when analyses were attempted
and every one of them failed.

Every run gets a folder under ``config.PIPELINE_RUNS_DIR``, named by its UTC
start: ``errors.jsonl`` and ``traces/``, one trace per Claude call
(``21-1234.jsonl``, ``21-1234.attempt-2.jsonl`` for a retry; the Bestandsrecht
selection as ``21-1234.select.jsonl``; a batched bill's calls as
``21-1234.batch-<key>.jsonl`` and ``21-1234.combining.jsonl``), a batched bill's
manifest as ``batches/21-1234.json`` with its diagram ``21-1234.html`` (written
after every step, also when one fails), and with the Bestandsrecht context on
``bestandsrecht/21-1234.json``: what was selected, resolved, fetched and fed. A
stored analysis names its trace — for a batched one its manifest — in
``analyses.analysis_trace``.
"""

import argparse
import logging
import sqlite3
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

from backend import bestandsrecht, config, db, errorlog, tracelog
from backend.analysis import batched_analysis, global_analysis, pipeline_selection, quotes
from backend.analysis.batched_analysis import combining
from backend.analysis.output import derive_risk
from backend.bill_inputs import BillInputs
from backend.dip import client as dip_client
from backend.dip import pdf_text
from backend.gii import index as gii_index

log = logging.getLogger("llm_lesung.pipeline")

# ``bill_documents.typ`` of the related documents the pipeline catalogues.
BESCHLUSSEMPFEHLUNG = "beschlussempfehlung"

# ``analysis_documents.typ`` of the existing §§ an analysis read.
BESTANDSRECHT = "bestandsrecht"

# Failed steps that fail the same way again: recorded once, never retried.
DETERMINISTIC_PHASES = frozenset({"parsing", "batch_preparation"})

# Exit code of a run asked for a Drucksache it does not know.
EXIT_UNKNOWN_BILL = 2


def document_versions(documents: list[dict]) -> set[tuple]:
    """The identity of each document version: id plus ``pdf_hash``.

    Falls back to ``aktualisiert`` for documents DIP publishes without a hash.
    Existing §§ (``bestandsrecht``) are left out: they follow from the draft and
    are only known once it is analyzed.
    """
    return {
        (d.get("document_id"), d.get("pdf_hash") or d.get("aktualisiert"))
        for d in documents
        if d.get("typ") != BESTANDSRECHT
    }


def needs_analysis(existing_row: dict | None, inputs: list[dict], force: bool,
                   outdated_prompt: bool = False) -> bool:
    """Decide whether a bill must be (re-)analyzed.

    Pure and side-effect free so it can be unit-tested in isolation. Analysis is
    needed when any of these hold:

    - ``force`` is set;
    - the bill is unknown (no existing row);
    - it has never been analyzed (stored ``risk`` is ``NULL``);
    - the documents the stored analysis read (``analysis_documents``) differ
      from ``inputs`` — a document added, removed, or with a new ``pdf_hash``
      (``aktualisiert`` when it has none) — including an analysis with no
      documents recorded;
    - ``outdated_prompt`` is set and the stored ``prompt_version`` no longer
      matches ``config.PROMPT_VERSION``.

    ``existing_row`` is the stored row (with ``analysis_documents`` parsed);
    ``inputs`` is the fresh input set, Gesetzentwurf first (see
    :func:`_input_documents`).
    """
    return _decision_reason(existing_row, inputs, force, outdated_prompt) != "unverändert"


def _decision_reason(existing_row: dict | None, inputs: list[dict], force: bool,
                     outdated_prompt: bool = False) -> str:
    """Reason for the (re-)analysis decision; ``"unverändert"`` means skip."""
    if force:
        return "force"
    if existing_row is None:
        return "neu"
    if existing_row.get("risk") is None:
        return "unanalysiert"
    stored = existing_row.get("analysis_documents") or []
    if not stored:
        return "Dokumente nicht erfasst"
    if document_versions(stored) != document_versions(inputs):
        return _documents_change(stored, inputs)
    if outdated_prompt and existing_row.get("prompt_version") != config.PROMPT_VERSION:
        return "prompt_version geändert"
    return "unverändert"


def _documents_change(stored: list[dict], inputs: list[dict]) -> str:
    """Name what differs between the stored and the fresh input documents."""
    stored = [d for d in stored if d.get("typ") != BESTANDSRECHT]
    stored_by_id = {d.get("document_id"): d for d in stored}
    input_ids = {d.get("document_id") for d in inputs}
    changes = []
    for doc in inputs:
        label = _document_label(doc)
        previous = stored_by_id.get(doc.get("document_id"))
        if previous is None:
            changes.append(f"neu: {label}")
        elif document_versions([previous]) != document_versions([doc]):
            changes.append(f"geändert: {label}")
    changes.extend(
        f"entfallen: {_document_label(d)}"
        for d in stored
        if d.get("document_id") not in input_ids
    )
    return "; ".join(changes) or "Dokumente geändert"


def _document_label(doc: dict) -> str:
    """``Beschlussempfehlung 21/6393`` — a document as named in log lines."""
    if doc.get("typ") == BESTANDSRECHT:
        return f"Bestandsrecht {doc.get('dokumentnummer')}"
    typ = "Beschlussempfehlung" if doc.get("typ") == BESCHLUSSEMPFEHLUNG else "Entwurf"
    return f"{typ} {doc.get('dokumentnummer')}"


def entwurf_document(bill: dict) -> dict:
    """The ``analysis_documents`` entry for the bill's Gesetzentwurf itself."""
    return {
        "document_id": bill.get("id"),
        "typ": "gesetzentwurf",
        "dokumentnummer": bill.get("dokumentnummer"),
        "datum": bill.get("datum"),
        "pdf_url": bill.get("pdf_url"),
        "pdf_hash": bill.get("pdf_hash"),
        "aktualisiert": bill.get("aktualisiert"),
        "text_chars": bill.get("text_chars"),
    }


def _input_documents(bill: dict, related: list[dict]) -> list[dict]:
    """The analysis input set: the Gesetzentwurf, then its related documents."""
    return [entwurf_document(bill)] + [
        {**d, "text_chars": None} for d in related
    ]


def locate_findings(findings: list[dict], documents: list[dict],
                    ranges: list[list[tuple[str, int, int]]] | None = None) -> list[dict]:
    """``findings`` with a ``location`` each: where its quote stands in ``documents``.

    ``documents`` are ``analysis_documents`` entries, searched in order; the
    existing §§ are not, since quotes come from the Drucksachen. ``ranges``
    (a batched run's, per finding: ``(Drucksache, start, end)`` of the text its
    batch read, see ``batched_analysis.quote_ranges``) are searched first.
    ``location`` is ``None`` for a finding without a quote or whose quote is not
    found. Never raises: a document whose pages cannot be read is left out.
    """
    prepared = []
    if any(f.get("quote") for f in findings):
        for doc in documents:
            if doc.get("typ") == BESTANDSRECHT:
                continue
            try:
                pages = pdf_text.get_pages(
                    doc.get("pdf_url"),
                    cache_key=doc.get("pdf_hash") or doc.get("aktualisiert"),
                )
            except Exception as exc:  # noqa: BLE001 — a missing page link must not cost the analysis
                log.warning("%s: no page texts (%s)", _document_label(doc), exc)
                continue
            prepared.append(quotes.Document(doc.get("document_id"), pages))
    ids = {doc.get("dokumentnummer"): doc.get("document_id") for doc in documents
           if doc.get("typ") != BESTANDSRECHT}
    if ranges is not None and len(ranges) != len(findings):
        log.warning("quote ranges for %d of %d findings: ignored", len(ranges), len(findings))
        ranges = None
    return [{**f, "location": quotes.locate(
                f.get("quote"), prepared,
                [(ids[d], a, b) for d, a, b in ranges[i] if d in ids] if ranges else ())}
            for i, f in enumerate(findings)]


def new_run_dir(suffix: str = "") -> Path:
    """A new run's folder under ``config.PIPELINE_RUNS_DIR``; created lazily by its writers.

    Named by the UTC start plus ``suffix``, which tells the passes' folders apart.
    """
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return Path(config.PIPELINE_RUNS_DIR) / f"{stamp}{suffix}"


def bill_stem(dokumentnummer: str) -> str:
    """``21-1234`` for Drucksache 21/1234: the bill's name in file names."""
    return dokumentnummer.replace("/", "-")


def drucksachen(value: str) -> list[str]:
    """``["21/1234", "21/5"]`` for ``"21/1234,5"``: argparse type of ``--bill``.

    Accepts ``21/1234``, ``21-1234`` (as in file names) and ``1234`` (the
    current Wahlperiode), comma-separated.
    """
    numbers = []
    for item in value.split(","):
        number = item.strip().replace("-", "/")
        if number.isdigit():
            number = f"{dip_client.WAHLPERIODE}/{number}"
        wahlperiode, _, nummer = number.partition("/")
        if not (wahlperiode.isdigit() and nummer.isdigit()):
            raise argparse.ArgumentTypeError(f"not a Drucksachennummer: {item.strip()!r}")
        numbers.append(number)
    return numbers


def add_bill_argument(parser: argparse.ArgumentParser, verb: str) -> None:
    """Add ``--bill`` (repeatable, comma-separated; ``None`` when not given)."""
    parser.add_argument(
        "--bill",
        action="extend",
        type=drucksachen,
        default=None,
        metavar="21/1234",
        help=(f"{verb} only this Drucksache (21/1234, 21-1234 or 1234); "
              "repeatable or comma-separated"),
    )


def unknown_bills(wanted: list[str] | None, known) -> list[str]:
    """The ``wanted`` Drucksachen not among ``known``, logged as an error."""
    missing = sorted(set(wanted or ()) - set(known))
    if missing:
        log.error("Unknown Drucksache(n) %s — nothing done", ", ".join(missing))
    return missing


def attempt_suffix(attempt: int) -> str:
    """``""`` for the first attempt, ``.attempt-2`` for the second, …"""
    return "" if attempt == 1 else f".attempt-{attempt}"


def trace_file(run_dir: Path, dokumentnummer: str, attempt: int, kind: str = "") -> Path:
    """``traces/21-1234.jsonl``, from the second attempt on ``21-1234.attempt-2.jsonl``;
    a ``kind`` such as ``select`` gives ``21-1234.select.jsonl``."""
    suffix = (f".{kind}" if kind else "") + attempt_suffix(attempt)
    return run_dir / "traces" / f"{bill_stem(dokumentnummer)}{suffix}.jsonl"


def trace_set(run_dir: Path | None, dokumentnummer: str, attempt: int) -> tracelog.TraceSet:
    """The traces of one attempt's calls: ``traces/21-1234.jsonl``, from the second
    attempt on ``21-1234.attempt-2.jsonl``; untraced without ``run_dir``."""
    stem = bill_stem(dokumentnummer) + attempt_suffix(attempt)
    return tracelog.TraceSet(run_dir / "traces" if run_dir is not None else None, stem)


def runs_relative(path: Path | None) -> str | None:
    """``path`` relative to ``config.PIPELINE_RUNS_DIR``, as ``analysis_trace`` stores it."""
    return path.relative_to(Path(config.PIPELINE_RUNS_DIR)).as_posix() if path else None


def selection_settings(mode: str | None = None,
                       batched: bool | None = None) -> pipeline_selection.Settings:
    """The pipeline selection as configured; ``mode`` and ``batched`` override
    ``config.LEKTOR_PIPELINE`` and ``config.BATCHED_ANALYSIS``."""
    mode = mode or config.LEKTOR_PIPELINE
    if mode not in ("auto", "global", "batched"):
        raise ValueError(f"Lektor pipeline {mode!r}: one of auto, global, batched")
    return pipeline_selection.Settings(
        max_input_chars=global_analysis.MAX_INPUT_CHARS,
        mode=mode,
        batched=config.BATCHED_ANALYSIS if batched is None else batched,
        batched_above=config.BATCHED_ABOVE_CHARS,
        batched_max=config.BATCHED_MAX_CHARS)


def batched_settings() -> batched_analysis.BatchedSettings:
    """The batched pipeline's settings as configured."""
    return batched_analysis.BatchedSettings.from_config()


def too_long_limit(settings: pipeline_selection.Settings, chars: int) -> int:
    """The limit a bill of ``chars`` that ``select`` found ``too_long`` exceeds."""
    above = (settings.max_input_chars if settings.batched_above is None
             else settings.batched_above)
    batched = settings.mode == "auto" and settings.batched and chars > above
    return settings.batched_max if batched and settings.batched_max else settings.max_input_chars


def manifest_file(run_dir: Path, dokumentnummer: str, attempt: int) -> Path:
    """``batches/21-1234.json``, from the second attempt on ``21-1234.attempt-2.json``:
    a batched bill's manifest."""
    return run_dir / "batches" / f"{bill_stem(dokumentnummer)}{attempt_suffix(attempt)}.json"


def bestandsrecht_log(run_dir: Path, dokumentnummer: str, attempt: int) -> Path:
    """``bestandsrecht/21-1234.json``: what the selection found and what was fed."""
    return run_dir / "bestandsrecht" / f"{bill_stem(dokumentnummer)}{attempt_suffix(attempt)}.json"


def _trace_fields(bill: dict, attempt: int, inputs: list[dict], context_on: bool = False,
                  context: bestandsrecht.Context | None = None,
                  fitted: global_analysis.Fitted | None = None) -> dict:
    """The header of a pipeline trace: the call's settings and its input set.

    ``inputs`` include the fed existing §§ with their ``rolle``; ``bestandsrecht``
    holds the size decision behind them and the selection.
    """
    fields = {
        "pass": "lektor",
        "doc": bill.get("dokumentnummer"),
        "bill_id": bill.get("id"),
        "attempt": attempt,
        "prompt_version": config.PROMPT_VERSION,
        "model": config.ANALYSIS_MODEL,
        "effort": config.ANALYSIS_EFFORT,
        "max_turns": global_analysis.MAX_TURNS,
        "bestandsrecht_context": context_on,
        "inputs": [trace_input(doc) for doc in inputs],
    }
    if context is not None:
        fields["bestandsrecht"] = (fitted.fit.summary() if fitted is not None else {}) | (
            context.summary())
    return fields


def trace_input(doc: dict) -> dict:
    keys = ["typ", "dokumentnummer", "document_id", "pdf_hash", "text_chars"]
    if doc.get("typ") == BESTANDSRECHT:
        keys.append("rolle")
    return {k: doc.get(k) for k in keys}


def _log_fit(bill: dict, fit: global_analysis.Fit) -> None:
    """One line per bill on what of the existing law the analysis reads."""
    prefix = f"[{bill.get('dokumentnummer')}] {short(bill.get('titel'))} — Bestandsrecht"
    if fit.decision == "keine":
        log.info("%s: nothing to feed", prefix)
    elif fit.decision == "vollstaendig":
        log.info("%s: %d § fed (%d chars)", prefix, len(fit.fed), fit.chars_fed)
    elif fit.decision == "nur_geaendert":
        log.warning("%s: over budget (%d of %d chars), only the %d amended § fed "
                    "(%d chars), %d cited § left out", prefix, fit.chars_all, fit.budget,
                    len(fit.fed), fit.chars_fed, len(fit.left_out))
    else:
        log.warning("%s: dropped, the amended § alone are over budget (%d of %d chars); "
                    "analyzing without it", prefix, fit.chars_geaendert, fit.budget)


def provide_bestandsrecht(bill: dict, text: str, run_dir: Path | None,
                          attempt: int, entries: list | None) -> bestandsrecht.Context:
    """The existing §§ for one bill, frozen under ``GII_DIR/frozen/<21-1234>/``."""
    dnr = bill.get("dokumentnummer")
    return bestandsrecht.provide(
        bill.get("titel") or "", text,
        freeze_dir=Path(config.GII_DIR) / "frozen" / bill_stem(dnr),
        log=bestandsrecht_log(run_dir, dnr, attempt) if run_dir is not None else None,
        trace=trace_file(run_dir, dnr, attempt, "select") if run_dir is not None else None,
        entries=entries)


def log_fit(bill: dict, fit: global_analysis.Fit, run_dir: Path | None, attempt: int) -> None:
    """Add the fit to the bill's ``bestandsrecht/21-1234.json`` and log one line on it."""
    _log_fit(bill, fit)
    if run_dir is not None:
        bestandsrecht.log_fit(bestandsrecht_log(run_dir, bill.get("dokumentnummer"), attempt),
                              asdict(fit))


def short(text: str | None, length: int = 60) -> str:
    """Truncate a title for single-line logging."""
    if not text:
        return ""
    text = text.strip()
    return text if len(text) <= length else text[: length - 1] + "…"


class _Slots:
    """Thread-safe cap on the bills that reach the Claude call; ``None`` = no cap.

    A bill keeps its slot across retries.
    """

    def __init__(self, limit: int | None) -> None:
        self._limit = limit
        self._claimed: set = set()
        self._lock = threading.Lock()

    def claim(self, bill_id) -> bool:
        with self._lock:
            if self._limit is None or bill_id in self._claimed:
                return True
            if len(self._claimed) >= self._limit:
                return False
            self._claimed.add(bill_id)
            return True


def _attempt_bill(
    existing: dict | None,
    bill: dict,
    related: list[dict],
    force: bool,
    skip_analysis: bool,
    run_dir: Path | None = None,
    attempt: int = 1,
    context_on: bool = False,
    entries: list | None = None,
    slots: _Slots | None = None,
    outdated_prompt: bool = False,
    settings: pipeline_selection.Settings | None = None,
) -> dict:
    """One attempt of the slow, thread-safe work for one bill.

    Does the DIP Vorgang fetch (unless the run's sweep set ``status``), the
    analysis decision, the PDF downloads + text extraction and the Claude
    call. ``related`` are the bill's
    Beschlussempfehlungen (``bill_documents`` rows). Touches no SQLite; all
    persistence happens on the main thread. Never raises: errors land in the
    returned dict so the main thread keeps per-bill isolation.

    Returned keys: ``bill`` (mutated in place), ``phase`` (``"skipped"``,
    ``"attempted"``, ``"deferred"`` — no slot left in ``slots`` — or
    ``"metadata"``), ``reason``, and on success
    ``analysis`` + ``findings`` (located, see ``locate_findings``) + ``risk`` +
    ``documents`` + ``trace`` + ``pipeline``, on failure ``error`` (and
    ``error_phase`` when a step of the batched pipeline failed).
    ``settings`` (default ``selection_settings()``) picks the pipeline; an input
    set it finds ``too_long`` returns ``"skipped"`` with a ``too_long`` reason.
    A bill for the batched pipeline (``batched_settings()``) is parsed and its
    batches checked on draft and Bempfs before it claims a slot, so one that
    cannot be batched fails without one. With ``run_dir`` set, the Claude calls are traced to
    ``trace_set(run_dir, …, attempt)`` and a batched bill's manifest is written
    to ``manifest_file``; ``trace`` is the global call's trace or the manifest,
    relative to ``config.PIPELINE_RUNS_DIR``. With ``context_on`` the existing
    §§ are fed (``entries`` is GII's list of laws); a failed selection call fails
    the attempt.
    """
    outcome: dict = {"bill": bill, "phase": "metadata"}
    try:
        if "status" not in bill:
            bill.update(dip_client.fetch_vorgang(bill.get("vorgang_id")))

        # Preserve a previously extracted text length across metadata-only
        # refreshes (the upsert would otherwise reset it to NULL).
        if existing is not None:
            bill["text_chars"] = existing.get("text_chars")

        inputs = _input_documents(bill, related)
        outcome["reason"] = _decision_reason(existing, inputs, force, outdated_prompt)
        do_analyze = (not skip_analysis) and outcome["reason"] != "unverändert"

        if not do_analyze:
            outcome["phase"] = "skipped"
            return outcome

        outcome["phase"] = "attempted"
        texts = []
        for doc in inputs:
            text = pdf_text.get_text(
                doc.get("pdf_url"),
                cache_key=doc.get("pdf_hash") or doc.get("aktualisiert"),
            )
            doc["text_chars"] = len(text)
            texts.append(text)
        bill["text_chars"] = inputs[0]["text_chars"]

        bill_inputs = BillInputs(
            bill.get("titel"), bill.get("dokumentnummer"), texts[0],
            tuple((doc.get("dokumentnummer"), text) for doc, text in zip(inputs[1:], texts[1:])))
        settings = settings or selection_settings()
        selected = pipeline_selection.select(bill_inputs, "lektor", settings)
        if selected == "too_long":
            chars = bill_inputs.document_chars()
            outcome["phase"] = "skipped"
            outcome["reason"] = (
                f"too_long: {chars} chars vs {too_long_limit(settings, chars)} ("
                + ", ".join(
                    f"{_document_label(d)} {d['text_chars']}" for d in inputs
                )
                + ")"
            )
            return outcome
        if selected == "batched":
            _check_batches(bill, bill_inputs, run_dir, attempt)
        if slots is not None and not slots.claim(bill.get("id")):
            outcome["phase"] = "deferred"
            return outcome

        log.info(
            "[%s] %s — analyze (%s), %s",
            bill.get("dokumentnummer"),
            short(bill.get("titel")),
            outcome["reason"],
            selected,
        )
        context = None
        if context_on:
            context = provide_bestandsrecht(bill, texts[0], run_dir, attempt, entries)
            bill_inputs = replace(bill_inputs, existing=tuple(context.existing_sections()))

        traces = trace_set(run_dir, bill.get("dokumentnummer"), attempt)
        if selected == "batched":
            result, trace = _analyse_batched(bill, bill_inputs, inputs, traces, run_dir, attempt,
                                             context_on, context, batched_settings())
        else:
            def header(fitted: global_analysis.Fitted | None) -> dict:
                if fitted is not None:
                    log_fit(bill, fitted.fit, run_dir, attempt)
                fed = [b.document() for b in fitted.fed] if fitted is not None else []
                return _trace_fields(bill, attempt, inputs + fed, context_on, context, fitted)

            result = global_analysis.analyse(bill_inputs, traces=traces, header=header)
            trace = result.trace
        analysis = result.analysis
        outcome["analysis"] = analysis
        outcome["findings"] = locate_findings(
            [f.model_dump() | {"severity": f.severity} for f in analysis.findings], inputs,
            batched_analysis.quote_ranges(result.record) if result.pipeline == "batched" else None,
        )
        outcome["risk"] = derive_risk(analysis.findings)
        outcome["documents"] = inputs + [b.document() for b in result.existing]
        outcome["trace"] = runs_relative(trace)
        outcome["pipeline"] = result.pipeline
        return outcome
    except Exception as exc:  # noqa: BLE001 — per-bill isolation is intentional
        outcome["error"] = exc
        if isinstance(exc, batched_analysis.BatchedAnalysisFailed):
            outcome["error_phase"] = exc.phase
        return outcome


def _check_batches(bill: dict, bill_inputs: BillInputs, run_dir: Path | None,
                   attempt: int) -> None:
    """Parse the draft and Bempfs and prepare their batches, without existing §§
    and without a call; a failure raises after writing its manifest."""
    try:
        batched_analysis.prepare(bill_inputs, batched_settings())
    except batched_analysis.BatchedAnalysisFailed as exc:
        if exc.manifest is not None:
            log.warning("[%s] %s — %s", bill.get("dokumentnummer"), short(bill.get("titel")),
                        batched_analysis.summary_line(exc.manifest))
            if run_dir is not None:
                batched_analysis.write_manifest(
                    manifest_file(run_dir, bill.get("dokumentnummer"), attempt),
                    exc.manifest | {"status": f"{exc.phase} failed", "cost_usd": 0,
                                    "check": exc.manifest["check"] | {"before_slot": True}})
        raise


def _analyse_batched(bill: dict, bill_inputs: BillInputs, inputs: list[dict],
                     traces: tracelog.TraceSet, run_dir: Path | None, attempt: int,
                     context_on: bool, context: bestandsrecht.Context | None,
                     settings: batched_analysis.BatchedSettings):
    """Run the batched pipeline; its manifest goes to ``manifest_file`` after every
    step. Returns the result and the manifest's path."""
    dnr = bill.get("dokumentnummer")
    path = manifest_file(run_dir, dnr, attempt) if run_dir is not None else None
    logged = []

    def on_manifest(manifest: dict) -> None:
        if not logged:
            logged.append(True)
            log.info("[%s] %s — %s", dnr, short(bill.get("titel")),
                     batched_analysis.summary_line(manifest))
        if path is not None:
            batched_analysis.write_manifest(path, manifest)

    header = _trace_fields(bill, attempt, inputs, context_on, context) | {
        "manifest": runs_relative(path)}
    result = batched_analysis.analyse(bill_inputs, settings=settings, traces=traces,
                                      header=header, on_manifest=on_manifest)
    combination = result.record["combination"]
    log.info("[%s] %s — %d batch(es), combining: %s, $%.2f",
             dnr, short(bill.get("titel")), len(result.record["batches"]),
             combining.describe(combination), result.record["cost_usd"])
    return result, path


def _fetch_related(errors: errorlog.ErrorLog) -> dict[str, list[dict]] | None:
    """Beschlussempfehlungen indexed by Vorgang id, or ``None`` if the sweep failed.

    A failed sweep is logged and recorded; the run continues and leaves the
    stored ``bill_documents`` rows untouched.
    """
    try:
        documents = dip_client.fetch_beschlussempfehlungen()
    except Exception as exc:  # noqa: BLE001 — a DIP outage must not abort the run
        errors.record({}, "beschlussempfehlungen", 1, 1, exc)
        log.error("Beschlussempfehlung sweep failed, keeping stored documents: %s", exc)
        return None
    log.info("Fetched metadata of %d Beschlussempfehlung(en) (no PDFs)", len(documents))
    return dip_client.index_by_vorgang(documents, BESCHLUSSEMPFEHLUNG)


def _fetch_vorgaenge(errors: errorlog.ErrorLog) -> dict[str, dict]:
    """``status`` and ``vorgang_datum`` by Vorgang id; empty if the sweep failed.

    A failed sweep is logged and recorded; every bill then fetches its own Vorgang.
    """
    try:
        vorgaenge = dip_client.fetch_vorgaenge()
    except Exception as exc:  # noqa: BLE001 — a DIP outage must not abort the run
        errors.record({}, "vorgaenge", 1, 1, exc)
        log.error("Vorgang sweep failed, fetching each bill's Vorgang: %s", exc)
        return {}
    log.info("Fetched %d Vorgang/Vorgänge", len(vorgaenge))
    return vorgaenge


def _related_for(
    bill: dict, existing: dict | None, related: dict[str, list[dict]] | None
) -> list[dict]:
    """A bill's Beschlussempfehlungen: from this run's sweep, else the stored catalog."""
    if related is not None:
        return related.get(bill.get("vorgang_id") or "", [])
    stored = (existing or {}).get("related_documents") or []
    return [d for d in stored if d.get("typ") == BESCHLUSSEMPFEHLUNG]


def _store_related(
    conn: sqlite3.Connection, bill: dict, related: dict[str, list[dict]] | None
) -> None:
    """Replace the bill's catalogued Beschlussempfehlungen — main thread only."""
    if related is None:
        return
    db.replace_bill_documents(
        conn,
        bill.get("id"),
        BESCHLUSSEMPFEHLUNG,
        related.get(bill.get("vorgang_id") or "", []),
    )


def _process_bill(
    existing: dict | None,
    bill: dict,
    related: list[dict],
    force: bool,
    skip_analysis: bool,
    errors: errorlog.ErrorLog,
    max_attempts: int,
    run_dir: Path | None = None,
    context_on: bool = False,
    entries: list | None = None,
    slots: _Slots | None = None,
    outdated_prompt: bool = False,
    settings: pipeline_selection.Settings | None = None,
) -> dict:
    """Process one bill with up to ``max_attempts`` attempts — worker thread.

    Every failed attempt is appended to the run's error log; non-final
    failures are retried from the top (the PDF cache makes the repeat cheap —
    only the DIP calls and the Claude analysis actually run again), except a
    failed step in ``DETERMINISTIC_PHASES``, which is recorded once. Returns the
    last attempt's outcome; never raises.
    """
    for attempt in range(1, max_attempts + 1):
        outcome = _attempt_bill(
            existing, bill, related, force, skip_analysis, run_dir, attempt,
            context_on=context_on, entries=entries, slots=slots,
            outdated_prompt=outdated_prompt, settings=settings,
        )
        error = outcome.get("error")
        if error is None:
            return outcome
        phase = outcome.get("error_phase", outcome["phase"])
        deterministic = phase in DETERMINISTIC_PHASES
        errors.record(bill, phase, attempt, max_attempts, error,
                      final=True if deterministic else None)
        if deterministic:
            return outcome
        if attempt < max_attempts:
            log.warning(
                "[%s] %s — attempt %d/%d failed (%s: %s); retrying",
                bill.get("dokumentnummer"),
                short(bill.get("titel")),
                attempt,
                max_attempts,
                type(error).__name__,
                error,
            )
    return outcome


def run(
    conn: sqlite3.Connection,
    limit: int | None = None,
    force: bool = False,
    skip_analysis: bool = False,
    concurrency: int | None = None,
    max_attempts: int | None = None,
    bestandsrecht_context: bool | None = None,
    outdated_prompt: bool = False,
    lektor_pipeline: str | None = None,
    batched: bool | None = None,
    bills: list[str] | None = None,
) -> int:
    """Run the pipeline against an open DB connection; return an exit code.

    Returns ``1`` only when at least one analysis was attempted and all attempts
    failed; otherwise ``0``. ``concurrency`` bounds how many bills are processed
    in parallel (default ``config.PIPELINE_CONCURRENCY``); ``max_attempts``
    bounds how often a failing bill is retried per run (default
    ``config.PIPELINE_MAX_ATTEMPTS``). Every failed attempt is appended to a
    run's ``errors.jsonl``; every Claude call is traced into the run's
    ``traces/`` (see the module docstring). ``bestandsrecht_context`` feeds
    the existing §§ (default ``config.BESTANDSRECHT_CONTEXT``); GII's list of
    laws is then loaded once, and the run aborts if it cannot be. ``limit``
    caps how many bills reach the Claude call. ``outdated_prompt`` also makes
    bills analyzed under another ``config.PROMPT_VERSION`` due.
    ``lektor_pipeline`` (``auto``/``global``/``batched``) and ``batched`` override
    ``config.LEKTOR_PIPELINE`` and ``config.BATCHED_ANALYSIS``; neither makes a
    bill due by itself. ``bills`` keeps only these Drucksachennummern; one DIP
    does not list returns ``EXIT_UNKNOWN_BILL`` before anything is stored.
    """
    if concurrency is None:
        concurrency = config.PIPELINE_CONCURRENCY
    concurrency = max(1, concurrency)
    if max_attempts is None:
        max_attempts = config.PIPELINE_MAX_ATTEMPTS
    max_attempts = max(1, max_attempts)
    if bestandsrecht_context is None:
        bestandsrecht_context = config.BESTANDSRECHT_CONTEXT
    context_on = bestandsrecht_context and not skip_analysis
    settings = selection_settings(lektor_pipeline, batched)
    run_dir = new_run_dir()
    errors = errorlog.ErrorLog(run_dir)

    log.info(
        "Pipeline run (analyses: %s, force=%s, outdated_prompt=%s, skip_analysis=%s, "
        "concurrency=%d, max_attempts=%d, bestandsrecht=%s, pipeline=%s, batched=%s, "
        "batched_above=%s, batched_max=%s, batched_version=%s, bills=%s)",
        "all due" if limit is None else f"at most {limit}",
        force,
        outdated_prompt,
        skip_analysis,
        concurrency,
        max_attempts,
        context_on,
        settings.mode,
        settings.batched,
        settings.batched_above or settings.max_input_chars,
        settings.batched_max,
        config.BATCHED_VERSION,
        ",".join(bills) if bills is not None else "all",
    )
    documents = dip_client.fetch_gesetzentwuerfe()
    log.info("Fetched metadata of %d Gesetzentwurf/-entwürfe (no PDFs)", len(documents))
    if bills is not None:
        if unknown_bills(bills, (d.get("dokumentnummer") for d in documents)):
            return EXIT_UNKNOWN_BILL
        documents = [d for d in documents if d.get("dokumentnummer") in bills]
    entries = gii_index.load() if context_on else None
    related = _fetch_related(errors)
    vorgaenge = _fetch_vorgaenge(errors)

    fetched = 0
    analyzed = 0
    by_pipeline = {"global": 0, "batched": 0}
    skipped = 0  # unchanged, or --skip-analysis
    too_long = 0
    not_a_bill = 0  # DIP entries without title or Vorgang, never stored
    failed = 0
    attempted = 0  # bills for which analysis was actually attempted
    deferred = 0  # due bills over the limit, left for a later run
    slots = _Slots(limit)

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = []
        for doc in documents:
            fetched += 1
            bill = dip_client.document_to_bill(doc)
            if not dip_client.is_bill(bill):
                not_a_bill += 1
                log.warning(
                    "[%s] skip (not a bill: titel %r, vorgang %r)",
                    bill.get("dokumentnummer"), bill.get("titel"), bill.get("vorgang_id"),
                )
                continue
            # Read the stored row BEFORE the (later) upsert, which overwrites
            # its metadata. All SQLite access stays on this thread; workers
            # only get plain dicts.
            existing = db.get_bill(conn, bill.get("id"))
            if bill.get("vorgang_id") in vorgaenge:
                bill.update(vorgaenge[bill["vorgang_id"]])
            futures.append(
                pool.submit(
                    _process_bill,
                    existing,
                    bill,
                    _related_for(bill, existing, related),
                    force,
                    skip_analysis,
                    errors,
                    max_attempts,
                    run_dir,
                    context_on,
                    entries,
                    slots,
                    outdated_prompt,
                    settings,
                )
            )

        for future in as_completed(futures):
            outcome = future.result()  # never raises; errors are in the dict
            bill = outcome["bill"]
            bill_id = bill.get("id")
            dokumentnummer = bill.get("dokumentnummer")
            title = short(bill.get("titel"))
            phase = outcome["phase"]

            if phase == "deferred":
                deferred += 1  # not written: the bill stays as it was
                log.info(
                    "[%s] %s — deferred (%s): --limit %d reached",
                    dokumentnummer, title, outcome["reason"], limit,
                )
                continue
            if phase == "attempted":
                attempted += 1

            error = outcome.get("error")
            if error is not None:
                failed += 1
                # Metadata-phase failures leave no row (nothing trustworthy to
                # store); analysis-phase failures still persist the metadata.
                if phase == "attempted":
                    db.upsert_bill(conn, bill)
                    _store_related(conn, bill, related)
                log.error(
                    "[%s] %s — %s failed: %s",
                    dokumentnummer,
                    title,
                    "analysis" if phase == "attempted" else "metadata",
                    error,
                )
                continue

            db.upsert_bill(conn, bill)
            _store_related(conn, bill, related)

            if phase == "skipped":
                if outcome["reason"].startswith("too_long"):
                    too_long += 1
                    log.warning(
                        "[%s] %s — skip (%s)", dokumentnummer, title, outcome["reason"]
                    )
                else:
                    skipped += 1
                    log.debug(
                        "[%s] %s — skip (%s)",
                        dokumentnummer,
                        title,
                        "skip-analysis" if skip_analysis else outcome["reason"],
                    )
                continue

            analysis = outcome["analysis"]
            risk = outcome["risk"]
            db.store_analysis(
                conn,
                bill_id,
                risk,
                analysis.summary,
                config.PROMPT_VERSION,
                config.ANALYSIS_MODEL,
                outcome["documents"],
                outcome["findings"],
                trace=outcome.get("trace"),
            )
            analyzed += 1
            by_pipeline[outcome["pipeline"]] = by_pipeline.get(outcome["pipeline"], 0) + 1
            log.info(
                "[%s] %s — done (%s): %d finding(s), risk=%s",
                dokumentnummer,
                title,
                outcome["pipeline"],
                len(analysis.findings),
                risk,
            )

    log.info(
        "Summary: fetched=%d analyzed=%d (%s) %s=%d too_long=%d not_a_bill=%d deferred=%d failed=%d",
        fetched,
        analyzed,
        ", ".join(f"{name}={n}" for name, n in by_pipeline.items()),
        "not analyzed (--skip-analysis)" if skip_analysis else "unchanged",
        skipped,
        too_long,
        not_a_bill,
        deferred,
        failed,
    )
    if deferred:
        log.info(
            "--limit %d reached: %d due bill(s) left for a later run",
            limit,
            deferred,
        )
    if errors.count:
        log.warning(
            "Logged %d failed attempt(s) to %s", errors.count, errors.path
        )

    # Non-zero exit only if analyses were attempted and every one failed.
    if attempted > 0 and analyzed == 0:
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Parses flags, runs the pipeline, returns an exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m backend.pipeline",
        description=(
            "LLM-Lesung analysis pipeline: fetch Gesetzentwürfe from DIP, "
            "extract PDF text, analyze with Claude and store findings + risk."
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="limit how many bills are analyzed by Claude, newest first (default: all)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="re-analyze every bill even if it appears unchanged",
    )
    parser.add_argument(
        "--outdated-prompt",
        action="store_true",
        help=(
            "also re-analyze bills analyzed with an older PROMPT_VERSION "
            "(newest first, within --limit)"
        ),
    )
    parser.add_argument(
        "--skip-analysis",
        action="store_true",
        help="stop after metadata + status refresh (no PDF download, no Claude)",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=None,
        metavar="N",
        help=(
            "how many bills to process in parallel "
            f"(default: PIPELINE_CONCURRENCY, currently {config.PIPELINE_CONCURRENCY})"
        ),
    )
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=None,
        metavar="N",
        help=(
            "how often a failing bill is attempted per run "
            f"(default: PIPELINE_MAX_ATTEMPTS, currently {config.PIPELINE_MAX_ATTEMPTS})"
        ),
    )
    parser.add_argument(
        "--bestandsrecht",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "feed the existing §§ the draft amends or cites "
            f"(default: BESTANDSRECHT_CONTEXT, currently "
            f"{'on' if config.BESTANDSRECHT_CONTEXT else 'off'}); "
            "never re-analyzes an analyzed bill by itself, use --force"
        ),
    )
    parser.add_argument(
        "--pipeline",
        choices=["auto", "global", "batched"],
        default=None,
        help=(
            "the Lektor pipeline: auto picks by size, global or batched force one "
            f"(default: LEKTOR_PIPELINE, currently {config.LEKTOR_PIPELINE})"
        ),
    )
    parser.add_argument(
        "--batched",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "whether auto analyzes bills over the one-call limit in batches "
            f"(default: BATCHED_ANALYSIS, currently "
            f"{'on' if config.BATCHED_ANALYSIS else 'off'}); "
            "never re-analyzes an analyzed bill by itself"
        ),
    )
    add_bill_argument(parser, "process")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )

    conn = db.connect()
    try:
        db.init_db(conn)
        return run(
            conn,
            limit=args.limit,
            force=args.force,
            skip_analysis=args.skip_analysis,
            concurrency=args.concurrency,
            max_attempts=args.max_attempts,
            bestandsrecht_context=args.bestandsrecht,
            outdated_prompt=args.outdated_prompt,
            lektor_pipeline=args.pipeline,
            batched=args.batched,
            bills=args.bill,
        )
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
