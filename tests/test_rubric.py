"""The severity rubric: its matrix, its schema and where its prompt text goes."""

import pytest
from pydantic import ValidationError

from backend.analysis import lektor_prompt
from backend.analysis.batched_analysis import combining
from backend.analysis.rubric import MATRIX, RUBRIC_SECTION, Rubric, severity
from backend.analysis.schema import Finding


@pytest.mark.parametrize("likelihood, impact, expected", [
    ("certain", "major", "hoch"), ("likely", "major", "hoch"),
    ("unlikely", "major", "niedrig"),
    ("certain", "moderate", "mittel"), ("likely", "moderate", "mittel"),
    ("unlikely", "moderate", "niedrig"),
    ("certain", "minor", "niedrig"), ("likely", "minor", "niedrig"),
    ("unlikely", "minor", "niedrig"),
])
def test_severity_follows_from_the_matrix(likelihood, impact, expected):
    assert severity(Rubric(impact=impact, likelihood=likelihood)) == expected


def test_matrix_covers_every_rating():
    impacts = Rubric.model_fields["impact"].annotation.__args__
    likelihoods = Rubric.model_fields["likelihood"].annotation.__args__
    assert set(MATRIX) == {(l, i) for l in likelihoods for i in impacts}


def test_rubric_answers_impact_before_likelihood_and_rejects_extras():
    assert list(Rubric.model_fields) == ["impact", "likelihood"]
    with pytest.raises(ValidationError):
        Rubric(impact="major", likelihood="likely", severity="hoch")


def test_finding_severity_is_derived_and_not_answered():
    finding = Finding(category="referenz", title="T", description="D", quote=None,
                      rubric={"impact": "moderate", "likelihood": "unlikely"})
    assert finding.severity == "niedrig"
    assert "severity" not in finding.model_dump()
    with pytest.raises(ValidationError):
        Finding(severity="hoch", category="referenz", title="T", description="D", quote=None,
                rubric={"impact": "major", "likelihood": "likely"})


def test_lektor_and_combining_rate_with_the_rubric_section():
    assert RUBRIC_SECTION in lektor_prompt.SYSTEM_PROMPT
    assert RUBRIC_SECTION in combining.SYSTEM_PROMPT
    for level in ("major:", "moderate:", "minor:", "certain:", "likely:", "unlikely:"):
        assert f"- {level}" in RUBRIC_SECTION
