"""Reviewer CLI — a sceptic second reading of the stored findings.

    uv run python -m backend.review_pipeline [--limit N] [--bill 21/1234 ...]
                                             [--min-severity hoch|mittel]
                                             [--concurrency N] [--max-attempts N]

Runs the reviewer (``backend/analysis/reviewer.py``) over the findings of
analyzed bills, newest first, and writes the result to the run folder only:
the database is read, never written, so a bill's findings and risk stay as the
Lektor left them.

Per bill the reviewer reads the documents the stored analysis read — its
``analysis_documents``, from the PDF cache or the public PDFs — and, when the
analysis was fed existing §§, the existing law as the current selection
settings provide it. There is no due check:
``--bill`` and ``--min-severity`` choose the bills, ``--limit`` caps the
number of Claude calls; a ``--bill`` that is not stored stops the run before
anything is done.

Every run gets a folder ``<UTC start>-review`` under
``config.PIPELINE_RUNS_DIR``: ``reviews/21-1234.json`` per bill, ``errors.jsonl``,
``traces/`` and, when existing law was fed, ``bestandsrecht/``. Kept findings
flagged ``highlight`` are the highlight candidates; the log names them.
"""

import argparse
import json
import logging
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from backend import config, db, errorlog, pipeline
from backend.analysis import global_analysis, reviewer
from backend.bill_inputs import BillInputs
from backend.dip import pdf_text
from backend.gii import index as gii_index

log = logging.getLogger("llm_lesung.review_pipeline")

RUN_DIR_SUFFIX = "-review"
PHASE = "review"

_RANK = {"niedrig": 0, "mittel": 1, "hoch": 2}


def select_bills(conn: sqlite3.Connection, limit: int | None = None,
                 bills: list[str] | None = None, min_severity: str | None = None) -> list[dict]:
    """The stored bills to review, newest first.

    Only analyzed bills with at least one finding; ``bills`` keeps those with
    one of these Drucksachennummern, ``min_severity`` those with a finding at
    least that severe. ``limit`` caps the result.
    """
    selected = []
    for bill_id in db.bill_ids(conn, bills):
        if limit is not None and len(selected) >= limit:
            break
        bill = db.get_bill(conn, bill_id)
        if bill.get("risk") is None or not bill["findings"]:
            continue
        if min_severity is not None and not any(
                _RANK[f["severity"]] >= _RANK[min_severity] for f in bill["findings"]):
            continue
        selected.append(bill)
    return selected


def _read_documents(bill: dict) -> list[dict]:
    """The Drucksachen the stored analysis read; the Entwurf when none are recorded."""
    recorded = [d for d in bill.get("analysis_documents") or []
                if d.get("typ") != pipeline.BESTANDSRECHT]
    return [dict(d) for d in recorded] or [pipeline.entwurf_document(bill)]


def _versions(documents: list[dict]) -> set[tuple]:
    """``(document_id, pdf_hash)`` of every document, existing §§ included."""
    return {(d.get("document_id"), d.get("pdf_hash")) for d in documents}


def _notes(bill: dict, documents: list[dict]) -> list[str]:
    """What the run should know about the reviewed analysis' inputs."""
    notes = []
    if not any(d.get("typ") != pipeline.BESTANDSRECHT
               for d in bill.get("analysis_documents") or []):
        notes.append("Eingaben der Analyse nicht aufgezeichnet; nur der Entwurf gelesen")
    current = pipeline.document_versions([pipeline.entwurf_document(bill)])
    if not current <= pipeline.document_versions(documents):
        notes.append("Entwurf seit der Analyse geändert")
    return notes


def _trace_fields(bill: dict, attempt: int, documents: list[dict], findings: int,
                  law: dict | None = None) -> dict:
    """The header of a review trace: settings, inputs and the reviewed analysis."""
    fields = {
        "pass": "reviewer",
        "doc": bill.get("dokumentnummer"),
        "bill_id": bill.get("id"),
        "attempt": attempt,
        "prompt_version": config.REVIEW_PROMPT_VERSION,
        "model": config.REVIEW_MODEL,
        "effort": config.REVIEW_EFFORT,
        "max_turns": reviewer.MAX_TURNS,
        "inputs": [pipeline.trace_input(d) for d in documents],
        "findings": findings,
        "reviewed_analysis": _analysis_meta(bill),
    }
    if law is not None:
        fields["bestandsrecht"] = law
    return fields


def _analysis_meta(bill: dict) -> dict:
    return {k: bill.get(k) for k in
            ("analysis_id", "prompt_version", "model", "analyzed_at", "risk", "analysis_trace")}


def _attempt_bill(bill: dict, run_dir: Path, attempt: int, entries: list | None) -> dict:
    """One attempt of the slow, thread-safe work for one bill.

    Touches no SQLite and never raises. Returned keys: ``bill``, ``candidates``
    and, on success, ``reviewed`` + ``documents`` + ``notes`` + ``trace``
    (relative to ``config.PIPELINE_RUNS_DIR``) and ``bestandsrecht`` (the fit
    summary, or ``None``); ``oversize`` (the input length) when the documents
    and findings exceed ``global_analysis.MAX_INPUT_CHARS``; ``error`` on failure.
    The existing §§ are fitted like the global pipeline fits them, into what
    documents and findings leave.
    """
    items = reviewer.candidates(bill["findings"])
    outcome: dict = {"bill": bill, "candidates": items}
    try:
        documents = _read_documents(bill)
        texts = []
        for doc in documents:
            text = pdf_text.get_text(
                doc.get("pdf_url"),
                cache_key=doc.get("pdf_hash") or doc.get("aktualisiert"),
            )
            doc["text_chars"] = len(text)
            texts.append(text)
        inputs = BillInputs(bill.get("titel"), bill.get("dokumentnummer"), texts[0],
                            tuple((d.get("dokumentnummer"), t)
                                  for d, t in zip(documents[1:], texts[1:])))
        total = inputs.document_chars() + len(reviewer.findings_block(items))
        if total > global_analysis.MAX_INPUT_CHARS:
            outcome["oversize"] = total
            return outcome

        notes = _notes(bill, documents)
        recorded = [d for d in bill.get("analysis_documents") or []
                    if d.get("typ") == pipeline.BESTANDSRECHT]
        fed, law, blocks = documents, None, None
        if recorded:
            context = pipeline.provide_bestandsrecht(bill, texts[0], run_dir, attempt, entries)
            fitted = global_analysis.fit_existing(context.existing_sections(),
                                                  global_analysis.MAX_INPUT_CHARS - total)
            pipeline.log_fit(bill, fitted.fit, run_dir, attempt)
            blocks = [b.message() for b in fitted.fed]
            law = fitted.fit.summary() | context.summary()
            fed = documents + [b.document() for b in fitted.fed]
            if _versions(fed[len(documents):]) != _versions(recorded):
                notes.append("Bestandsrecht weicht von dem der Analyse ab")

        trace = pipeline.trace_file(run_dir, bill.get("dokumentnummer"), attempt)
        outcome["reviewed"] = reviewer.review_bill(
            inputs.titel,
            inputs.dokumentnummer,
            inputs.draft,
            items,
            context_docs=list(inputs.bempfs),
            bestandsrecht=blocks,
            trace=trace,
            trace_fields=_trace_fields(bill, attempt, fed, len(items), law),
        )
        outcome["documents"] = fed
        outcome["notes"] = notes
        outcome["bestandsrecht"] = law
        outcome["trace"] = pipeline.runs_relative(trace)
        return outcome
    except Exception as exc:  # noqa: BLE001 — per-bill isolation is intentional
        outcome["error"] = exc
        return outcome


def _process_bill(bill: dict, errors: errorlog.ErrorLog, max_attempts: int, run_dir: Path,
                  entries: list | None) -> dict:
    """Review one bill with up to ``max_attempts`` attempts — worker thread."""
    for attempt in range(1, max_attempts + 1):
        outcome = _attempt_bill(bill, run_dir, attempt, entries)
        error = outcome.get("error")
        if error is None:
            return outcome
        errors.record(bill, PHASE, attempt, max_attempts, error)
        if attempt < max_attempts:
            log.warning("[%s] %s — attempt %d/%d failed (%s: %s); retrying",
                        bill.get("dokumentnummer"), pipeline.short(bill.get("titel")),
                        attempt, max_attempts, type(error).__name__, error)
    return outcome


def review_record(outcome: dict) -> dict:
    """The ``reviews/21-1234.json`` record of one reviewed bill."""
    bill, reviewed = outcome["bill"], outcome["reviewed"]
    by_id = {c.id: c for c in outcome["candidates"]}
    stored = {c.id: f for c, f in zip(outcome["candidates"], bill["findings"])}

    def source(i: str) -> dict:
        return {"id": i, "finding_id": stored[i].get("id"), "source": by_id[i].source,
                **{k: stored[i].get(k) for k in
                   ("severity", "category", "title", "description", "quote")}}

    return {
        "bill_id": bill.get("id"),
        "dokumentnummer": bill.get("dokumentnummer"),
        "titel": bill.get("titel"),
        "urheber": bill.get("urheber"),
        "status": bill.get("status"),
        "analysis": _analysis_meta(bill) | {"summary": bill.get("summary")},
        "review": {
            "prompt_version": config.REVIEW_PROMPT_VERSION,
            "model": config.REVIEW_MODEL,
            "effort": config.REVIEW_EFFORT,
            "trace": outcome["trace"],
            "call": reviewed.call,
        },
        "documents": outcome["documents"],
        "bestandsrecht": outcome["bestandsrecht"],
        "notes": outcome["notes"],
        "findings": [f.model_dump() | {"severity": f.severity,
                                       "sources": [source(i) for i in f.source_ids]}
                     for f in reviewed.findings],
        "rejected": [v.model_dump() | {"source": source(v.id)} for v in reviewed.rejected],
        "outcomes": [{"id": o.id, "finding_id": stored[o.id].get("id"), "outcome": o.outcome,
                      "from": o.severity_from, "to": o.severity_to,
                      "combined_with": list(o.combined_with)} for o in reviewed.outcomes],
    }


def run(
    conn: sqlite3.Connection,
    limit: int | None = None,
    bills: list[str] | None = None,
    min_severity: str | None = None,
    concurrency: int | None = None,
    max_attempts: int | None = None,
) -> int:
    """Review the selected bills; return an exit code.

    Returns ``1`` only when at least one call was attempted and all failed,
    ``pipeline.EXIT_UNKNOWN_BILL`` when a wanted Drucksache is not stored.
    """
    if pipeline.unknown_bills(bills, db.dokumentnummern(conn)):
        return pipeline.EXIT_UNKNOWN_BILL
    concurrency = max(1, concurrency or config.PIPELINE_CONCURRENCY)
    max_attempts = max(1, max_attempts or config.PIPELINE_MAX_ATTEMPTS)
    run_dir = pipeline.new_run_dir(RUN_DIR_SUFFIX)
    errors = errorlog.ErrorLog(run_dir)

    selected = select_bills(conn, limit, bills, min_severity)
    log.info("Reviewing %d bill(s) (limit=%s, bills=%s, min_severity=%s, concurrency=%d, "
             "max_attempts=%d)", len(selected), limit, ",".join(bills) if bills is not None else "all", min_severity or "-",
             concurrency, max_attempts)
    needs_law = any(d.get("typ") == pipeline.BESTANDSRECHT
                    for b in selected for d in b.get("analysis_documents") or [])
    entries = gii_index.load() if needs_law else None

    records: dict[str, dict] = {}
    oversize = failed = 0
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        futures = []
        for bill in selected:
            log.info("[%s] %s — review %d finding(s)", bill.get("dokumentnummer"),
                     pipeline.short(bill.get("titel")), len(bill["findings"]))
            futures.append(pool.submit(_process_bill, bill, errors, max_attempts, run_dir,
                                       entries))
        for future in as_completed(futures):
            outcome = future.result()  # never raises; errors are in the dict
            bill = outcome["bill"]
            dokumentnummer = bill.get("dokumentnummer")
            title = pipeline.short(bill.get("titel"))
            if outcome.get("error") is not None:
                failed += 1
                log.error("[%s] %s — review failed: %s", dokumentnummer, title, outcome["error"])
                continue
            if "oversize" in outcome:
                oversize += 1
                log.warning("[%s] %s — skip (oversize: %d chars vs %d)", dokumentnummer, title,
                            outcome["oversize"], global_analysis.MAX_INPUT_CHARS)
                continue
            record = review_record(outcome)
            path = run_dir / "reviews" / f"{pipeline.bill_stem(dokumentnummer)}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
            records[bill.get("id")] = record
            counts = {k: sum(o["outcome"] == k for o in record["outcomes"])
                      for k in ("valid", "severity_changed", "invalid")}
            log.info("[%s] %s — done: %d valid, %d severity changed, %d invalid",
                     dokumentnummer, title, counts["valid"], counts["severity_changed"],
                     counts["invalid"])
            for f in record["findings"]:
                if f["highlight"]:
                    log.info("[%s] highlight candidate (%s; likelihood %s, impact %s): %s — %s",
                             dokumentnummer, f["severity"], f["rubric"]["likelihood"],
                             f["rubric"]["impact"],
                             f["title"], f["affected"] or "–")
    log.info("Summary: reviewed=%d oversize=%d failed=%d", len(records), oversize, failed)
    if errors.count:
        log.warning("Logged %d failed attempt(s) to %s", errors.count, errors.path)
    return 1 if failed > 0 and not records else 0


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Parses flags, runs the review, returns an exit code."""
    parser = argparse.ArgumentParser(
        prog="python -m backend.review_pipeline",
        description=("LLM-Lesung reviewer: a sceptic second reading of the stored findings, "
                     "written to the run folder."),
    )
    parser.add_argument("--limit", type=int, default=None, metavar="N",
                        help="review at most N bills, newest first (default: all selected)")
    pipeline.add_bill_argument(parser, "review")
    parser.add_argument("--min-severity", choices=["hoch", "mittel"], default=None,
                        help="only bills with a finding at least this severe")
    parser.add_argument(
        "--concurrency", type=int, default=None, metavar="N",
        help=("how many bills to process in parallel "
              f"(default: PIPELINE_CONCURRENCY, currently {config.PIPELINE_CONCURRENCY})"))
    parser.add_argument(
        "--max-attempts", type=int, default=None, metavar="N",
        help=("how often a failing bill is attempted per run "
              f"(default: PIPELINE_MAX_ATTEMPTS, currently {config.PIPELINE_MAX_ATTEMPTS})"))
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        stream=sys.stdout)
    conn = db.connect()
    try:
        db.init_db(conn)
        return run(conn, limit=args.limit, bills=args.bill, min_severity=args.min_severity,
                   concurrency=args.concurrency, max_attempts=args.max_attempts)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
