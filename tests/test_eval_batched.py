"""The harness on the batched pipeline (offline, no Claude): pipeline routing and run
names, the batched sample, ``batches``, ``combine --from`` on a stored run and on a
research run, and the comparison before and after combining.

``structured.run`` is replaced by a fake that answers one finding per batch and
the combining call as given, each call costing 0.25."""

import asyncio
import hashlib
import json
from types import SimpleNamespace

import pytest

from backend import bestandsrecht, config as backend_config
from backend.analysis import pipeline_selection
from backend.analysis.batched_analysis import BatchedSettings, BatchFailed
from backend.analysis.batched_analysis.batch_preparation.batch_manifest import _entry
from backend.analysis.batched_analysis.combining import Combination, Withdrawal
from backend.analysis.schema import BillAnalysis, Finding
from backend.bill_inputs import BillInputs
from backend.llm import structured
from tests.rubrics import RUBRIC
from eval.harness import batches, combine, config, report, run, tasks
from tests import batched_fixtures as fx
from tests.test_eval_harness import _document, _fake_query, _finding as _finding_dict
from tests.test_testset_export_score import TEXT, _doc

LEKTOR = tasks.get("lektor")
TITEL = "Entwurf eines Gesetzes zur Änderung des Beispielgesetzes"
COST = 0.25
SETTINGS = BatchedSettings.from_config(batch_chars=600, window_tokens=20_000, concurrency=4)
KEYS = ["art1", "art2", "E-allgemein1", "BE9998-1", "BE9998-2"]
# A passage of each batch, quoted by its finding.
QUOTES = {"art1": "die Angabe „30 Tage“ durch die Angabe „60 Tage“ ersetzt",
          "art2": "Dieses Gesetz tritt am Tag nach der Verkündung in Kraft.",
          "E-allgemein1": "Das Beispielgesetz (BspG) soll geändert werden.",
          "BE9998-1": "Annahme in geänderter Fassung.",
          "BE9998-2": "Der Gesetzentwurf wurde überwiesen."}


def _finding(key: str) -> Finding:
    return Finding(rubric=RUBRIC["mittel"], category="referenz", title=f"Befund {key}",
                   description=f"Beschreibung {key}.", quote=QUOTES[key])


def _key(message: str) -> str:
    return next(k for k, q in QUOTES.items() if q in message)


class FakeRun:
    """``structured.run``: one finding per batch, the combining answer as given."""

    def __init__(self, withdrawn=()):
        self.withdrawn = list(withdrawn)
        self.messages: dict[str, str] = {}
        self.combining_message = None

    async def __call__(self, message, options, model, schema, on_message=None):
        result = SimpleNamespace(num_turns=1, session_id="s", total_cost_usd=COST,
                                 usage={"input_tokens": 100, "output_tokens": 10})
        if on_message is not None:
            on_message(SimpleNamespace(content="stream"))
        if model is Combination:
            self.combining_message = message
            answer = Combination(withdrawn=[Withdrawal(id=i, reason=f"Grund {i}")
                                            for i in self.withdrawn], summary="Gesamt.")
            return structured.StructuredRun(answer, result, [], None, None)
        key = _key(message)
        self.messages[key] = message
        await asyncio.sleep(0)
        return structured.StructuredRun(BillAnalysis(summary=f"Teil {key}.",
                                                     findings=[_finding(key)]),
                                        result, [], None, None)


@pytest.fixture()
def fake(monkeypatch):
    def install(**kwargs) -> FakeRun:
        f = FakeRun(**kwargs)
        monkeypatch.setattr(structured, "run", f)
        return f
    return install


def _pins(tmp_path, monkeypatch):
    """The fixture draft and Bempf pinned under ``tmp_path``, as ``run`` reads them."""
    monkeypatch.setattr(run, "TEXTS", tmp_path)
    out = {}
    for name, text in (("21-9999.txt", fx.DRAFT), ("21-9998.txt", fx.BEMPF)):
        (tmp_path / name).write_text(text, encoding="utf-8")
        out[name] = hashlib.sha256(text.encode()).hexdigest()
    document = {"doc": "21/9999", "split": "dev", "titel": TITEL, "file": "21-9999.txt",
                "sha256": out["21-9999.txt"]}
    pin = {"doc": "21/9998", "file": "21-9998.txt", "sha256": out["21-9998.txt"]}
    return document, pin


def _context():
    """A retrieval serving §§ 2 and 3 BspG."""
    return SimpleNamespace(existing_sections=lambda: list(fx.existing()),
                           summary=lambda: {"references": 2, "selection": {"frozen": True}})


def _batched_run(tmp_path, monkeypatch, out=None, **kwargs):
    document, pin = _pins(tmp_path, monkeypatch)
    out = out or tmp_path / "run"
    seen = []

    def provide(titel, text):
        seen.append(titel)
        return _context()
    record = run.run_one(LEKTOR, document, fx.DRAFT, "claude-x", "tag",
                         run.trace_path(out, document), "high",
                         committee=[(pin, fx.BEMPF)], provide=provide,
                         settings=run.selection_settings(10**6, "batched"), batched=SETTINGS,
                         manifest=run.manifest_path(out, document), **kwargs)
    return record, out, document, seen


# --- routing and run names --------------------------------------------------------------


def test_auto_follows_the_production_rule_and_batched_above_turns_batching_on(monkeypatch):
    inputs = BillInputs(TITEL, "21/9999", "x" * 1000, (("21/9998", "y" * 500),))

    def pick(limit, pipeline="auto", above=None):
        return pipeline_selection.select(inputs, "lektor",
                                         run.selection_settings(limit, pipeline, above))
    monkeypatch.setattr(run.backend_config, "BATCHED_ANALYSIS", False)
    assert pick(1500) == "global" and pick(1499) == "too_long"
    assert pick(10**6, above=1499) == "batched" and pick(10**6, above=1500) == "global"
    monkeypatch.setattr(run.backend_config, "BATCHED_ANALYSIS", True)
    assert pick(1499) == "batched"
    monkeypatch.setattr(run.backend_config, "BATCHED_MAX_CHARS", 1499)
    assert pick(1499) == "too_long"
    assert pick(10, "batched") == "batched" and pick(1499, "global") == "too_long"


def test_run_directories_name_pipeline_threshold_and_batch_settings():
    base = config.default_tag(LEKTOR, "m", "high", committee=True, retrieved=True)
    default = BatchedSettings.from_config(**config.BATCH_DEFAULTS)
    assert config.default_tag(LEKTOR, "m", "high", committee=True, retrieved=True,
                              pipeline="auto", batched=default) == base
    assert config.default_tag(LEKTOR, "m", "high", committee=True, retrieved=True,
                              pipeline="batched", batched=default) == base + "-pipeline-batched"
    assert config.default_tag(LEKTOR, "m", "high", batched_above=150_000) == (
        config.default_tag(LEKTOR, "m", "high") + "-batched-above-150k")
    small = BatchedSettings.from_config(batch_chars=30_000, window_tokens=100_000,
                                        max_output_tokens=32_000)
    assert config.batch_suffix(small) == "-batch-30k-window-100k-out-32k"
    assert config.default_tag(LEKTOR, "m", pipeline="batched", batched=small).endswith(
        "-pipeline-batched-batch-30k-window-100k-out-32k")
    # a forced global run never batches: the batch settings do not name it
    assert config.default_tag(LEKTOR, "m", pipeline="global", batched=small).endswith(
        "-pipeline-global")


def test_dry_run_names_the_batched_run(capsys):
    assert run.main(["--cases", "synthetic", "--context", "all", "--beschlussempfehlung",
                     "--retrieved", "--pipeline", "batched", "--split", "dev", "--dry-run"]) == 0
    head = capsys.readouterr().out.splitlines()[0]
    assert "-beschlussempfehlung-abgerufen-pipeline-batched" in head and "pipeline=batched" in head


@pytest.mark.parametrize("argv", [["--pipeline", "batched", "--batched-above", "1000"],
                                  ["--task", "exploit", "--pipeline", "batched"],
                                  ["--task", "exploit", "--batched-above", "1000"]])
def test_pipeline_flags_are_lektor_flags(argv):
    with pytest.raises(SystemExit) as exit_:
        run.main(argv + ["--dry-run"])
    assert exit_.value.code == 2


def test_a_global_sample_lists_its_one_call(tmp_path, monkeypatch):
    _fake_query(monkeypatch, [], [])
    record = run.run_one(LEKTOR, _document(_doc(tmp_path)), TEXT, "claude-x", "tag")
    assert record["pipeline"] == "global"
    assert [(c["kind"], c["key"], c["cost_usd"]) for c in record["calls"]] == [("global", None, 0.5)]


def test_too_long_stays_oversize_and_sends_nothing(tmp_path, monkeypatch):
    document, _ = _pins(tmp_path, monkeypatch)
    monkeypatch.setattr(run.backend_config, "BATCHED_ANALYSIS", True)
    monkeypatch.setattr(run.backend_config, "BATCHED_MAX_CHARS", len(fx.DRAFT) - 1)
    record = run.run_one(LEKTOR, document, fx.DRAFT, "claude-x", "tag",
                         settings=run.selection_settings(len(fx.DRAFT) - 1))
    assert (record["pipeline"], record["status"]) == ("too_long", "oversize")


def test_pinned_paragraphs_do_not_count_toward_the_one_call_limit_when_batched(tmp_path, monkeypatch,
                                                                                fake):
    fake()
    document, _ = _pins(tmp_path, monkeypatch)
    excerpt = {"id": "bspg/__2", "gesetz": "BspG", "paragraph": "§ 2", "fassung": "2025-01-01",
               "file": "f", "sha256": "s"}
    record = run.run_one(LEKTOR, document | {"rollen": {}}, fx.DRAFT, "claude-x", "tag",
                         excerpts=[(excerpt, "x" * 10**6)],
                         settings=run.selection_settings(10**6, "batched"), batched=SETTINGS)
    assert record["status"] == "ok" and record["input_set"] == "entwurf+bestandsrecht"


# --- the batched sample -----------------------------------------------------------------


def test_batched_sample_records_its_calls_batches_and_combination(tmp_path, monkeypatch, fake):
    f = fake(withdrawn=["F2"])
    record, out, document, seen = _batched_run(tmp_path, monkeypatch)

    assert seen == [TITEL]
    assert (record["pipeline"], record["status"], record["risk"]) == ("batched", "ok", "mittel")
    # the batch message frames the pinned Bempf and the retrieved §§ as the pipeline does
    assert '<beschlussempfehlung nummer="21/9998">' in f.messages["BE9998-1"]
    assert fx.LAW_2 in f.messages["art1"]
    assert [(c["kind"], c["key"]) for c in record["calls"]] == (
        [("batch", k) for k in KEYS] + [("combining", None)])
    assert record["cost_usd"] == pytest.approx(COST * 6)
    assert record["usage"] == {"input_tokens": 600, "output_tokens": 60}
    assert record["num_turns"] == 6
    b = record["batched"]
    assert b["version"] == backend_config.BATCHED_VERSION and b["settings"]["batch_chars"] == SETTINGS.batch_chars
    assert [x["key"] for x in b["batches"]] == KEYS
    assert all(x["findings"] == 1 and x["cost_usd"] == COST and x["error"] is None
               for x in b["batches"])
    assert b["batches"][0]["existing_fed"] == ["bspg/__2", "bspg/__3"]
    assert b["combination"] == {"withdrawn": [{"id": "F2", "reason": "Grund F2"}],
                                "ranking": [{"id": i, "rank": n, "rubric_before": RUBRIC["mittel"],
                                             "rubric": RUBRIC["mittel"],
                                             "severity_before": "mittel",
                                             "severity": "mittel", "kept": True}
                                            for n, i in enumerate(["F1", "F3", "F4", "F5"], 1)],
                                "unranked": ["F1", "F3", "F4", "F5"],
                                "max_findings": backend_config.COMBINING_MAX_FINDINGS,
                                "min_share": backend_config.COMBINING_MIN_SHARE, "limit": 5,
                                "findings_in": 5, "findings_out": 4, "cost_usd": COST}
    assert b["manifest"] == "batches/21-9999.json"
    assert len(record["analysis"]["findings"]) == 4
    # the existing §§ the batches carried, as inputs and as a per-batch decision
    assert [i["id"] for i in record["inputs"] if i["typ"] == "bestandsrecht"] == [
        "bspg/__2", "bspg/__3"]
    assert record["bestandsrecht"]["decision"] == "per_batch"
    assert record["bestandsrecht"]["fed_count"] == 2 and record["bestandsrecht"]["references"] == 2
    # the pipeline's trace names and the manifest with its diagram
    traces = sorted(p.name for p in (out / "traces").iterdir())
    assert traces == sorted([f"21-9999.batch-{k}.jsonl" for k in KEYS] + ["21-9999.combining.jsonl"])
    header = json.loads((out / "traces" / "21-9999.batch-art1.jsonl").read_text().splitlines()[0])
    assert header["manifest"] == "batches/21-9999.json" and header["batch"] == "art1"
    manifest = json.loads((out / "batches" / "21-9999.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "ok" and (out / "batches" / "21-9999.html").is_file()


def test_a_failed_batch_leaves_its_manifest_and_names_the_phase(tmp_path, monkeypatch):
    async def failing(message, options, model, schema, on_message=None):
        raise structured.StructuredOutputError("boom", [], "s-x")
    monkeypatch.setattr(structured, "run", failing)
    with pytest.raises(BatchFailed) as failed:
        _batched_run(tmp_path, monkeypatch)
    out = tmp_path / "run"
    fields = run.failure_phase(failed.value, out, {"doc": "21/9999"})
    assert {k: fields[k] for k in ("pipeline", "phase", "manifest")} == {
        "pipeline": "batched", "phase": "batch", "manifest": "batches/21-9999.json"}
    manifest = json.loads((out / "batches" / "21-9999.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "batch failed"
    assert run.failure_phase(ValueError("x"), out, {"doc": "21/9999"}) == {}


def test_call_totals_sum_over_the_calls():
    calls = [{"cost_usd": 0.5, "usage": {"input_tokens": 3, "service_tier": "standard"},
              "num_turns": 1, "tool_calls": 1, "rescued_by": None},
             {"cost_usd": None, "usage": None, "num_turns": 1, "tool_calls": 0,
              "rescued_by": "call", "rescue_cost_usd": 0.1}]
    totals = run.call_totals(calls)
    assert (totals["cost_usd"], totals["usage"], totals["num_turns"], totals["rescued_by"],
            totals["rescue_cost_usd"]) == (0.5, {"input_tokens": 3}, 2, "call", 0.1)


# --- batches ----------------------------------------------------------------------------


def test_batches_prepares_and_writes_manifests_without_a_call(tmp_path, monkeypatch):
    document, pin = _pins(tmp_path, monkeypatch)
    row = batches.prepare_one(document | {"beschlussempfehlungen": [pin]}, SETTINGS,
                              tmp_path / "out", draft_only=False, retrieved=False, days={})
    assert row["ok"] and row["batches"] == len(row["keys"]) and "BE9998-1" in row["keys"]
    assert (tmp_path / "out" / "21-9999.json").is_file()
    assert (tmp_path / "out" / "21-9999.html").is_file()
    draft = batches.prepare_one(document | {"beschlussempfehlungen": [pin]}, SETTINGS,
                                tmp_path / "out2", draft_only=True, retrieved=False, days={})
    assert not any(k.startswith("BE") for k in draft["keys"])


def test_batches_never_calls_a_model():
    with batches.no_model_calls():
        with pytest.raises(batches.NotFrozen):
            bestandsrecht.select("t", "text")
        with pytest.raises(batches.NotFrozen):
            structured.query(prompt="x")


def test_batches_output_is_named_by_its_settings():
    name = batches.out_dir(BatchedSettings.from_config(batch_chars=30_000, window_tokens=100_000,
                                                       max_output_tokens=config.BATCH_DEFAULTS["max_output_tokens"]),
                           draft_only=True, retrieved=True).name
    assert name == f"{backend_config.BATCHED_VERSION}-rule_based-batch-30k-window-100k-entwurf-abgerufen"


# --- combine --from ---------------------------------------------------------------------


def test_combine_reruns_only_the_combining_call_on_a_stored_run(tmp_path, monkeypatch, fake):
    fake()
    record, source, _, _ = _batched_run(tmp_path, monkeypatch)
    f = fake(withdrawn=["F1", "F3"])
    out = tmp_path / "derived"

    derived = combine.combine_one(record, combine.stored_manifest(source, record), "src",
                                  "src-combining-b1", out, "claude-x", "high")

    assert f.messages == {}  # no batch call
    assert "F5 · referenz · moderate/likely · Befund BE9998-2" in f.combining_message
    assert [x["title"] for x in derived["analysis"]["findings"]] == [
        "Befund art2", "Befund BE9998-1", "Befund BE9998-2"]
    assert [(c["kind"], c["key"]) for c in derived["calls"]][-1] == ("combining", None)
    assert derived["cost_usd"] == pytest.approx(COST * 6)
    assert derived["batched"]["combination"]["withdrawn"] == [
        {"id": "F1", "reason": "Grund F1"}, {"id": "F3", "reason": "Grund F3"}]
    assert derived["batched"]["batches_from"] == "src"
    assert derived["combining"] == {"source": "src", "version": backend_config.BATCHED_VERSION, "model": "claude-x",
                                    "effort": "high"}
    assert derived["inputs"] == record["inputs"] and derived["split"] == "dev"
    manifest = json.loads((out / "batches" / "21-9999.json").read_text(encoding="utf-8"))
    assert manifest["combined_from"] == "src" and len(manifest["combination"]["withdrawn"]) == 2
    assert (out / "traces" / "21-9999.combining.jsonl").is_file()


def test_a_harness_run_is_named_by_its_tag_a_replay_reads_its_source(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EVAL_DIR", tmp_path / "eval")
    harness = tmp_path / "eval" / "runs" / "lektor-v8-x-pipeline-batched"
    research = tmp_path / "agentic" / "S2c-x"
    replay = tmp_path / "agentic" / "S2c-x-replay-r1"
    for path in (harness / "batches", research / "split", replay / "samples"):
        path.mkdir(parents=True)
    assert combine.source_name(harness) == "v8-x-pipeline-batched"
    assert combine.source_name(research) == "S2c-x" and combine.is_research(research)
    assert not combine.is_research(harness)
    assert combine.batch_run(replay) == research and combine.batch_run(research) == research


def _research_run(tmp_path, monkeypatch):
    """A research run of two batches of the fixture draft: split manifest, sample, traces."""
    document, pin = _pins(tmp_path, monkeypatch)
    root = tmp_path / "agentic" / "S2c-tiny"
    draft = fx.draft()
    art1, art2 = draft.regelungstext()[:2]
    split = {"doc": "21/9999", "titel": TITEL, "item_chars": 600, "window_chars": 9000,
             "law_unit_chars": 12000,
             "documents": [{"id": draft.id, "typ": draft.typ, "drucksache": draft.drucksache,
                            "toc": [_entry(n) for n in draft.entries]}],
             "items": [{"key": "art1", "chars": art1.end - art1.start,
                        "spans": [{"doc": "E", "start": art1.start, "end": art1.end,
                                   "focus": True}], "laws": ["bspg/__2"], "dropped": []},
                       {"key": "art2", "chars": art2.end - art2.start,
                        "spans": [{"doc": "E", "start": art2.start, "end": art2.end,
                                   "focus": True}], "laws": [], "dropped": []}],
             "check": {"ok": True}}
    sample = {"task": "lektor", "doc": "21/9999", "titel": TITEL, "split": "dev",
              "input_set": "entwurf+beschlussempfehlung+abgerufen", "prompt_version": "v7u",
              "model": "claude-x", "effort": "high", "max_turns": 1, "status": "ok",
              "inputs": [{"typ": "gesetzentwurf", "doc": "21/9999", "file": document["file"],
                          "sha256": document["sha256"], "chars": len(fx.DRAFT)},
                         {"typ": "beschlussempfehlung", **pin, "chars": len(fx.BEMPF)}],
              "analysis": {"summary": "s", "findings": []}, "agentic": {"loops": []}}
    for sub, name, data in (("split", "21-9999.json", split), ("samples", "21-9999.json", sample)):
        (root / sub).mkdir(parents=True, exist_ok=True)
        (root / sub / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (root / "traces").mkdir()
    for start, (key, n) in enumerate((("art1", 2), ("art2", 1))):
        answer = {"summary": f"Teil {key}.", "findings": [_finding(key).model_dump()] * n}
        lines = [{"record": "header", "timestamp": f"2026-11-10T10:00:0{start}+00:00",
                  "model": "claude-x", "effort": "high", "prompt_version": "v7u", "worker": key},
                 {"record": "request", "call": "main", "user_message": "…"},
                 {"i": 1, "type": "AssistantMessage", "blocks": [
                     {"block": "ThinkingBlock", "thinking": "…"},
                     {"block": "TextBlock", "text": "```json\n" + json.dumps(answer) + "\n```"}]},
                 {"i": 2, "type": "ResultMessage", "session_id": f"s-{key}",
                  "total_cost_usd": 0.1, "usage": {"input_tokens": 7}},
                 {"record": "footer", "timestamp": "2026-11-10T10:00:30+00:00", "ok": True}]
        (root / "traces" / f"21-9999.{key}.jsonl").write_text(
            "\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")
    return root, sample


def test_research_batches_rebuild_the_findings_from_the_traces(tmp_path, monkeypatch, fake):
    root, sample = _research_run(tmp_path, monkeypatch)
    manifest = combine.research_batches(root, "21/9999")

    assert [b["key"] for b in manifest["batches"]] == ["art1", "art2"]
    assert manifest["batches"][0]["description"].startswith("Art. 1")
    assert manifest["batches"][0]["description"].endswith("1 geltende §§")
    first = manifest["batches"][0]["outcome"]
    assert [f["id"] for f in first["findings"]] == ["F1", "F2"]
    assert first["findings"][0]["location"] == {"doc": "E", "entry": "E/art1/nr1", "page": 2}
    assert (first["cost_usd"], first["seconds"], first["session_id"]) == (0.1, 30.0, "s-art1")
    assert manifest["batches"][1]["outcome"]["seconds"] == 29.0
    assert manifest["batches"][1]["outcome"]["findings"][0]["id"] == "F3"
    assert (manifest["model"], manifest["prompt_version"]) == ("claude-x", "v7u")

    f = fake(withdrawn=["F2"])
    derived = combine.combine_one(sample, manifest, "S2c-tiny", "S2c-tiny-combining-b1",
                                  tmp_path / "derived", "claude-x", "high")
    assert "F2 · referenz · moderate/likely · Befund art1 · Teil art1 · E/art1/nr1, S. 2" in (
        f.combining_message)
    assert len(derived["analysis"]["findings"]) == 2 and "agentic" not in derived
    assert derived["cost_usd"] == pytest.approx(0.1 * 2 + COST)
    assert derived["pipeline"] == "batched" and derived["prompt_version"] == "v7u"
    assert (tmp_path / "derived" / "batches" / "21-9999.json").is_file()


def test_a_research_run_without_split_reads_its_worker_traces(tmp_path, monkeypatch):
    root, _ = _research_run(tmp_path, monkeypatch)
    (root / "split" / "21-9999.json").unlink()
    (root / "split").rmdir()
    trace = root / "traces" / "21-9999.art1.jsonl"
    # a policy's own finding field is dropped, the finding kept
    trace.write_text(trace.read_text(encoding="utf-8").replace(
        '"quote":', '"gegenstelle": "§ 2", "quote":'), encoding="utf-8")
    assert combine.batch_run(root) == root
    manifest = combine.research_batches(root, "21/9999")
    assert [b["key"] for b in manifest["batches"]] == ["art1", "art2"]
    assert [len(b["outcome"]["findings"]) for b in manifest["batches"]] == [2, 1]
    assert manifest["batches"][0]["description"] == ""
    assert "gegenstelle" not in manifest["batches"][0]["outcome"]["findings"][0]


def test_a_trace_without_an_answer_fails_the_document(tmp_path, monkeypatch):
    root, _ = _research_run(tmp_path, monkeypatch)
    trace = root / "traces" / "21-9999.art2.jsonl"
    trace.write_text("\n".join(l for l in trace.read_text().splitlines()
                               if "AssistantMessage" not in l), encoding="utf-8")
    with pytest.raises(ValueError, match="21-9999.art2.jsonl"):
        combine.research_batches(root, "21/9999")


# --- before and after combining --------------------------------------------------------


def test_comparison_follows_the_findings_combining_withdrew(tmp_path):
    case = _doc(tmp_path)
    manifest = {"batches": [
        {"key": "a", "outcome": {"findings": [
            _finding_dict("§ 10 Absatz 3 wird gestrichen.") | {"id": "F1", "batch": "a",
                                                               "severity": "hoch"}]}},
        {"key": "b", "outcome": {"findings": [
            _finding_dict("Artikel 9 Inkrafttreten", "datum") | {"id": "F2", "batch": "b",
                                                                 "severity": "hoch"}]}}],
        "combination": {"ok": True, "cost_usd": 0.2,
                        "withdrawn": [{"id": "F1", "reason": "doppelt"}]}}
    combined = {"doc": "21/537", "status": "ok", "pipeline": "batched",
                "analysis": {"summary": "s", "findings": [
                    _finding_dict("Artikel 9 Inkrafttreten", "datum")]}}
    union = combine._union(combined, manifest, LEKTOR)
    assert [f["quote"] for f in union["analysis"]["findings"]] == [
        "§ 10 Absatz 3 wird gestrichen.", "Artikel 9 Inkrafttreten"]
    assert "id" not in union["analysis"]["findings"][0]

    inputs = {"21/537": {"titel": "T", "gesetzentwurf": case["text"]}}
    before, _ = report.build(LEKTOR, [case], {"21/537": union}, inputs, texts=tmp_path, near=100)
    after, _ = report.build(LEKTOR, [case], {"21/537": combined}, inputs, texts=tmp_path, near=100)
    comparison = combine.compare([case], before, after, {"21/537": manifest})

    assert comparison["verdicts"] == {"hit -> miss": 1}
    assert comparison["matched"] == {"withdrawn": 1}
    assert comparison["findings"] == {"in": 2, "withdrawn": 1, "cut": 0, "out": 1,
                                      "severity_changed": 0}
    assert comparison["cases"][0]["matched"] == [{"id": "F1", "title": "t", "batch": "a",
                                                  "withdrawn": True, "reason": "doppelt",
                                                  "rank": None, "of": None,
                                                  "severity": ["hoch", None],
                                                  "rubric": [RUBRIC["hoch"], None]}]
    assert comparison["hit_ranks"] == {case["id"]: None}

    manifest["combination"] |= {"withdrawn": [], "findings_out": 2, "ranking": [
        {"id": "F2", "rank": 1, "severity": "hoch"}, {"id": "F1", "rank": 2, "severity": "mittel"}]}
    comparison = combine.compare([case], before, before, {"21/537": manifest})
    assert comparison["cases"][0]["matched"][0] | {"title": "t"} == {
        "id": "F1", "title": "t", "batch": "a", "withdrawn": False, "reason": None,
        "rank": 2, "of": 2, "severity": ["hoch", "mittel"],
        "rubric": [RUBRIC["hoch"], None]}
    assert comparison["hit_ranks"] == {case["id"]: 2}
