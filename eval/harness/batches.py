"""Parse test-set documents and prepare their batches, offline: no Claude call.

For each document the pinned draft and Bempfs (``--draft-only``: the draft) are
parsed and prepared into batches exactly as the batched pipeline does it, under
the ``BATCH_*`` settings, and the manifest and its diagram are written to
``data/eval/batches/<BATCHED_VERSION>-<parser>[-batch-<n>k-window-<n>k][-entwurf][-abgerufen]/
<21-90001>.json|html`` with ``summary.json`` beside them. It reports per document
the coverage check, the batch count and the existing §§ fed, dropped and never
fed — the basis for comparing parsers and batch settings.

``--retrieved`` adds the existing law a ``run --retrieved`` reads: the selection
frozen under ``data/eval/bestandsrecht/<21-90001>/`` resolved against the draft's
archive day. Only a frozen selection is used; a document whose selection is not
frozen under the current settings is reported, never selected — the selection
call and every other Claude call are refused for the whole command.

    uv run python -m eval.harness batches --docs 21/90001,21/90002,21/90003 --retrieved
    uv run python -m eval.harness batches --cases synthetic --split dev
"""

import argparse
import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from backend import bestandsrecht
from backend.analysis import batched_analysis
from backend.analysis.batched_analysis import BatchedAnalysisFailed, BatchedSettings
from backend.analysis.batched_analysis.batch_preparation.batch_manifest import manifest
from backend.bill_inputs import BillInputs
from backend.llm import structured
from eval.testset.lint import load_manifest

from . import config, report, run, tasks

LEKTOR = tasks.get("lektor")


class NotFrozen(RuntimeError):
    """The command would have called a model: the selection is not frozen."""


@contextmanager
def no_model_calls() -> Iterator[None]:
    """Refuse the Bestandsrecht selection call and every Claude call."""
    def refuse(*args, **kwargs):
        raise NotFrozen("no frozen selection under the current settings; "
                        "a run --retrieved would call the selection model")
    with mock.patch.object(bestandsrecht, "select", refuse), \
            mock.patch.object(structured, "query", refuse):
        yield


def out_dir(settings: BatchedSettings, draft_only: bool, retrieved: bool) -> Path:
    name = (f"{settings.version}-{settings.parser}{config.batch_suffix(settings)}"
            + ("-entwurf" if draft_only else "") + ("-abgerufen" if retrieved else ""))
    return config.BATCHES_DIR / name


def documents(docs: list[str] | None, case_set: str, split: str) -> list[dict]:
    """The documents named by ``docs`` (any in ``inputs.yaml``), else those of the
    case set's cases on ``split``, each with its pinned Bempfs."""
    pins = load_manifest()
    if docs is None:
        cases = report.load_cases(LEKTOR, case_set, "all")
        return run.select(cases, pins, split, None, committee=True)
    unknown = [d for d in docs if d not in pins]
    if unknown:
        raise SystemExit(f"not in inputs.yaml: {', '.join(unknown)}")
    out = []
    for doc in docs:
        entry = pins[doc]
        document = {"doc": doc, "split": None, "titel": entry["titel"], **entry["gesetzentwurf"],
                    "beschlussempfehlungen": entry.get("beschlussempfehlungen", [])}
        if entry.get("gii_archiv"):
            document["gii_archiv"] = str(entry["gii_archiv"])
        out.append(document)
    return out


def prepare_one(document: dict, settings: BatchedSettings, out: Path, draft_only: bool,
                retrieved: bool, days: dict) -> dict:
    """Prepare one document's batches and write its manifest; its summary row."""
    text = run.read_pinned(document["file"], document["sha256"])
    bempfs = () if draft_only else tuple(
        (pin["doc"], run.read_pinned(pin["file"], pin["sha256"]))
        for pin in document["beschlussempfehlungen"])
    inputs = BillInputs(document["titel"], document["doc"], text, bempfs)
    row = {"doc": document["doc"], "chars": inputs.document_chars(), "bempfs": len(bempfs)}
    if retrieved:
        day = days.get(document.get("gii_archiv"))
        provide = run.retrieval(out, document, day)
        try:
            context = provide(document["titel"], text)
        except NotFrozen as exc:
            return row | {"ok": False, "error": str(exc)}
        sections = tuple(context.existing_sections())
        inputs = BillInputs(inputs.titel, inputs.dokumentnummer, text, bempfs, sections)
        row["existing"] = len(sections)
        if day is None:
            row["existing_reason"] = run.NO_ARCHIVE_DAY
    try:
        prepared = batched_analysis.prepare(inputs, settings)
        m = manifest(prepared, inputs.titel)
    except BatchedAnalysisFailed as exc:
        if exc.manifest is None:
            return row | {"ok": False, "error": f"{exc.phase}: {exc}"}
        m = exc.manifest
    m = {"pipeline": "batched", "batched_version": settings.version,
         "parser": settings.parser, "window_tokens": settings.window_tokens} | m
    batched_analysis.write_manifest(out / f"{run.stem(document)}.json", m)
    check, existing = m["check"], m["existing"]
    return row | {
        "ok": check["ok"], "batches": len(m["batches"]),
        "keys": [b["key"] for b in m["batches"]],
        "uncovered_chars": check["uncovered_chars"], "over_window": len(check["over_window"]),
        "redundancy": check["redundancy"],
        "existing_fed": sum(1 for e in existing if e["fed_in"]),
        "existing_dropped": sum(1 for e in existing if e["dropped_in"]),
        "existing_never_fed": sum(1 for e in existing if not e["fed_in"]),
        "summary": batched_analysis.summary_line(m)}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.harness batches",
        description="Parse test-set documents and prepare their batches; write manifests and "
        "diagrams. Offline, free: no Claude call.")
    parser.add_argument("--docs", help="comma-separated Drucksachen, e.g. 21/90001,21/90002")
    parser.add_argument("--cases", choices=report.ALL_CASE_SETS,
                        help="without --docs: the documents of this case set "
                        "(default: the Lektor's first)")
    parser.add_argument("--split", choices=["dev", "test", "all"], default="all",
                        help="without --docs: the documents of this split")
    parser.add_argument("--draft-only", action="store_true",
                        help="leave out the Beschlussempfehlungen")
    parser.add_argument("--retrieved", action="store_true",
                        help="add the existing law of the frozen selection, from the draft's "
                        "archive day (never a selection call)")
    args = parser.parse_args(argv)

    settings = config.batched_settings()
    out = out_dir(settings, args.draft_only, args.retrieved)
    selected = documents(args.docs.split(",") if args.docs else None,
                         report.case_set(LEKTOR, args.cases), args.split)
    if not selected:
        print("no documents selected")
        return 1
    print(f"batched={settings.version} parser={settings.parser} batch={settings.batch_chars} "
          f"window={settings.window_tokens} tokens, existing § {settings.existing_section_chars}"
          f"{' draft only' if args.draft_only else ''}"
          f"{' retrieved' if args.retrieved else ''} -> {out}")
    rows = []
    with no_model_calls():
        days = run.archive_days(selected) if args.retrieved else {}
        for document in selected:
            row = prepare_one(document, settings, out, args.draft_only, args.retrieved, days)
            rows.append(row)
            if "batches" in row:
                existing = (f", existing §§ {row.get('existing', 0)}: fed {row['existing_fed']}, "
                            f"dropped somewhere {row['existing_dropped']}, never fed "
                            f"{row['existing_never_fed']}" if args.retrieved else "")
                print(f"  {row['doc']}: {row['batches']} batches, "
                      f"coverage {'ok' if row['ok'] else 'NOT OK'} (uncovered "
                      f"{row['uncovered_chars']}, over window {row['over_window']}, "
                      f"×{row['redundancy']}){existing}\n    {' '.join(row['keys'])}")
            else:
                print(f"  {row['doc']}: FAILED {row['error']}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    print(f"-> {out}")
    return 0 if all(r["ok"] for r in rows) else 1
