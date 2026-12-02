"""Run a pass — Lektor or red-team — over the documents of a case set.

By default a run reads the draft alone. ``--beschlussempfehlung`` (Lektor) adds
the document's pinned Beschlussempfehlungen after it, as the pipeline sends them;
a document without one is read alone, as the pipeline would. What the flag
measures depends on the case set (``report.load_cases``): on the committee-repair
set every case is a defect the Beschlussempfehlung repaired, which the run must
not report — the precision run, kept apart from that set's recall run, which
never reads the Beschlussempfehlung that is its answer key. On every other set it
is recall under the pipeline's input: repaired cases (if any) must stay
unreported, the others are scored as they are, and the cases a Beschlussempfehlung
introduced (``introduced_by``) apply only here.

``--context`` picks the cases that select documents and get scored: ``none``
(the default) the cases the draft alone settles, ``bestandsrecht`` the cases
that need the existing law, ``all`` every case. Those run without existing law
(the same samples as a ``none`` run) or, for ``bestandsrecht`` with ``--oracle``,
with the paragraphs pinned for the document fed after the draft and any
Beschlussempfehlungen (Lektor only; its own run directory).

``--retrieved`` (Lektor, not with ``--oracle``) feeds the existing law the
pipeline retrieves instead: ``bestandsrecht.provide`` selects, resolves and
fetches it for the pinned draft, and the global pipeline fits it into its
budget. It is
pipeline output, not test content: the selection is frozen per document under
``data/eval/bestandsrecht/<21-537>/`` and shared by every run, so runs on other
models or Lektor prompts read the same context, while a new selection prompt,
model or effort, or a changed resolver, gives a new one. The laws come from the
pinned archive of the document's ``gii_archiv`` day in ``inputs.yaml``
(``eval/testset/archive.py``): only the laws pinned for the day can resolve, their
texts as they read then. Live GII holds today's text, which for an enacted draft
already carries its own change, so a document without a day is fed no existing
law (decision ``keine``, reason ``no archive day``). Each sample lists what was
fed. It combines with every ``--context`` and with ``--beschlussempfehlung``.

Inputs come from the test set alone: the pinned draft text, the title, the
pinned paragraphs and Beschlussempfehlungen in ``eval/testset/inputs.yaml``,
built into ``BillInputs``. ``pipeline_selection.select`` picks the pipeline for
the task's pass and the pipeline's own function sends it — the code the pass
ships with — so the run measures the shipped prompt, model and input format
without reading or writing the database. A document the selection finds
``too_long`` (over ``global_analysis.MAX_INPUT_CHARS`` for the global pipeline
and the red team, over ``BATCHED_MAX_CHARS`` for the batched one) is not sent and
recorded as ``oversize``, as the pipeline skips it; for the global pipeline,
pinned paragraphs, sent whole, count toward the limit. ``--max-input-chars`` sets another
limit for a run (and names its directory ``…-max-<n>k``): the oversize rule and
the budget retrieved existing law may fill both follow it.

``--pipeline`` (``EVAL_PIPELINE``) picks the Lektor pipeline: ``auto`` follows the
production rule (``BATCHED_ANALYSIS``, ``BATCHED_MAX_CHARS``; documents over the
input limit are batched), ``global`` and ``batched`` force one (``…-pipeline-<name>``).
``--batched-above N`` (``EVAL_BATCHED_ABOVE``) is ``auto``'s threshold and turns
batched analysis on (``…-batched-above-<n>k``). The batched pipeline runs with the
``BATCH_*`` settings (``…-batch-<n>k-window-<n>k`` when not the default) and reads
the existing §§ unfitted — retrieved or pinned — each batch carrying those its
focus touches. Its batch calls are traced as ``traces/<21-90001>.batch-<key>.jsonl``,
the combining call as ``traces/<21-90001>.combining.jsonl``; its manifest and
diagram land in ``batches/<21-90001>.json|html``, also when a step fails.

One sample per document lands in ``data/eval/runs/<task>-<tag>/samples/``; the
calls' message streams in ``traces/``. A sample names its ``pipeline`` and lists
its ``calls``; ``cost_usd``, ``usage``, ``num_turns`` and ``seconds`` (model time)
sum over them. A batched sample adds ``batched``: the settings, each batch (chars,
existing §§ fed and dropped, findings, cost, error), the combination (withdrawn
ids with reasons, cut ones marked; the ranking with rubric and severity before and after;
unranked ids; the cap; cost) and the manifest's path. After the calls the run is
scored (``report.py``).

    uv run python -m eval.harness run --split dev --only 21/537,21/1493
    uv run python -m eval.harness run --task exploit --split dev
    uv run python -m eval.harness run --context bestandsrecht --oracle --split dev
    uv run python -m eval.harness run --context all --split dev
    uv run python -m eval.harness run --beschlussempfehlung --split dev
    uv run python -m eval.harness run --cases lektor --beschlussempfehlung --split dev
    uv run python -m eval.harness run --cases aenderungsbefehle --context bestandsrecht \
        --oracle --beschlussempfehlung --split dev
    uv run python -m eval.harness run --retrieved --context bestandsrecht --split dev
    uv run python -m eval.harness run --cases synthetic --context all --beschlussempfehlung \
        --retrieved --pipeline batched --split dev
"""

import argparse
import json
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, replace
from pathlib import Path

from backend import bestandsrecht
from backend import config as backend_config
from backend.analysis import batched_analysis, global_analysis, pipeline_selection, red_team
from backend.analysis.batched_analysis import BatchedSettings, combining
from backend.analysis.output import AnalysisOutput
from backend.bestandsrecht.resolve import Resolution
from backend.bill_inputs import BillInputs, ExistingSection
from backend.llm import structured
from backend.tracelog import TraceSet
from eval.testset import archive
from eval.testset.lint import TEXTS, load_manifest, sha256

from . import config, report, tasks
from .tasks import Task

# What a sample read: the Gesetzentwurf, then its Beschlussempfehlungen, then the
# pinned paragraphs; ``+abgerufen`` adds the retrieved existing law.
ENTWURF = "entwurf"
ORACLE = "entwurf+bestandsrecht"
BESCHLUSSEMPFEHLUNG = "entwurf+beschlussempfehlung"
ABGERUFEN = "+abgerufen"

# The reason a retrieved run records for a document it fed no existing law.
NO_ARCHIVE_DAY = "no archive day"

# ``(titel, text) -> Context``: the retrieval for one document.
Provide = Callable[[str, str], bestandsrecht.Context]


def input_set(oracle: bool = False, committee: bool = False, retrieved: bool = False) -> str:
    """``entwurf[+beschlussempfehlung][+bestandsrecht][+abgerufen]``."""
    base = BESCHLUSSEMPFEHLUNG if committee else ENTWURF
    return base + ("+bestandsrecht" if oracle else "") + (ABGERUFEN if retrieved else "")


def stem(document: dict) -> str:
    """``21-537`` for Drucksache 21/537, wherever its text file lies."""
    return document["doc"].replace("/", "-")


def sample_path(out: Path, document: dict) -> Path:
    return out / "samples" / f"{stem(document)}.json"


def failure_path(out: Path, document: dict) -> Path:
    return out / "samples" / f"{stem(document)}.failed.json"


def trace_path(out: Path, document: dict) -> Path:
    return out / "traces" / f"{stem(document)}.jsonl"


def manifest_path(out: Path, document: dict) -> Path:
    """``batches/<21-90001>.json``: a batched sample's manifest (its diagram beside it)."""
    return out / "batches" / f"{stem(document)}.json"


def selection_settings(max_input_chars: int, pipeline: str = "auto",
                       batched_above: int | None = None) -> pipeline_selection.Settings:
    """The pipeline selection of a run: ``auto`` the production rule, with
    ``batched_above`` as its threshold (which turns batched analysis on)."""
    return pipeline_selection.Settings(
        max_input_chars=max_input_chars, mode=pipeline,
        batched=batched_above is not None or backend_config.BATCHED_ANALYSIS,
        batched_above=batched_above, batched_max=backend_config.BATCHED_MAX_CHARS)


def call_totals(calls: list[dict]) -> dict:
    """The fields of ``structured.record_fields`` summed over a pipeline's calls:
    cost, usage (its counts), turns and tool calls; the rescues named."""
    def total(key: str):
        values = [c[key] for c in calls if c.get(key) is not None]
        return sum(values) if values else None
    usage: dict[str, int] = {}
    for c in calls:
        for k, v in (c.get("usage") or {}).items():
            if isinstance(v, int) and not isinstance(v, bool):
                usage[k] = usage.get(k, 0) + v
    rescued = sorted({c["rescued_by"] for c in calls if c.get("rescued_by")})
    return {"num_turns": total("num_turns"), "session_id": None,
            "cost_usd": round(total("cost_usd"), 6) if total("cost_usd") is not None else None,
            "usage": usage or None, "tool_calls": total("tool_calls") or 0,
            "rescued_by": ", ".join(rescued) or None, "rescue_session_id": None,
            "rescue_cost_usd": total("rescue_cost_usd")}


def batched_record(manifest: dict, settings: dict | None, path: str | None) -> dict:
    """A batched sample's ``batched`` field from its manifest."""
    combination = manifest.get("combination") or {}
    return {
        "version": manifest.get("batched_version"),
        "settings": settings,
        "batches": [{"key": b["key"], "chars": b["chars"],
                     "existing_fed": b.get("existing_fed", []),
                     "existing_dropped": b.get("existing_dropped", []),
                     "findings": len((b.get("outcome") or {}).get("findings", [])),
                     "cost_usd": (b.get("outcome") or {}).get("cost_usd"),
                     "error": (b.get("outcome") or {}).get("error")}
                    for b in manifest["batches"]],
        "combination": {"withdrawn": [{"id": w["id"], "reason": w["reason"]}
                                      | ({"cut": True} if w.get("cut") else {})
                                      for w in combination.get("withdrawn", [])],
                        "ranking": [{k: r[k] for k in ("id", "rank", "rubric_before", "rubric",
                                                       "severity_before", "severity", "kept")
                                     if k in r}
                                    for r in combination.get("ranking", [])],
                        "unranked": combination.get("unranked", []),
                        "max_findings": combination.get("max_findings"),
                        "min_share": combination.get("min_share"),
                        "limit": combination.get("limit"),
                        "findings_in": combination.get("findings_in"),
                        "findings_out": combination.get("findings_out"),
                        "cost_usd": combination.get("cost_usd")},
        "manifest": path,
    }


def batched_calls(manifest: dict) -> list[dict]:
    """The batch calls of a manifest as ``CallRecord`` dicts."""
    return [{"kind": "batch", "key": b["key"], "model": manifest.get("model"),
             "effort": manifest.get("effort"), "usage": o.get("usage"),
             "cost_usd": o.get("cost_usd"), "seconds": o.get("seconds"),
             "session_id": o.get("session_id"), "rescued_by": o.get("rescued_by")}
            for b in manifest["batches"] if (o := b.get("outcome"))]


def _existing_summary(manifest: dict, result: AnalysisOutput, inputs: BillInputs) -> dict:
    """What the batches carried of the existing §§, in the shape of a ``Fit`` summary."""
    existing = manifest.get("existing", [])
    fed = [e["id"] for e in existing if e["fed_in"]]
    return {"decision": "per_batch" if existing else "keine", "budget": None,
            "chars_all": sum(len(s.text) for s in inputs.existing or ()),
            "chars_geaendert": sum(len(s.text) for s in inputs.existing or ()
                                   if s.rolle == "geaendert"),
            "chars_fed": sum(len(b.text) for b in result.existing),
            "fed_count": len(fed), "left_out_count": len(existing) - len(fed),
            "dropped_somewhere": sum(1 for e in existing if e["dropped_in"])}


def retrieval(out: Path, document: dict, day: archive.Day | None) -> Provide:
    """The pipeline's retrieval for ``document`` against its archive ``day``: the
    selection frozen in ``config.RETRIEVED_DIR`` across runs, logged to
    ``bestandsrecht/<21-537>.json``, the selection call traced beside the
    Lektor's, the laws resolved and read from that day alone, every run. Without
    a day, ``no_context``."""
    if day is None:
        return no_context

    def provide(titel: str, text: str) -> bestandsrecht.Context:
        return bestandsrecht.provide(
            titel, text, freeze_dir=config.RETRIEVED_DIR / stem(document),
            log=log_path(out, document),
            trace=out / "traces" / f"{stem(document)}.select.jsonl",
            entries=day.entries, load_law=day.load_law,
            no_candidate=archive.NOT_IN_ARCHIVE, freeze_texts=False)
    return provide


def log_path(out: Path, document: dict) -> Path:
    """``bestandsrecht/<21-537>.json``: what the retrieval selected, fetched and fed."""
    return out / "bestandsrecht" / f"{stem(document)}.json"


def no_context(titel: str, text: str) -> bestandsrecht.Context:
    """The retrieval of a document without an archive day: no selection, no law."""
    return bestandsrecht.Context(bestandsrecht.Selected([], [], {}),
                                 Resolution([], [], {}), [])


def archive_days(documents: list[dict]) -> dict[str, archive.Day]:
    """The archive day of every document that has one, each day parsed once."""
    days = {d["gii_archiv"] for d in documents if d.get("gii_archiv")}
    manifest = archive.load_manifest() if days else {}
    return {day: archive.load(day, manifest) for day in sorted(days)}


def select(cases: list[dict], manifest: dict[str, dict], split: str,
           only: set[str] | None, oracle: bool = False,
           committee: bool = False) -> list[dict]:
    """The documents to run, in case order, each with its manifest inputs.

    ``only`` holds Drucksachen or case ids. With ``oracle`` each document also
    carries its pinned paragraphs under ``bestandsrecht`` and, under ``rollen``,
    whether its cases name each as amended (else cited); with ``committee`` its
    pinned Beschlussempfehlungen under ``beschlussempfehlungen``.
    """
    documents: dict[str, dict] = {}
    for case in cases:
        doc = case["doc"]
        if split != "all" and case["split"] != split:
            continue
        if only is not None and doc not in only and case["id"] not in only:
            continue
        entry = manifest[doc]
        document = documents.setdefault(doc, {"doc": doc, "split": case["split"],
                                              "titel": entry["titel"], **entry["gesetzentwurf"]})
        if entry.get("gii_archiv"):
            document["gii_archiv"] = str(entry["gii_archiv"])
        if oracle:
            document["bestandsrecht"] = entry.get("bestandsrecht", [])
            rollen = document.setdefault("rollen", {})
            for needed in case.get("bestandsrecht") or []:
                if rollen.get(needed["id"]) != "geaendert":
                    rollen[needed["id"]] = ("geaendert" if needed["rolle"] == "geaendert"
                                            else "verwiesen")
        if committee:
            document["beschlussempfehlungen"] = entry.get("beschlussempfehlungen", [])
    return list(documents.values())


def read_pinned(file: str, digest: str) -> str:
    path = TEXTS / file
    if sha256(path) != digest:
        raise SystemExit(f"{file}: sha256 mismatch — run make eval-lint")
    return path.read_text(encoding="utf-8")


def pinned_sections(document: dict,
                    excerpts: list[tuple[dict, str]]) -> tuple[ExistingSection, ...]:
    """The pinned paragraphs as existing §§, read as they stand and dated by their
    Fassung; their law is cited by its abbreviation (which batched analysis links
    the draft's citations by)."""
    rollen = document.get("rollen", {})
    return tuple(ExistingSection(ex["id"], ex["gesetz"], ex["paragraph"], "", str(ex["fassung"]),
                                 None, text, rollen.get(ex["id"], "verwiesen"), (ex["gesetz"],),
                                 (), ex["sha256"], pinned=True)
                 for ex, text in excerpts)


def run_one(task: Task, document: dict, text: str, model: str, tag: str,
            trace: Path | None = None, effort: str | None = None,
            max_turns: int | None = None,
            excerpts: list[tuple[dict, str]] | None = None,
            committee: list[tuple[dict, str]] | None = None,
            provide: Provide | None = None, archived: dict | None = None,
            max_input_chars: int | None = None, fit_log: Path | None = None,
            settings: pipeline_selection.Settings | None = None,
            batched: BatchedSettings | None = None, manifest: Path | None = None) -> dict:
    """One run of the task's pass on one document. Returns the sample record.

    ``excerpts`` are the document's pinned paragraphs with their text; given (even
    empty), the sample counts as an oracle run. ``committee`` are its pinned
    Beschlussempfehlungen with their text, sent as the pipeline sends them; the
    input set names them only when there are any.
    ``provide`` retrieves the existing law, which the global pipeline fits into
    the characters the documents leave, as in the pipeline; the sample lists what
    was fed under ``inputs`` and the decision under ``bestandsrecht``, with the
    archive day it read (``archived``: datum and commit), or the reason
    ``no archive day`` when it is ``no_context``; ``fit_log``, the log ``provide``
    wrote, gets the fit. ``max_input_chars`` is the
    input limit (the pipeline's by default): over it the sample is ``oversize``,
    and retrieved existing law gets what the documents leave of it. ``pipeline``
    names what ``pipeline_selection`` picked under ``settings`` (default: the
    global pipeline within ``max_input_chars``); ``too_long`` is ``oversize``.
    The batched pipeline runs with ``batched`` (default: the ``BATCH_*``
    settings), reads the existing §§ unfitted and writes its manifest to
    ``manifest`` after every step; it raises ``BatchedAnalysisFailed`` naming
    the failed step.
    """
    max_input_chars = max_input_chars or global_analysis.MAX_INPUT_CHARS
    max_turns = max_turns or task.max_turns
    oracle = excerpts is not None
    excerpts = excerpts or []
    committee = committee or []
    record = {
        "task": task.name,
        "doc": document["doc"],
        "titel": document["titel"],
        "split": document["split"],
        "input_set": input_set(oracle, bool(committee), provide is not None),
        "inputs": [{"typ": "gesetzentwurf", "doc": document["doc"],
                    "file": document["file"], "sha256": document["sha256"],
                    "chars": len(text)}]
        + [{"typ": "beschlussempfehlung", "doc": pin["doc"], "file": pin["file"],
            "sha256": pin["sha256"], "chars": len(be_text)} for pin, be_text in committee]
        + [{"typ": "bestandsrecht", "id": ex["id"], "gesetz": ex["gesetz"], "paragraph": ex["paragraph"],
            "fassung": str(ex["fassung"]), "file": ex["file"], "sha256": ex["sha256"],
            "chars": len(paragraph_text)} for ex, paragraph_text in excerpts],
        "prompt_version": task.prompt_version,
        "model": model,
        "effort": effort,
        "max_turns": max_turns,
        "max_input_chars": max_input_chars,
    }
    inputs = BillInputs(document["titel"], document["doc"], text,
                        tuple((pin["doc"], be_text) for pin, be_text in committee),
                        pinned_sections(document, excerpts) if oracle else None)
    settings = settings or pipeline_selection.Settings(max_input_chars=max_input_chars)
    pipeline = pipeline_selection.select(inputs, task.pass_, settings)
    if pipeline != "batched" and sum(i["chars"] for i in record["inputs"]) > max_input_chars:
        pipeline = "too_long"  # the pinned paragraphs are test content, sent whole
    record["pipeline"] = pipeline
    if pipeline == "too_long":
        return record | {"status": "oversize"}

    retrieved = None
    if provide is not None:
        retrieved = provide(document["titel"], text)
        inputs = replace(inputs, existing=tuple(retrieved.existing_sections()))
    base = {k: record[k] for k in ("task", "doc", "input_set", "prompt_version",
                                   "model", "effort", "max_turns")}

    def header(fitted: global_analysis.Fitted | None) -> dict:
        if retrieved is None:
            return base | {"tag": tag}
        record["inputs"] += [{"typ": "bestandsrecht", "id": d["document_id"],
                              "gesetz": d["gesetz"], "paragraph": d["dokumentnummer"],
                              "rolle": d["rolle"], "sha256": d["pdf_hash"],
                              "chars": d["text_chars"]}
                             for d in (b.document() for b in fitted.fed)]
        record["bestandsrecht"] = fitted.fit.summary() | retrieved.summary()
        if archived is not None:
            record["bestandsrecht"]["archiv"] = archived
        if provide is no_context:
            record["bestandsrecht"]["reason"] = NO_ARCHIVE_DAY
        if fit_log is not None:
            bestandsrecht.log_fit(fit_log, asdict(fitted.fit))
        return base | {"inputs": record["inputs"], "bestandsrecht": record["bestandsrecht"],
                       "tag": tag}

    traces = TraceSet(trace.parent if trace is not None else None,
                      trace.stem if trace is not None else stem(document))
    if pipeline == "batched":
        return record | _run_batched(task, record, inputs, traces, base | {"tag": tag},
                                     model, effort, batched or config.batched_settings(),
                                     manifest, retrieved, archived, provide is no_context,
                                     fit_log)
    started = time.time()
    if pipeline == "red_team":
        result = red_team.analyse(inputs, traces=traces, header=header(None), model=model,
                                  effort=effort, max_turns=max_turns)
    else:
        result = global_analysis.analyse(inputs, traces=traces, header=header, model=model,
                                         effort=effort, max_turns=max_turns,
                                         max_input_chars=max_input_chars)
    analysis = result.analysis.model_dump()
    (call,) = result.calls
    return record | {
        "status": "ok",
        "seconds": round(time.time() - started, 1),
        **call.run_fields(),
        "calls": [asdict(call)],
        "risk": task.risk(analysis),
        "analysis": analysis,
    }


def _run_batched(task: Task, record: dict, inputs: BillInputs, traces: TraceSet, header: dict,
                 model: str, effort: str | None, settings: BatchedSettings,
                 manifest: Path | None, retrieved: bestandsrecht.Context | None,
                 archived: dict | None, no_day: bool, fit_log: Path | None) -> dict:
    """The batched pipeline on ``inputs``: the sample's fields after ``record``'s."""
    name = f"{manifest.parent.name}/{manifest.name}" if manifest is not None else None
    if retrieved is not None:
        record["bestandsrecht"] = retrieved.summary()
        if archived is not None:
            record["bestandsrecht"]["archiv"] = archived
        if no_day:
            record["bestandsrecht"]["reason"] = NO_ARCHIVE_DAY
        header = header | {"bestandsrecht": record["bestandsrecht"]}

    def on_manifest(m: dict) -> None:
        if manifest is not None:
            batched_analysis.write_manifest(manifest, m)

    result = batched_analysis.analyse(inputs, settings=settings, traces=traces,
                                      header=header | {"inputs": record["inputs"],
                                                       "manifest": name},
                                      model=model, effort=effort, on_manifest=on_manifest)
    if retrieved is not None:
        record["inputs"] += [{"typ": "bestandsrecht", "id": d["document_id"],
                              "gesetz": d["gesetz"], "paragraph": d["dokumentnummer"],
                              "rolle": d["rolle"], "sha256": d["pdf_hash"],
                              "chars": d["text_chars"]}
                             for d in (b.document() for b in result.existing)]
        fit = _existing_summary(result.record, result, inputs)
        record["bestandsrecht"] = fit | record["bestandsrecht"]
        if fit_log is not None:
            existing = result.record.get("existing", [])
            bestandsrecht.log_fit(fit_log, fit | {
                "fed": [e["id"] for e in existing if e["fed_in"]],
                "left_out": [e["id"] for e in existing if not e["fed_in"]]})
    analysis = result.analysis.model_dump()
    calls = [asdict(c) for c in result.calls]
    return ({"bestandsrecht": record["bestandsrecht"]} if retrieved is not None else {}) | {
        "inputs": record["inputs"],
        "status": "ok",
        **call_totals(calls),
        "seconds": round(sum(c["seconds"] or 0 for c in calls), 1),
        "calls": calls,
        "batched": batched_record(result.record, asdict(settings), name),
        "risk": task.risk(analysis),
        "analysis": analysis,
    }


def failure_phase(exc: BaseException, out: Path, document: dict) -> dict:
    """A failed batched step's ``phase``, the manifest written so far and each
    failed call's session and attempts."""
    if not isinstance(exc, batched_analysis.BatchedAnalysisFailed):
        return {}
    path = manifest_path(out, document)
    return {"pipeline": "batched", "phase": exc.phase,
            "manifest": f"{path.parent.name}/{path.name}" if path.exists() else None,
            "calls": getattr(exc, "calls", None)}


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.harness run",
        description="Run the Lektor or the red-team pass on the test set. "
        "Every document is a paid Claude call.",
    )
    parser.add_argument("--task", choices=sorted(tasks.TASKS), default="lektor")
    parser.add_argument("--cases", choices=report.ALL_CASE_SETS,
                        help="which case file of the task; defaults to its first")
    parser.add_argument("--split", choices=["dev", "test", "all"], default="all")
    parser.add_argument("--only", help="comma-separated Drucksachen or case ids, "
                        "e.g. 21/537,R-C1")
    parser.add_argument("--model", help="defaults to the task's shipped model")
    parser.add_argument("--effort", choices=config.EFFORTS,
                        help="reasoning effort; defaults to the task's shipped effort")
    parser.add_argument("--max-turns", type=int, metavar="N",
                        help="model responses per call")
    parser.add_argument("--max-input-chars", type=int, metavar="N",
                        help="input limit instead of the pipeline's "
                        f"{global_analysis.MAX_INPUT_CHARS:,} characters (names the run directory)")
    parser.add_argument("--tag", help="run directory name; defaults to "
                        "<prompt version>-<model>[-effort-<level>][-turns-<n>]")
    parser.add_argument("--force", action="store_true",
                        help="re-run documents that already have a sample")
    parser.add_argument("--concurrency", type=int, default=config.CONCURRENCY)
    parser.add_argument("--dry-run", action="store_true",
                        help="list what would run, make no calls")
    parser.add_argument("--context", choices=report.CONTEXTS, default="none",
                        help="run and score the cases that require this context")
    parser.add_argument("--oracle", action="store_true",
                        help="feed the pinned Bestandsrecht after the draft "
                        "(Lektor, --context bestandsrecht)")
    parser.add_argument("--beschlussempfehlung", action="store_true",
                        help="feed the pinned Beschlussempfehlungen after the draft, as the "
                        "pipeline does; every case with repaired_by is then a defect that "
                        "must not be reported, the cases with introduced_by apply (Lektor)")
    parser.add_argument("--retrieved", action="store_true",
                        help="feed the existing law the pipeline retrieves (selection, the "
                        "draft's archive day) "
                        "after the draft and any Beschlussempfehlungen (Lektor, not with "
                        "--oracle; one cheap selection call per document not yet frozen)")
    config.add_pipeline_arguments(parser)
    args = parser.parse_args(argv)
    if args.oracle and (args.task != "lektor" or args.context != "bestandsrecht"):
        parser.error("--oracle needs --task lektor and --context bestandsrecht")
    if args.beschlussempfehlung and args.task != "lektor":
        parser.error("--beschlussempfehlung needs --task lektor")
    if args.retrieved and (args.task != "lektor" or args.oracle):
        parser.error("--retrieved needs --task lektor, without --oracle")
    config.check_pipeline_arguments(parser, args)
    inputs = input_set(args.oracle, args.beschlussempfehlung, args.retrieved)

    task = tasks.get(args.task)
    case_set = report.case_set(task, args.cases)
    model = args.model or task.model
    effort = args.effort or task.effort
    max_turns = args.max_turns or task.max_turns
    limit = args.max_input_chars or global_analysis.MAX_INPUT_CHARS
    batched = config.batched_settings()
    settings = selection_settings(limit, args.pipeline, args.batched_above)
    tag = args.tag or config.default_tag(task, model, effort, max_turns, oracle=args.oracle,
                                         committee=args.beschlussempfehlung,
                                         retrieved=args.retrieved,
                                         max_input_chars=None if limit == global_analysis.MAX_INPUT_CHARS
                                         else limit, **config.pipeline_tag(task, args, batched))
    out = config.run_dir(task.name, tag)
    cases = report.load_cases(task, case_set, args.context, committee=args.beschlussempfehlung)
    only = set(args.only.split(",")) if args.only else None
    documents = select(cases, load_manifest(), args.split, only, oracle=args.oracle,
                       committee=args.beschlussempfehlung)
    if args.beschlussempfehlung:
        without = [d["doc"] for d in documents if not d["beschlussempfehlungen"]]
        if without:
            print("no Beschlussempfehlung pinned, the draft alone: " + ", ".join(without))
    if not documents:
        print("no documents selected")
        return 1

    jobs = [d for d in documents if args.force or not sample_path(out, d).exists()]
    print(f"task={task.name} tag={tag} model={model} effort={effort} "
          f"max_turns={max_turns} prompt={task.prompt_version} "
          f"cases={case_set} context={args.context} "
          f"split={args.split} "
          f"input={inputs} pipeline={args.pipeline}"
          + (f" batched_above={args.batched_above}" if args.batched_above else "")
          + (f" batched={batched.version} batch={batched.batch_chars} "
             f"window={batched.window_tokens} out={batched.max_output_tokens}"
             if task.pass_ == "lektor" and args.pipeline != "global" else "")
          + f" -> {out}")
    if not jobs:
        print(f"nothing to run — all {len(documents)} documents have samples "
              "(use --force to re-run)")
    else:
        print(f"running {len(jobs)}: " + ", ".join(d["doc"] for d in jobs))
    if args.dry_run:
        return 0

    texts = {d["doc"]: read_pinned(d["file"], d["sha256"]) for d in documents}
    excerpts = {d["doc"]: [(ex, read_pinned(ex["file"], ex["sha256"]))
                           for ex in d["bestandsrecht"]]
                for d in documents if "bestandsrecht" in d}
    committee = {d["doc"]: [(pin, read_pinned(pin["file"], pin["sha256"]))
                            for pin in d["beschlussempfehlungen"]]
                 for d in documents if "beschlussempfehlungen" in d}
    days = archive_days(jobs) if args.retrieved else {}
    if args.retrieved:
        without = [d["doc"] for d in jobs if not d.get("gii_archiv")]
        if without:
            print(f"{NO_ARCHIVE_DAY}, no existing law fed: " + ", ".join(without))

    failed = 0
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = {pool.submit(run_one, task, d, texts[d["doc"]], model, tag,
                               trace_path(out, d), effort, max_turns,
                               excerpts.get(d["doc"]), committee.get(d["doc"]),
                               retrieval(out, d, days.get(d.get("gii_archiv")))
                               if args.retrieved else None,
                               days[d["gii_archiv"]].meta() if d.get("gii_archiv") in days
                               else None, limit,
                               log_path(out, d) if d.get("gii_archiv") in days else None,
                               settings, batched, manifest_path(out, d)): d
                   for d in jobs}
        for fut in as_completed(futures):
            d = futures[fut]
            label = stem(d)
            try:
                record = fut.result()
            except Exception as exc:  # one bad document never aborts the run
                failed += 1
                _write(failure_path(out, d), {
                    "task": task.name, "doc": d["doc"], "split": d["split"],
                    "input_set": inputs, "prompt_version": task.prompt_version,
                    "model": model, "effort": effort,
                    "max_turns": max_turns, "status": "failed",
                    "error_type": type(exc).__name__, "error": str(exc),
                    **structured.failure_fields(exc),
                    **failure_phase(exc, out, d),
                    "traceback": "".join(traceback.format_exception(
                        type(exc), exc, exc.__traceback__)),
                })
                print(f"  {label}: FAILED {type(exc).__name__}: {exc}")
                continue
            failure_path(out, d).unlink(missing_ok=True)
            _write(sample_path(out, d), record)
            if record["status"] == "oversize":
                print(f"  {label}: oversize "
                      f"({sum(i['chars'] for i in record['inputs'])} chars)")
            else:
                recovered = (f", rescued ({record['rescued_by']})"
                             if record["rescued_by"] else "")
                fit = record.get("bestandsrecht")
                fed = (f", Bestandsrecht {fit['decision']} ({fit['fed_count']} fed, "
                       f"{fit['left_out_count']} left out)" if fit else "")
                findings = len(task.findings(record["analysis"]))
                if record["pipeline"] == "batched":
                    b = record["batched"]
                    print(f"  {label}: batched, {len(b['batches'])} batches, "
                          f"{combining.describe(b['combination'])}, "
                          f"${record['cost_usd'] or 0:.2f}{recovered}{fed}")
                else:
                    print(f"  {label}: {findings} findings, "
                          f"{record['num_turns']} turns, ${record['cost_usd'] or 0:.2f}"
                          f"{recovered}{fed}")

    if jobs:
        print(f"\nwrote {len(jobs) - failed}/{len(jobs)} samples")
    report.write_report(out, task, case_set, tag, split=args.split, context=args.context,
                        committee=args.beschlussempfehlung)
    return 1 if failed else 0
