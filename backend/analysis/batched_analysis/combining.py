"""One call over all batch findings of a bill: withdraw duplicate, refuted and
unfounded ones, rank the rest by impact and rate them on the rubric aligned
across batches, write the bill's summary.

The call sees the findings and a list of the batches, never document text. The
findings are listed by where their quote stands, and a quote overlapping another
finding's is marked, so duplicates from different batches stand together. Its
answer is applied mechanically: withdrawn findings are dropped, the rest keep
their text, take the rubric the ranking gives them and stand in its order;
findings the answer neither withdraws nor ranks follow, unchanged; only the first
``keep_count`` are kept (``max_findings``, or ``min_share`` of the findings if that
is more), the others are withdrawn as ``nachrangig``. An unknown
or repeated id fails it. Usable on its own over stored batch findings
(``from_manifest``).
"""

import asyncio
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions
from pydantic import BaseModel, ConfigDict

from backend import config
from backend.llm import structured
from backend.text import squash
from backend.tracelog import TraceSet

from ..output import CallRecord, CostWatch
from ..quotes import MIN_QUOTE_CHARS
from ..rubric import RUBRIC_SECTION, Rubric, severity
from ..schema import BillAnalysis, Finding
from ..style import STYLE_SECTION

SYSTEM_PROMPT = """\
Du bist ein erfahrener juristischer Lektor für Gesetzentwürfe des Deutschen Bundestags. \
Der Entwurf wurde in Teilen geprüft, jeder Teil in einem eigenen Durchgang. Du siehst die \
Befunde aller Teile vollständig, die Dokumente nicht.

Prüfe jeden Befund noch einmal und ziehe zurück:
- doppelte: derselbe Mangel mehrfach gemeldet, auch aus verschiedenen Teilen oder unter \
anderer Kategorie; behalte den genauesten. Gleichartige Mängel in parallelen Vorschriften \
verschiedener Artikel oder Gesetze sind keine Doppel;
- widerlegte: ein anderer Befund zeigt mit seinem Zitat, dass der Mangel nicht besteht;
- unbelegte: Beschreibung und Zitat tragen den Befund nicht.
Die Befunde stehen nach Fundstelle geordnet; „Zitat überschneidet sich mit“ ist ein Hinweis \
auf mögliche Doppel, kein Urteil.
Ordne dann alle übrigen Befunde nach Tragweite, den gewichtigsten zuerst (ranking). Vorn \
stehen Mängel, die ändern, was das Gesetz bewirkt oder ob es Bestand hat: falsche Beträge, \
Fristen oder Verweise im Regelungstext, Regelungslücken, Verfassungsrisiken. Hinten stehen \
Fehler, die nur Begründung oder Vorblatt betreffen.
Jeder Teil wurde für sich bewertet. Bewerte jeden gereihten Befund neu im Feld rubric, nach \
dem Abschnitt Bewertung: gleich gewichtige Mängel gleich, unabhängig davon, aus welchem Teil \
sie stammen. Der Maßstab ist absolut und hängt nicht vom Rang ab.
Fasse dann die Gesamteinschätzung des Entwurfs in 1 bis 3 Sätzen zusammen (summary).
""" + RUBRIC_SECTION + STYLE_SECTION


class Withdrawal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str  # "F3"
    reason: str


class Ranked(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str  # "F3"
    rubric: Rubric


class Combination(BaseModel):
    model_config = ConfigDict(extra="forbid")

    withdrawn: list[Withdrawal]
    ranking: list[Ranked] = []  # the findings not withdrawn, most important first
    summary: str  # 1–3 Sätze Gesamteinschätzung


class CombiningError(ValueError):
    """The answer names an id that is not a finding, or one id twice; ``call``
    is the call that gave it (set by ``combine``)."""

    call: CallRecord | None = None


class CombiningCallFailed(RuntimeError):
    """The combining call gave no usable answer; ``call`` holds what it cost,
    ``session_id`` and ``attempts`` what the call's error carries."""

    def __init__(self, error: BaseException, call: CallRecord):
        super().__init__(f"{type(error).__name__}: {error}")
        self.call = call
        self.session_id = getattr(error, "session_id", None)
        self.attempts = getattr(error, "attempts", None)


@dataclass(frozen=True)
class BatchInfo:
    key: str
    description: str  # what the batch covers: "Artikel 1 Nummer 1–9, Begründung, …"


@dataclass(frozen=True)
class BatchFinding:
    """A batch's finding and where its quote stands."""

    finding: Finding
    batch: str  # the batch key
    location: tuple[str, str, int] | None  # (document id, entry id, page)

    def record(self) -> dict:
        loc = self.location
        return self.finding.model_dump() | {
            "severity": self.finding.severity, "batch": self.batch,
            "location": None if loc is None else {"doc": loc[0], "entry": loc[1], "page": loc[2]}}

    @classmethod
    def from_record(cls, record: dict) -> "BatchFinding":
        loc = record.get("location")
        return cls(Finding.model_validate({k: record.get(k) for k in Finding.model_fields}),
                   record["batch"], None if loc is None else (loc["doc"], loc["entry"], loc["page"]))


def output_schema() -> dict:
    schema = Combination.model_json_schema()
    schema.pop("title", None)
    return schema


def options(model: str, effort: str) -> ClaudeAgentOptions:
    return ClaudeAgentOptions(
        system_prompt=SYSTEM_PROMPT, model=model, effort=effort, tools=[],
        disallowed_tools=structured.DISALLOWED_TOOLS, extra_args=structured.EXTRA_ARGS,
        max_turns=structured.MAX_TURNS)


def finding_ids(findings: Sequence[BatchFinding]) -> list[str]:
    """``F1`` … in the order given."""
    return [f"F{n}" for n in range(1, len(findings) + 1)]


def listing_order(findings: Sequence[BatchFinding]) -> list[int]:
    """Indices of ``findings`` by where their quote stands: documents in the order
    they first appear, then page and entry; unlocated findings last, as given."""
    docs: dict[str, int] = {}
    for bf in findings:
        if bf.location is not None:
            docs.setdefault(bf.location[0], len(docs))

    def key(i: int) -> tuple:
        loc = findings[i].location
        if loc is None:
            return (1, 0, 0, "", i)
        return (0, docs[loc[0]], loc[2], loc[1], i)

    return sorted(range(len(findings)), key=key)


def quote_overlaps(findings: Sequence[BatchFinding]) -> dict[int, list[int]]:
    """Per finding index, the other findings whose quote contains its quote or is
    contained in it (normalised as quote location does; quotes too short to
    locate are left out)."""
    quotes = [squash(bf.finding.quote or "") for bf in findings]
    overlaps: dict[int, list[int]] = {}
    for i, a in enumerate(quotes):
        if len(a) < MIN_QUOTE_CHARS:
            continue
        for j, b in enumerate(quotes):
            if j != i and len(b) >= MIN_QUOTE_CHARS and (a in b or b in a):
                overlaps.setdefault(i, []).append(j)
    return overlaps


def message(titel: str, dokumentnummer: str, batches: Sequence[BatchInfo],
            findings: Sequence[BatchFinding], max_findings: int | None = None) -> str:
    """The bill, the batches and every finding with its batch and location,
    listed in ``listing_order``; ids follow the order given. With more findings
    than ``max_findings``, a closing line says how many are published."""
    ids = finding_ids(findings)
    overlaps = quote_overlaps(findings)
    width = max((len(b.key) for b in batches), default=0)
    lines = [f"Gesetzentwurf {dokumentnummer}: {titel}", "", "Geprüfte Teile:"]
    lines += [f"{b.key:<{width}}   {b.description}" for b in batches]
    lines += ["", "Befunde:"]
    for i in listing_order(findings):
        bf = findings[i]
        f = bf.finding
        head = [ids[i], f.category, f"{f.rubric.impact}/{f.rubric.likelihood}", f.title,
                f"Teil {bf.batch}"]
        if bf.location is not None:
            head.append(f"{bf.location[1]}, S. {bf.location[2]}")
        lines.append(" · ".join(head))
        lines.append(f"  description: {f.description}")
        lines.append(f"  quote: {f.quote if f.quote is not None else '(keins)'}")
        if i in overlaps:
            lines.append("  Zitat überschneidet sich mit: "
                         + ", ".join(ids[j] for j in overlaps[i]))
    if not findings:
        lines.append("(keine)")
    if max_findings is not None and len(findings) > max_findings:
        lines += ["", f"Veröffentlicht werden die ersten {max_findings} des Rankings."]
    return "\n".join(lines)


def keep_count(findings_in: int, max_findings: int, min_share: float) -> int:
    """How many ranked findings a bill keeps: ``max_findings``, or ``min_share`` of
    the findings that went into the call if that is more."""
    return max(min(findings_in, max_findings), math.ceil(min_share * findings_in))


@dataclass(frozen=True)
class Applied:
    """The ids of ``combination`` applied: ``order`` the findings kept and cut,
    ranked first, then the unranked in the order given; ``kept`` the first
    ``max_findings`` of it."""

    order: list[tuple[str, BatchFinding]]  # (id, finding with its new rubric)
    kept: list[tuple[str, BatchFinding]]
    cut: list[tuple[str, BatchFinding]]
    unranked: list[str]
    rubric_before: dict[str, Rubric]


def apply(findings: Sequence[BatchFinding], combination: Combination,
          max_findings: int | None = None) -> Applied:
    """Drop the withdrawn findings, set the ranked ones' rubric and order, append
    the unranked unchanged and keep the first ``max_findings``. Raises
    ``CombiningError`` for an unknown id or one named twice."""
    ids = finding_ids(findings)
    by_id = dict(zip(ids, findings))
    withdrawn = [w.id.strip() for w in combination.withdrawn]
    ranked = [r.id.strip() for r in combination.ranking]
    named = withdrawn + ranked
    unknown = [i for i in named if i not in by_id]
    repeated = sorted({i for i in named if named.count(i) > 1})
    if unknown or repeated:
        raise CombiningError(f"ids: unknown {unknown}, repeated {repeated}")
    order = []
    for r in combination.ranking:
        bf = by_id[r.id.strip()]
        finding = bf.finding.model_copy(update={"rubric": r.rubric})
        order.append((r.id.strip(), BatchFinding(finding, bf.batch, bf.location)))
    unranked = [i for i in ids if i not in named]
    order += [(i, by_id[i]) for i in unranked]
    n = len(order) if max_findings is None else max_findings
    return Applied(order, order[:n], order[n:], unranked,
                   {i: bf.finding.rubric for i, bf in by_id.items()})


@dataclass(frozen=True)
class Combined:
    analysis: BillAnalysis  # the combination's summary, the findings it keeps
    combination: Combination
    applied: Applied
    max_findings: int | None
    min_share: float
    limit: int  # keep_count of this bill
    findings_in: int
    call: CallRecord
    trace: Path | None

    def record(self, findings: Sequence[BatchFinding]) -> dict:
        """The combination as the manifest logs it; ``findings`` are its input.
        ``withdrawn`` holds the call's withdrawals, then the findings cut below
        ``max_findings`` (``cut``: true); ``ranking`` every finding not withdrawn
        by the call, in order, with its rubric and severity before and after."""
        by_id = dict(zip(finding_ids(findings), findings))
        applied = self.applied
        total = len(applied.order)
        cut = {i: n for n, (i, _) in enumerate(applied.order, 1) if n > len(applied.kept)}
        return {"ok": True, "summary": self.combination.summary,
                "findings_in": self.findings_in, "findings_out": len(self.analysis.findings),
                "max_findings": self.max_findings, "min_share": self.min_share,
                "limit": self.limit,
                "withdrawn": [{"id": w.id, "reason": w.reason,
                               "batch": by_id[w.id.strip()].batch,
                               "title": by_id[w.id.strip()].finding.title}
                              for w in self.combination.withdrawn]
                + [{"id": i, "reason": f"nachrangig: Rang {n} von {total}",
                    "batch": by_id[i].batch, "title": by_id[i].finding.title, "cut": True}
                   for i, n in cut.items()],
                "ranking": [{"id": i, "rank": n, "batch": bf.batch, "title": bf.finding.title,
                             "rubric_before": applied.rubric_before[i].model_dump(),
                             "rubric": bf.finding.rubric.model_dump(),
                             "severity_before": severity(applied.rubric_before[i]),
                             "severity": bf.finding.severity, "kept": i not in cut}
                            for n, (i, bf) in enumerate(applied.order, 1)],
                "unranked": applied.unranked,
                "cost_usd": self.call.cost_usd, "seconds": self.call.seconds,
                "session_id": self.call.session_id, "rescued_by": self.call.rescued_by,
                "usage": self.call.usage,
                "trace": self.trace.name if self.trace is not None else None}


def tally(record: dict) -> dict:
    """Counts of a logged combination: findings in and out, withdrawn by the call,
    cut below ``max_findings``, kept findings whose severity changed."""
    withdrawn = record.get("withdrawn", [])
    cut = sum(1 for w in withdrawn if w.get("cut"))
    return {"in": record.get("findings_in"), "out": record.get("findings_out"),
            "withdrawn": len(withdrawn) - cut, "cut": cut,
            "severity_changed": sum(1 for r in record.get("ranking", [])
                                    if r.get("kept", True)
                                    and r.get("severity_before", r["severity"]) != r["severity"])}


def describe(record: dict) -> str:
    """``in -> out findings (w withdrawn, c cut, s severity changed)``."""
    t = tally(record)
    return (f"{t['in']} -> {t['out']} findings ({t['withdrawn']} withdrawn, {t['cut']} cut, "
            f"{t['severity_changed']} severity changed)")


def combine(titel: str, dokumentnummer: str, batches: Sequence[BatchInfo],
            findings: Sequence[BatchFinding], *, traces: TraceSet | None = None,
            header: dict | None = None, model: str | None = None,
            effort: str | None = None, max_findings: int | None = None,
            min_share: float | None = None) -> Combined:
    """Run the combining call over ``findings`` and apply its answer.

    Traced as ``<stem>.combining.jsonl``. Model and effort default to the
    Lektor's, ``max_findings`` to ``COMBINING_MAX_FINDINGS``, ``min_share`` to
    ``COMBINING_MIN_SHARE``. Raises
    ``CombiningCallFailed`` when the call fails, or ``CombiningError`` for an
    answer that names an unknown or repeated id.
    """
    model = model or config.ANALYSIS_MODEL
    effort = effort or config.ANALYSIS_EFFORT
    max_findings = max_findings or config.COMBINING_MAX_FINDINGS
    min_share = config.COMBINING_MIN_SHARE if min_share is None else min_share
    limit = keep_count(len(findings), max_findings, min_share)
    traces = traces or TraceSet(None, "")
    text = message(titel, dokumentnummer, batches, findings, limit)
    fields = (header or {}) | {"step": "combining", "findings": len(findings),
                               "max_findings": max_findings, "min_share": min_share,
                               "limit": limit,
                               "batches": [b.key for b in batches]}
    started = time.time()
    watch = CostWatch()
    try:
        with traces.call("combining", None, fields) as on_message:
            watch.forward = on_message
            run = asyncio.run(structured.run(text, options(model, effort), Combination,
                                             output_schema(), watch))
    except Exception as exc:
        failed = CallRecord("combining", None, model, effort, watch.usage, watch.cost_usd,
                            round(time.time() - started, 1), getattr(exc, "session_id", None),
                            None)
        raise CombiningCallFailed(exc, failed) from exc
    call = CallRecord.of("combining", None, model, effort, run, round(time.time() - started, 1))
    try:
        applied = apply(findings, run.output, limit)
    except CombiningError as exc:
        exc.call = call
        raise
    analysis = BillAnalysis(summary=run.output.summary,
                            findings=[bf.finding for _, bf in applied.kept])
    return Combined(analysis, run.output, applied, max_findings, min_share, limit,
                    len(findings), call, traces.path("combining"))


def from_manifest(manifest: dict) -> tuple[str, str, list[BatchInfo], list[BatchFinding]]:
    """``(titel, dokumentnummer, batches, findings)`` of a batched manifest whose
    batches all ran: the input of ``combine`` as that run had it."""
    batches, findings = [], []
    for b in manifest["batches"]:
        batches.append(BatchInfo(b["key"], b.get("description", "")))
        outcome = b.get("outcome")
        if not outcome or not outcome.get("ok"):
            raise ValueError(f"batch {b['key']}: no findings recorded")
        findings += [BatchFinding.from_record(f) for f in outcome["findings"]]
    return manifest.get("titel", ""), manifest["doc"], batches, findings
