"""Re-run the combining call on stored batch findings, and score what combining withdraws.

``combine --from <source>`` reads the batch findings of a batched run and sends
them to ``combining.combine`` — the call the pipeline ships with — without
re-running a batch. The source is a harness run (its tag or its directory): each
batched sample's manifest ``batches/<21-90001>.json`` holds the findings
(``combining.from_manifest``). Or a research run of the agentic branch (a
directory under ``data/agentic/runs/`` with ``split/`` and per-batch traces):
``research_batches`` reconstructs each batch's findings from the answer in its
trace ``traces/<21-90001>.<key>.jsonl`` and its description from the split
manifest ``split/<21-90001>.json``, and locates the quotes in the pinned texts
the run read. A run without split manifests gives its batch traces in the order they
started, described by their key alone. A replay (``…-replay-<x>``) stands for
its source run: same batch findings, same derived run.

Derived samples land in ``data/eval/runs/lektor-<source>-combining-<BATCHED_VERSION>/``,
``<source>`` the harness tag or the research run's directory name: the source
sample with the combined analysis, the batch calls and the new combining call,
the manifest (the source's batches, the new combination) under ``batches/`` and
the combining trace under ``traces/<21-90001>.combining.jsonl``. Samples the
source did not complete, or analysed globally, are copied as they are. The run
is scored like any run, then by ``before_combining``.

``before_combining`` (also ``report --before-combining``) scores the union of
each batched sample's batch findings as a sibling run ``<tag>-before-combining``
and writes ``combining-<cases>.json``: every case's verdict before and after
combining and, for each finding that hit, came near or touched it before,
whether combining withdrew it and why.

    uv run python -m eval.harness combine --from <tag> --cases synthetic --context all --split dev
    uv run python -m eval.harness combine --from data/agentic/runs/S2c-… --cases synthetic \\
        --context all --split dev
"""

import argparse
import json
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from pydantic import ConfigDict

from backend import config as backend_config, tracelog
from backend.analysis import batched_analysis
from backend.analysis.batched_analysis import combining
from backend.analysis.batched_analysis.batch_preparation import Batch
from backend.analysis.batched_analysis.batch_preparation.batch_manifest import description
from backend.analysis.batched_analysis.combining import BatchFinding
from backend.analysis.batched_analysis.document_parsing import (ParsedDocument, Span, get_parser,
                                                                locate)
from backend.analysis.schema import BillAnalysis, Finding
from backend.llm import structured
from eval.testset import config as testset_config
from eval.testset.lint import load_manifest

from . import config, report, run, tasks
from .tasks import Task

LEKTOR = tasks.get("lektor")

# Verdicts before combining whose matched findings the comparison follows.
MATCHED = ("hit", "near", "touched")

REPLAY = "-replay-"


def source_dir(source: str) -> Path:
    """A harness tag's run directory, or ``source`` itself when it is a directory."""
    path = Path(source)
    if not path.is_dir():
        path = config.run_dir(LEKTOR.name, source)
    if not (path / "samples").is_dir():
        raise SystemExit(f"no samples in {path}")
    return path


def source_name(path: Path) -> str:
    """The tag of a harness run (its directory without ``lektor-``), else the directory name."""
    if path.resolve().parent == (config.EVAL_DIR / "runs").resolve():
        return path.name.removeprefix(f"{LEKTOR.name}-")
    return path.name


def is_research(path: Path) -> bool:
    """A run whose batch findings live in traces, not in manifests."""
    return not (path / "batches").is_dir()


def worker_traces(run_dir: Path, stem: str | None = None) -> list[Path]:
    """The batch traces of a research run (``<stem>.<key>.jsonl`` headed by their
    ``worker``), in the order the batch calls started."""
    found = []
    for path in (run_dir / "traces").glob(f"{stem or '*'}.*.jsonl"):
        with path.open(encoding="utf-8") as lines:
            header = json.loads(lines.readline() or "{}")
        if header.get("worker"):
            found.append((header.get("timestamp", ""), path))
    return [path for _, path in sorted(found)]


def batch_run(path: Path) -> Path:
    """The research run holding ``path``'s batch traces: itself, or a replay's source."""
    candidates = [path]
    if REPLAY in path.name:
        candidates.append(path.with_name(path.name.split(REPLAY)[0]))
    for run_dir in candidates:
        if (run_dir / "split").is_dir() or (run_dir / "traces").is_dir() and worker_traces(run_dir):
            return run_dir
    raise SystemExit(f"{path}: no batch manifests (batches/) and no research batch traces")


def parsed_documents(record: dict) -> list[ParsedDocument]:
    """The pinned draft and Bempfs a sample read, parsed."""
    parser = get_parser(backend_config.DOCUMENT_PARSER)
    draft = next((parser.parse_draft(run.read_pinned(item["file"], item["sha256"]), item["doc"])
                  for item in record["inputs"] if item["typ"] == "gesetzentwurf"), None)
    bempfs = [parser.parse_bempf(run.read_pinned(item["file"], item["sha256"]), item["doc"], draft)
              for item in record["inputs"] if item["typ"] == "beschlussempfehlung"]
    return ([draft] if draft is not None else []) + bempfs


class _ResearchFinding(Finding):
    """A finding as a research policy may have answered it: fields the Lektor's
    schema lacks (``gegenstelle`` …) are ignored."""

    model_config = ConfigDict(extra="ignore")


class _ResearchAnalysis(BillAnalysis):
    model_config = ConfigDict(extra="ignore")
    findings: list[_ResearchFinding]


def trace_answer(messages: list[dict]) -> tuple[BillAnalysis | None, dict, str]:
    """The ``BillAnalysis`` a stored batch trace answered (fields beyond the
    Lektor's schema dropped), its result line, and why there is none."""
    texts, result = [], {}
    for entry in messages:
        if entry.get("record") == "request":
            if entry.get("call") != "main":
                break
            texts, result = [], {}
        elif entry.get("type") == "AssistantMessage":
            texts += [b["text"] for b in entry.get("blocks", []) if b.get("block") == "TextBlock"]
        elif entry.get("type") == "ResultMessage":
            result = entry
    answer, why = structured.parse_answer(texts, _ResearchAnalysis)
    if answer is None:
        return None, result, why
    fields = set(Finding.model_fields)
    return BillAnalysis(summary=answer.summary,
                        findings=[Finding(**f.model_dump(include=fields))
                                  for f in answer.findings]), result, why


def _seconds(header: dict, footer: dict | None) -> float | None:
    if not footer or "timestamp" not in header:
        return None
    took = datetime.fromisoformat(footer["timestamp"]) - datetime.fromisoformat(header["timestamp"])
    return round(took.total_seconds(), 1)


def research_batches(run_dir: Path, doc: str) -> dict:
    """The batched manifest of research run ``run_dir`` for ``doc``: the batches of
    ``split/<stem>.json`` in their order, each with the findings its trace
    answered, numbered ``F1`` … across batches and located in the pinned texts.
    A run without split manifests gives its batch traces in the order they
    started, described by their key alone."""
    stem = doc.replace("/", "-")
    path = run_dir / "split" / f"{stem}.json"
    if path.is_file():
        split = json.loads(path.read_text(encoding="utf-8"))
    else:
        split = {"documents": [], "items": [
            {"key": tracelog.read(t)[0]["worker"], "chars": None, "spans": []}
            for t in worker_traces(run_dir, stem)]}
    record = json.loads((run_dir / "samples" / f"{stem}.json").read_text(encoding="utf-8"))
    documents = parsed_documents(record)
    described = [d | {"entries": d.get("entries", d.get("toc", []))} for d in split["documents"]]
    batches, first, n = [], {}, 0
    for item in split["items"]:
        trace = run_dir / "traces" / f"{stem}.{item['key']}.jsonl"
        header, messages, footer = tracelog.read(trace)
        first = first or header
        answer, result, why = trace_answer(messages)
        if answer is None:
            raise ValueError(f"{trace}: {why}")
        batch = Batch(item["key"], [Span(s["doc"], s["start"], s["end"], s["focus"])
                                    for s in item["spans"]],
                      list(item.get("laws", [])), list(item.get("dropped", [])))
        own = sorted(batch.spans, key=lambda sp: not sp.focus)
        findings = []
        for f in answer.findings:
            n += 1
            located = locate(documents, f.quote, own) if f.quote else None
            findings.append(BatchFinding(f, item["key"], located).record() | {"id": f"F{n}"})
        batches.append({
            "key": item["key"], "description": description(described, batch),
            "chars": item["chars"], "focus_chars": item.get("focus_chars"),
            "existing_chars": item.get("law_chars"), "total_chars": item.get("total_chars"),
            "spans": item["spans"], "existing_fed": batch.existing_fed,
            "existing_dropped": batch.existing_dropped,
            "outcome": {"ok": True, "findings": findings, "summary": answer.summary,
                        "cost_usd": result.get("total_cost_usd"),
                        "seconds": _seconds(header, footer),
                        "session_id": result.get("session_id"), "rescued_by": None,
                        "usage": result.get("usage"), "trace": str(trace), "error": None}})
    return {"pipeline": "batched", "source": "research", "run": run_dir.name, "doc": doc,
            "titel": split.get("titel") or record["titel"], "model": first.get("model"),
            "effort": first.get("effort"), "prompt_version": first.get("prompt_version"),
            "batch_chars": split.get("item_chars"), "window_chars": split.get("window_chars"),
            "existing_section_chars": split.get("law_unit_chars"),
            "batches": batches, "check": split.get("check")}


def stored_manifest(source: Path, record: dict) -> dict:
    """The manifest a harness sample names."""
    return json.loads((source / record["batched"]["manifest"]).read_text(encoding="utf-8"))


def write_manifest(path: Path, manifest: dict) -> None:
    """The manifest, and its diagram where it carries the parsed documents."""
    if manifest.get("documents"):
        batched_analysis.write_manifest(path, manifest)
    else:
        _write(path, manifest)


def combine_one(record: dict, manifest: dict, source: str, tag: str, out: Path,
                model: str, effort: str) -> dict:
    """The combining call over ``manifest``'s batch findings; the derived sample."""
    version = backend_config.BATCHED_VERSION
    titel, doc, batches, findings = combining.from_manifest(manifest)
    stem = doc.replace("/", "-")
    header = {"task": LEKTOR.name, "doc": doc, "input_set": record.get("input_set"),
              "source": source, "tag": tag, "pipeline": "batched", "batched_version": version}
    combined = combining.combine(titel or record["titel"], doc, batches, findings,
                                 traces=tracelog.TraceSet(out / "traces", stem), header=header,
                                 model=model, effort=effort)
    calls = run.batched_calls(manifest) + [asdict(combined.call)]
    derived_manifest = manifest | {"batched_version": version, "combined_from": source,
                                   "combination": combined.record(findings),
                                   "cost_usd": round(sum(c["cost_usd"] or 0 for c in calls), 4),
                                   "status": "ok"}
    path = out / "batches" / f"{stem}.json"
    write_manifest(path, derived_manifest)
    analysis = combined.analysis.model_dump()
    settings = (record.get("batched") or {}).get("settings")
    kept = {k: v for k, v in record.items() if k not in ("agentic", "batched", "calls")}
    return kept | {
        "status": "ok",
        "pipeline": "batched",
        **run.call_totals(calls),
        "seconds": round(sum(c["seconds"] or 0 for c in calls), 1),
        "calls": calls,
        "batched": run.batched_record(derived_manifest, settings, f"batches/{path.name}")
        | {"batches_from": source},
        "combining": {"source": source, "version": version, "model": model, "effort": effort},
        "risk": LEKTOR.risk(analysis),
        "analysis": analysis,
    }


def _findings(manifest: dict | None) -> list[dict]:
    """The batch findings of a manifest, in order (``F1`` …)."""
    if manifest is None:
        return []
    return [f for b in manifest["batches"] for f in (b.get("outcome") or {}).get("findings", [])]


def _withdrawn(manifest: dict | None) -> dict[str, str]:
    """Withdrawn finding id -> reason."""
    combination = (manifest or {}).get("combination") or {}
    return {w["id"].strip(): w["reason"] for w in combination.get("withdrawn", [])}


def _ranking(manifest: dict | None) -> dict[str, dict]:
    """Finding id -> its ranking entry (rank, rubric and severity before and after, kept)."""
    combination = (manifest or {}).get("combination") or {}
    return {r["id"]: r for r in combination.get("ranking", [])}


def compare(cases: list[dict], before: list[dict], after: list[dict],
            manifests: dict[str, dict]) -> dict:
    """Each case's verdict over the batch findings and over the combined ones; for
    the findings it matched before, whether combining withdrew them and why, or
    their rank and severity."""
    doc_of = {c["id"]: c["doc"] for c in cases}
    after_of = {r["id"]: r["verdict"] for r in after}
    rows = []
    for row in before:
        doc = doc_of[row["id"]]
        manifest = manifests.get(doc)
        found, withdrawn, ranking = _findings(manifest), _withdrawn(manifest), _ranking(manifest)
        kept = ((manifest or {}).get("combination") or {}).get("findings_out")
        matched = [{"id": f["id"], "title": f["title"], "batch": f["batch"],
                    "withdrawn": f["id"] in withdrawn, "reason": withdrawn.get(f["id"]),
                    "rank": ranking.get(f["id"], {}).get("rank"), "of": kept,
                    "severity": [f.get("severity"), ranking.get(f["id"], {}).get("severity")],
                    "rubric": [f.get("rubric"), ranking.get(f["id"], {}).get("rubric")]}
                   for m in row.get("matched", []) if m["index"] < len(found)
                   for f in [found[m["index"]]]]
        rows.append({"id": row["id"], "doc": doc, "kind": row["kind"],
                     "before": row["verdict"], "after": after_of[row["id"]],
                     "matched": matched})
    findings_in = sum(len(_findings(m)) for m in manifests.values())
    tallies = [combining.tally((m.get("combination") or {})) for m in manifests.values()]
    withdrawn = sum(t["withdrawn"] for t in tallies)
    cut = sum(t["cut"] for t in tallies)
    return {
        "verdicts": dict(Counter(f"{r['before']} -> {r['after']}" for r in rows)),
        "matched": dict(Counter("withdrawn" if m["withdrawn"] else "kept"
                                for r in rows if r["before"] in MATCHED for m in r["matched"])),
        "findings": {"in": findings_in, "withdrawn": withdrawn, "cut": cut,
                     "out": findings_in - withdrawn - cut,
                     "severity_changed": sum(t["severity_changed"] for t in tallies)},
        "cost_usd": round(sum(((m.get("combination") or {}).get("cost_usd") or 0)
                              for m in manifests.values()), 2),
        "hit_ranks": {r["id"]: min((m["rank"] for m in r["matched"] if m["rank"]), default=None)
                      for r in rows if r["before"] in ("hit", "near")},
        "cases": rows,
    }


def _union(record: dict, manifest: dict, task: Task) -> dict:
    """The sample with its batch findings in place of the combined ones."""
    findings = [{k: f.get(k) for k in (*Finding.model_fields, "severity")}
                for f in _findings(manifest)]
    analysis = record["analysis"] | {"findings": findings}
    return record | {"analysis": analysis, "risk": task.risk(analysis)}


def before_combining(out: Path, task: Task, case_set: str, tag: str,
                     near: int = testset_config.NEAR_CHARS, split: str = "all",
                     context: str = "none", committee: bool = False) -> dict:
    """Score the union of every batched sample's batch findings in the sibling run
    ``<out>-before-combining`` and compare it per case with ``out``; writes and
    returns the comparison (``combining-<name>.json``)."""
    samples = report.load_samples(out)
    union, manifests = {}, {}
    for doc, record in samples.items():
        path = (record.get("batched") or {}).get("manifest")
        if record.get("status") == "ok" and record.get("pipeline") == "batched" and path:
            manifests[doc] = json.loads((out / path).read_text(encoding="utf-8"))
            union[doc] = _union(record, manifests[doc], task)
        else:
            union[doc] = record
    if not manifests:
        print(f"no batched samples in {out}")
        return {}
    before_out = out.with_name(f"{out.name}-before-combining")
    for doc, record in union.items():
        suffix = ".failed.json" if record.get("status") == "failed" else ".json"
        _write(before_out / "samples" / f"{doc.replace('/', '-')}{suffix}", record)
    report.write_report(before_out, task, case_set, f"{tag}-before-combining", near, split,
                        context, committee)
    cases = [c for c in report.load_cases(task, case_set, context, committee)
             if split == "all" or c["split"] == split]
    inputs = load_manifest()
    before, _ = report.build(task, cases, union, inputs, near=near)
    after, _ = report.build(task, cases, samples, inputs, near=near)
    comparison = compare(cases, before, after, manifests)
    path = out / f"combining-{report.report_name(case_set, split, context, committee)}.json"
    _write(path, {"tag": tag, **comparison})
    _print(comparison, path)
    return comparison


def _print(comparison: dict, path: Path) -> None:
    f = comparison["findings"]
    print(f"\ncombining: {f['in']} batch findings, {f['withdrawn']} withdrawn, {f['cut']} cut, "
          f"{f['out']} kept, {f['severity_changed']} severity changed, "
          f"${comparison['cost_usd']:.2f}")
    print(f"verdicts   {comparison['verdicts']}")
    print(f"hit ranks  {comparison.get('hit_ranks')}  (best rank among each hit/near case's findings)")
    print(f"matched    {comparison['matched']}  (findings that hit/near/touched a case before)")
    for row in comparison["cases"]:
        if row["before"] in MATCHED or row["before"] != row["after"]:
            what = ", ".join(f"{m['id']} {'withdrawn' if m['withdrawn'] else 'kept'}"
                             + (f" ({m['reason']})" if m["reason"] else "")
                             + (f" #{m['rank']}/{m['of']} {m['severity'][0]}->{m['severity'][1]}"
                                if m.get("rank") and not m["withdrawn"] else "")
                             for m in row["matched"])
            print(f"  {row['id']:24} {row['doc']:8} {row['before']:>8} -> {row['after']:8} {what}")
    print(f"-> {path}")


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _batched(record: dict, research: bool) -> bool:
    return record.get("status") == "ok" and (research or record.get("pipeline") == "batched")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.harness combine",
        description="Re-run the combining call on a batched run's stored batch findings and "
        "score the result. Every document is a paid Claude call; --dry-run is free.",
    )
    parser.add_argument("--from", dest="source", required=True,
                        help="a harness run's tag, or a run directory (also a research run "
                        "of the agentic branch)")
    parser.add_argument("--cases", choices=report.ALL_CASE_SETS,
                        help="which case file; defaults to the Lektor's first")
    parser.add_argument("--split", choices=["dev", "test", "all"], default="all")
    parser.add_argument("--context", choices=report.CONTEXTS, default="none",
                        help="combine and score the cases that require this context")
    parser.add_argument("--only", help="comma-separated Drucksachen or case ids")
    parser.add_argument("--model", help="defaults to the source run's model")
    parser.add_argument("--effort", choices=config.EFFORTS,
                        help="defaults to the source run's effort")
    parser.add_argument("--tag", help="run directory name; defaults to "
                        "<source>-combining-<BATCHED_VERSION>[-<model>][-effort-<level>]")
    parser.add_argument("--near", type=int, default=testset_config.NEAR_CHARS)
    parser.add_argument("--force", action="store_true",
                        help="re-combine documents that already have a sample")
    parser.add_argument("--concurrency", type=int, default=config.CONCURRENCY)
    parser.add_argument("--dry-run", action="store_true",
                        help="list the batches and their findings, make no calls")
    args = parser.parse_args(argv)

    given = source_dir(args.source)
    research = is_research(given)
    source = batch_run(given) if research else given  # a replay: its source run
    samples = report.load_samples(source)
    name = source_name(source)
    input_sets = {s["input_set"] for s in samples.values() if s.get("input_set")}
    committee = ("-beschlussempfehlung" in source.name
                 or any(run.BESCHLUSSEMPFEHLUNG in i for i in input_sets))
    tag = args.tag or (f"{name}-combining-{backend_config.BATCHED_VERSION}"
                       + (f"-{args.model}" if args.model else "")
                       + (f"-effort-{args.effort}" if args.effort else ""))
    out = config.run_dir(LEKTOR.name, tag)
    case_set = report.case_set(LEKTOR, args.cases)
    only = set(args.only.split(",")) if args.only else None
    cases = [c for c in report.load_cases(LEKTOR, case_set, args.context, committee)
             if (args.split == "all" or c["split"] == args.split)
             and (only is None or c["doc"] in only or c["id"] in only)]
    docs = list(dict.fromkeys(c["doc"] for c in cases))
    missing = [d for d in docs if d not in samples]
    jobs = [samples[d] for d in docs if d in samples
            and (args.force or not (out / "samples" / f"{d.replace('/', '-')}.json").exists())]
    print(f"source={given} ({'research run' if research else 'harness run'}"
          + (f", replay of {source.name}" if source != given else "")
          + f") combining={backend_config.BATCHED_VERSION} cases={case_set} split={args.split} "
          f"beschlussempfehlung={'read' if committee else 'not read'} -> {out}")
    if missing:
        print("no source sample, not combined: " + ", ".join(missing))
    todo = [j for j in jobs if _batched(j, research)]
    print(f"combining {len(todo)} of {len(docs)} documents"
          + (": " + ", ".join(j["doc"] for j in todo) if todo else ""))

    def manifest_of(record: dict) -> dict:
        return (research_batches(source, record["doc"]) if research
                else stored_manifest(source, record))

    if args.dry_run:
        for record in todo:
            m = manifest_of(record)
            counts = ", ".join(f"{b['key']} {len(b['outcome']['findings'])}" for b in m["batches"])
            print(f"  {record['doc']}: {len(m['batches'])} batches, "
                  f"{len(_findings(m))} findings ({counts})")
        return 0

    failed = 0
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {}
        for record in jobs:
            stem = record["doc"].replace("/", "-")
            if not _batched(record, research):
                kept = {k: v for k, v in record.items() if k != "agentic"}
                suffix = ".failed.json" if record.get("status") == "failed" else ".json"
                _write(out / "samples" / f"{stem}{suffix}", kept)
                continue
            model = args.model or record.get("model") or LEKTOR.model
            effort = args.effort or record.get("effort") or LEKTOR.effort
            futures[pool.submit(lambda r=record, m=model, e=effort: combine_one(
                r, manifest_of(r), name, tag, out, m, e))] = (record, stem)
        for fut in as_completed(futures):
            record, stem = futures[fut]
            failure = out / "samples" / f"{stem}.failed.json"
            try:
                derived = fut.result()
            except Exception as exc:  # one bad document never aborts the run
                failed += 1
                _write(failure, {
                    "task": LEKTOR.name, "doc": record["doc"], "split": record["split"],
                    "input_set": record.get("input_set"),
                    "prompt_version": record.get("prompt_version"),
                    "model": record.get("model"), "effort": record.get("effort"),
                    "max_turns": record.get("max_turns"), "status": "failed",
                    "pipeline": "batched", "phase": "combining",
                    "combining": {"source": name, "version": backend_config.BATCHED_VERSION},
                    "error_type": type(exc).__name__, "error": str(exc),
                    **structured.failure_fields(exc),
                    "traceback": "".join(traceback.format_exception(
                        type(exc), exc, exc.__traceback__)),
                })
                print(f"  {stem}: FAILED {type(exc).__name__}: {exc}")
                continue
            failure.unlink(missing_ok=True)
            _write(out / "samples" / f"{stem}.json", derived)
            c = derived["batched"]["combination"]
            print(f"  {stem}: {combining.describe(c)}, ${c['cost_usd'] or 0:.2f}")

    report.write_report(out, LEKTOR, case_set, tag, args.near, args.split, args.context, committee)
    before_combining(out, LEKTOR, case_set, tag, args.near, args.split, args.context, committee)
    return 1 if failed else 0
