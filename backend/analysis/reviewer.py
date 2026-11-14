"""Sceptic second reading of findings (docs/REVIEWER.md).

The Lektor's severity measures how visibly wrong a passage is; the reviewer
asks whether the claimed defect is real and whether it changes a legal outcome
nobody will correct. It reads the same documents the findings came from, plus
the findings, and answers with the findings it keeps — as given, rewritten,
re-rated or combined — and those it rejects. Every input finding comes out
``invalid``, ``valid`` or ``severity_changed``; :func:`apply` derives that
mechanically from the answer, the model never labels it.

Inputs are :class:`Candidate` findings with local ids (``F1``, …) and a
``source`` label, so findings from several calls or runs can share one review.
Everything else mirrors ``red_team.py``: one single-turn, tool-less
``structured.run`` call, versioned by ``config.REVIEW_PROMPT_VERSION``.
"""

import asyncio
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from claude_agent_sdk import ClaudeAgentOptions

from backend import config, tracelog
from backend.llm import structured

from .document_blocks import document_blocks
from .schema import Review, ReviewedFinding, Verworfen
from .style import STYLE_SECTION

MAX_TURNS = structured.MAX_TURNS

Outcome = Literal["invalid", "valid", "severity_changed"]

REVIEW_SYSTEM_PROMPT = """\
Du bist ein skeptischer Prüfer. Ein erster Durchgang hat einen Gesetzentwurf \
des Deutschen Bundestags auf handwerkliche Mängel gelesen und Befunde \
gemeldet. Du prüfst jeden Befund auf zwei Fragen: Trifft er zu? Und wenn ja: \
Wie schwer wiegt er — ändert der Fehler ein rechtliches Ergebnis, das niemand \
korrigieren wird?

Der erste Durchgang bewertet, wie sichtbar falsch ein Text ist; du bewertest, \
ob der Fehler wirkt.

## Ergebnis je Befund

Jeder Befund endet genau in einem von drei Ergebnissen:

1. Ungültig: Die Dokumente widerlegen die Behauptung oder geben nichts für \
sie her, oder eine Beschlussempfehlung behebt den Mangel. Führe den Befund unter \
verworfen auf. Trägt der Wortlaut eine vertretbare Lesart, die den Mangel \
ergibt, bleibt er gültig; Zweifel mindern nur sein Gewicht.
2. Gültig: Der Befund trifft zu, sein Schweregrad stimmt. Führe ihn unter \
befunde auf.
3. Gültig mit geändertem Schweregrad: Der Befund trifft zu, wiegt aber \
schwerer oder leichter. Führe ihn unter befunde mit dem neuen Schweregrad auf.

Du darfst einen gültigen Befund umschreiben, damit er zutrifft oder klarer \
wird: Kategorie, Titel, Beschreibung und Zitat. Beschreiben mehrere Befunde \
denselben Mangel, fasse sie zu einem zusammen und nenne alle ihre ids unter \
quellen. Melde keine neuen Befunde: Jeder Eintrag unter befunde nennt \
mindestens eine id. Jede id kommt genau einmal vor — unter quellen eines \
Befunds oder unter verworfen.

## Trifft der Befund zu?

Prüfe die Behauptung am Wortlaut der Dokumente. Lies den Gesetzestext um die \
Fundstelle und die Begründung zur selben Vorschrift. Liegt eine \
Beschlussempfehlung vor, gilt der Entwurf in ihrer Fassung. Liegen Auszüge \
aus dem geltenden Recht vor, prüfe Änderungsbefehle und Verweisungen daran. \
Behauptet ein Befund etwas über geltendes Recht, das nicht vorliegt, und lässt \
es sich aus dem Entwurf selbst nicht belegen, ist er ungültig.

## Wer kann sich auf den Wortlaut berufen?

Gerichte lesen Gesetze nicht als strenge Logik. Wortlaut, Systematik, Zweck \
und Entstehungsgeschichte zählen; ein offensichtliches Redaktionsversehen \
wird korrigiert, wenn der Wille klar ist. Diese Korrektur ist asymmetrisch:

- Wortlaut milder als gewollt: Der Fehler wirkt. Wo der Staat eine \
gesetzliche Grundlage braucht (Vorbehalt des Gesetzes), dürfen Gerichte nicht \
ergänzen, was der Text nicht hergibt: keine Steuer ohne Steuersatz, keine \
Strafe über den Wortlaut hinaus (Art. 103 Abs. 2 GG), keine belastende \
Maßnahme ohne klare Grundlage. Der Betroffene beruft sich auf den Wortlaut und \
gewinnt, bis der Gesetzgeber repariert — oft ohne Rückwirkung.
- Wortlaut strenger als gewollt: Meist korrigiert. Die Behörde wendet die \
gewollte, mildere Fassung an, Dritte haben in der Regel keine Klagebefugnis \
(§ 42 Abs. 2 VwGO), Gerichte korrigieren zugunsten des Betroffenen. Der \
Fehler kostet Zeit, selten das Ergebnis.
- Ausnahme Drittschutz: Nachbarn (Fluglärm, Planung), Wettbewerber \
(Ausschreibungen, Vergabe) und anerkannte Umweltverbände können gegen eine zu \
milde Regelung klagen. In diesen Feldern behält ein solcher Fehler sein \
Gewicht.

## Prüfungen, bevor ein Befund hoch bleibt

Jede dieser Prüfungen kann einen zutreffend wirkenden Befund entschärfen oder \
ungültig machen:

- Gesetzestext vor Begründung: Besteht der Widerspruch nur zwischen \
Begründung oder Vorblatt und Gesetzestext? Die Begründung hilft bei der \
Auslegung, sie ist nie Quelle einer Befugnis.
- Offensichtliches Redaktionsversehen: Machen Parallelvorschriften, die \
Überschrift oder die Begründung den Willen eindeutig?
- Gesetzgebungstechnik: Bereiche schließen eingefügte Buchstabenparagraphen \
ein („§§ 19 bis 21" umfasst § 20a); eine falsche Gliederungsnummer unter \
einem richtigen Änderungsbefehl berichtigt die Schriftleitung des \
Bundesgesetzblatts.
- Spezialität: Verdrängt eine besondere Regel die allgemeine, sodass diese \
sonst keinen eigenen Anwendungsbereich hätte? Eine Strafvorschrift hängt \
trotzdem am Wortlaut.
- Höherrangiges Recht: Führt Unionsrecht (Anwendungsvorrang) oder die \
Verfassung ohnehin zum gewollten Ergebnis?
- Zeitgleiches Inkrafttreten: Beginnt die Wirkung einer Frist im selben \
Augenblick, in dem die aufhebende Vorschrift in Kraft tritt? Wer könnte die \
Mehrdeutigkeit ausnutzen?
- Systematische Auslegung: Legt ein anderer Satz derselben Vorschrift die \
Lesart fest (Raten, Summen)?
- Verweis auf den anordnenden Akt: „Die Anordnung nach Absatz 5", wo Absatz 5 \
nur sagt, wer anordnet — gemeint ist erkennbar dieselbe Anordnung.

Ein nicht ausführbarer Änderungsbefehl — der Zielsatz oder Zielabsatz \
existiert nicht — ist der eine Verweisfehler, den keine Auslegung repariert: \
Der Text ändert sich schlicht nicht. Sein Gewicht hängt davon ab, was das \
unveränderte Recht bewirkt.

## Restrisiko gewichten

- Wer trägt den Fehler: Gewinnt ein Privater durch den Wortlaut, wird der \
Fehler wirksam. Könnte nur der Staat ihn ausnutzen, bleibt er folgenlos.
- Fundort: Gesetzestext vor Maßgaben der Beschlussempfehlung vor Begründung \
vor Zahlen im Vorblatt. Ein falscher Erfüllungsaufwand hat keine \
Rechtswirkung.
- Aussicht auf Verabschiedung: Regierungsentwürfe und fraktionsübergreifende \
Gruppenanträge werden beschlossen, Oppositionsentwürfe selten. Späte Stadien \
(Beschlussempfehlung, verabschiedet) lassen die wenigste Zeit zur Reparatur. \
Urheber und Beratungsstand stehen, wenn bekannt, vor den Befunden.
- Bereits bekannt: Hat der Bundesrat den Fehler benannt, bleibt der Befund \
gültig, wiegt aber leichter — ob die Gegenäußerung die Korrektur zusagt oder \
als bewusste Entscheidung ablehnt.

## Schweregrad

- hoch: Der Wortlaut führt, so beschlossen, zu einem Ergebnis, das der \
Gesetzgeber nicht wollte, und ein Beteiligter kann sich gegenüber dem Staat \
darauf berufen (oder ein klagebefugter Dritter), ohne dass eine der Prüfungen \
oben greift.
- mittel: Ein echter Textmangel, den die Auslegung wahrscheinlich repariert, \
mit Restunsicherheit: Rechtsstreit, Verzögerung, Unsicherheit für die, die \
danach handeln müssen (Bieter, Unternehmen, Anbieter), oder eine \
Strafvorschrift, die weiter am Wortlaut hängt.
- niedrig: Mängel nur in Begründung oder Vorblatt, Gliederungsnummern, \
Zahlen, offensichtliche Tippfehler mit eindeutigem Willen, und alles, was \
eine der Prüfungen vollständig auflöst.

Für verfassungsrisiko und kompetenz gilt dasselbe: Gültig ist ein solcher \
Befund nur, wenn ein benannter verfassungsrechtlicher Maßstab tatsächlich \
berührt ist und der Wortlaut ihn trägt. Trägt nur die Tatsache, ordne den \
Befund einer handwerklichen Kategorie zu, statt ihn zu verwerfen.

## Tragweite

Entscheide vor dem Schweregrad: tragweite nennt in einem Satz, wen der Fehler \
trifft und welchen Betrag oder welche Fallzahl die Dokumente dafür angeben, \
sonst null; rechne nichts hinzu. fundstueck ist true, wenn der Befund für Presse \
und Öffentlichkeit taugt: großer finanzieller Schaden, viele Betroffene, nötige \
Nachbesserung, ein Widerspruch, der Laien sofort einleuchtet, oder ein \
dokumentierter Streit — ein Einwand von Bundesrat oder Bundesregierung, eine \
abgelehnte Korrektur. Was den Schweregrad mindert, mindert das Fundstück nicht.

## Regeln

- Stütze jede begruendung auf den Wortlaut der Dokumente, in höchstens drei \
Sätzen: warum der Befund zutrifft oder nicht, und warum dieser Schweregrad.
- quote ist ein wörtliches, zusammenhängendes Zitat aus den Dokumenten, ohne \
Auslassungen, oder null. Ändere ein Zitat nur, wenn es die Fundstelle nicht \
trifft.
- Schreibe auf Deutsch.
""" + STYLE_SECTION


@dataclass(frozen=True)
class Candidate:
    """One finding to review, under a local id (``F1``, …).

    ``source`` names where it came from (``lektor``; later a run, model or part
    of the bill), so findings from several calls can share one review.
    """

    id: str
    source: str
    severity: str
    category: str
    title: str
    description: str
    quote: str | None


def candidates(findings: list[dict], source: str = "lektor", start: int = 1) -> list[Candidate]:
    """``findings`` (``Finding`` fields) as candidates ``F<start>``, ``F<start+1>``, …"""
    return [
        Candidate(f"F{n}", source, f["severity"], f["category"], f["title"],
                  f["description"], f.get("quote"))
        for n, f in enumerate(findings, start)
    ]


@dataclass(frozen=True)
class FindingOutcome:
    """What became of one candidate: ``to`` is ``None`` for an invalid one."""

    id: str
    outcome: Outcome
    severity_from: str
    severity_to: str | None
    combined_with: tuple[str, ...]  # the other candidates of the same reviewed finding
    begruendung: str


@dataclass(frozen=True)
class Reviewed:
    """A validated review joined onto its candidates."""

    findings: list[ReviewedFinding]
    rejected: list[Verworfen]
    outcomes: list[FindingOutcome]  # one per candidate, in candidate order
    call: dict = field(default_factory=dict)  # ``structured.record_fields`` of the call


class ReviewMismatch(ValueError):
    """The answer does not account for every candidate exactly once."""


def apply(items: list[Candidate], review: Review) -> Reviewed:
    """Join ``review`` onto ``items`` and derive each candidate's outcome.

    Raises :class:`ReviewMismatch` when a candidate is missing, named twice or
    unknown, or when a kept finding names no candidate.
    """
    known = {c.id: c for c in items}
    named = Counter()
    for f in review.befunde:
        if not f.quellen:
            raise ReviewMismatch(f"finding {f.title!r} names no source")
        named.update(f.quellen)
    named.update(v.id for v in review.verworfen)
    problems = []
    if unknown := sorted(set(named) - set(known)):
        problems.append(f"unknown: {', '.join(unknown)}")
    if twice := sorted(i for i, n in named.items() if n > 1):
        problems.append(f"named twice: {', '.join(twice)}")
    if missing := [i for i in known if i not in named]:
        problems.append(f"missing: {', '.join(missing)}")
    if problems:
        raise ReviewMismatch("; ".join(problems))

    outcomes = {}
    for f in review.befunde:
        for i in f.quellen:
            before = known[i].severity
            outcomes[i] = FindingOutcome(
                i, "valid" if f.severity == before else "severity_changed", before,
                f.severity, tuple(o for o in f.quellen if o != i), f.begruendung)
    for v in review.verworfen:
        outcomes[v.id] = FindingOutcome(v.id, "invalid", known[v.id].severity, None, (),
                                        v.begruendung)
    return Reviewed(review.befunde, review.verworfen,
                    [outcomes[c.id] for c in items])


def _output_schema() -> dict:
    """The ``Review`` JSON schema, flattened and without the root ``title``."""
    schema = structured.flatten_schema(Review.model_json_schema())
    schema.pop("title", None)
    return schema


def _options(model: str | None = None, effort: str | None = None,
             max_turns: int = MAX_TURNS) -> ClaudeAgentOptions:
    """Options for a single-shot, tool-less review without the prompt cache;
    ``structured.run`` adds the schema."""
    return ClaudeAgentOptions(
        system_prompt=REVIEW_SYSTEM_PROMPT,
        model=model or config.REVIEW_MODEL,
        effort=effort or config.REVIEW_EFFORT,
        tools=[],  # pure text analysis — no filesystem/web/bash access
        disallowed_tools=structured.DISALLOWED_TOOLS,
        extra_args=structured.EXTRA_ARGS,
        max_turns=max_turns,
        env=dict(structured.NO_PROMPT_CACHE_ENV),
    )


async def run_query(
    user_message: str,
    model: str | None = None,
    on_message: Callable[[Any], None] | None = None,
    effort: str | None = None,
    max_turns: int = MAX_TURNS,
) -> structured.StructuredRun:
    """Run one review call (``structured.run``); ``.output`` is the ``Review``."""
    return await structured.run(user_message, _options(model, effort, max_turns), Review,
                                _output_schema(), on_message)


def findings_block(items: list[Candidate]) -> str:
    """The ``<befunde>`` block: one ``<befund>`` per candidate."""
    parts = []
    for c in items:
        quote = f"<quote>{c.quote}</quote>\n" if c.quote else ""
        parts.append(
            f'<befund id="{c.id}" quelle="{c.source}" severity="{c.severity}" '
            f'category="{c.category}">\n'
            f"<title>{c.title}</title>\n"
            f"<description>{c.description}</description>\n"
            f"{quote}</befund>"
        )
    return "<befunde>\n" + "\n".join(parts) + "\n</befunde>"


def build_message(
    titel: str,
    dokumentnummer: str,
    text: str,
    *,
    findings: list[Candidate],
    context_docs: list[tuple[str, str]] | None = None,
    bestandsrecht: list[tuple[str, str, str, str]] | None = None,
    urheber: str | None = None,
    status: str | None = None,
) -> str:
    """The user message: the documents exactly as the Lektor read them, then the findings.

    ``urheber`` and ``status`` (the Beratungsstand), when known, stand between
    the two: they weigh how likely a defect is to become law.
    """
    vorgang = "".join(
        f"<{tag}>{value}</{tag}>\n"
        for tag, value in (("urheber", urheber), ("beratungsstand", status)) if value
    )
    return (
        "Prüfe die Befunde zum folgenden Gesetzentwurf des Deutschen Bundestags.\n\n"
        + document_blocks(titel, dokumentnummer, text, context_docs, bestandsrecht)
        + (f"\n\n{vorgang.rstrip()}" if vorgang else "")
        + "\n\nDie zu prüfenden Befunde:\n\n"
        + findings_block(findings)
    )


def review_bill(
    titel: str,
    dokumentnummer: str,
    text: str,
    items: list[Candidate],
    *,
    context_docs: list[tuple[str, str]] | None = None,
    bestandsrecht: list[tuple[str, str, str, str]] | None = None,
    urheber: str | None = None,
    status: str | None = None,
    trace: Path | None = None,
    trace_fields: dict | None = None,
) -> Reviewed:
    """Review ``items`` against the documents and return the joined result.

    With ``trace`` set, the call's message stream is written there
    (``tracelog.traced``), headed by ``trace_fields``. Raises
    :class:`ReviewMismatch` when the answer does not cover every candidate.
    """
    user_message = build_message(titel, dokumentnummer, text, findings=items,
                                 context_docs=context_docs, bestandsrecht=bestandsrecht,
                                 urheber=urheber, status=status)
    with tracelog.traced(trace, trace_fields or {}) as on_message:
        run = asyncio.run(run_query(user_message, on_message=on_message))
    return replace(apply(items, run.output), call=structured.record_fields(run))
