"""The batched pipeline with a fake Claude call: batch messages and options,
order under concurrency, the combining call and its mechanical application,
and every way an attempt fails."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from backend import config
from backend.analysis import batched_analysis
from backend.analysis.batched_analysis import (
    BatchedSettings,
    BatchFailed,
    BatchPreparationFailed,
    CombiningFailed,
    combining,
    processing,
)
from backend.analysis.batched_analysis.combining import (
    BatchFinding,
    BatchInfo,
    Combination,
    CombiningError,
    Ranked,
    Withdrawal,
)
from backend.analysis.lektor_prompt import SYSTEM_PROMPT
from backend.analysis.schema import BillAnalysis, Finding
from backend.bill_inputs import BillInputs
from backend.llm import structured
from backend.tracelog import TraceSet
from tests.rubrics import RUBRIC

from . import batched_fixtures as fx

SETTINGS = BatchedSettings(batch_chars=600, window_tokens=20_000, concurrency=4)
KEYS = ["art1", "art2", "E-allgemein1", "BE9998-1", "BE9998-2"]
# A passage of each batch, quoted by its finding.
QUOTES = {"art1": "die Angabe „30 Tage“ durch die Angabe „60 Tage“ ersetzt",
          "art2": "Dieses Gesetz tritt am Tag nach der Verkündung in Kraft.",
          "E-allgemein1": "Das Beispielgesetz (BspG) soll geändert werden.",
          "BE9998-1": "Annahme in geänderter Fassung.",
          "BE9998-2": "Der Gesetzentwurf wurde überwiesen."}


def _inputs(existing=True) -> BillInputs:
    return BillInputs("Entwurf eines Gesetzes zur Änderung des Beispielgesetzes", "21/9999",
                      fx.DRAFT, (("21/9998", fx.BEMPF),), fx.existing() if existing else None)


def _finding(key: str) -> Finding:
    return Finding(rubric=RUBRIC["mittel"], category="referenz", title=f"Befund {key}",
                   description=f"Beschreibung {key}.", quote=QUOTES[key])


def _key(message: str) -> str:
    return next(k for k, q in QUOTES.items() if q in message)


class Fake:
    """``structured.run``: one finding per batch, the combining answer as given."""

    def __init__(self, combination=None, fail=(), delays=None, fail_combining=False):
        self.combination = combination or Combination(withdrawn=[], summary="Gesamt.")
        self.fail, self.delays, self.fail_combining = set(fail), delays or {}, fail_combining
        self.messages: dict[str, str] = {}
        self.options = {}
        self.combining_message = None

    async def __call__(self, message, options, model, schema, on_message=None):
        if model is Combination:
            self.combining_message = message
            self.combining_options = options
            on_message(SimpleNamespace(total_cost_usd=0.25, usage=None))
            if self.fail_combining:
                raise structured.StructuredOutputError("no answer", [{"answer": "?"}], "s-c")
            return structured.StructuredRun(self.combination, None, [], None, None)
        key = _key(message)
        self.messages[key], self.options[key] = message, options
        await asyncio.sleep(self.delays.get(key, 0))
        on_message(SimpleNamespace(total_cost_usd=0.5, usage={"input_tokens": 1}))
        if key in self.fail:
            raise structured.StructuredOutputError(
                "boom", [{"call": "main", "attempt": 0, "answer": f"Antwort {key}"}], f"s-{key}")
        result = SimpleNamespace(total_cost_usd=0.5, usage={"input_tokens": 1})
        return structured.StructuredRun(BillAnalysis(summary=f"Teil {key}.",
                                                     findings=[_finding(key)]),
                                        result, [], None, None)


@pytest.fixture()
def fake(monkeypatch):
    def install(**kwargs) -> Fake:
        f = Fake(**kwargs)
        monkeypatch.setattr(structured, "run", f)
        return f
    return install


def _analyse(manifests=None, **kwargs):
    return batched_analysis.analyse(_inputs(), settings=SETTINGS,
                                    on_manifest=(manifests.append if manifests is not None
                                                 else None), **kwargs)


# --- the batch call ------------------------------------------------------------------


def test_a_batch_message_is_the_excerpt_head_and_the_batch_s_documents(fake):
    f = fake()
    _analyse()
    art1 = f.messages["art1"]
    assert art1.startswith(processing.MESSAGE_HEAD + "<dokumentnummer>21/9999</dokumentnummer>\n")
    # existing §§ framed as the research framed them: GII's Stand, the § text alone
    assert (f'<geltende-fassung gesetz="BspG" paragraph="§ 2" stand="Stand 2025">\n'
            f"{fx.LAW_2}\n</geltende-fassung>") in art1
    be = f.messages["BE9998-1"]
    assert "<entwurfstext>\n\n</entwurfstext>" in be
    assert '<beschlussempfehlung nummer="21/9998">' in be and "<geltende-fassung" not in be


def test_batch_calls_run_the_lektor_prompt_with_the_batch_cap_and_the_5m_cache(fake):
    f = fake()
    _analyse()
    options = f.options["art1"]
    assert options.system_prompt == SYSTEM_PROMPT and options.tools == []
    assert options.env["FORCE_PROMPT_CACHING_5M"] == "1"
    assert options.env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == str(SETTINGS.max_output_tokens)


def test_concurrency_keeps_the_batch_order(fake):
    fake(delays={"art1": 0.2, "art2": 0.1})  # the first batches finish last
    result = _analyse()
    assert [c.key for c in result.calls] == KEYS + [None]
    assert [c.kind for c in result.calls] == ["batch"] * 5 + ["combining"]
    ids = [(f["id"], b["key"]) for b in result.record["batches"]
           for f in b["outcome"]["findings"]]
    assert ids == [(f"F{n}", k) for n, k in enumerate(KEYS, 1)]


def test_each_finding_is_located_for_the_combining_call(fake):
    f = fake()
    outcome = _analyse().record["batches"][0]["outcome"]
    assert "F1 · referenz · moderate/likely · Befund art1 · Teil art1 · E/art1/nr1, S. 2" in f.combining_message
    assert outcome["findings"][0]["location"] == {"doc": "E", "entry": "E/art1/nr1", "page": 2}


def test_quote_ranges_name_each_kept_finding_s_batch_focus_first():
    manifest = {
        "documents": [{"id": "E", "drucksache": "21/1"}, {"id": "BE2", "drucksache": "21/2"}],
        "batches": [{"key": "art1", "spans": [{"doc": "BE2", "start": 50, "end": 60, "focus": False},
                                              {"doc": "E", "start": 0, "end": 10, "focus": True}]},
                    {"key": "BE2-1", "spans": [{"doc": "BE2", "start": 0, "end": 50, "focus": True}]}],
        "combination": {"ok": True, "ranking": [
            {"id": "F2", "batch": "BE2-1", "kept": True},
            {"id": "F1", "batch": "art1", "kept": True},
            {"id": "F3", "batch": "art1", "kept": False}]},
    }
    assert batched_analysis.quote_ranges(manifest) == [
        [("21/2", 0, 50)], [("21/1", 0, 10), ("21/2", 50, 60)]]
    assert batched_analysis.quote_ranges({**manifest, "combination": {"ok": False}}) is None


# --- the combining call ----------------------------------------------------------------


def test_the_combining_message_lists_batches_and_findings_never_document_text(fake):
    f = fake()
    _analyse()
    text = f.combining_message
    assert text.startswith("Gesetzentwurf 21/9999: Entwurf eines Gesetzes zur Änderung")
    assert "\nGeprüfte Teile:\nart1  " in text and "2 geltende §§" in text
    assert "  description: Beschreibung art1.\n  quote: die Angabe" in text
    assert fx.LAW_2 not in text and "Der Bundestag hat das folgende Gesetz beschlossen" not in text
    assert f.combining_options.system_prompt == combining.SYSTEM_PROMPT


def test_the_combining_message_lists_findings_by_location_and_marks_overlapping_quotes():
    def bf(title, batch, location, quote):
        return BatchFinding(Finding(rubric=RUBRIC["mittel"], category="referenz", title=title,
                                    description=".", quote=quote), batch, location)
    findings = [bf("Begründung", "art2", ("E", "E/begr/art1", 9), "Frist von zwölf Monaten ab Inkrafttreten"),
                bf("Ohne Fundstelle", "art1", None, None),
                bf("Bempf", "BE1", ("BE1", "BE1/nr1", 1), "Annahme in geänderter Fassung."),
                bf("Regelungstext", "art1", ("E", "E/art1", 2), "zwölf Monaten ab Inkrafttreten"),
                bf("Doppel", "art1", ("E", "E/begr/art1", 9), "Frist von zwölf Monaten ab Inkrafttreten gilt")]
    text = combining.message("T", "21/1", [BatchInfo("art1", "Art. 1")], findings)
    heads = [line.split(" · ")[:4:3] for line in text.splitlines() if line.startswith("F")]
    assert heads == [["F4", "Regelungstext"], ["F1", "Begründung"], ["F5", "Doppel"],
                     ["F3", "Bempf"], ["F2", "Ohne Fundstelle"]]
    assert "quote: zwölf Monaten ab Inkrafttreten\n  Zitat überschneidet sich mit: F1, F5\n" in text
    assert "Zitat überschneidet sich mit: F1, F4\nF3" in text  # F5's mark, then the next finding
    assert text.count("Zitat überschneidet sich mit") == 3  # F1, F4, F5; never F2 or F3


def test_withdrawn_findings_are_dropped_and_the_rest_pass_unchanged(fake):
    fake(combination=Combination(withdrawn=[Withdrawal(id="F2", reason="doppelt")],
                                 summary="Zwei Mängel."))
    result = _analyse()
    assert result.pipeline == "batched" and result.analysis.summary == "Zwei Mängel."
    assert result.analysis.findings == [_finding(k) for k in KEYS if k != "art2"]
    combination = result.record["combination"]
    assert combination["withdrawn"] == [{"id": "F2", "reason": "doppelt", "batch": "art2",
                                         "title": "Befund art2"}]
    assert (combination["findings_in"], combination["findings_out"]) == (5, 4)
    assert [b.key for b in result.existing] == ["bspg/__2", "bspg/__3"]


@pytest.mark.parametrize("ids", [["F9"], ["F1", "F1"]])
def test_unknown_or_repeated_withdrawals_fail_the_attempt(fake, ids):
    fake(combination=Combination(withdrawn=[Withdrawal(id=i, reason="x") for i in ids],
                                 summary="."))
    manifests = []
    with pytest.raises(CombiningFailed) as failed:
        _analyse(manifests)
    assert isinstance(failed.value.__cause__, CombiningError) and failed.value.phase == "combining"
    assert manifests[-1]["combination"]["ok"] is False


def test_a_failed_combining_call_fails_the_attempt(fake):
    fake(fail_combining=True)
    with pytest.raises(CombiningFailed) as failed:
        _analyse()
    assert failed.value.manifest["status"] == "combining failed"


def test_apply_keeps_order_and_objects():
    findings = [BatchFinding(_finding(k), k, None) for k in KEYS]
    applied = combining.apply(findings, Combination(withdrawn=[Withdrawal(id=" F1", reason="")],
                                                    summary=""))
    assert [bf for _, bf in applied.kept] == findings[1:] and applied.cut == []
    assert applied.unranked == ["F2", "F3", "F4", "F5"]


def test_ranking_orders_and_sets_the_rubric_the_unranked_follow():
    findings = [BatchFinding(_finding(k), k, None) for k in KEYS]
    applied = combining.apply(findings, Combination(
        withdrawn=[Withdrawal(id="F2", reason="doppelt")],
        ranking=[Ranked(id="F4", rubric=RUBRIC["hoch"]), Ranked(id=" F1", rubric=RUBRIC["niedrig"])],
        summary=""))
    assert [i for i, _ in applied.kept] == ["F4", "F1", "F3", "F5"]
    assert [bf.finding.severity for _, bf in applied.kept] == ["hoch", "niedrig", "mittel", "mittel"]
    assert applied.kept[0][1].finding.title == "Befund BE9998-1"
    assert applied.unranked == ["F3", "F5"]


def test_a_bill_keeps_at_least_min_share_of_its_batch_findings(fake):
    f = fake(combination=Combination(
        withdrawn=[], ranking=[Ranked(id=f"F{n}", rubric=RUBRIC["mittel"]) for n in range(1, 6)],
        summary="."))
    result = batched_analysis.analyse(_inputs(), settings=replace(SETTINGS, max_findings=2,
                                                                  min_share=0.55))
    assert len(result.analysis.findings) == 3  # ⌈0.55 × 5⌉ beats the cap of 2
    assert result.record["combination"]["limit"] == 3
    assert "Veröffentlicht werden die ersten 3 des Rankings." in f.combining_message


@pytest.mark.parametrize("findings_in, expected", [(0, 0), (10, 10), (15, 15), (20, 15),
                                                    (27, 15), (28, 16), (154, 85)])
def test_keep_count_is_the_cap_or_the_share_whichever_is_more(findings_in, expected):
    assert combining.keep_count(findings_in, 15, 0.55) == expected


def test_findings_below_max_findings_are_cut_and_logged(fake):
    f = fake(combination=Combination(
        withdrawn=[Withdrawal(id="F2", reason="doppelt")],
        ranking=[Ranked(id=i, rubric=RUBRIC["hoch"]) for i in ("F5", "F3", "F1", "F4")],
        summary="."))
    result = batched_analysis.analyse(_inputs(), settings=replace(SETTINGS, max_findings=2,
                                                                  min_share=0))
    assert [f.title for f in result.analysis.findings] == ["Befund BE9998-2", "Befund E-allgemein1"]
    assert {f.severity for f in result.analysis.findings} == {"hoch"}
    combination = result.record["combination"]
    assert (combination["findings_in"], combination["findings_out"]) == (5, 2)
    assert [(w["id"], w["reason"], w.get("cut")) for w in combination["withdrawn"]] == [
        ("F2", "doppelt", None), ("F1", "nachrangig: Rang 3 von 4", True),
        ("F4", "nachrangig: Rang 4 von 4", True)]
    assert combination["ranking"][0]["rubric_before"] == RUBRIC["mittel"]
    assert combination["ranking"][0]["rubric"] == RUBRIC["hoch"]
    assert [(r["id"], r["rank"], r["severity_before"], r["severity"], r["kept"])
            for r in combination["ranking"]] == [
        ("F5", 1, "mittel", "hoch", True), ("F3", 2, "mittel", "hoch", True),
        ("F1", 3, "mittel", "hoch", False), ("F4", 4, "mittel", "hoch", False)]
    assert (combination["max_findings"], combination["min_share"], combination["limit"]) == (2, 0, 2)
    assert combining.describe(combination) == (
        "5 -> 2 findings (1 withdrawn, 2 cut, 2 severity changed)")
    assert "Veröffentlicht werden die ersten 2 des Rankings." in f.combining_message


@pytest.mark.parametrize("ranking,withdrawn", [(["F9"], []), (["F1", "F1"], []), (["F1"], ["F1"])])
def test_unknown_or_repeated_ranked_ids_fail_the_attempt(fake, ranking, withdrawn):
    fake(combination=Combination(withdrawn=[Withdrawal(id=i, reason="x") for i in withdrawn],
                                 ranking=[Ranked(id=i, rubric=RUBRIC["hoch"]) for i in ranking],
                                 summary="."))
    with pytest.raises(CombiningFailed) as failed:
        _analyse()
    assert isinstance(failed.value.__cause__, CombiningError)


def test_combine_runs_alone_on_stored_batch_findings(fake):
    fake()
    stored = _analyse().record
    titel, dnr, batches, findings = combining.from_manifest(json.loads(json.dumps(stored)))
    assert dnr == "21/9999" and [b.key for b in batches] == KEYS
    assert findings[0] == BatchFinding(_finding("art1"), "art1", ("E", "E/art1/nr1", 2))
    combined = combining.combine(titel, dnr, batches, findings)
    assert combined.analysis.findings == [_finding(k) for k in KEYS]


def test_without_findings_the_combining_call_still_writes_the_summary(fake):
    f = fake()
    combining.combine("T", "21/1", [BatchInfo("art1", "Art. 1")], [])
    assert f.combining_message.endswith("Befunde:\n(keine)")


# --- failures --------------------------------------------------------------------------


def test_a_failed_batch_fails_the_attempt_after_every_batch_ran(fake):
    f = fake(fail={"art2"})
    manifests = []
    with pytest.raises(BatchFailed) as failed:
        _analyse(manifests)
    assert failed.value.phase == "batch" and "art2: StructuredOutputError: boom" in str(failed.value)
    assert set(f.messages) == set(KEYS) and f.combining_message is None
    outcomes = {b["key"]: b["outcome"] for b in manifests[-1]["batches"]}
    assert [k for k, o in outcomes.items() if not o["ok"]] == ["art2"]
    assert outcomes["art2"]["session_id"] == "s-art2" and len(outcomes["art1"]["findings"]) == 1


def test_incomplete_coverage_makes_no_call_and_hands_out_the_manifest(fake):
    f = fake()
    manifests = []
    with pytest.raises(BatchPreparationFailed) as failed:
        batched_analysis.analyse(_inputs(), settings=BatchedSettings(batch_chars=600,
                                                                     window_tokens=9_000),
                                 on_manifest=manifests.append)
    assert failed.value.phase == "batch_preparation" and not f.messages
    assert manifests == [failed.value.manifest] and not manifests[0]["check"]["ok"]


def test_a_rejected_structure_makes_no_call_and_hands_out_the_manifest(fake):
    f = fake()
    manifests = []
    broken = fx.DRAFT.replace("Artikel 2\nInkrafttreten", "Arti\nkel 2\nInkrafttreten")
    inputs = BillInputs("Entwurf eines Gesetzes zur Änderung des Beispielgesetzes", "21/9999",
                        broken, (("21/9998", fx.BEMPF),), fx.existing())
    with pytest.raises(batched_analysis.ParsingFailed, match="Artikel run stops after Artikel 1") as failed:
        batched_analysis.analyse(inputs, settings=SETTINGS, on_manifest=manifests.append)
    assert failed.value.phase == "parsing" and not f.messages
    m = manifests[0]
    assert manifests == [failed.value.manifest] and m["status"] == "parsing failed"
    assert m["structure"]["lost_after"] == "1" and m["batches"]
    assert "structure REJECTED" in batched_analysis.summary_line(m)


def test_an_accepted_structure_is_logged_in_the_manifest(fake):
    fake()
    assert _analyse().record["structure"]["ok"]


# --- traces and manifest ---------------------------------------------------------------


def test_every_call_is_traced_under_the_bill_s_stem(fake, tmp_path):
    fake()
    _analyse(traces=TraceSet(tmp_path, "21-9999"), header={"doc": "21/9999"})
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == sorted([f"21-9999.batch-{k}.jsonl" for k in KEYS] + ["21-9999.combining.jsonl"])
    header = json.loads((tmp_path / "21-9999.batch-art1.jsonl").read_text().splitlines()[0])
    assert header["pipeline"] == "batched" and header["batched_version"] == config.BATCHED_VERSION
    assert header["batch"] == "art1" and header["doc"] == "21/9999"
    assert header["existing_fed"] == ["bspg/__2", "bspg/__3"] and header["spans"][0][0] == "E"


def test_the_manifest_is_written_with_its_diagram(fake, tmp_path):
    fake()
    result = _analyse()
    path = tmp_path / "batches" / "21-9999.json"
    batched_analysis.write_manifest(path, result.record)
    assert json.loads(path.read_text())["status"] == "ok"
    assert path.with_suffix(".html").read_text().startswith("<!doctype html>")

    from backend.analysis.batched_analysis.__main__ import main
    assert main(["view", str(path), "-o", str(tmp_path / "view.html")]) == 0
    assert (tmp_path / "view.html").is_file()


def test_a_failed_batch_keeps_its_answer_and_cost_for_the_error_log(fake, tmp_path):
    from backend import errorlog

    fake(fail={"art2"})
    with pytest.raises(BatchFailed) as failed:
        _analyse()
    exc = failed.value
    assert exc.session_id == "s-art2" and exc.attempts[0]["answer"] == "Antwort art2"
    assert exc.calls["art2"]["attempts"] == exc.attempts
    outcome = {b["key"]: b["outcome"] for b in exc.manifest["batches"]}["art2"]
    assert outcome["attempts"] == exc.attempts and outcome["cost_usd"] == 0.5
    assert exc.manifest["cost_usd"] == 2.5  # every batch call's stream reported 0.5

    log = errorlog.ErrorLog(tmp_path)
    log.record({"id": "1"}, exc.phase, 1, 2, exc)
    entry = json.loads(log.path.read_text())
    assert entry["session_id"] == "s-art2" and entry["calls"]["art2"]["error"].endswith("boom")


def test_a_failed_combining_call_keeps_its_answer_and_cost(fake):
    fake(fail_combining=True)
    with pytest.raises(CombiningFailed) as failed:
        _analyse()
    exc = failed.value
    assert exc.session_id == "s-c" and exc.attempts == [{"answer": "?"}]
    combination = exc.manifest["combination"]
    assert combination["cost_usd"] == 0.25 and combination["attempts"] == [{"answer": "?"}]
    assert exc.manifest["cost_usd"] == 2.75


def test_the_combining_answer_forbids_extra_keys():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Combination.model_validate({"withdrawn": [], "summary": "", "findings": []})
    with pytest.raises(ValidationError):
        Withdrawal.model_validate({"id": "F1", "reason": "", "replacement": "x"})


def test_settings_from_config_read_the_environment(monkeypatch):
    from backend import config

    monkeypatch.setattr(config, "BATCH_CHARS", 30_000)
    assert BatchedSettings.from_config().batch_chars == 30_000
    assert BatchedSettings.from_config(concurrency=1).concurrency == 1
    assert BatchedSettings().version == config.BATCHED_VERSION
