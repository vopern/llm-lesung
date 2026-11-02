"""Mechanical passage recall: did a finding land on a case's anchor?

Every anchored case points at a verbatim span of its pinned text, and every
finding carries a verbatim quote. Both are located in the same squashed text, so
"the run looked at the passage" is a position comparison — no model, no judge.
It measures location, never the defect, and bounds neither way: a ``hit`` whose
finding says something else about the passage is still a hit (run 2 has two),
and a finding that names the defect but quotes the Begründung is a ``miss``. Use
it as triage and as a regression signal between runs; the verdict on whether
the defect was found stays with the hand verdicts.

Per case:

``hit``         a finding's quote overlaps the anchor.
``near``        none overlaps, but one lies within ``NEAR_CHARS`` of it.
``miss``        the run has findings, none of them on or near the anchor.
``touched``     negative or inverse case: a finding sits on or near the passage
                of the forbidden claim — a candidate false positive to read,
                not a counted one. A repaired case (kind ``behoben``) is a
                positive scored on a run that read the Beschlussempfehlung
                which repaired it; ``touched`` there means the run re-reported
                a repaired defect, and ``category_match`` says whether the
                finding's category is the defect's.
``clear``       negative, inverse or repaired case: nothing on or near that passage.
``fired``       unanchored negative whose draft offers nothing to find
                (``quiet_negatives``): the run reported something anyway.
``quiet``       the same, and the run reported nothing.
``unanchored``  the case has no anchor, so nothing can be located.
``not_run``     no run covers the document.

The stored Lektor analyses are scored here, against the pinned texts rather
than whatever the pipeline read, so a quote from a different revision shows up
as ``unlocated``. A case whose repairing Beschlussempfehlung the stored analysis
read is scored as repaired. Eval harness runs are scored by ``eval.harness report``:

    uv run python -m eval.testset score db
"""

import argparse
import json
import sqlite3
from collections import Counter
from pathlib import Path

from backend import db
from eval.quotecheck import longest_run, squash

from . import config
from .lint import FILES, TEXTS, anchor_file, documents, load, load_manifest

POSITIVE = ["hit", "near", "miss", "unanchored", "not_run"]
NEGATIVE = ["touched", "clear", "fired", "quiet", "unanchored", "not_run"]
# A positive case scored on a run that read the Beschlussempfehlung repairing it.
REPAIRED = "behoben"

Span = tuple[int, int]


def occurrences(needle: str, haystack: str) -> list[Span]:
    """Every ``(start, end)`` of ``needle`` in ``haystack``, overlaps included."""
    spans, at = [], haystack.find(needle)
    while needle and at >= 0:
        spans.append((at, at + len(needle)))
        at = haystack.find(needle, at + 1)
    return spans


def locate(quote: str | None, squashed: str) -> list[Span]:
    """Where a quote sits in the squashed text; ``[]`` when it cannot be placed.

    A quote that is not verbatim is placed by its longest grounded run, if that
    run reaches clause length (``config.MIN_PARTIAL_CHARS``), the cut that tells a
    spliced quote from an invented one.
    """
    needle = squash(quote or "")
    if not needle:
        return []
    spans = occurrences(needle, squashed)
    if spans:
        return spans
    start, length = longest_run(needle, squashed)
    if length < config.MIN_PARTIAL_CHARS:
        return []
    return occurrences(needle[start:start + length], squashed)


def distance(a: Span, b: Span) -> int:
    """Squashed characters between two spans; negative when they overlap."""
    return max(b[0] - a[1], a[0] - b[1])


def score_case(case: dict, findings: list[dict], squashed: str,
               near: int = config.NEAR_CHARS, quiet_negatives: bool = False) -> dict:
    """The verdict for one case against the findings of one run on its document.

    ``quiet_negatives``: an unanchored ``negativ`` case means the draft offers
    nothing to find at all, so any finding is ``fired``. True for the exploit task;
    a Lektor negative forbids one specific claim, which no position can check.
    """
    row = {k: case[k] for k in ("id", "kind", "split", "requires_context",
                                "expected_category")}
    positive = case["kind"] == "positiv"
    row |= {"verdict": "unanchored", "category_match": None, "distance": None,
            "matched": [], "unlocated": 0}

    placed = []
    for finding in findings:
        spans = locate(finding["quote"], squashed)
        if spans:
            placed.append((finding, spans))
        else:
            row["unlocated"] += 1
    if case["anchor"] is None:
        if quiet_negatives and case["kind"] == "negativ":
            row["verdict"] = "fired" if findings else "quiet"
        return row

    anchors = occurrences(squash(case["anchor"]), squashed)
    scored = sorted(((min(distance(a, s) for a in anchors for s in spans), finding)
                     for finding, spans in placed if anchors), key=lambda pair: pair[0])
    close = [(d, f) for d, f in scored if d <= near]
    if not close:
        row["verdict"] = "miss" if positive else "clear"
        row["distance"] = scored[0][0] if scored else None
        return row

    best = close[0][0]
    level = [f for d, f in close if (d < 0) == (best < 0)]
    row["verdict"] = ("hit" if best < 0 else "near") if positive else "touched"
    row["distance"] = best
    # ``index`` (position in the run's findings) is kept when the caller passes it.
    row["matched"] = [{k: f[k] for k in ("index", "category", "title") if k in f}
                      for f in level]
    if case["expected_category"] is not None:
        row["category_match"] = any(f["category"] == case["expected_category"] for f in level)
    return row


def score(cases: list[dict], runs: dict[tuple[str, str], list[dict]],
          texts: Path = TEXTS, near: int = config.NEAR_CHARS,
          manifest: dict[str, dict] | None = None) -> list[dict]:
    """One row per case per run; ``runs`` maps ``(suite, doc)`` to its runs.

    A run's optional ``beschlussempfehlungen`` names the ones it read: a case
    whose ``repaired_by`` is among them is scored as repaired (``behoben``); a
    case whose ``introduced_by`` is among them is scored against that text, and
    is left out of a run that did not read it (the defect is not in its input).
    """
    rows = []
    for (suite, file), group in documents(cases).items():
        doc_runs = runs.get((suite, group[0]["doc"]), [])
        if not doc_runs:
            rows += [{"id": c["id"], "kind": c["kind"], "split": c["split"],
                      "requires_context": c["requires_context"],
                      "expected_category": c["expected_category"],
                      "verdict": "not_run", "run": None} for c in group]
            continue
        squashed = squash((texts / file).read_text(encoding="utf-8"))
        for run in doc_runs:
            read = set(run.get("beschlussempfehlungen", ()))
            for c in group:
                text = squashed
                if c.get("introduced_by") is not None:
                    if manifest is None or c["introduced_by"] not in read:
                        continue
                    text = squash((texts / anchor_file(c, manifest)).read_text(encoding="utf-8"))
                case = c | {"kind": REPAIRED} if c.get("repaired_by") in read else c
                rows.append(score_case(case, run["findings"], text, near) | {"run": run["label"]})
    return rows


def repaired_summary(rows: list[dict]) -> dict:
    """Repaired cases: how many the run left alone.

    ``precision`` counts every ``touched`` as a re-report; ``precision_category``
    only those whose finding has the defect's category.
    """
    counts = Counter(r["verdict"] for r in rows)
    same = sum(r["verdict"] == "touched" and bool(r.get("category_match")) for r in rows)
    scorable = counts["clear"] + counts["touched"]
    return {
        "counts": dict(counts),
        "touched_same_category": same,
        "scorable": scorable,
        "precision": round(counts["clear"] / scorable, 3) if scorable else None,
        "precision_category": round((scorable - same) / scorable, 3) if scorable else None,
    }


def summarize(rows: list[dict]) -> dict:
    """Verdict counts and recall per split, positives also by context; repaired
    cases get a ``behoben`` block of their own, also by context."""
    out: dict[str, dict] = {}
    for split in sorted({r["split"] for r in rows}):
        in_split = [r for r in rows if r["split"] == split]
        pos = [r for r in in_split if r["kind"] == "positiv"]
        repaired = [r for r in in_split if r["kind"] == REPAIRED]
        entry = {"negatives": dict(Counter(r["verdict"] for r in in_split
                                           if r["kind"] not in ("positiv", REPAIRED)))}
        if repaired:
            entry[REPAIRED] = {
                context: repaired_summary(subset) for context, subset in (
                    ("all", repaired),
                    ("none", [r for r in repaired if r["requires_context"] == "none"]),
                    ("context", [r for r in repaired if r["requires_context"] != "none"]))}
        for context, subset in (("all", pos),
                                ("none", [r for r in pos if r["requires_context"] == "none"]),
                                ("context", [r for r in pos if r["requires_context"] != "none"])):
            counts = Counter(r["verdict"] for r in subset)
            scorable = counts["hit"] + counts["near"] + counts["miss"]
            entry[context] = {
                "counts": dict(counts),
                "scorable": scorable,
                "strict": round(counts["hit"] / scorable, 3) if scorable else None,
                "lenient": round((counts["hit"] + counts["near"]) / scorable, 3)
                if scorable else None,
                "category_match": sum(bool(r.get("category_match")) for r in subset),
            }
        out[split] = entry
    return out


def db_runs(conn: sqlite3.Connection, docs: set[str]) -> dict[tuple[str, str], list[dict]]:
    """The current analysis of every Lektor document that has one, with the
    Beschlussempfehlungen it read."""
    runs: dict[tuple[str, str], list[dict]] = {}
    bills = conn.execute(
        "SELECT b.id, b.dokumentnummer, a.id AS analysis_id, a.prompt_version, a.model, "
        "a.analysis_documents FROM bills b JOIN analyses a ON a.id = b.analysis_id "
        "ORDER BY a.analyzed_at").fetchall()
    for bill in bills:
        if bill["dokumentnummer"] not in docs:
            continue
        findings = [dict(f) for f in conn.execute(
            "SELECT category, title, quote FROM findings WHERE analysis_id = ? ORDER BY id",
            (bill["analysis_id"],))]
        # Ordered by analysis time, so a re-analysed Drucksache keeps its latest.
        runs[("lektor", bill["dokumentnummer"])] = [{
            "label": bill["dokumentnummer"], "prompt_version": bill["prompt_version"],
            "model": bill["model"], "findings": findings,
            "beschlussempfehlungen": [d["dokumentnummer"]
                                      for d in json.loads(bill["analysis_documents"] or "[]")
                                      if d.get("typ") == "beschlussempfehlung"]}]
    return runs


def _pct(x: float | None) -> str:
    return "  –  " if x is None else f"{x:5.0%}"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.testset score",
        description="Passage recall against the anchors. Offline, free.",
    )
    parser.add_argument("source", choices=["db"])
    parser.add_argument("--near", type=int, default=config.NEAR_CHARS)
    args = parser.parse_args(argv)

    cases = [c for path in FILES["lektor"] for c in load(path)]
    conn = db.connect()
    db.init_db(conn)
    runs = db_runs(conn, {c["doc"] for c in cases})

    rows = score(cases, runs, near=args.near, manifest=load_manifest())
    summary = summarize(rows)
    versions = Counter(r["prompt_version"] for rs in runs.values() for r in rs)
    result = {"source": args.source, "near_chars": args.near, "prompt_versions": dict(versions),
              "summary": summary, "rows": rows}
    path = config.score_path(args.source)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"prompt versions: {dict(versions)}")
    for split, entry in summary.items():
        for context in ("all", "none", "context"):
            e = entry[context]
            counts = " ".join(f"{v}={e['counts'].get(v, 0)}" for v in POSITIVE)
            print(f"{split:8} positives {context:8} {counts}  strict {_pct(e['strict'])}"
                  f"  lenient {_pct(e['lenient'])}  category {e['category_match']}")
        counts = " ".join(f"{v}={entry['negatives'].get(v, 0)}" for v in NEGATIVE)
        print(f"{split:8} negatives          {counts}")
        for context in ("all", "none", "context"):
            e = entry.get(REPAIRED, {}).get(context)
            if e:
                counts = " ".join(f"{v}={e['counts'].get(v, 0)}" for v in ("clear", "touched"))
                print(f"{split:8} {REPAIRED:9} {context:8} {counts}  precision "
                      f"{_pct(e['precision'])}  same category {e['touched_same_category']}")
    print(f"-> {path}")
    return 0
