"""What a pipeline hands back: the analysis, its calls and its traces; the bill's severity."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.bill_inputs import ExistingBlock
from backend.llm import structured

from .schema import RISK_BEARING_CATEGORIES, Finding, Severity


@dataclass(frozen=True)
class CallRecord:
    """One Claude call of a pipeline."""

    kind: str  # global | red_team | batch | combining
    key: str | None  # the batch key; None for a pipeline's only call
    model: str | None
    effort: str | None
    usage: dict | None
    cost_usd: float | None
    seconds: float
    session_id: str | None
    rescued_by: str | None
    num_turns: int | None = None
    tool_calls: int = 0
    rescue_session_id: str | None = None
    rescue_cost_usd: float | None = None

    @classmethod
    def of(cls, kind: str, key: str | None, model: str | None, effort: str | None,
           run: structured.StructuredRun, seconds: float) -> "CallRecord":
        f = structured.record_fields(run)
        return cls(kind, key, model, effort, f["usage"], f["cost_usd"], seconds,
                   f["session_id"], f["rescued_by"], f["num_turns"], f["tool_calls"],
                   f["rescue_session_id"], f["rescue_cost_usd"])

    def run_fields(self) -> dict:
        """The call's metadata in the shape of ``structured.record_fields``."""
        return {"num_turns": self.num_turns, "session_id": self.session_id,
                "cost_usd": self.cost_usd, "usage": self.usage, "tool_calls": self.tool_calls,
                "rescued_by": self.rescued_by, "rescue_session_id": self.rescue_session_id,
                "rescue_cost_usd": self.rescue_cost_usd}


class CostWatch:
    """Passes a call's stream on to ``forward`` and adds up the cost of its
    result messages (main and rescue call), so a call that raises still has one."""

    def __init__(self, forward: Callable[[Any], None] | None = None):
        self.forward = forward
        self.cost_usd: float | None = None
        self.usage: dict | None = None

    def __call__(self, message: Any) -> None:
        cost = getattr(message, "total_cost_usd", None)
        if cost is not None:
            self.cost_usd = (self.cost_usd or 0) + cost
            self.usage = getattr(message, "usage", None) or self.usage
        if self.forward is not None:
            self.forward(message)


@dataclass(frozen=True)
class AnalysisOutput:
    analysis: Any  # BillAnalysis, or RedTeamAnalysis for the red team
    pipeline: str  # global | batched | red_team
    calls: list[CallRecord]
    record: dict | None  # the batched manifest; None for a one-call pipeline
    trace: Path | None  # what ``analyses.analysis_trace`` names
    existing: tuple[ExistingBlock, ...] = ()  # the existing-law blocks the analysis read


def derive_risk(findings: list[Finding]) -> Severity:
    """Derive a bill's overall risk from its risk-bearing findings (``risk_of``)."""
    return risk_of((f.category, f.severity) for f in findings)


def risk_of(findings: Iterable[tuple[str, str]]) -> Severity:
    """A bill's overall risk from its findings' ``(category, severity)`` pairs.

    Only findings whose category is in ``RISK_BEARING_CATEGORIES`` count;
    ``verfassungsrisiko`` and ``kompetenz`` are reported but never raise the
    headline risk.

    ``hoch`` if any counting finding is ``hoch``, else ``mittel`` if any is
    ``mittel``, else ``niedrig`` — including the no-findings case and the case
    of purely constitutional findings.
    """
    severities = {severity for category, severity in findings
                  if category in RISK_BEARING_CATEGORIES}
    if "hoch" in severities:
        return "hoch"
    if "mittel" in severities:
        return "mittel"
    return "niedrig"
