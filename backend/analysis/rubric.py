"""The severity rubric: how a finding is rated and how its severity follows.

The model rates every finding on the axes of :class:`Rubric`; the severity is
never the model's but follows from the rating through ``MATRIX``. Lektor,
combining call and reviewer rate with the same ``RUBRIC_SECTION``. The rating is
stored as given (``findings.rubric``), the severity derived when a run is stored.

Changing the rubric means editing this module: a new axis or level in
``Rubric``, ``severity`` and ``RUBRIC_SECTION``; any change bumps the prompt
versions of the passes that rate with it.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict

# Severity of a single finding and, by extension, the bill's overall risk.
Severity = Literal["hoch", "mittel", "niedrig"]

Impact = Literal["major", "moderate", "minor"]  # how much it matters if it takes effect
Likelihood = Literal["certain", "likely", "unlikely"]  # does the wording take effect


class Rubric(BaseModel):
    """A finding's rating; field order is answer order, so doubt about the effect
    does not anchor the impact."""

    model_config = ConfigDict(extra="forbid")

    impact: Impact
    likelihood: Likelihood


# (likelihood, impact) -> severity: ``hoch`` needs a large impact that is not
# unlikely to take effect, ``mittel`` a moderate one; an unlikely effect or a small
# impact is always ``niedrig``.
MATRIX: dict[tuple[Likelihood, Impact], Severity] = {
    ("certain", "major"): "hoch",
    ("certain", "moderate"): "mittel",
    ("certain", "minor"): "niedrig",
    ("likely", "major"): "hoch",
    ("likely", "moderate"): "mittel",
    ("likely", "minor"): "niedrig",
    ("unlikely", "major"): "niedrig",
    ("unlikely", "moderate"): "niedrig",
    ("unlikely", "minor"): "niedrig",
}


def severity(rubric: Rubric) -> Severity:
    """The severity ``MATRIX`` gives ``rubric``."""
    return MATRIX[(rubric.likelihood, rubric.impact)]


RUBRIC_SECTION = """\

Bewertung (rubric) — der Schweregrad folgt aus ihr, nicht direkt aus deinem Urteil. Wie \
weit das Verfahren ist und ob der Fehler noch im Prozess repariert werden könnte, zählt \
nicht. Ein Fehler heißt, dass Folgen unbeabsichtigt sind.

impact — wie schwer das Ergebnis wöge, wenn der Fehler wirkt:
- major: Das Ergebnis ist schwer und konkret, etwa: \
große Gruppen verlieren Rechte oder Leistungen; hohe \
Beträge werden falsch erhoben oder verteilt; \
Menschen verlieren Freiheit, Rechtsstellung oder ihre wirtschaftliche Existenz oder werden ungewollt strafbar; \
eine zentrale Pflicht, ein Ausschluss oder ein Schutz greift nicht (mehr); \
oder das Gesetz verfehlt seinen Kernzweck.
- moderate: Er trifft eine abgegrenzte Gruppe spürbar, einen begrenzten, aber substantiellen Betrag, \
oder schafft Rechtsunsicherheit für die, die danach handeln müssen.
- minor: Lästigkeit, Verwaltungsaufwand, Folgen ohne Gewicht für Betroffene.
Bei Unklarheit bewerte die Unsicherheit (moderate) oder das Ergebnis einer \
bestimmten Lesart; likelihood ist dann, wie wahrscheinlich diese Lesart gilt.

likelihood — ob der Wortlaut, so beschlossen, das ungewollte Ergebnis herbeiführt:
- certain: Keine Auslegung repariert ihn, und ein Betroffener oder klagebefugter \
Dritter kann sich gegenüber dem Staat darauf berufen. Ein nicht ausführbarer \
Änderungsbefehl ist immer certain.
- likely: Ein echter Textmangel, den die Auslegung nicht sicher repariert: Bis \
ein Gericht oder der Gesetzgeber entscheidet, handeln Behörden und Betroffene \
nach dem Wortlaut oder streiten darüber.
- unlikely: Parallelvorschriften, Überschrift oder Systematik machen den Willen \
eindeutig, und die Korrektur geht nicht zulasten der Betroffenen; der \
Regelungstext tut, was Begründung und Vorblatt ankündigen, und nur sie, \
Gliederungsnummern oder Zahlen ohne Rechtswirkung sind falsch; oder die Lesart, \
die den Mangel ergibt, ist zweifelhaft. Weicht dagegen der Regelungstext von dem \
Willen ab, den Begründung oder Vorblatt erklären, wirkt der Text: mindestens \
likely.

Gerichte korrigieren ein offensichtliches Redaktionsversehen, aber nicht zulasten \
der Betroffenen: Ist der Wortlaut milder als gewollt, wo der Staat eine \
gesetzliche Grundlage braucht (Steuer, Strafe, belastende Maßnahme), wirkt der \
Fehler. Ist er strenger als gewollt, wird er meist korrigiert, außer wo Dritte \
klagen können (Nachbarn, Wettbewerber, Umweltverbände). Könnte nur der Staat den \
Fehler ausnutzen, bleibt er folgenlos. Bei verfassungsrisiko und kompetenz ist \
likelihood, wie eindeutig der benannte Prüfmaßstab ausgelöst ist, und impact, \
was die Nichtigkeit bedeutete.
"""
