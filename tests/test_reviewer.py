"""The reviewer's message, schema and the join of its answer onto the candidates.

No network and no Claude call.
"""

import json

import jsonschema
import pytest

from backend.analysis import document_blocks, global_analysis, reviewer
from backend.analysis.reviewer import Candidate, ReviewMismatch, apply, build_message
from backend.analysis.schema import Review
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


def _kept(quellen, severity="hoch", **overrides) -> dict:
    return {"quellen": quellen, "severity": severity, "category": "referenz",
            "title": "Verweis leer", "description": "Beschreibung.", "quote": None,
            "begruendung": "Weil.", "tragweite": None, "fundstueck": False} | overrides


def _review(befunde=(), verworfen=()) -> Review:
    return Review.model_validate({"befunde": list(befunde),
                                  "verworfen": list(verworfen)})


def test_candidates_number_the_findings_and_name_their_source():
    items = reviewer.candidates(_findings())
    assert [c.id for c in items] == ["F1", "F2", "F3"]
    assert items[1] == Candidate("F2", "lektor", "mittel", "datum", "Frist", "Zu kurz.", None)
    assert reviewer.candidates(_findings(), source="run-b", start=4)[0].id == "F4"


def test_message_holds_the_lektors_documents_then_the_findings():
    items = reviewer.candidates(_findings())
    be, law = [("21/5", "BE.")], [("SG", "§ 37", "2025-01-01", "§ 37 Text")]
    message = build_message("Titel", "21/1", "Entwurf.", findings=items, context_docs=be,
                            bestandsrecht=law, urheber="Bundesregierung", status="Beschlussempfehlung")
    documents = document_blocks.document_blocks("Titel", "21/1", "Entwurf.", be, law)
    assert documents in message
    lektor = global_analysis.build_message("Titel", "21/1", "Entwurf.", be, law)
    assert lektor.endswith(documents)
    assert message.index(documents) < message.index("<urheber>Bundesregierung</urheber>")
    assert message.index("<beratungsstand>") < message.index("<befunde>")
    assert message.endswith("</befunde>")
    assert '<befund id="F1" quelle="lektor" severity="hoch" category="referenz">' in message
    assert "<quote>§ 37 Absatz 1 Nummer 3</quote>" in message
    # a finding without a quote has no quote element
    second = message.split('<befund id="F2"', 1)[1].split("</befund>", 1)[0]
    assert "<quote>" not in second


def test_message_without_vorgang_details_has_no_empty_tags():
    message = build_message("Titel", "21/1", "Entwurf.", findings=reviewer.candidates(_findings()))
    assert "<urheber>" not in message and "<beratungsstand>" not in message


def test_output_schema_is_flat_and_validates_an_answer():
    schema = reviewer._output_schema()
    blob = json.dumps(schema)
    assert "$ref" not in blob and "$defs" not in blob and "title" not in schema
    answer = {"befunde": [_kept(["F1", "F3"], tragweite="Alle Antragsteller.", fundstueck=True)],
              "verworfen": [{"id": "F2", "begruendung": "Nicht belegt."}]}
    jsonschema.validate(answer, schema)
    Review.model_validate(answer)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(answer | {"verworfen": [{"id": "F2"}]}, schema)
    without_flag = {k: v for k, v in answer["befunde"][0].items() if k != "fundstueck"}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(answer | {"befunde": [without_flag]}, schema)


def test_prompt_ends_with_the_style_section_and_names_the_three_outcomes():
    prompt = reviewer.REVIEW_SYSTEM_PROMPT
    assert prompt.endswith(STYLE_SECTION)
    for outcome in ("Ungültig", "Gültig:", "Gültig mit geändertem Schweregrad"):
        assert outcome in prompt


def test_apply_derives_valid_changed_and_invalid():
    items = reviewer.candidates(_findings())
    reviewed = apply(items, _review(
        befunde=[_kept(["F1"], "hoch"), _kept(["F3"], "niedrig")],
        verworfen=[{"id": "F2", "begruendung": "Die Frist steht so im Gesetz."}]))
    assert [(o.id, o.outcome, o.severity_from, o.severity_to) for o in reviewed.outcomes] == [
        ("F1", "valid", "hoch", "hoch"),
        ("F2", "invalid", "mittel", None),
        ("F3", "severity_changed", "hoch", "niedrig"),
    ]
    assert reviewed.outcomes[1].begruendung == "Die Frist steht so im Gesetz."


def test_apply_reports_combined_findings_with_each_source():
    items = reviewer.candidates(_findings())
    reviewed = apply(items, _review(befunde=[_kept(["F1", "F3"], "mittel"), _kept(["F2"], "mittel",
                                                                                   category="datum")]))
    by_id = {o.id: o for o in reviewed.outcomes}
    assert by_id["F1"].combined_with == ("F3",) and by_id["F3"].combined_with == ("F1",)
    assert by_id["F1"].outcome == by_id["F3"].outcome == "severity_changed"
    assert by_id["F2"].outcome == "valid" and by_id["F2"].combined_with == ()
    assert len(reviewed.findings) == 2


@pytest.mark.parametrize("befunde, verworfen, message", [
    ([_kept(["F1", "F3"])], [], "missing: F2"),
    ([_kept(["F1", "F2", "F3"])], [{"id": "F2", "begruendung": "x"}], "named twice: F2"),
    ([_kept(["F1", "F2", "F3", "F9"])], [], "unknown: F9"),
    ([_kept([]), _kept(["F1", "F2", "F3"])], [], "names no source"),
])
def test_apply_rejects_an_answer_that_misses_a_candidate(befunde, verworfen, message):
    with pytest.raises(ReviewMismatch, match=message):
        apply(reviewer.candidates(_findings()), _review(befunde, verworfen))


def test_review_bill_sends_the_message_and_joins_the_answer(monkeypatch):
    items = reviewer.candidates(_findings()[:1])
    sent = []

    async def _fake(user_message, on_message=None):
        sent.append(user_message)
        return structured.StructuredRun(_review(befunde=[_kept(["F1"], "mittel")]), None, [],
                                        None, None)

    monkeypatch.setattr(reviewer, "run_query", _fake)
    reviewed = reviewer.review_bill("Titel", "21/1", "Entwurf.", items, urheber="Bundesrat")
    assert sent == [build_message("Titel", "21/1", "Entwurf.", findings=items, urheber="Bundesrat")]
    assert reviewed.outcomes[0].outcome == "severity_changed"
    assert reviewed.call["rescued_by"] is None
