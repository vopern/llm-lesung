"""The global pipeline: fitting the existing §§, the message it sends, its output.

Offline: the Claude call is faked. The golden message pins the bytes the
pipeline and the harness send for a draft with a Beschlussempfehlung, retrieved
existing §§ (one amended, one cited, a long cited range read as headings) and a
pinned excerpt.
"""

import ast
from pathlib import Path
from types import SimpleNamespace

from backend import bestandsrecht, tracelog
from backend.analysis import global_analysis, lektor_prompt
from backend.analysis.schema import BillAnalysis
from backend.bestandsrecht.reference import Reference, Resolved
from backend.bestandsrecht.resolve import Resolution
from backend.bill_inputs import BillInputs, ExistingSection
from backend.llm import structured
from tests.test_bestandsrecht import _context, _range_context


def test_fit_feeds_all_then_the_amended_then_nothing():
    ctx = _context(("wehrpflg/__2", "geaendert", "x" * 10), ("wehrpflg/__3", "verwiesen", "y" * 20))
    size = {b.key: len(b.text) for b in ctx.blocks()}
    everything, amended = sum(size.values()), size["wehrpflg/__2"]

    full = global_analysis.fit(ctx.blocks(), everything)
    assert (full.decision, full.fed, full.left_out) == (
        "vollstaendig", ["wehrpflg/__2", "wehrpflg/__3"], [])
    assert full.chars_fed == everything

    reduced = global_analysis.fit(ctx.blocks(), everything - 1)
    assert (reduced.decision, reduced.fed, reduced.left_out) == (
        "nur_geaendert", ["wehrpflg/__2"], ["wehrpflg/__3"])
    assert (reduced.chars_all, reduced.chars_geaendert, reduced.chars_fed) == (
        everything, amended, amended)

    dropped = global_analysis.fit(ctx.blocks(), amended - 1)
    assert (dropped.decision, dropped.fed, dropped.chars_fed) == ("entfallen", [], 0)
    assert dropped.left_out == ["wehrpflg/__2", "wehrpflg/__3"]

    assert global_analysis.fit(_context().blocks(), 100).decision == "keine"


def test_over_budget_without_amended_units_feeds_nothing():
    ctx = _context(("wehrpflg/__3", "verwiesen", "y" * 20))
    assert global_analysis.fit(ctx.blocks(), 5).decision == "entfallen"


def test_the_fed_blocks_and_documents_follow_the_fit():
    ctx = _context(("wehrpflg/__2", "geaendert", "x" * 10), ("wehrpflg/__3", "verwiesen", "y" * 20))
    fitted = global_analysis.fit_existing(ctx.existing_sections(), 15)
    assert [b.message()[1] for b in fitted.fed] == ["§ 2"]
    (doc,) = [b.document() for b in fitted.fed]
    assert doc == {"document_id": "wehrpflg/__2", "typ": "bestandsrecht", "form": "wortlaut",
                   "dokumentnummer": "§ 2 WPflG", "gesetz": "WPflG", "rolle": "geaendert",
                   "stand": None, "builddate": "20260506120000",
                   "pdf_url": "https://www.gesetze-im-internet.de/wehrpflg/__2.html",
                   "pdf_hash": "hwehrpflg/__2", "text_chars": len(fitted.fed[0].text)}
    summary = fitted.fit.summary()
    assert summary["decision"] == "nur_geaendert"
    assert (summary["fed_count"], summary["left_out_count"]) == (1, 1)
    assert "fed" not in summary
    assert ctx.summary()["selection"]["cost_usd"] == 0.01


def test_a_range_of_headings_counts_as_cited_in_the_fit_and_the_documents():
    ctx = _range_context(8)
    amended = len(ctx.blocks()[0].text)
    fitted = global_analysis.fit_existing(ctx.existing_sections(), amended)
    assert fitted.fit.decision == "nur_geaendert" and fitted.fit.fed == ["wehrpflg/__2"]
    fitted = global_analysis.fit_existing(ctx.existing_sections(), 10 ** 6)
    headings = fitted.fed[-1].document()
    assert headings["document_id"] == "wehrpflg/§§ 10 bis 17"
    assert headings["form"] == "ueberschriften" and headings["rolle"] == "verwiesen"
    assert headings["dokumentnummer"] == "§§ 10 bis 17 WPflG" and len(headings["ids"]) == 8


# --- the message ---------------------------------------------------------------

def _retrieved_sections() -> list[ExistingSection]:
    """§ 2 amended, § 10 cited alone and in the long cited range §§ 10 bis 15."""
    amended = Reference(gesetz="Wehrpflichtgesetz", paragraph="§ 2", rolle="geaendert", beleg="b")
    single = Reference(gesetz="Wehrpflichtgesetz", paragraph="§ 10", rolle="verwiesen", beleg="b")
    rng = Reference(gesetz="Wehrpflichtgesetz", paragraph="§§ 10 bis 15", rolle="verwiesen",
                    beleg="b")
    ids = ["wehrpflg/__2"] + [f"wehrpflg/__{n}" for n in range(10, 16)]
    resolved = ([Resolved(ids[0], "§ 2", amended)]
                + [Resolved(i, "§ " + i.split("__")[1], rng) for i in ids[1:]]
                + [Resolved("wehrpflg/__10", "§ 10", single)])
    fetched = [bestandsrecht.Fetched(i, "WPflG", "§ " + i.split("__")[1],
                                     f"Titel {i.split('__')[1]}", "Stand", "20260506120000",
                                     f"Text {i.split('__')[1]}.", "h" + i) for i in ids]
    ctx = bestandsrecht.Context(bestandsrecht.Selected([], [], {}),
                                Resolution(resolved, [], {}), fetched)
    return ctx.existing_sections()


PINNED = ExistingSection("aufenthg_2004/__44a", "AufenthG", "§ 44a", "", "2025-06-23", None,
                         "§ 44a Titel\n(1) Satz.", "verwiesen", (), (), "s", pinned=True)

GOLDEN = (
    "Analysiere den folgenden Gesetzentwurf des Deutschen Bundestags.\n\n"
    "<dokumentnummer>21/1</dokumentnummer>\n<titel>Titel</titel>\n"
    "<entwurfstext>\nArtikel 1\nEntwurf.\n</entwurfstext>\n\n"
    + lektor_prompt.BESCHLUSSEMPFEHLUNG_NOTICE
    + '\n\n<beschlussempfehlung nummer="21/5">\nBE eins.\n</beschlussempfehlung>\n\n'
    + lektor_prompt.BESTANDSRECHT_NOTICE
    + '\n\n<geltende-fassung gesetz="WPflG" paragraph="§ 2" stand="2026-05-06">\n'
    "§ 2 Titel 2\nText 2.\n</geltende-fassung>\n\n"
    '<geltende-fassung gesetz="WPflG" paragraph="§ 10" stand="2026-05-06">\n'
    "§ 10 Titel 10\nText 10.\n</geltende-fassung>\n\n"
    '<geltende-fassung gesetz="WPflG" paragraph="§§ 10 bis 15" stand="2026-05-06">\n'
    "§§ 10 bis 15: nur die Überschriften, der Wortlaut ist nicht abgedruckt.\n"
    "§ 10 Titel 10\n§ 11 Titel 11\n§ 12 Titel 12\n§ 13 Titel 13\n§ 14 Titel 14\n§ 15 Titel 15\n"
    "</geltende-fassung>\n\n"
    '<geltende-fassung gesetz="AufenthG" paragraph="§ 44a" stand="2025-06-23">\n'
    "§ 44a Titel\n(1) Satz.\n</geltende-fassung>"
)


def _fake(monkeypatch) -> list[str]:
    sent = []

    async def run_query(message, model=None, on_message=None, effort=None, max_turns=1):
        sent.append(message)
        on_message(SimpleNamespace(content="stream"))
        result = SimpleNamespace(num_turns=1, session_id="s", total_cost_usd=0.25, usage={"x": 1})
        return structured.StructuredRun(BillAnalysis(summary="s", findings=[]), result, [],
                                        None, None)

    monkeypatch.setattr(global_analysis, "run_query", run_query)
    return sent


def _inputs(existing=None) -> BillInputs:
    return BillInputs("Titel", "21/1", "Artikel 1\nEntwurf.", (("21/5", "BE eins."),), existing)


def test_the_message_bytes_are_pinned(monkeypatch):
    sent = _fake(monkeypatch)
    result = global_analysis.analyse(_inputs((*_retrieved_sections(), PINNED)))
    assert sent == [GOLDEN]
    assert [b.key for b in result.existing] == [
        "wehrpflg/__2", "wehrpflg/__10", "wehrpflg/§§ 10 bis 15", "aufenthg_2004/__44a"]
    headings = result.existing[2].document()
    assert headings["pdf_url"] == "https://www.gesetze-im-internet.de/wehrpflg/__10.html"
    assert headings["pdf_hash"] == (
        "81fcbdac76c0acf031120ff3449bd776f037f04dd1ea925e22842fb25b6cb31f")
    assert headings["text_chars"] == 155 and headings["stand"] == "Stand"


def test_without_context_or_bempfs_the_message_is_the_draft_alone(monkeypatch):
    sent = _fake(monkeypatch)
    global_analysis.analyse(BillInputs("Titel", "21/1", "Entwurf."))
    global_analysis.analyse(BillInputs("Titel", "21/1", "Entwurf.", (), ()))
    assert sent[0] == sent[1] == global_analysis.build_message("Titel", "21/1", "Entwurf.")


def test_the_existing_law_gets_what_the_documents_leave(monkeypatch, tmp_path):
    sent = _fake(monkeypatch)
    sections = _retrieved_sections()
    amended = len("§ 2 Titel 2\nText 2.")
    seen = []

    def header(fitted):
        seen.append(fitted.fit)
        return {"doc": "21/1"}

    documents = len("Artikel 1\nEntwurf.") + len("BE eins.")
    traces = tracelog.TraceSet(tmp_path, "21-1")
    result = global_analysis.analyse(_inputs(tuple(sections)), traces=traces, header=header,
                                     max_input_chars=documents + amended, model="claude-x",
                                     effort="low")
    (fit,) = seen
    assert (fit.decision, fit.budget, fit.fed) == ("nur_geaendert", amended, ["wehrpflg/__2"])
    assert 'paragraph="§ 2"' in sent[0] and 'paragraph="§ 10"' not in sent[0]
    assert [b.key for b in result.existing] == ["wehrpflg/__2"]

    assert result.pipeline == "global" and result.trace == tmp_path / "21-1.jsonl"
    header_line, _, footer = tracelog.read(result.trace)
    assert header_line["doc"] == "21/1" and header_line["pipeline"] == "global"
    assert footer["ok"] is True
    (call,) = result.calls
    assert (call.kind, call.model, call.effort, call.cost_usd) == ("global", "claude-x", "low", 0.25)
    assert call.run_fields() == {"num_turns": 1, "session_id": "s", "cost_usd": 0.25,
                                 "usage": {"x": 1}, "tool_calls": 0, "rescued_by": None,
                                 "rescue_session_id": None, "rescue_cost_usd": None}

    global_analysis.analyse(_inputs(tuple(sections)), max_input_chars=documents + amended - 1)
    assert "<geltende-fassung" not in sent[1]


def test_analysis_imports_no_source_and_no_store():
    """``analysis`` receives plain data: it never imports dip, bestandsrecht, gii or db."""
    forbidden = {"backend.dip", "backend.bestandsrecht", "backend.gii", "backend.db"}
    root = Path(__file__).parent.parent / "backend" / "analysis"
    offenders = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            else:
                continue
            if any(n == f or n.startswith(f + ".") for n in names for f in forbidden):
                offenders.append(f"{path.relative_to(root)}: {names[0]}")
    assert offenders == []
