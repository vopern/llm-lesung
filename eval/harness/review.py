"""Review a Lektor run's samples with the reviewer and score what it leaves.

Reads the samples of a harness Lektor run (``--source``, its tag) and sends each
document's pinned inputs — exactly those the sample read — with the sample's
findings to the reviewer, through ``reviewer.build_message`` and ``run_query``,
the calls the pass ships with. Each review becomes a derived sample in
``lektor-<source>-review-<prompt version>-<model>-effort-<level>/samples/``: the
Lektor's findings without the rejected ones, each at the reviewer's rubric and
severity and with its original quote, so only the reviewer's decisions move the score. The
sample keeps the Lektor's fields; the call and each finding's outcome are under
``review``. Samples the source did not complete are copied as they are.

The derived run is scored by ``report.py`` like any run; a source that read the
Beschlussempfehlungen is scored as a precision run. ``review-<name>.json``
compares it with the source: every case's verdict before and after, and what the
reviewer did to the findings that hit or touched it.

    uv run python -m eval.harness review --source v7-claude-sonnet-5-5-effort-high --split dev
"""

import argparse
import asyncio
import json
import time
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from backend import config as backend_config, tracelog
from backend.analysis import global_analysis, reviewer
from backend.analysis.schema import ReviewedFinding
from backend.llm import structured
from eval.testset import config as testset_config
from eval.testset.lint import load_manifest

from . import config, report, run, tasks
from .tasks import SEVERITY_ORDER

LEKTOR = tasks.get("lektor")

# Source verdicts whose matched findings the comparison follows.
MATCHED = ("hit", "near", "touched")


def default_tag(source: str, model: str, effort: str) -> str:
    return f"{source}-review-{backend_config.REVIEW_PROMPT_VERSION}-{model}-effort-{effort}"


def pinned_inputs(record: dict) -> tuple[str, list[tuple[str, str]], list[tuple[str, str, str, str]]]:
    """The draft, Beschlussempfehlungen and pinned paragraphs a sample read.

    Raises ``ValueError`` for an input without a pinned file (retrieved existing law).
    """
    text, committee, excerpts = None, [], []
    for item in record["inputs"]:
        if "file" not in item:
            raise ValueError(f"{record['doc']}: input {item.get('id')} has no pinned file")
        body = run.read_pinned(item["file"], item["sha256"])
        if item["typ"] == "gesetzentwurf":
            text = body
        elif item["typ"] == "beschlussempfehlung":
            committee.append((item["doc"], body))
        else:
            excerpts.append((item["gesetz"], item["paragraph"], item["fassung"], body))
    return text, committee, excerpts


def reviewed_analysis(analysis: dict, reviewed: reviewer.Reviewed) -> dict:
    """The Lektor's analysis without the rejected findings, each with the rubric and
    severity of the kept finding it went into."""
    kept_as = {i: f for f in reviewed.findings for i in f.source_ids}
    kept = [f | {"rubric": kept_as[o.id].rubric.model_dump(), "severity": o.severity_to}
            for f, o in zip(LEKTOR.findings(analysis), reviewed.outcomes)
            if o.outcome != "invalid"]
    return analysis | {"findings": kept}


def outcome_record(index: int, o: reviewer.FindingOutcome,
                   kept: ReviewedFinding | None, source_rubric: dict | None = None) -> dict:
    """One candidate's outcome; ``highlight``, ``affected`` and the ``rubric`` from
    the kept finding it went into (``None`` when rejected); ``from_rubric`` the
    Lektor's own (``None`` for a finding rated before the rubric)."""
    return {"index": index, "id": o.id, "outcome": o.outcome, "from": o.severity_from,
            "from_rubric": source_rubric,
            "to": o.severity_to, "combined_with": list(o.combined_with),
            "reasoning": o.reasoning,
            "highlight": kept.highlight if kept else None,
            "affected": kept.affected if kept else None,
            "rubric": kept.rubric.model_dump() if kept else None}


def review_one(record: dict, source: str, model: str, effort: str,
               trace: Path | None = None) -> dict:
    """Review one ``ok`` source sample. Returns the derived sample."""
    sources = LEKTOR.findings(record["analysis"])
    items = reviewer.candidates(sources)
    text, committee, excerpts = pinned_inputs(record)
    meta = {"source": source, "prompt_version": backend_config.REVIEW_PROMPT_VERSION,
            "model": model, "effort": effort}
    total = sum(i["chars"] for i in record["inputs"]) + len(reviewer.findings_block(items))
    if total > global_analysis.MAX_INPUT_CHARS:
        return record | {"status": "oversize", "review": meta}

    message = reviewer.build_message(record["titel"], record["doc"], text, findings=items,
                                     context_docs=committee or None,
                                     bestandsrecht=excerpts or None)
    started = time.time()
    header = {"pass": "reviewer", "doc": record["doc"], "input_set": record["input_set"],
              "findings": len(items)} | meta
    with tracelog.traced(trace, header) as on_message:
        result = asyncio.run(reviewer.run_query(message, model, on_message=on_message,
                                                effort=effort))
    reviewed = reviewer.apply(items, result.output)
    analysis = reviewed_analysis(record["analysis"], reviewed)
    kept_as = {i: f for f in reviewed.findings for i in f.source_ids}
    return record | {
        "risk": LEKTOR.risk(analysis),
        "analysis": analysis,
        "review": meta | {
            "seconds": round(time.time() - started, 1),
            **structured.record_fields(result),
            "outcomes": [outcome_record(i, o, kept_as.get(o.id), sources[i].get("rubric"))
                         for i, o in enumerate(reviewed.outcomes)],
            "findings": [f.model_dump() | {"severity": f.severity} for f in reviewed.findings],
        },
    }


def rubric_agreement(outcomes) -> dict:
    """Over kept findings both rated: how often the reviewer's rubric equals the
    Lektor's, as a whole and per axis — whether the Lektor can rate its own findings."""
    pairs = [(o["from_rubric"], o["rubric"]) for o in outcomes
             if o.get("from_rubric") and o.get("rubric")]
    axes = sorted({k for a, b in pairs for k in a} & {k for a, b in pairs for k in b})
    return {"rated": len(pairs), "same": sum(a == b for a, b in pairs),
            **{axis: sum(a.get(axis) == b.get(axis) for a, b in pairs) for axis in axes}}


def _shift(o: dict) -> str:
    """``valid``, ``invalid``, ``up`` or ``down``."""
    if o["outcome"] != "severity_changed":
        return o["outcome"]
    return "up" if SEVERITY_ORDER.index(o["to"]) > SEVERITY_ORDER.index(o["from"]) else "down"


def _flags(outcomes) -> dict:
    """``highlight`` of kept findings: ``flagged`` / ``not``; rejected ones apart."""
    return dict(Counter("rejected" if o["highlight"] is None else
                        "flagged" if o["highlight"] else "not" for o in outcomes))


def compare(cases: list[dict], before: list[dict], after: list[dict],
            reviewed: dict[str, dict]) -> dict:
    """Each case's verdict before and after review, with the outcomes of the
    findings it matched before; the outcomes of every reviewed finding; and the
    Fundstück flag on findings that hit a positive, on findings that touched a
    negative, and on all of them."""
    doc_of = {c["id"]: c["doc"] for c in cases}
    after_of = {r["id"]: r["verdict"] for r in after}
    rows = []
    for row in before:
        outcomes = (reviewed.get(doc_of[row["id"]]) or {}).get("review", {}).get("outcomes", [])
        rows.append({
            "id": row["id"], "doc": doc_of[row["id"]], "kind": row["kind"],
            "before": row["verdict"], "after": after_of[row["id"]],
            "matched": [{"title": m["title"], **outcomes[m["index"]]}
                        for m in row.get("matched", []) if m["index"] < len(outcomes)],
        })
    outcomes = [o for r in reviewed.values() for o in r.get("review", {}).get("outcomes", [])]
    return {
        "verdicts": dict(Counter(f"{r['before']} -> {r['after']}" for r in rows)),
        "matched": dict(Counter(_shift(m) for r in rows if r["before"] in MATCHED
                                for m in r["matched"])),
        "findings": dict(Counter(_shift(o) for o in outcomes)),
        "highlight": {
            "hit": _flags(m for r in rows if r["before"] in ("hit", "near") for m in r["matched"]),
            "touched": _flags(m for r in rows if r["before"] == "touched" for m in r["matched"]),
            "all": _flags(o for o in outcomes if "highlight" in o),
        },
        "findings_by_severity": {s: dict(Counter(_shift(o) for o in outcomes if o["from"] == s))
                                 for s in SEVERITY_ORDER},
        "rubric": dict(Counter("/".join(o["rubric"].values()) for o in outcomes
                               if o.get("rubric"))),
        "rubric_agreement": rubric_agreement(outcomes),
        "cost_usd": round(sum(r["review"].get("cost_usd") or 0 for r in reviewed.values()
                              if "review" in r), 2),
        "cases": rows,
    }


def _print(comparison: dict, path: Path) -> None:
    print(f"\nreview cost ${comparison['cost_usd']:.2f}")
    print(f"verdicts   {comparison['verdicts']}")
    print(f"matched    {comparison['matched']}  (outcomes of findings that hit/near/touched a case)")
    print(f"findings   {comparison['findings']}")
    print(f"rubric     {comparison['rubric']}  (rubric of kept findings)")
    print(f"agreement  {comparison['rubric_agreement']}  (reviewer's rubric = Lektor's)")
    flags = comparison["highlight"]
    print(f"highlight on hits {flags['hit']}  on touched negatives {flags['touched']}  "
          f"all {flags['all']}")
    for row in comparison["cases"]:
        if row["before"] in MATCHED or row["before"] != row["after"]:
            shifts = ", ".join(f"{m['id']} {_shift(m)} {m['from']}->{m['to'] or '–'}"
                               + (" highlight" if m.get("highlight") else "")
                               for m in row["matched"])
            print(f"  {row['id']:24} {row['doc']:8} {row['before']:>8} -> {row['after']:8} {shifts}")
    print(f"-> {path}")


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.harness review",
        description="Review a Lektor run's findings with the reviewer and score what it "
        "leaves. Every document is a paid Claude call.",
    )
    parser.add_argument("--source", required=True,
                        help="tag of the Lektor run to review, e.g. v7-claude-sonnet-5-5-effort-high")
    parser.add_argument("--cases", choices=report.ALL_CASE_SETS,
                        help="which case file; defaults to the Lektor's first")
    parser.add_argument("--split", choices=["dev", "test", "all"], default="all")
    parser.add_argument("--context", choices=report.CONTEXTS, default="none",
                        help="review and score the cases that require this context")
    parser.add_argument("--only", help="comma-separated Drucksachen or case ids")
    parser.add_argument("--model", help="defaults to REVIEW_MODEL")
    parser.add_argument("--effort", choices=config.EFFORTS, help="defaults to REVIEW_EFFORT")
    parser.add_argument("--near", type=int, default=testset_config.NEAR_CHARS)
    parser.add_argument("--force", action="store_true",
                        help="re-review documents that already have a sample")
    parser.add_argument("--concurrency", type=int, default=config.CONCURRENCY)
    parser.add_argument("--dry-run", action="store_true",
                        help="list what would run, make no calls")
    args = parser.parse_args(argv)

    source_dir = config.run_dir(LEKTOR.name, args.source)
    samples = report.load_samples(source_dir)
    if not samples:
        print(f"no samples in {source_dir}")
        return 1
    # A source run with --beschlussempfehlung: named so by its tag, since a document
    # without a pinned Beschlussempfehlung reads the draft alone there.
    input_sets = {s["input_set"] for s in samples.values() if s.get("input_set")}
    committee = ("-beschlussempfehlung" in args.source
                 or any(run.BESCHLUSSEMPFEHLUNG in i for i in input_sets))

    model = args.model or backend_config.REVIEW_MODEL
    effort = args.effort or backend_config.REVIEW_EFFORT
    tag = default_tag(args.source, model, effort)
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
    print(f"source={args.source} review={backend_config.REVIEW_PROMPT_VERSION} model={model} "
          f"effort={effort} cases={case_set} split={args.split} "
          f"beschlussempfehlung={'read' if committee else 'not read'} -> {out}")
    if missing:
        print("no source sample, not reviewed: " + ", ".join(missing))
    print(f"reviewing {sum(j['status'] == 'ok' for j in jobs)} of {len(docs)} documents"
          + (": " + ", ".join(j["doc"] for j in jobs if j["status"] == "ok") if jobs else ""))
    if args.dry_run:
        return 0

    failed = 0
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {}
        for record in jobs:
            stem = record["doc"].replace("/", "-")
            if record["status"] != "ok":
                _write(out / "samples" / f"{stem}.json", record)
                continue
            futures[pool.submit(review_one, record, args.source, model, effort,
                                out / "traces" / f"{stem}.jsonl")] = (record, stem)
        for fut in as_completed(futures):
            record, stem = futures[fut]
            failure = out / "samples" / f"{stem}.failed.json"
            try:
                derived = fut.result()
            except Exception as exc:  # one bad document never aborts the run
                failed += 1
                _write(failure, {
                    "task": LEKTOR.name, "doc": record["doc"], "split": record["split"],
                    "input_set": record["input_set"], "prompt_version": record["prompt_version"],
                    "model": record["model"], "effort": record["effort"],
                    "max_turns": record["max_turns"], "status": "failed",
                    "review": {"source": args.source, "model": model, "effort": effort},
                    "error_type": type(exc).__name__, "error": str(exc),
                    **structured.failure_fields(exc),
                    "traceback": "".join(traceback.format_exception(
                        type(exc), exc, exc.__traceback__)),
                })
                print(f"  {stem}: FAILED {type(exc).__name__}: {exc}")
                continue
            failure.unlink(missing_ok=True)
            _write(out / "samples" / f"{stem}.json", derived)
            if derived["status"] == "oversize":
                print(f"  {stem}: oversize")
            else:
                shifts = Counter(_shift(o) for o in derived["review"]["outcomes"])
                print(f"  {stem}: {dict(shifts)}, ${derived['review']['cost_usd'] or 0:.2f}")

    report.write_report(out, LEKTOR, case_set, tag, args.near, args.split, args.context, committee)
    manifest = load_manifest()
    before, _ = report.build(LEKTOR, cases, samples, manifest, near=args.near)
    reviewed = report.load_samples(out)
    after, _ = report.build(LEKTOR, cases, reviewed, manifest, near=args.near)
    comparison = compare(cases, before, after, reviewed)
    path = out / f"review-{report.report_name(case_set, args.split, args.context, committee)}.json"
    _write(path, {"source": args.source, "tag": tag, **comparison})
    _print(comparison, path)
    return 1 if failed else 0
