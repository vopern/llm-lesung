"""Unit tests for the reviewer run over the stored findings.

Fully offline: the PDF text, the existing law and the Claude call are patched.
"""

import json

import pytest

from backend import config, db, pipeline, review_pipeline
from backend.analysis.reviewer import ReviewMismatch, apply
from backend.analysis.schema import Review
from backend.bill_inputs import ExistingSection


@pytest.fixture()
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def runs_dir(tmp_path, monkeypatch):
    directory = tmp_path / "runs"
    monkeypatch.setattr(config, "PIPELINE_RUNS_DIR", str(directory))
    return directory


@pytest.fixture(autouse=True)
def pdf(monkeypatch):
    read = []

    def _get_text(url, cache_key=None):
        read.append(url)
        return f"Text aus {url}."

    monkeypatch.setattr(review_pipeline.pdf_text, "get_text", _get_text)
    return read


def _bill(bill_id: str, **overrides) -> dict:
    return {
        "id": bill_id,
        "dokumentnummer": f"21/{bill_id}",
        "wahlperiode": 21,
        "titel": f"Entwurf {bill_id}",
        "urheber": "Bundesregierung",
        "status": "Beschlussempfehlung liegt vor",
        "datum": "2026-01-01",
        "aktualisiert": f"2026-01-{int(bill_id):02d}T10:00:00",
        "pdf_url": f"https://example.org/{bill_id}.pdf",
        "pdf_hash": "abc",
    } | overrides


def _finding(severity="hoch", title="Verweis leer") -> dict:
    return {"severity": severity, "category": "referenz", "title": title,
            "description": "Beschreibung.", "quote": "§ 37 Absatz 1"}


def _store(conn, bill_id, findings, documents=None, risk="hoch", **overrides):
    bill = _bill(bill_id, **overrides)
    db.upsert_bill(conn, bill)
    if findings is None:
        return bill
    if documents is None:
        documents = [pipeline.entwurf_document(bill)]
    db.store_analysis(conn, bill_id, risk, "Lektor-Zusammenfassung.", "v7", "claude-x", documents,
                      findings, trace="20260101-000000/traces/x.jsonl")
    return bill


def _patch_review(monkeypatch, fail_on=(), answer=None):
    """Stand in for the Claude call: keeps F1 as mittel, rejects the rest."""
    calls = []

    def _review_bill(titel, dokumentnummer, text, items, **kwargs):
        calls.append({"doc": dokumentnummer, "text": text, "items": items} | kwargs)
        if dokumentnummer in fail_on:
            raise ReviewMismatch("missing: F2")
        review = answer(items) if answer else Review.model_validate({
            "findings": [{"source_ids": ["F1"], "affected": "Alle Antragsteller.",
                         "rubric": {"impact": "moderate", "likelihood": "likely"},
                         "highlight": True,
                         "category": "referenz", "title": "Verweis leer", "description": "Neu.",
                         "quote": None, "reasoning": "Auslegung repariert es wohl nicht sicher."}],
            "rejected": [{"id": c.id, "reasoning": "Nicht belegt."} for c in items[1:]],
        })
        return apply(items, review)

    monkeypatch.setattr(review_pipeline.reviewer, "review_bill", _review_bill)
    return calls


def _records(runs_dir):
    return {p.stem: json.loads(p.read_text(encoding="utf-8"))
            for p in runs_dir.glob("*-review/reviews/*.json")}


# --- selection ----------------------------------------------------------------
def test_select_skips_unanalyzed_bills_and_bills_without_findings(conn):
    _store(conn, "1", [_finding()])
    _store(conn, "2", [], risk="niedrig")
    _store(conn, "3", None)
    assert [b["id"] for b in review_pipeline.select_bills(conn)] == ["1"]


def test_select_filters_by_drucksache_severity_and_limit(conn):
    _store(conn, "1", [_finding("hoch")])
    _store(conn, "2", [_finding("niedrig")], risk="niedrig")
    _store(conn, "3", [_finding("mittel")], risk="mittel")
    assert [b["id"] for b in review_pipeline.select_bills(conn)] == ["3", "2", "1"]
    assert [b["id"] for b in review_pipeline.select_bills(conn, min_severity="mittel")] == ["3", "1"]
    assert [b["id"] for b in review_pipeline.select_bills(conn, min_severity="hoch")] == ["1"]
    assert [b["id"] for b in review_pipeline.select_bills(conn, bills=["21/2"])] == ["2"]
    assert [b["id"] for b in review_pipeline.select_bills(conn, limit=2)] == ["3", "2"]


# --- run ----------------------------------------------------------------------
def test_run_reads_the_analysis_documents_and_writes_the_review(conn, monkeypatch, runs_dir, pdf):
    bill = _bill("1")
    be = {"document_id": "900", "typ": "beschlussempfehlung", "dokumentnummer": "21/900",
          "pdf_url": "https://example.org/900.pdf", "pdf_hash": "be"}
    _store(conn, "1", [_finding(), _finding("mittel", "Frist")],
           documents=[pipeline.entwurf_document(bill), be])
    calls = _patch_review(monkeypatch)

    assert review_pipeline.run(conn) == 0

    assert pdf == ["https://example.org/1.pdf", "https://example.org/900.pdf"]
    call = calls[0]
    assert call["text"] == "Text aus https://example.org/1.pdf."
    assert call["context_docs"] == [("21/900", "Text aus https://example.org/900.pdf.")]
    assert call["bestandsrecht"] is None
    assert call["trace_fields"]["pass"] == "reviewer"
    assert call["trace_fields"]["reviewed_analysis"]["prompt_version"] == "v7"

    record = _records(runs_dir)["21-1"]
    assert record["analysis"]["model"] == "claude-x"
    assert record["review"]["model"] == config.REVIEW_MODEL
    assert [(o["id"], o["outcome"], o["from"], o["to"]) for o in record["outcomes"]] == [
        ("F1", "severity_changed", "hoch", "mittel"), ("F2", "invalid", "mittel", None)]
    assert record["findings"][0]["sources"][0]["title"] == "Verweis leer"
    assert record["rejected"][0]["source"]["title"] == "Frist"
    assert record["notes"] == []

    kept = record["findings"][0]
    assert (kept["highlight"], kept["affected"], kept["severity"]) == (
        True, "Alle Antragsteller.", "mittel")
    assert kept["rubric"] == {"impact": "moderate", "likelihood": "likely"}
    assert not list(runs_dir.glob("*-review/summary.md"))


def test_run_never_writes_the_database(conn, monkeypatch):
    _store(conn, "1", [_finding()])
    before = db.get_bill(conn, "1")
    _patch_review(monkeypatch)
    review_pipeline.run(conn)
    assert db.get_bill(conn, "1") == before


def test_run_feeds_existing_law_only_when_the_analysis_read_it(conn, monkeypatch, runs_dir):
    bill = _bill("1")
    law = {"document_id": "sg/__37", "typ": "bestandsrecht", "pdf_hash": "h37"}
    _store(conn, "1", [_finding()], documents=[pipeline.entwurf_document(bill), law])
    _store(conn, "2", [_finding()])
    provided = []

    class _Context:
        def existing_sections(self):
            return [ExistingSection("sg/__37", "SG", "§ 37", "Titel", None, "20260101",
                                    "Wortlaut.", "geaendert", ("SG",), (), "neu")]

        def summary(self):
            return {"references": 1}

    def _provide(bill, text, run_dir, attempt, entries):
        provided.append(bill["id"])
        return _Context()

    monkeypatch.setattr(review_pipeline.pipeline, "provide_bestandsrecht", _provide)
    monkeypatch.setattr(review_pipeline.gii_index, "load", lambda: ["entries"])
    recorded = _patch_review(monkeypatch)

    review_pipeline.run(conn, concurrency=1)

    calls = {c["doc"]: c for c in recorded}
    assert provided == ["1"]
    assert calls["21/1"]["bestandsrecht"] == [("SG", "§ 37", "2026-01-01", "§ 37 Titel\nWortlaut.")]
    assert calls["21/1"]["trace_fields"]["bestandsrecht"]["decision"] == "vollstaendig"
    assert calls["21/2"]["bestandsrecht"] is None
    assert _records(runs_dir)["21-1"]["notes"] == ["Bestandsrecht weicht von dem der Analyse ab"]


def test_run_notes_a_draft_changed_since_the_analysis(conn, monkeypatch, runs_dir):
    old = _bill("1", pdf_hash="old")
    _store(conn, "1", [_finding()], documents=[pipeline.entwurf_document(old)])
    _patch_review(monkeypatch)
    review_pipeline.run(conn)
    assert _records(runs_dir)["21-1"]["notes"] == ["Entwurf seit der Analyse geändert"]


def test_a_failed_bill_is_logged_and_the_run_continues(conn, monkeypatch, runs_dir):
    _store(conn, "1", [_finding()])
    _store(conn, "2", [_finding()])
    calls = _patch_review(monkeypatch, fail_on={"21/2"})

    assert review_pipeline.run(conn, max_attempts=2) == 0

    assert sorted(c["doc"] for c in calls) == ["21/1", "21/2", "21/2"]
    assert set(_records(runs_dir)) == {"21-1"}
    errors = [json.loads(line) for line in
              next(runs_dir.glob("*-review/errors.jsonl")).read_text().splitlines()]
    assert [(e["phase"], e["attempt"]) for e in errors] == [("review", 1), ("review", 2)]


def test_run_unknown_bill_stops_before_any_call(conn, monkeypatch):
    _store(conn, "1", [_finding()])
    calls = _patch_review(monkeypatch)
    assert review_pipeline.run(conn, bills=["21/9"]) == pipeline.EXIT_UNKNOWN_BILL
    assert calls == []


def test_run_fails_when_every_review_fails(conn, monkeypatch):
    _store(conn, "1", [_finding()])
    _patch_review(monkeypatch, fail_on={"21/1"})
    assert review_pipeline.run(conn, max_attempts=1) == 1


def test_oversize_input_is_skipped(conn, monkeypatch):
    _store(conn, "1", [_finding()])
    monkeypatch.setattr(review_pipeline.global_analysis, "MAX_INPUT_CHARS", 10)
    calls = _patch_review(monkeypatch)
    assert review_pipeline.run(conn) == 0
    assert calls == []
