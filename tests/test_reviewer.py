"""The reviewer's message, schema and the join of its answer onto the candidates.

No network and no Claude call.
"""

import json

import jsonschema
import pytest

from backend.analysis import document_blocks, global_analysis, reviewer
from backend.analysis.reviewer import Candidate, ReviewMismatch, apply, build_message
from backend.analysis.rubric import RUBRIC_SECTION
from backend.analysis.schema import Review, ReviewedFinding
from backend.analysis.style import STYLE_SECTION
from backend.llm import structured


def _findings() -> list[dict]:
    return [
        {"severity": "hoch", "category": "referenz", "title": "Verweis leer",
         "description": "§ 37 Abs. 1 Nr. 3 gibt es nicht mehr.", "quote": "§ 37 Absatz 1 Nummer 3"},
        {"severity": "mittel", "category": "datum", "title": "Frist", "description": "Zu kurz.",
         "quote": None},
        {"severity": "hoch", "category": "referenz", "title": "Verweis leer (2)",
         "description": "Derselbe Verweis.", "quote": "Nummer 3"},
    ]


# a rubric per severity
RUBRICS = {"hoch": {"impact": "major", "likelihood": "certain"},
           "mittel": {"impact": "moderate", "likelihood": "certain"},
           "niedrig": {"impact": "minor", "likelihood": "unlikely"}}


def _kept(source_ids, severity="hoch", **overrides) -> dict:
    return {"source_ids": source_ids, "affected": None, "rubric": RUBRICS[severity],
            "highlight": False, "category": "referenz",
            "title": "Verweis leer", "description": "Beschreibung.", "quote": None,
            "reasoning": "Weil."} | overrides


def _review(findings=(), rejected=()) -> Review:
    return Review.model_validate({"findings": list(findings),
                                  "rejected": list(rejected)})


def test_candidates_number_the_findings_and_name_their_source():
    items = reviewer.candidates(_findings())
    assert [c.id for c in items] == ["F1", "F2", "F3"]
    assert items[1] == Candidate("F2", "lektor", "mittel", "datum", "Frist", "Zu kurz.", None)
    assert reviewer.candidates(_findings(), source="run-b", start=4)[0].id == "F4"


def test_message_holds_the_lektors_documents_then_the_findings():
    items = reviewer.candidates(_findings())
    be, law = [("21/5", "BE.")], [("SG", "§ 37", "2025-01-01", "§ 37 Text")]
    message = build_message("Titel", "21/1", "Entwurf.", findings=items, context_docs=be,
                            bestandsrecht=law)
    documents = document_blocks.document_blocks("Titel", "21/1", "Entwurf.", be, law)
    assert documents in message
    lektor = global_analysis.build_message("Titel", "21/1", "Entwurf.", be, law)
    assert lektor.endswith(documents)
    assert message.index(documents) < message.index("<befunde>")
    assert message.endswith("</befunde>")
    # neither the Lektor's severity nor the procedural stage reaches the reviewer
    assert '<befund id="F1" quelle="lektor" category="referenz">' in message
    assert "severity" not in message
    assert "<urheber>" not in message and "<beratungsstand>" not in message
    assert "<quote>§ 37 Absatz 1 Nummer 3</quote>" in message
    # a finding without a quote has no quote element
    second = message.split('<befund id="F2"', 1)[1].split("</befund>", 1)[0]
    assert "<quote>" not in second


def test_output_schema_is_flat_and_validates_an_answer():
    schema = reviewer._output_schema()
    blob = json.dumps(schema)
    assert "$ref" not in blob and "$defs" not in blob and "title" not in schema
    answer = {"findings": [_kept(["F1", "F3"], affected="Alle Antragsteller.", highlight=True)],
              "rejected": [{"id": "F2", "reasoning": "Nicht belegt."}]}
    jsonschema.validate(answer, schema)
    Review.model_validate(answer)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(answer | {"rejected": [{"id": "F2"}]}, schema)
    for field in ("highlight", "rubric"):
        without = {k: v for k, v in answer["findings"][0].items() if k != field}
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(answer | {"findings": [without]}, schema)
    kept = answer["findings"][0]
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(answer | {"findings": [kept | {"rubric": {"impact": "major"}}]},
                            schema)
    # the severity is derived, never answered
    assert "severity" not in blob
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(answer | {"findings": [answer["findings"][0] | {"severity": "hoch"}]},
                            schema)


@pytest.mark.parametrize("severity", ["hoch", "mittel", "niedrig"])
def test_kept_finding_derives_its_severity_from_the_rubric(severity):
    finding = ReviewedFinding.model_validate(_kept(["F1"], severity))
    assert finding.severity == severity
    assert "severity" not in finding.model_dump()


def test_prompt_ends_with_rubric_and_style_and_names_the_outcomes():
    prompt = reviewer.REVIEW_SYSTEM_PROMPT
    assert prompt.endswith(RUBRIC_SECTION + STYLE_SECTION)
    for heading in ("Ungültig:", "Gültig:", "## Prüfungen zur likelihood"):
        assert heading in prompt


def test_apply_derives_valid_changed_and_invalid():
    items = reviewer.candidates(_findings())
    reviewed = apply(items, _review(
        findings=[_kept(["F1"], "hoch"), _kept(["F3"], "niedrig")],
        rejected=[{"id": "F2", "reasoning": "Die Frist steht so im Gesetz."}]))
    assert [(o.id, o.outcome, o.severity_from, o.severity_to) for o in reviewed.outcomes] == [
        ("F1", "valid", "hoch", "hoch"),
        ("F2", "invalid", "mittel", None),
        ("F3", "severity_changed", "hoch", "niedrig"),
    ]
    assert reviewed.outcomes[1].reasoning == "Die Frist steht so im Gesetz."


def test_apply_reports_combined_findings_with_each_source():
    items = reviewer.candidates(_findings())
    reviewed = apply(items, _review(findings=[_kept(["F1", "F3"], "mittel"), _kept(["F2"], "mittel",
                                                                                   category="datum")]))
    by_id = {o.id: o for o in reviewed.outcomes}
    assert by_id["F1"].combined_with == ("F3",) and by_id["F3"].combined_with == ("F1",)
    assert by_id["F1"].outcome == by_id["F3"].outcome == "severity_changed"
    assert by_id["F2"].outcome == "valid" and by_id["F2"].combined_with == ()
    assert len(reviewed.findings) == 2


@pytest.mark.parametrize("findings, rejected, message", [
    ([_kept(["F1", "F3"])], [], "missing: F2"),
    ([_kept(["F1", "F2", "F3"])], [{"id": "F2", "reasoning": "x"}], "named twice: F2"),
    ([_kept(["F1", "F2", "F3", "F9"])], [], "unknown: F9"),
    ([_kept([]), _kept(["F1", "F2", "F3"])], [], "names no source"),
])
def test_apply_rejects_an_answer_that_misses_a_candidate(findings, rejected, message):
    with pytest.raises(ReviewMismatch, match=message):
        apply(reviewer.candidates(_findings()), _review(findings, rejected))


def test_review_bill_sends_the_message_and_joins_the_answer(monkeypatch):
    items = reviewer.candidates(_findings()[:1])
    sent = []

    async def _fake(user_message, on_message=None):
        sent.append(user_message)
        return structured.StructuredRun(_review(findings=[_kept(["F1"], "mittel")]), None, [],
                                        None, None)

    monkeypatch.setattr(reviewer, "run_query", _fake)
    reviewed = reviewer.review_bill("Titel", "21/1", "Entwurf.", items)
    assert sent == [build_message("Titel", "21/1", "Entwurf.", findings=items)]
    assert reviewed.outcomes[0].outcome == "severity_changed"
    assert reviewed.call["rescued_by"] is None
