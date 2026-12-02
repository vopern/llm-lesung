"""Unit tests for the pipeline composition root (Story S5).

Fully offline: the DIP client, PDF functions and the Claude call are all
patched, so no network call and no Claude credentials are ever needed.
"""

import json

import pytest

from backend import config, db, pipeline
from backend.analysis.schema import BillAnalysis, Finding
from tests.rubrics import RUBRIC


# --------------------------------------------------------------------------- #
# Fixtures / helpers
# --------------------------------------------------------------------------- #
@pytest.fixture()
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def runs_dir(tmp_path, monkeypatch):
    """Redirect the per-run folders (error log, traces) away from ./data for every test."""
    directory = tmp_path / "runs"
    monkeypatch.setattr(config, "PIPELINE_RUNS_DIR", str(directory))
    return directory


@pytest.fixture(autouse=True)
def no_beschlussempfehlungen(monkeypatch):
    """Keep the Beschlussempfehlung sweep offline; tests override as needed."""
    monkeypatch.setattr(pipeline.dip_client, "fetch_beschlussempfehlungen", lambda: [])


@pytest.fixture(autouse=True)
def no_vorgang_sweep(monkeypatch):
    """Keep the Vorgang sweep offline; bills fetch their own Vorgang."""
    monkeypatch.setattr(pipeline.dip_client, "fetch_vorgaenge", lambda: {})


def _error_records(directory):
    """All JSONL records across a test's run error logs, oldest first."""
    import json

    records = []
    if directory.exists():
        for path in sorted(directory.glob("*/errors.jsonl")):
            with path.open(encoding="utf-8") as f:
                records.extend(json.loads(line) for line in f)
    return records


def _doc(doc_id: str, **overrides) -> dict:
    """A minimal DIP document as document_to_bill expects it."""
    base = {
        "id": doc_id,
        "dokumentnummer": f"21/{doc_id}",
        "wahlperiode": 21,
        "titel": f"Entwurf eines Gesetzes {doc_id}",
        "urheber": [{"bezeichnung": "Bundesregierung"}],
        "datum": "2026-01-01",
        "aktualisiert": "2026-01-02T10:00:00",
        "pdf_hash": f"hash-{doc_id}",
        "fundstelle": {"pdf_url": f"https://example.org/{doc_id}.pdf"},
        "vorgangsbezug": [{"id": f"v{doc_id}"}],
    }
    base.update(overrides)
    return base


def _fresh(**overrides) -> dict:
    """A freshly mapped bill dict (as produced by document_to_bill)."""
    base = {
        "id": "1",
        "dokumentnummer": "21/1",
        "aktualisiert": "2026-01-02T10:00:00",
        "pdf_hash": "hash-1",
    }
    base.update(overrides)
    return base


def _inputs(*related: dict, **overrides) -> list[dict]:
    """The input set for ``_fresh(**overrides)`` plus related catalog rows."""
    return pipeline._input_documents(_fresh(**overrides), list(related))


def _be_row(doc_id: str = "900", **overrides) -> dict:
    """A ``bill_documents`` row for a Beschlussempfehlung."""
    base = {
        "document_id": doc_id,
        "typ": "beschlussempfehlung",
        "dokumentnummer": f"21/{doc_id}",
        "titel": f"Beschlussempfehlung {doc_id}",
        "datum": "2026-03-01",
        "aktualisiert": "2026-03-02T10:00:00",
        "pdf_url": f"https://example.org/{doc_id}.pdf",
        "pdf_hash": f"hash-{doc_id}",
    }
    base.update(overrides)
    return base


def _analysis(*findings: Finding, summary: str = "Zusammenfassung.") -> BillAnalysis:
    return BillAnalysis(summary=summary, findings=list(findings))


def _finding(severity: str = "mittel", category: str = "referenz") -> Finding:
    return Finding(
        rubric=RUBRIC[severity],
        category=category,
        title="Titel",
        description="Beschreibung.",
        quote="Zitat",
    )


@pytest.fixture(autouse=True)
def pages(monkeypatch):
    """Serve every document's page texts from memory; tests override as needed."""
    monkeypatch.setattr(
        pipeline.pdf_text, "get_pages", lambda url, cache_key=None: ["Ein Gesetzestext."]
    )


def _patch_analyze(monkeypatch, analyze):
    """Stand in for the global pipeline: ``analyze(titel, dnr, text, context_docs=…)``
    returns the bill's ``BillAnalysis``."""
    from backend.analysis.output import AnalysisOutput

    def analyse(inputs, **_):
        analysis = analyze(inputs.titel, inputs.dokumentnummer, inputs.draft,
                           context_docs=list(inputs.bempfs))
        return AnalysisOutput(analysis, "global", [], None, None)

    monkeypatch.setattr(pipeline.global_analysis, "analyse", analyse)


def _patch_dip(monkeypatch, documents):
    monkeypatch.setattr(
        pipeline.dip_client, "fetch_gesetzentwuerfe", lambda: documents
    )
    monkeypatch.setattr(
        pipeline.dip_client,
        "fetch_vorgang",
        lambda vorgang_id: {"status": "Überwiesen", "vorgang_datum": "2026-01-20"},
    )


def _patch_pdf(monkeypatch, text="Ein Gesetzestext."):
    monkeypatch.setattr(
        pipeline.pdf_text, "get_text", lambda url, cache_key=None: text
    )


# --------------------------------------------------------------------------- #
# needs_analysis decision logic (pure function)
# --------------------------------------------------------------------------- #
def _stored(**overrides) -> dict:
    """A stored, analyzed row whose analysis read the bill as ``_fresh()`` maps it."""
    base = {
        "risk": "mittel",
        "prompt_version": config.PROMPT_VERSION,
        "analysis_documents": [pipeline.entwurf_document(_fresh())],
    }
    base.update(overrides)
    return base


def test_needs_analysis_fresh_bill_unknown():
    assert pipeline.needs_analysis(None, _inputs(), force=False) is True


def test_needs_analysis_risk_null():
    existing = _stored(risk=None)
    assert pipeline.needs_analysis(existing, _inputs(), force=False) is True


def test_needs_analysis_unchanged_analyzed_bill_is_false():
    assert pipeline.needs_analysis(_stored(), _inputs(), force=False) is False


def test_needs_analysis_aktualisiert_alone_does_not_count_when_hashed():
    # DIP bumps aktualisiert on metadata-only edits; the pdf_hash identifies the text.
    inputs = _inputs(aktualisiert="2026-03-01T00:00:00")
    assert pipeline.needs_analysis(_stored(), inputs, force=False) is False


def test_needs_analysis_changed_aktualisiert_without_hash():
    existing = _stored(
        analysis_documents=[pipeline.entwurf_document(_fresh(pdf_hash=None))]
    )
    inputs = _inputs(pdf_hash=None, aktualisiert="2026-03-01T00:00:00")
    assert pipeline.needs_analysis(existing, inputs, force=False) is True


def test_needs_analysis_changed_pdf_hash():
    inputs = _inputs(pdf_hash="new-hash")
    assert pipeline.needs_analysis(_stored(), inputs, force=False) is True
    assert (
        pipeline._decision_reason(_stored(), inputs, force=False)
        == "geändert: Entwurf 21/1"
    )


def test_needs_analysis_changed_prompt_version_only_with_outdated_prompt():
    existing = _stored(prompt_version="v0-alt")
    assert pipeline.needs_analysis(existing, _inputs(), force=False) is False
    assert pipeline.needs_analysis(existing, _inputs(), force=False, outdated_prompt=True) is True
    assert (
        pipeline._decision_reason(existing, _inputs(), force=False, outdated_prompt=True)
        == "prompt_version geändert"
    )


def test_needs_analysis_changed_documents_under_an_old_prompt():
    existing = _stored(prompt_version="v0-alt")
    inputs = _inputs(pdf_hash="new-hash")
    assert (
        pipeline._decision_reason(existing, inputs, force=False)
        == "geändert: Entwurf 21/1"
    )


def test_needs_analysis_force_overrides_unchanged():
    assert pipeline.needs_analysis(_stored(), _inputs(), force=True) is True


def test_needs_analysis_no_documents_recorded():
    existing = _stored(analysis_documents=[])
    assert pipeline.needs_analysis(existing, _inputs(), force=False) is True
    assert (
        pipeline._decision_reason(existing, _inputs(), force=False)
        == "Dokumente nicht erfasst"
    )


def test_needs_analysis_ignores_bill_metadata_columns():
    # The row's own aktualisiert/pdf_hash are overwritten by every upsert, so
    # only the documents the analysis read count.
    existing = _stored(aktualisiert="2026-03-01T00:00:00", pdf_hash="new-hash")
    inputs = _inputs(aktualisiert="2026-03-01T00:00:00", pdf_hash="new-hash")
    assert pipeline.needs_analysis(existing, inputs, force=False) is True


def test_needs_analysis_new_beschlussempfehlung():
    inputs = _inputs(_be_row("900"))
    assert pipeline.needs_analysis(_stored(), inputs, force=False) is True
    assert (
        pipeline._decision_reason(_stored(), inputs, force=False)
        == "neu: Beschlussempfehlung 21/900"
    )


def test_needs_analysis_unchanged_with_beschlussempfehlung():
    existing = _stored(analysis_documents=_inputs(_be_row("900")))
    assert pipeline.needs_analysis(existing, _inputs(_be_row("900")), force=False) is False


def test_needs_analysis_changed_beschlussempfehlung_hash():
    existing = _stored(analysis_documents=_inputs(_be_row("900")))
    inputs = _inputs(_be_row("900", pdf_hash="hash-neu"))
    assert (
        pipeline._decision_reason(existing, inputs, force=False)
        == "geändert: Beschlussempfehlung 21/900"
    )


def test_needs_analysis_beschlussempfehlung_without_hash_keys_on_aktualisiert():
    existing = _stored(analysis_documents=_inputs(_be_row("900", pdf_hash=None)))
    same = _inputs(_be_row("900", pdf_hash=None))
    bumped = _inputs(_be_row("900", pdf_hash=None, aktualisiert="2026-04-01T00:00:00"))
    assert pipeline.needs_analysis(existing, same, force=False) is False
    assert pipeline.needs_analysis(existing, bumped, force=False) is True


def test_needs_analysis_vanished_beschlussempfehlung():
    existing = _stored(analysis_documents=_inputs(_be_row("900")))
    assert (
        pipeline._decision_reason(existing, _inputs(), force=False)
        == "entfallen: Beschlussempfehlung 21/900"
    )


# --------------------------------------------------------------------------- #
# End-to-end run with fully mocked deps
# --------------------------------------------------------------------------- #
def test_run_end_to_end_persists_bill_findings_risk_status(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch, text="Text mit 20 Zeichen!!")
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: _analysis(_finding("hoch")),
    )

    code = pipeline.run(conn, limit=None, force=False, skip_analysis=False)
    assert code == 0

    bill = db.get_bill(conn, "1")
    assert bill is not None
    assert bill["status"] == "Überwiesen"
    assert bill["risk"] == "hoch"
    assert bill["summary"] == "Zusammenfassung."
    assert bill["prompt_version"] == config.PROMPT_VERSION
    assert bill["model"] == config.ANALYSIS_MODEL
    assert bill["text_chars"] == len("Text mit 20 Zeichen!!")
    assert len(bill["findings"]) == 1
    assert bill["findings"][0]["severity"] == "hoch"
    assert bill["analysis_documents"] == [
        {
            "document_id": "1",
            "typ": "gesetzentwurf",
            "dokumentnummer": "21/1",
            "datum": "2026-01-01",
            "pdf_url": "https://example.org/1.pdf",
            "pdf_hash": "hash-1",
            "aktualisiert": "2026-01-02T10:00:00",
            "text_chars": len("Text mit 20 Zeichen!!"),
        }
    ]


def test_run_derive_risk_hoch_beats_mittel(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: _analysis(
            _finding("mittel"), _finding("hoch"), _finding("niedrig")
        ),
    )

    pipeline.run(conn)
    bill = db.get_bill(conn, "1")
    assert bill["risk"] == "hoch"
    # each finding is stored with the severity its rubric gives and the rubric as rated
    rows = conn.execute("SELECT severity, rubric FROM findings ORDER BY id").fetchall()
    assert [r["severity"] for r in rows] == ["mittel", "hoch", "niedrig"]
    # the detail shows them most severe first
    assert [f["severity"] for f in bill["findings"]] == ["hoch", "mittel", "niedrig"]
    assert [json.loads(r["rubric"]) for r in rows] == [RUBRIC[s] for s in
                                                       ("mittel", "hoch", "niedrig")]


def test_run_skips_dip_entries_that_are_not_bills(conn, monkeypatch):
    # DIP listed a Petitionsausschuss Sammelübersicht as a Gesetzentwurf: no
    # title, no Vorgang. It is never stored nor analyzed.
    calls = {"n": 0}

    def _analyze(titel, dnr, text, context_docs=None, **_):
        calls["n"] += 1
        return _analysis()

    _patch_dip(monkeypatch, [_doc("1", titel="", vorgangsbezug=None), _doc("2")])
    _patch_pdf(monkeypatch)
    _patch_analyze(monkeypatch, _analyze)

    pipeline.run(conn)
    assert db.get_bill(conn, "1") is None
    assert db.get_bill(conn, "2") is not None
    assert calls["n"] == 1


def test_run_idempotent_second_run_skips(conn, monkeypatch):
    calls = {"n": 0}

    def _analyze(titel, dnr, text, context_docs=None, **_):
        calls["n"] += 1
        return _analysis(_finding("mittel"))

    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    _patch_analyze(monkeypatch, _analyze)

    pipeline.run(conn)  # first run analyzes
    pipeline.run(conn)  # second run: unchanged -> skip
    assert calls["n"] == 1


def test_run_force_reanalyzes(conn, monkeypatch):
    calls = {"n": 0}

    def _analyze(titel, dnr, text, context_docs=None, **_):
        calls["n"] += 1
        return _analysis(_finding("mittel"))

    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    _patch_analyze(monkeypatch, _analyze)

    pipeline.run(conn)
    pipeline.run(conn, force=True)
    assert calls["n"] == 2


def test_run_reanalyzes_an_outdated_prompt_only_when_asked(conn, monkeypatch):
    calls = {"n": 0}

    def _analyze(titel, dnr, text, context_docs=None, **_):
        calls["n"] += 1
        return _analysis(_finding("mittel"))

    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    _patch_analyze(monkeypatch, _analyze)

    pipeline.run(conn)
    monkeypatch.setattr(config, "PROMPT_VERSION", "v-next")
    pipeline.run(conn)
    assert calls["n"] == 1
    pipeline.run(conn, outdated_prompt=True)
    assert calls["n"] == 2
    assert db.get_bill(conn, "1")["prompt_version"] == "v-next"
    pipeline.run(conn, outdated_prompt=True)
    assert calls["n"] == 2


# --------------------------------------------------------------------------- #
# Per-bill error isolation
# --------------------------------------------------------------------------- #
def test_run_error_isolation_one_bad_bill_does_not_stop_others(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1"), _doc("2"), _doc("3")])
    _patch_pdf(monkeypatch)

    def _analyze(titel, dnr, text, context_docs=None, **_):
        if dnr == "21/2":
            raise RuntimeError("boom")
        return _analysis(_finding("mittel"))

    _patch_analyze(monkeypatch, _analyze)

    code = pipeline.run(conn)
    # Not everything failed -> exit 0.
    assert code == 0
    # The two good bills are analyzed; the bad one has no risk.
    assert db.get_bill(conn, "1")["risk"] == "mittel"
    assert db.get_bill(conn, "3")["risk"] == "mittel"
    assert db.get_bill(conn, "2")["risk"] is None
    # But bill 2's metadata still landed (upsert happened before analysis).
    assert db.get_bill(conn, "2") is not None
    assert db.get_bill(conn, "2")["status"] == "Überwiesen"
    assert db.get_bill(conn, "2")["analysis_documents"] == []


def test_run_failed_reanalysis_is_retried_next_run(conn, monkeypatch):
    _patch_pdf(monkeypatch)
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: _analysis(_finding("mittel")),
    )
    pipeline.run(conn)
    before = db.get_bill(conn, "1")["analysis_documents"]

    def _boom(titel, dnr, text, context_docs=None, **_):
        raise RuntimeError("boom")

    _patch_dip(monkeypatch, [_doc("1", pdf_hash="hash-neu")])
    _patch_analyze(monkeypatch, _boom)
    pipeline.run(conn)

    bill = db.get_bill(conn, "1")
    assert bill["pdf_hash"] == "hash-neu"
    assert bill["analysis_documents"] == before
    assert bill["analysis_documents"][0]["pdf_hash"] == "hash-1"

    # The next run sees the analysis read an older PDF and retries.
    calls = {"n": 0}

    def _analyze(titel, dnr, text, context_docs=None, **_):
        calls["n"] += 1
        return _analysis(_finding("hoch"))

    _patch_analyze(monkeypatch, _analyze)
    pipeline.run(conn)

    assert calls["n"] == 1
    bill = db.get_bill(conn, "1")
    assert bill["risk"] == "hoch"
    assert bill["analysis_documents"][0]["pdf_hash"] == "hash-neu"


def test_run_exit_1_when_all_attempts_fail(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1"), _doc("2")])
    _patch_pdf(monkeypatch)

    def _analyze(titel, dnr, text, context_docs=None, **_):
        raise RuntimeError("always boom")

    _patch_analyze(monkeypatch, _analyze)

    code = pipeline.run(conn)
    assert code == 1


def test_run_no_attempts_exits_0(conn, monkeypatch):
    # Skip-analysis makes zero attempts -> exit 0 even though nothing analyzed.
    _patch_dip(monkeypatch, [_doc("1")])
    code = pipeline.run(conn, skip_analysis=True)
    assert code == 0


# --------------------------------------------------------------------------- #
# --skip-analysis touches neither the PDF nor the Claude call
# --------------------------------------------------------------------------- #
def test_skip_analysis_does_not_analyze_or_touch_pdf(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])

    def _boom(*a, **k):
        raise AssertionError("must not be called under --skip-analysis")

    monkeypatch.setattr(pipeline.pdf_text, "get_text", _boom)
    _patch_analyze(monkeypatch, _boom)

    code = pipeline.run(conn, skip_analysis=True)
    assert code == 0

    bill = db.get_bill(conn, "1")
    assert bill is not None
    assert bill["status"] == "Überwiesen"  # metadata + status refreshed
    assert bill["risk"] is None  # but never analyzed


# --------------------------------------------------------------------------- #
# Concurrency: many bills through the worker pool, serial DB writes
# --------------------------------------------------------------------------- #
def test_run_concurrent_analyzes_all_bills(conn, monkeypatch):
    import threading

    docs = [_doc(str(i)) for i in range(1, 9)]
    _patch_dip(monkeypatch, docs)
    _patch_pdf(monkeypatch)

    active = {"now": 0, "peak": 0}
    lock = threading.Lock()
    gate = threading.Barrier(4, timeout=5)

    def _analyze(titel, dnr, text, context_docs=None, **_):
        with lock:
            active["now"] += 1
            active["peak"] = max(active["peak"], active["now"])
        gate.wait()  # forces ≥4 analyses to overlap before any finishes
        with lock:
            active["now"] -= 1
        return _analysis(_finding("mittel"))

    _patch_analyze(monkeypatch, _analyze)

    code = pipeline.run(conn, concurrency=4)
    assert code == 0
    assert active["peak"] >= 4
    for i in range(1, 9):
        assert db.get_bill(conn, str(i))["risk"] == "mittel"


def test_run_concurrency_floor_is_one(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: _analysis(_finding("niedrig")),
    )
    assert pipeline.run(conn, concurrency=0) == 0
    assert db.get_bill(conn, "1")["risk"] == "niedrig"


# --------------------------------------------------------------------------- #
# --bill keeps only the named Drucksachen (shared by every pass)
# --------------------------------------------------------------------------- #
def test_drucksachen_accepts_slash_dash_bare_and_commas():
    assert pipeline.drucksachen("21/1234") == ["21/1234"]
    assert pipeline.drucksachen("21-1234, 5") == ["21/1234", "21/5"]
    with pytest.raises(pipeline.argparse.ArgumentTypeError):
        pipeline.drucksachen("21/12a")
    with pytest.raises(pipeline.argparse.ArgumentTypeError):
        pipeline.drucksachen("")


def test_bill_argument_is_repeatable_and_none_when_absent():
    parser = pipeline.argparse.ArgumentParser()
    pipeline.add_bill_argument(parser, "process")
    assert parser.parse_args([]).bill is None
    assert parser.parse_args(["--bill", "21/1,2", "--bill", "21-3"]).bill == ["21/1", "21/2", "21/3"]


def test_run_bill_processes_only_the_named_bills(conn, monkeypatch):
    analyzed = []

    def _analyze(titel, dnr, text, context_docs=None, **_):
        analyzed.append(dnr)
        return _analysis(_finding("niedrig"))

    _patch_dip(monkeypatch, [_doc("1"), _doc("2"), _doc("3")])
    _patch_pdf(monkeypatch)
    _patch_analyze(monkeypatch, _analyze)

    assert pipeline.run(conn, bills=["21/2"]) == 0
    assert analyzed == ["21/2"]
    assert db.get_bill(conn, "1") is None  # not named: not even stored
    assert db.get_bill(conn, "3") is None
    # The due check still applies; --force overrides it.
    pipeline.run(conn, bills=["21/2"])
    assert analyzed == ["21/2"]
    pipeline.run(conn, bills=["21/2"], force=True)
    assert analyzed == ["21/2", "21/2"]


def test_run_unknown_bill_stops_before_anything_is_done(conn, monkeypatch):
    analyzed = []
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    _patch_analyze(monkeypatch, lambda *a, **k: analyzed.append(a) or _analysis())

    assert pipeline.run(conn, bills=["21/1", "21/9"]) == pipeline.EXIT_UNKNOWN_BILL
    assert analyzed == []
    assert db.get_bill(conn, "1") is None


# --------------------------------------------------------------------------- #
# --limit caps the bills that reach the Claude call, newest first
# --------------------------------------------------------------------------- #
def test_run_limit_caps_due_bills_not_fetched_ones(conn, monkeypatch):
    # DIP lists newest first; "1" is analyzed and unchanged, so it is not due.
    _patch_dip(monkeypatch, [_doc("1"), _doc("2"), _doc("3"), _doc("4")])
    _patch_pdf(monkeypatch)
    analyzed = []

    def _analyze(titel, dnr, text, context_docs=None, **_):
        analyzed.append(dnr)
        return _analysis(_finding("niedrig"))

    _patch_analyze(monkeypatch, _analyze)
    pipeline.run(conn, limit=None, concurrency=1)  # "1"-"4" analyzed
    conn.execute("UPDATE bills SET analysis_id = NULL WHERE id IN ('2', '3', '4')")
    analyzed.clear()

    assert pipeline.run(conn, limit=2, concurrency=1) == 0
    assert sorted(analyzed) == ["21/2", "21/3"]
    assert db.get_bill(conn, "4")["risk"] is None  # over the limit, still due
    assert db.get_bill(conn, "1")["risk"] == "niedrig"


def test_run_limit_does_not_count_oversize_bills(conn, monkeypatch):
    monkeypatch.setattr(config, "BATCHED_ANALYSIS", False)  # over the limit is too long
    _patch_dip(monkeypatch, [_doc("1"), _doc("2")])
    monkeypatch.setattr(
        pipeline.pdf_text, "get_text",
        lambda url, cache_key=None: (
            "x" * (pipeline.global_analysis.MAX_INPUT_CHARS + 1) if url.endswith("/1.pdf") else "Text."
        ),
    )
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: _analysis(_finding("niedrig")),
    )
    pipeline.run(conn, limit=1, concurrency=1)
    assert db.get_bill(conn, "1")["risk"] is None  # oversize, stored unanalyzed
    assert db.get_bill(conn, "2")["risk"] == "niedrig"


def test_run_limit_keeps_slot_across_retries(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1"), _doc("2")])
    _patch_pdf(monkeypatch)
    calls = []

    def _analyze(titel, dnr, text, context_docs=None, **_):
        calls.append(dnr)
        if len(calls) == 1:
            raise RuntimeError("transient")
        return _analysis(_finding("niedrig"))

    _patch_analyze(monkeypatch, _analyze)
    pipeline.run(conn, limit=1, concurrency=1, max_attempts=2)
    assert calls == ["21/1", "21/1"]
    assert db.get_bill(conn, "1")["risk"] == "niedrig"
    assert db.get_bill(conn, "2") is None


def test_run_limit_leaves_due_bill_over_limit_untouched(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1"), _doc("2")])
    _patch_pdf(monkeypatch)
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: _analysis(_finding("niedrig")),
    )
    pipeline.run(conn, limit=1, concurrency=1)
    assert db.get_bill(conn, "1")["risk"] == "niedrig"
    assert db.get_bill(conn, "2") is None


# --------------------------------------------------------------------------- #
# Retries and the per-run error log
# --------------------------------------------------------------------------- #
def test_run_retries_failed_bill_and_logs_the_attempt(conn, monkeypatch, runs_dir):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    calls = {"n": 0}

    def _analyze(titel, dnr, text, context_docs=None, **_):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient boom")
        return _analysis(_finding("mittel"))

    _patch_analyze(monkeypatch, _analyze)

    code = pipeline.run(conn)  # default max_attempts = 2
    assert code == 0
    assert calls["n"] == 2
    assert db.get_bill(conn, "1")["risk"] == "mittel"

    records = _error_records(runs_dir)
    assert len(records) == 1
    record = records[0]
    assert record["dokumentnummer"] == "21/1"
    assert record["phase"] == "attempted"
    assert record["attempt"] == 1
    assert record["max_attempts"] == 2
    assert record["final"] is False
    assert record["error_type"] == "RuntimeError"
    assert "transient boom" in record["error"]
    assert "RuntimeError" in record["traceback"]


def _traced_run_query(fail_first: bool):
    """A ``run_query`` stand-in that streams one message through ``on_message``."""
    from types import SimpleNamespace

    from backend.llm import structured

    calls = {"n": 0}

    async def _run_query(user_message, on_message=None, **_):
        calls["n"] += 1
        on_message(SimpleNamespace(content=[SimpleNamespace(text=f"call {calls['n']}")]))
        if fail_first and calls["n"] == 1:
            raise RuntimeError("transient boom")
        return structured.StructuredRun(_analysis(_finding("mittel")), None, [], None, None)

    return _run_query


def test_run_traces_the_call_and_links_it_from_the_bill(conn, monkeypatch, runs_dir):
    from backend import tracelog

    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    monkeypatch.setattr(pipeline.global_analysis, "run_query", _traced_run_query(False))

    assert pipeline.run(conn) == 0
    trace = db.get_bill(conn, "1")["analysis_trace"]
    assert trace.endswith("/traces/21-1.jsonl")
    header, messages, footer = tracelog.read(runs_dir / trace)
    assert header["doc"] == "21/1" and header["attempt"] == 1
    assert header["prompt_version"] == config.PROMPT_VERSION
    assert header["inputs"][0]["typ"] == "gesetzentwurf"
    assert len(messages) == 1 and footer["ok"] is True


def test_run_keeps_the_failed_attempts_trace_beside_the_retry(conn, monkeypatch, runs_dir):
    from backend import tracelog

    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    monkeypatch.setattr(pipeline.global_analysis, "run_query", _traced_run_query(True))

    assert pipeline.run(conn) == 0
    (run_dir,) = runs_dir.iterdir()
    first = run_dir / "traces" / "21-1.jsonl"
    second = run_dir / "traces" / "21-1.attempt-2.jsonl"
    assert tracelog.read(first)[2]["ok"] is False
    assert tracelog.read(second)[2]["ok"] is True
    assert db.get_bill(conn, "1")["analysis_trace"] == f"{run_dir.name}/traces/21-1.attempt-2.jsonl"
    assert (run_dir / "errors.jsonl").exists()


def test_run_logs_every_attempt_up_to_final_threshold(conn, monkeypatch, runs_dir):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)

    def _analyze(titel, dnr, text, context_docs=None, **_):
        raise RuntimeError("always boom")

    _patch_analyze(monkeypatch, _analyze)

    code = pipeline.run(conn)  # default max_attempts = 2
    assert code == 1
    # Metadata still persisted, analysis never succeeded.
    assert db.get_bill(conn, "1")["risk"] is None

    records = _error_records(runs_dir)
    assert [r["attempt"] for r in records] == [1, 2]
    assert [r["final"] for r in records] == [False, True]
    assert all(r["max_attempts"] == 2 for r in records)


def test_run_max_attempts_one_disables_retry(conn, monkeypatch, runs_dir):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    calls = {"n": 0}

    def _analyze(titel, dnr, text, context_docs=None, **_):
        calls["n"] += 1
        raise RuntimeError("boom")

    _patch_analyze(monkeypatch, _analyze)

    pipeline.run(conn, max_attempts=1)
    assert calls["n"] == 1

    records = _error_records(runs_dir)
    assert len(records) == 1
    assert records[0]["final"] is True


def test_run_metadata_failure_is_retried_and_logged(conn, monkeypatch, runs_dir):
    _patch_dip(monkeypatch, [_doc("1")])

    def _boom_status(vorgang_id):
        raise RuntimeError("DIP down")

    monkeypatch.setattr(pipeline.dip_client, "fetch_vorgang", _boom_status)

    pipeline.run(conn)
    # Metadata-phase failures leave no row.
    assert db.get_bill(conn, "1") is None

    records = _error_records(runs_dir)
    assert len(records) == 2
    assert all(r["phase"] == "metadata" for r in records)
    assert "DIP down" in records[0]["error"]


def test_run_takes_status_from_vorgang_sweep(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1"), _doc("2")])
    _patch_pdf(monkeypatch)
    monkeypatch.setattr(
        pipeline.dip_client,
        "fetch_vorgaenge",
        lambda: {"v1": {"status": "Verkündet", "vorgang_datum": "2026-03-05"}},
    )
    fetched = []

    def _vorgang(vorgang_id):
        fetched.append(vorgang_id)
        return {"status": "Überwiesen", "vorgang_datum": "2026-01-20"}

    monkeypatch.setattr(pipeline.dip_client, "fetch_vorgang", _vorgang)
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: _analysis(_finding("niedrig")),
    )

    pipeline.run(conn)
    assert db.get_bill(conn, "1")["status"] == "Verkündet"
    assert db.get_bill(conn, "1")["vorgang_datum"] == "2026-03-05"
    assert db.get_bill(conn, "2")["status"] == "Überwiesen"  # not in the sweep
    assert db.get_bill(conn, "2")["vorgang_datum"] == "2026-01-20"
    assert fetched == ["v2"]


def test_run_vorgang_sweep_failure_falls_back_per_bill(conn, monkeypatch, runs_dir):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)

    def _boom():
        raise RuntimeError("DIP down")

    monkeypatch.setattr(pipeline.dip_client, "fetch_vorgaenge", _boom)
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: _analysis(_finding("niedrig")),
    )

    assert pipeline.run(conn) == 0
    assert db.get_bill(conn, "1")["status"] == "Überwiesen"
    records = _error_records(runs_dir)
    assert [r["phase"] for r in records] == ["vorgaenge"]


def test_run_without_errors_writes_no_error_file(conn, monkeypatch, runs_dir):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: _analysis(_finding("niedrig")),
    )

    assert pipeline.run(conn) == 0
    assert not runs_dir.exists()


# --------------------------------------------------------------------------- #
# Beschlussempfehlungen: catalogued in bill_documents and analysis inputs
# --------------------------------------------------------------------------- #
def _be_doc(doc_id: str, *vorgang_ids: str, **overrides) -> dict:
    """A minimal DIP Beschlussempfehlung covering the given Vorgänge."""
    base = {
        "id": doc_id,
        "dokumentnummer": f"21/{doc_id}",
        "titel": f"Beschlussempfehlung {doc_id}",
        "datum": "2026-03-01",
        "aktualisiert": "2026-03-02T10:00:00",
        "pdf_hash": f"hash-{doc_id}",
        "fundstelle": {"pdf_url": f"https://example.org/{doc_id}.pdf"},
        "vorgangsbezug": [{"id": v} for v in vorgang_ids],
    }
    base.update(overrides)
    return base


def _patch_be(monkeypatch, documents):
    monkeypatch.setattr(
        pipeline.dip_client, "fetch_beschlussempfehlungen", lambda: documents
    )


def _related_ids(conn, bill_id):
    return [d["document_id"] for d in db.get_bill_documents(conn, bill_id)]


def test_run_catalogues_beschlussempfehlungen_under_skip_analysis(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1"), _doc("2")])
    _patch_be(monkeypatch, [_be_doc("900", "v1", "v2"), _be_doc("901", "v1"), _be_doc("902", "vX")])

    assert pipeline.run(conn, skip_analysis=True) == 0

    assert _related_ids(conn, "1") == ["900", "901"]
    assert _related_ids(conn, "2") == ["900"]
    row = db.get_bill_documents(conn, "2")[0]
    assert row["typ"] == "beschlussempfehlung"
    assert row["pdf_url"] == "https://example.org/900.pdf"


def test_run_new_beschlussempfehlung_triggers_reanalysis_with_its_text(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    monkeypatch.setattr(
        pipeline.pdf_text, "get_text",
        lambda url, cache_key=None: {"https://example.org/900.pdf": "BE-Text."}.get(
            url, "Entwurfstext."
        ),
    )
    calls = []

    def _analyze(titel, dnr, text, context_docs=None, **_):
        calls.append((dnr, text, context_docs))
        return _analysis()

    _patch_analyze(monkeypatch, _analyze)
    pipeline.run(conn)
    _patch_be(monkeypatch, [_be_doc("900", "v1")])
    pipeline.run(conn)
    pipeline.run(conn)

    assert calls == [
        ("21/1", "Entwurfstext.", []),
        ("21/1", "Entwurfstext.", [("21/900", "BE-Text.")]),
    ]
    documents = db.get_bill(conn, "1")["analysis_documents"]
    assert [(d["document_id"], d["typ"], d["text_chars"]) for d in documents] == [
        ("1", "gesetzentwurf", len("Entwurfstext.")),
        ("900", "beschlussempfehlung", len("BE-Text.")),
    ]


def test_run_beschlussempfehlungen_are_sent_in_date_order(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    _patch_be(monkeypatch, [
        _be_doc("902", "v1", datum="2026-05-01"),
        _be_doc("901", "v1", datum="2026-04-01"),
    ])
    seen = []
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: seen.append(
            [n for n, _ in context_docs]
        ) or _analysis(),
    )
    pipeline.run(conn)
    assert seen == [["21/901", "21/902"]]


def test_run_one_beschlussempfehlung_covering_two_bills(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1"), _doc("2")])
    _patch_pdf(monkeypatch)
    _patch_be(monkeypatch, [_be_doc("900", "v1", "v2")])
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: _analysis(),
    )
    pipeline.run(conn)
    for bill_id in ("1", "2"):
        ids = [d["document_id"] for d in db.get_bill(conn, bill_id)["analysis_documents"]]
        assert ids == [bill_id, "900"]


def test_run_vanished_beschlussempfehlung_reanalyzes(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    _patch_be(monkeypatch, [_be_doc("900", "v1")])
    calls = []
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: calls.append(context_docs) or _analysis(),
    )
    pipeline.run(conn)
    _patch_be(monkeypatch, [])
    pipeline.run(conn)
    assert calls == [[("21/900", "Ein Gesetzestext.")], []]
    assert _related_ids(conn, "1") == []


def test_run_failed_sweep_uses_stored_catalog_and_does_not_reanalyze(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    _patch_be(monkeypatch, [_be_doc("900", "v1")])
    calls = []
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: calls.append(dnr) or _analysis(),
    )
    pipeline.run(conn)

    def _boom():
        raise RuntimeError("DIP down")

    monkeypatch.setattr(pipeline.dip_client, "fetch_beschlussempfehlungen", _boom)
    pipeline.run(conn)
    assert calls == ["21/1"]

    # Forced, the stored catalog row is still an input.
    seen = []
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: seen.append(context_docs) or _analysis(),
    )
    pipeline.run(conn, force=True)
    assert seen == [[("21/900", "Ein Gesetzestext.")]]


# --------------------------------------------------------------------------- #
# Oversize inputs are skipped, never truncated
# --------------------------------------------------------------------------- #
def _patch_sizes(monkeypatch, sizes: dict[str, int]):
    monkeypatch.setattr(
        pipeline.pdf_text, "get_text", lambda url, cache_key=None: "x" * sizes[url]
    )


def _count_calls(monkeypatch) -> list:
    calls = []
    _patch_analyze(
        monkeypatch,
        lambda titel, dnr, text, context_docs=None, **_: calls.append(dnr) or _analysis(),
    )
    return calls


def test_run_oversize_entwurf_is_skipped(conn, monkeypatch):
    monkeypatch.setattr(config, "BATCHED_ANALYSIS", False)
    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100)
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_sizes(monkeypatch, {"https://example.org/1.pdf": 101})
    calls = _count_calls(monkeypatch)

    assert pipeline.run(conn) == 0
    assert calls == []
    bill = db.get_bill(conn, "1")
    assert bill["risk"] is None
    assert bill["analysis_documents"] == []


def test_run_oversize_sum_keeps_previous_analysis(conn, monkeypatch, runs_dir):
    monkeypatch.setattr(config, "BATCHED_ANALYSIS", False)
    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100)
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_sizes(monkeypatch, {
        "https://example.org/1.pdf": 60, "https://example.org/900.pdf": 41,
    })
    calls = _count_calls(monkeypatch)
    pipeline.run(conn)
    _patch_be(monkeypatch, [_be_doc("900", "v1")])
    pipeline.run(conn)

    assert calls == ["21/1"]
    documents = db.get_bill(conn, "1")["analysis_documents"]
    assert [d["document_id"] for d in documents] == ["1"]
    assert _related_ids(conn, "1") == ["900"]
    assert not runs_dir.exists()


def test_run_input_exactly_at_limit_is_analyzed(conn, monkeypatch):
    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100)
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_be(monkeypatch, [_be_doc("900", "v1")])
    _patch_sizes(monkeypatch, {
        "https://example.org/1.pdf": 60, "https://example.org/900.pdf": 40,
    })
    calls = _count_calls(monkeypatch)
    pipeline.run(conn)
    assert calls == ["21/1"]


def test_run_vanished_beschlussempfehlung_is_removed(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_be(monkeypatch, [_be_doc("900", "v1")])
    pipeline.run(conn, skip_analysis=True)
    _patch_be(monkeypatch, [])
    pipeline.run(conn, skip_analysis=True)
    assert _related_ids(conn, "1") == []


def test_run_failed_sweep_keeps_stored_documents(conn, monkeypatch, runs_dir):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_be(monkeypatch, [_be_doc("900", "v1")])
    pipeline.run(conn, skip_analysis=True)

    def _boom():
        raise RuntimeError("DIP down")

    monkeypatch.setattr(pipeline.dip_client, "fetch_beschlussempfehlungen", _boom)
    assert pipeline.run(conn, skip_analysis=True) == 0

    assert _related_ids(conn, "1") == ["900"]
    assert db.get_bill(conn, "1")["status"] == "Überwiesen"  # run continued
    records = _error_records(runs_dir)
    assert [r["phase"] for r in records] == ["beschlussempfehlungen"]


def test_run_failed_analysis_still_catalogues(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    _patch_be(monkeypatch, [_be_doc("900", "v1")])

    def _boom(titel, dnr, text, context_docs=None, **_):
        raise RuntimeError("Claude down")

    _patch_analyze(monkeypatch, _boom)
    pipeline.run(conn, max_attempts=1)
    assert _related_ids(conn, "1") == ["900"]


# --------------------------------------------------------------------------- #
# Quotes are located in the documents the analysis read
# --------------------------------------------------------------------------- #
def test_run_stores_where_a_quote_stands(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    monkeypatch.setattr(
        pipeline.pdf_text, "get_pages",
        lambda url, cache_key=None: ["Seite eins.", "Die Frist be-\nträgt drei Monate. Ende."],
    )
    finding = _finding()
    finding.quote = "Die Frist beträgt drei Monate."
    _patch_analyze(
        monkeypatch,
        lambda *a, **k: BillAnalysis(summary="S", findings=[finding, _finding()]),
    )

    assert pipeline.run(conn) == 0

    located, unlocated = db.get_bill(conn, "1")["findings"]
    assert located["location"] == {
        "document_id": "1",
        "page": 2,
        "before": "Seite eins. ",
        "match": "Die Frist beträgt drei Monate.",
        "after": " Ende.",
    }
    assert unlocated["location"] is None


def test_unreadable_pages_do_not_cost_the_analysis(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)

    def _boom(url, cache_key=None):
        raise RuntimeError("no pages")

    monkeypatch.setattr(pipeline.pdf_text, "get_pages", _boom)
    _patch_analyze(
        monkeypatch,
        lambda *a, **k: BillAnalysis(summary="S", findings=[_finding()]),
    )

    assert pipeline.run(conn) == 0

    bill = db.get_bill(conn, "1")
    assert bill["risk"] == "mittel"
    assert bill["findings"][0]["location"] is None


# --------------------------------------------------------------------------- #
# Bestandsrecht context
# --------------------------------------------------------------------------- #
def _bestandsrecht_context(*units):
    """A retrieved context of ``(id, rolle, text)`` units, without a model call or GII."""
    from backend import bestandsrecht
    from backend.bestandsrecht.reference import Reference, Resolved
    from backend.bestandsrecht.resolve import Resolution

    resolved = [Resolved(i, "§ " + i.split("__")[1],
                         Reference(gesetz="Wehrpflichtgesetz", paragraph="§ x", rolle=rolle,
                                   beleg="x"))
                for i, rolle, _ in units]
    fetched = [bestandsrecht.Fetched(i, "WPflG", "§ " + i.split("__")[1], "", None,
                                     "20260506120000", text, f"sha-{i}") for i, _, text in units]
    return bestandsrecht.Context(
        bestandsrecht.Selected([], [], {"model": "haiku", "cost_usd": 0.02}),
        Resolution(resolved, [], {}), fetched)


def _patch_provide(monkeypatch, *units, seen=None):
    """Serve ``units`` as every bill's existing law."""
    import json

    monkeypatch.setattr(pipeline.gii_index, "load", lambda: [])

    def provide(titel, text, **kwargs):
        if seen is not None:
            seen.append(kwargs)
        if kwargs.get("log") is not None:
            kwargs["log"].parent.mkdir(parents=True, exist_ok=True)
            kwargs["log"].write_text(json.dumps({"ids": [u[0] for u in units]}), encoding="utf-8")
        return _bestandsrecht_context(*units)

    monkeypatch.setattr(pipeline.bestandsrecht, "provide", provide)


def _messages(monkeypatch) -> list[str]:
    """Stand in for the Claude call; returns the list of messages sent."""
    from backend.llm import structured

    messages = []

    async def run_query(user_message, on_message=None, **_):
        messages.append(user_message)
        return structured.StructuredRun(_analysis(_finding()), None, [], None, None)

    monkeypatch.setattr(pipeline.global_analysis, "run_query", run_query)
    return messages


UNITS = (("wehrpflg/__2", "geaendert", "Alter Text von § 2."),
         ("wehrpflg/__3", "verwiesen", "Alter Text von § 3."))


def test_run_feeds_the_existing_law_records_and_traces_it(conn, monkeypatch, runs_dir, tmp_path):
    import json

    from backend import tracelog

    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    monkeypatch.setattr(config, "GII_DIR", str(tmp_path / "gii"))
    seen = []
    _patch_provide(monkeypatch, *UNITS, seen=seen)
    messages = _messages(monkeypatch)

    assert pipeline.run(conn, bestandsrecht_context=True) == 0
    (message,) = messages
    assert message.index("<entwurfstext>") < message.index('<geltende-fassung gesetz="WPflG"')
    assert "Alter Text von § 3." in message

    (call,) = seen
    assert call["freeze_dir"] == tmp_path / "gii" / "frozen" / "21-1"
    assert call["trace"].name == "21-1.select.jsonl"
    assert call["log"].parent.name == "bestandsrecht"
    logged = json.loads(call["log"].read_text(encoding="utf-8"))
    assert logged["ids"] == ["wehrpflg/__2", "wehrpflg/__3"]  # provide's log, kept
    assert logged["fit"]["decision"] == "vollstaendig"
    assert logged["fit"]["budget"] == (
        pipeline.global_analysis.MAX_INPUT_CHARS - len("Ein Gesetzestext."))

    stored = db.get_bill(conn, "1")
    documents = stored["analysis_documents"]
    assert [d["typ"] for d in documents] == ["gesetzentwurf", "bestandsrecht", "bestandsrecht"]
    assert documents[1]["rolle"] == "geaendert" and documents[1]["pdf_hash"] == "sha-wehrpflg/__2"
    assert stored["prompt_version"] == config.PROMPT_VERSION

    header, _, _ = tracelog.read(runs_dir / stored["analysis_trace"])
    assert header["bestandsrecht_context"] is True
    assert header["pipeline"] == "global"
    assert header["bestandsrecht"]["decision"] == "vollstaendig"
    assert header["bestandsrecht"]["selection"]["model"] == "haiku"
    assert header["bestandsrecht"]["fed_count"] == 2
    assert header["inputs"][2] == {"typ": "bestandsrecht", "dokumentnummer": "§ 3 WPflG",
                                   "document_id": "wehrpflg/__3", "pdf_hash": "sha-wehrpflg/__3",
                                   "text_chars": documents[2]["text_chars"],
                                   "rolle": "verwiesen"}


def test_run_over_budget_feeds_the_amended_paragraphs_or_none_but_still_analyzes(
        conn, monkeypatch, caplog):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch, text="x" * 100)
    _patch_provide(monkeypatch, *UNITS)
    sent = _messages(monkeypatch)
    block = len("§ 2\nAlter Text von § 2.")
    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100 + block)

    assert pipeline.run(conn, bestandsrecht_context=True) == 0
    assert 'paragraph="§ 2"' in sent[0] and 'paragraph="§ 3"' not in sent[0]
    assert "only the 1 amended § fed" in caplog.text

    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100 + block - 1)
    assert pipeline.run(conn, force=True, bestandsrecht_context=True) == 0
    assert "<geltende-fassung" not in sent[1]
    assert "analyzing without it" in caplog.text
    stored = db.get_bill(conn, "1")
    assert stored["risk"] is not None
    assert [d["typ"] for d in stored["analysis_documents"]] == ["gesetzentwurf"]


def test_switching_the_context_on_reanalyzes_only_with_force(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    seen = []
    _patch_provide(monkeypatch, *UNITS, seen=seen)
    _messages(monkeypatch)

    pipeline.run(conn, bestandsrecht_context=False)
    pipeline.run(conn, bestandsrecht_context=True)
    assert seen == []  # analyzed and unchanged: the switch alone is no reason
    assert [d["typ"] for d in db.get_bill(conn, "1")["analysis_documents"]] == ["gesetzentwurf"]

    pipeline.run(conn, force=True, bestandsrecht_context=True)
    assert len(seen) == 1
    stored = db.get_bill(conn, "1")["analysis_documents"]
    assert [d["typ"] for d in stored].count("bestandsrecht") == 2

    pipeline.run(conn, bestandsrecht_context=False)
    assert db.get_bill(conn, "1")["analysis_documents"] == stored  # off again: kept


def test_needs_analysis_ignores_the_existing_law_an_analysis_read():
    existing = _stored(analysis_documents=[
        pipeline.entwurf_document(_fresh()),
        {"document_id": "wehrpflg/__2", "typ": "bestandsrecht", "pdf_hash": "sha"}])
    assert pipeline.needs_analysis(existing, _inputs(), force=False) is False
    changed = _inputs(pdf_hash="hash-new")
    assert "bestandsrecht" not in pipeline._decision_reason(existing, changed, force=False)


def test_locate_findings_skips_the_existing_law(monkeypatch):
    opened = []
    monkeypatch.setattr(pipeline.pdf_text, "get_pages",
                        lambda url, cache_key=None: opened.append(url) or ["Zitat steht hier."])
    documents = [{"document_id": "wehrpflg/__2", "typ": "bestandsrecht",
                  "pdf_url": "https://www.gesetze-im-internet.de/wehrpflg/__2.html"},
                 pipeline.entwurf_document(_fresh(pdf_url="https://example.org/1.pdf"))]
    (located,) = pipeline.locate_findings([{"quote": "Zitat steht hier"}], documents)
    assert opened == ["https://example.org/1.pdf"]
    assert located["location"]["document_id"] == "1"


def test_a_failed_selection_fails_the_attempt(conn, monkeypatch, runs_dir):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch)
    monkeypatch.setattr(pipeline.gii_index, "load", lambda: [])

    def provide(*args, **kwargs):
        raise RuntimeError("selection failed")

    monkeypatch.setattr(pipeline.bestandsrecht, "provide", provide)
    _patch_analyze(monkeypatch, lambda *a, **k: _analysis())

    assert pipeline.run(conn, bestandsrecht_context=True) == 1
    assert db.get_bill(conn, "1")["risk"] is None
    assert [r["error"] for r in _error_records(runs_dir)] == ["selection failed"] * 2


def test_the_list_of_laws_is_loaded_only_with_the_context_on(conn, monkeypatch):
    _patch_dip(monkeypatch, [])

    def load():
        raise RuntimeError("GII down")

    monkeypatch.setattr(pipeline.gii_index, "load", load)
    assert pipeline.run(conn, bestandsrecht_context=False) == 0
    with pytest.raises(RuntimeError, match="GII down"):
        pipeline.run(conn, bestandsrecht_context=True)


# --------------------------------------------------------------------------- #
# The batched pipeline
# --------------------------------------------------------------------------- #
from backend.analysis.batched_analysis.combining import Combination  # noqa: E402
from backend.llm import structured  # noqa: E402

from . import batched_fixtures as fx  # noqa: E402


def _batched_calls(monkeypatch, fail_batch: str | None = None, fail_combining: bool = False):
    """``structured.run`` for the batch and combining calls: one ``hoch`` finding per
    batch; the first call of the batch reading ``fail_batch`` fails."""
    calls = []
    failed = []

    async def run(message, options, model, schema, on_message=None):
        if model is Combination:
            calls.append("combining")
            if fail_combining:
                raise structured.StructuredOutputError("no answer", [], None)
            return structured.StructuredRun(Combination(withdrawn=[], summary="Gesamt."),
                                            None, [], None, None)
        calls.append("batch")
        if fail_batch and fail_batch in message and not failed:
            failed.append(True)
            raise structured.StructuredOutputError("boom", [], None)
        return structured.StructuredRun(_analysis(_finding("hoch")), None, [], None, None)

    monkeypatch.setattr(structured, "run", run)
    return calls


def _texts(monkeypatch, texts: dict[str, str]):
    monkeypatch.setattr(pipeline.pdf_text, "get_text", lambda url, cache_key=None: texts[url])


def _one_run_dir(runs_dir):
    (run_dir,) = [p for p in runs_dir.iterdir() if p.is_dir()]
    return run_dir


def test_run_batches_a_bill_over_the_one_call_limit(conn, monkeypatch, runs_dir):
    import json

    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100)
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch, fx.DRAFT)
    global_calls = _count_calls(monkeypatch)
    calls = _batched_calls(monkeypatch)

    assert pipeline.run(conn) == 0
    assert global_calls == [] and calls.count("combining") == 1 and calls.count("batch") >= 2
    bill = db.get_bill(conn, "1")
    assert bill["risk"] == "hoch" and bill["summary"] == "Gesamt."
    run_dir = _one_run_dir(runs_dir)
    assert bill["analysis_trace"] == f"{run_dir.name}/batches/21-1.json"
    manifest = json.loads((run_dir / "batches" / "21-1.json").read_text())
    assert manifest["status"] == "ok" and manifest["batched_version"] == config.BATCHED_VERSION
    assert (run_dir / "batches" / "21-1.html").is_file()
    traces = sorted(p.name for p in (run_dir / "traces").iterdir())
    assert traces == sorted([f"21-1.batch-{b['key']}.jsonl" for b in manifest["batches"]]
                            + ["21-1.combining.jsonl"])
    header = json.loads((run_dir / "traces" / "21-1.combining.jsonl").read_text().splitlines()[0])
    assert header["pass"] == "lektor" and header["pipeline"] == "batched"
    assert header["manifest"] == bill["analysis_trace"]


def test_run_counts_analyses_per_pipeline(conn, monkeypatch, caplog):
    import logging

    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100)
    monkeypatch.setattr(config, "BATCHED_MAX_CHARS", 5_000)
    _patch_dip(monkeypatch, [_doc("1"), _doc("2"), _doc("3")])
    _texts(monkeypatch, {"https://example.org/1.pdf": fx.DRAFT,
                         "https://example.org/2.pdf": "Kurz.",
                         "https://example.org/3.pdf": "x" * 5_001})
    _count_calls(monkeypatch)
    _batched_calls(monkeypatch)

    with caplog.at_level(logging.INFO, logger="llm_lesung.pipeline"):
        pipeline.run(conn, concurrency=1)
    summary = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("Summary"))
    assert "analyzed=2 (global=1, batched=1)" in summary and "too_long=1" in summary
    assert db.get_bill(conn, "3")["risk"] is None
    assert any("too_long: 5001 chars vs 5000" in r.getMessage() for r in caplog.records)


def test_run_forced_pipelines(conn, monkeypatch):
    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100)
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch, fx.DRAFT)
    global_calls = _count_calls(monkeypatch)
    calls = _batched_calls(monkeypatch)

    pipeline.run(conn, lektor_pipeline="global")  # over the one-call limit: too long
    assert db.get_bill(conn, "1")["risk"] is None and not calls and not global_calls

    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 1_000_000)
    pipeline.run(conn, lektor_pipeline="batched")  # within it, batched all the same
    assert "combining" in calls and not global_calls


def test_run_batched_off_leaves_long_bills_too_long(conn, monkeypatch):
    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100)
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch, fx.DRAFT)
    calls = _batched_calls(monkeypatch)
    pipeline.run(conn, batched=False)
    assert not calls and db.get_bill(conn, "1")["risk"] is None


def test_changing_the_threshold_or_switch_reanalyzes_nothing(conn, monkeypatch):
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch, fx.DRAFT)
    global_calls = _count_calls(monkeypatch)
    calls = _batched_calls(monkeypatch)
    pipeline.run(conn)  # within the one-call limit: global
    assert global_calls == ["21/1"]

    monkeypatch.setattr(config, "BATCHED_ABOVE_CHARS", 100)
    pipeline.run(conn)
    pipeline.run(conn, lektor_pipeline="batched")
    assert global_calls == ["21/1"] and calls == []


def test_failed_coverage_keeps_the_previous_analysis(conn, monkeypatch, runs_dir):
    import json

    from backend.analysis import batched_analysis
    from backend.analysis.batched_analysis.batch_preparation import (
        IncompleteCoverage,
        build_batches,
    )

    _patch_dip(monkeypatch, [_doc("1")])
    _texts(monkeypatch, {"https://example.org/1.pdf": fx.DRAFT,
                         "https://example.org/900.pdf": fx.BEMPF})
    _count_calls(monkeypatch)
    pipeline.run(conn)
    before = db.get_bill(conn, "1")

    def incomplete(draft, bempfs, existing, limits):
        raise IncompleteCoverage(build_batches(draft, bempfs, existing, limits))

    monkeypatch.setattr(batched_analysis, "prepare_batches", incomplete)
    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100)
    calls = _batched_calls(monkeypatch)
    _patch_be(monkeypatch, [_be_doc("900", "v1")])  # a new input: due again
    assert pipeline.run(conn) == 1

    after = db.get_bill(conn, "1")
    assert not calls
    assert after["analysis_id"] == before["analysis_id"] and after["risk"] == before["risk"]
    records = _error_records(runs_dir)  # deterministic: recorded once, never retried
    assert [(r["phase"], r["final"]) for r in records] == [("batch_preparation", True)]
    (manifest,) = runs_dir.glob("*/batches/*.json")
    assert manifest.name == "21-1.json"
    manifest = json.loads(manifest.read_text())
    assert manifest["status"] == "batch_preparation failed" and manifest["check"]["before_slot"]


def test_a_bill_that_cannot_be_batched_claims_no_slot(conn, monkeypatch, runs_dir):
    from backend.analysis import batched_analysis

    def unparsable(text, drucksache=""):
        raise ValueError("no structure")

    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100)
    monkeypatch.setattr(batched_analysis.get_parser().__class__, "parse_draft",
                        lambda self, text, drucksache="": unparsable(text))
    _patch_dip(monkeypatch, [_doc("2"), _doc("1")])
    _texts(monkeypatch, {"https://example.org/2.pdf": fx.DRAFT, "https://example.org/1.pdf": "Kurz."})
    global_calls = _count_calls(monkeypatch)
    calls = _batched_calls(monkeypatch)

    pipeline.run(conn, limit=1, concurrency=1)
    assert global_calls == ["21/1"] and not calls  # 21/2 failed parsing without a slot
    assert [(r["phase"], r["final"]) for r in _error_records(runs_dir)] == [("parsing", True)]


def test_a_failed_batch_is_logged_as_phase_batch_and_retried(conn, monkeypatch, runs_dir):
    import json

    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100)
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch, fx.DRAFT)
    _batched_calls(monkeypatch, fail_batch="Inkrafttreten")

    assert pipeline.run(conn) == 0
    assert [r["phase"] for r in _error_records(runs_dir)] == ["batch"]
    run_dir = _one_run_dir(runs_dir)
    first = json.loads((run_dir / "batches" / "21-1.json").read_text())
    assert first["status"] == "batch failed"
    assert [b["outcome"]["ok"] for b in first["batches"]].count(False) == 1
    assert db.get_bill(conn, "1")["analysis_trace"] == f"{run_dir.name}/batches/21-1.attempt-2.json"
    assert (run_dir / "traces" / "21-1.attempt-2.combining.jsonl").is_file()


def test_a_failed_combining_call_is_logged_as_phase_combining(conn, monkeypatch, runs_dir):
    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100)
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch, fx.DRAFT)
    _batched_calls(monkeypatch, fail_combining=True)

    assert pipeline.run(conn, max_attempts=1) == 1
    assert [r["phase"] for r in _error_records(runs_dir)] == ["combining"]
    assert db.get_bill(conn, "1")["risk"] is None


def test_the_batched_pipeline_reads_the_existing_law_unfitted(conn, monkeypatch, runs_dir):
    from types import SimpleNamespace

    from backend.analysis import batched_analysis
    from backend.analysis.output import AnalysisOutput

    monkeypatch.setattr(pipeline.global_analysis, "MAX_INPUT_CHARS", 100)
    monkeypatch.setattr(pipeline.gii_index, "load", lambda: [])
    context = SimpleNamespace(existing_sections=lambda: list(fx.existing()),
                              summary=lambda: {"selected": 2})
    monkeypatch.setattr(pipeline, "provide_bestandsrecht", lambda *a, **k: context)
    _patch_dip(monkeypatch, [_doc("1")])
    _patch_pdf(monkeypatch, fx.DRAFT)
    seen = {}

    def analyse(inputs, **kwargs):
        seen["existing"] = inputs.existing
        seen["header"] = kwargs["header"]
        fed = batched_analysis._fed(batched_analysis.prepare(inputs, kwargs["settings"]))
        record = {"batches": [], "combination": {"withdrawn": [], "findings_in": 0},
                  "cost_usd": 0}
        return AnalysisOutput(_analysis(), "batched", [], record, None, fed)

    monkeypatch.setattr(batched_analysis, "analyse", analyse)
    pipeline.run(conn, bestandsrecht_context=True)

    assert seen["existing"] == fx.existing()  # every §, no fit
    assert seen["header"]["bestandsrecht"] == {"selected": 2}
    documents = db.get_bill(conn, "1")["analysis_documents"]
    assert [d["document_id"] for d in documents] == ["1", "bspg/__2", "bspg/__3"]
    assert not list(runs_dir.glob("*/bestandsrecht/*.json"))  # the fit log is the global's
