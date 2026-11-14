"""The per-day law archive, the synthetic drafts and their wiring into lint, fetch and harness."""

import hashlib
import json

import pytest

from backend import bestandsrecht
from backend.bestandsrecht import model as bestandsrecht_model
from backend.llm import structured
from eval.harness import config as harness_config
from eval.harness import run
from eval.testset import archive, fetch, lint, pin, synth
from tests import gii_fixtures

SELECTION = bestandsrecht_model.Selection(gesetze=[
    bestandsrecht_model.SelectedLaw(
        gesetz="Wehrpflichtgesetz", abk="WPflG",
        fundstelle="in der Fassung der Bekanntmachung vom 15. August 2011 (BGBl. I S. 1730)",
        paragraphen=[{"paragraph": "§ 2", "rolle": "geaendert",
                      "beleg": "§ 2 wird durch die folgenden §§ 2 und 2a ersetzt"}]),
    bestandsrecht_model.SelectedLaw(
        gesetz="Soldatenversorgungsgesetz", abk="SVG",
        fundstelle="vom 20. August 2021 (BGBl. I S. 3932, 3958)",
        paragraphen=[{"paragraph": "§ 16", "rolle": "verwiesen",
                      "beleg": "§ 2 wird durch die folgenden §§ 2 und 2a ersetzt"}]),
])
DRAFT = ("Der Bundestag hat das folgende Gesetz beschlossen:\nArtikel 1\n"
         "Das Wehrpflichtgesetz in der Fassung der Bekanntmachung vom 15. August 2011 (BGBl. I "
         "S. 1730) wird wie folgt geändert:\n1. § 2 wird durch die folgenden §§ 2 und 2a ersetzt:\n"
         "„§ 2 Neu“\nBegründung\n")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _archive(texts, day="2025-09-29", slugs=("wehrpflg",)) -> dict[str, dict]:
    """A one-day archive manifest with the fixture laws written under ``texts``."""
    pins = []
    for slug in slugs:
        data = gii_fixtures.LAWS[slug].encode()
        file = f"gii/{day}/{slug}.xml"
        (texts / file).parent.mkdir(parents=True, exist_ok=True)
        (texts / file).write_bytes(data)
        pins.append({"slug": slug, "quelle": f"data/items/{slug}/BJNR000.xml", "file": file,
                     "sha256": _sha(data)})
    return {day: {"commit": "c0ffee", "gesetze": pins}}


def _fake_call(seen):
    async def fake(user_message, model=None, effort=None, on_message=None):
        seen.append(1)
        return structured.StructuredRun(SELECTION, None, [], None, None)
    return fake


def test_an_archive_day_lists_its_laws_as_gii_lists_them(tmp_path):
    day = archive.load("2025-09-29", _archive(tmp_path, slugs=("wehrpflg", "svg_2025")), tmp_path)
    assert {(e.slug, e.abk) for e in day.entries} == {("wehrpflg", "WPflG"), ("svg_2025", "SVG")}
    assert day.load_law("wehrpflg").unit("§ 2").titel == "Anwendung dieses Gesetzes"
    assert day.meta() == {"datum": "2025-09-29", "commit": "c0ffee"}
    with pytest.raises(KeyError):
        day.load_law("svg_alt")


def test_a_changed_archive_file_stops_the_run(tmp_path):
    manifest = _archive(tmp_path)
    (tmp_path / "gii/2025-09-29/wehrpflg.xml").write_text("<x/>", encoding="utf-8")
    with pytest.raises(SystemExit):
        archive.load("2025-09-29", manifest, tmp_path)


def test_retrieval_reads_the_archive_day_alone_and_freezes_only_the_selection(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(bestandsrecht_model, "run_query", _fake_call(calls))
    monkeypatch.setattr(harness_config, "RETRIEVED_DIR", tmp_path / "frozen")
    day = archive.load("2025-09-29", _archive(tmp_path), tmp_path)
    document = {"doc": "21/90001", "file": "synthetic/21-90001.txt", "gii_archiv": "2025-09-29"}
    provide = run.retrieval(tmp_path / "out", document, day)

    ctx = provide("Titel", DRAFT)
    assert ctx.resolution.ids == ["wehrpflg/__2"]
    assert [(u.reference.gesetz, u.reason) for u in ctx.resolution.unresolved] == [
        ("Soldatenversorgungsgesetz", archive.NOT_IN_ARCHIVE)]
    assert [p.name for p in (tmp_path / "frozen" / "21-90001").iterdir()] == ["selection.json"]
    provide("Titel", DRAFT)
    assert len(calls) == 1  # the selection is frozen, the texts are read again


def test_the_sample_files_are_named_after_the_drucksache():
    assert run.stem({"doc": "21/90001", "file": "synthetic/21-90001.txt"}) == "21-90001"
    assert run.stem({"doc": "21/537", "file": "21-537.txt"}) == "21-537"


def test_fetch_downloads_drucksachen_and_archive_laws_but_never_synthetic_texts():
    cases = [{"text": {"file": "synthetic/21-90001.txt", "sha256": "a"}},
             {"text": {"file": "21-537.txt", "sha256": "b"}}]
    assert fetch.pins(cases, {}) == {"21-537.txt": "b"}
    days = {"2025-09-29": {"commit": "c0ffee", "gesetze": [
        {"slug": "wehrpflg", "quelle": "data/items/wehrpflg/X.xml",
         "file": "gii/2025-09-29/wehrpflg.xml", "sha256": "h"}]}}
    assert fetch.archive_pins(days) == {"gii/2025-09-29/wehrpflg.xml": (
        "https://raw.githubusercontent.com/QuantLaw/gesetze-im-internet/c0ffee/"
        "data/items/wehrpflg/X.xml", "h")}
    assert fetch.fetch("synthetic/odd-name.txt", "h", None).endswith("like 21-1497.txt")


def _synthetic_world(texts):
    (texts / "21-1.txt").write_text("Drucksache 21/1 ändert § 2. Siehe 21/10 und 21/100.\n",
                                    encoding="utf-8")
    (texts / "beschlussempfehlung").mkdir()
    (texts / "beschlussempfehlung" / "21-2.txt").write_text("Zu Drucksache 21/1: § 2.\n",
                                                            encoding="utf-8")
    manifest = {
        "21/1": {"gesetzentwurf": {"file": "21-1.txt"},
                 "beschlussempfehlungen": [{"doc": "21/2", "file": "beschlussempfehlung/21-2.txt"}]},
        "21/90001": {"gesetzentwurf": {"file": "synthetic/21-90001.txt"},
                     "beschlussempfehlungen": [{"doc": "21/90101",
                                                "file": "synthetic/beschlussempfehlung/21-90101.txt"}]},
    }
    recipe = {"source": "21/1", "id_map": {"21/1": "21/90001", "21/2": "21/90101"}}
    return manifest, recipe


def test_synth_swaps_the_numbers_and_applies_each_injection(tmp_path):
    manifest, recipe = _synthetic_world(tmp_path)
    cases = [{"id": "L-SYN1-I01", "doc": "21/90001",
              "injection": [{"in": "gesetzentwurf", "old": "§ 2.", "new": "§ 3."},
                            {"in": "beschlussempfehlung", "old": "§ 2.", "new": "§ 3."}]}]
    built = synth.build("21/90001", recipe, manifest, cases, tmp_path)
    assert built == {
        "synthetic/21-90001.txt": "Drucksache 21/90001 ändert § 3. Siehe 21/10 und 21/100.\n",
        "synthetic/beschlussempfehlung/21-90101.txt": "Zu Drucksache 21/90001: § 3.\n"}


@pytest.mark.parametrize("edits, message", [
    ([{"in": "gesetzentwurf", "old": "§ 9", "new": "§ 8"}], "old occurs 0x"),
    ([{"in": "gesetzentwurf", "old": "§ 2", "new": "§ 3"},
      {"in": "gesetzentwurf", "old": "§ 2.", "new": "§ 4."}], "overlaps"),
])
def test_synth_rejects_a_missing_or_overlapping_old(tmp_path, edits, message):
    manifest, recipe = _synthetic_world(tmp_path)
    with pytest.raises(ValueError, match=message):
        synth.build("21/90001", recipe, manifest, [{"id": "X", "doc": "21/90001",
                                                    "injection": edits}], tmp_path)


def _synthetic_case(texts, **overrides):
    text = "Artikel 1\n§ 10 Absatz 3 wird gestrichen.\n"
    (texts / "synthetic").mkdir(exist_ok=True)
    (texts / "synthetic" / "21-90001.txt").write_text(text, encoding="utf-8")
    case = {"id": "L-SYN1-I01", "suite": "lektor", "doc": "21/90001",
            "drucksachetyp": "Gesetzentwurf",
            "text": {"file": "synthetic/21-90001.txt", "sha256": _sha(text.encode())},
            "kind": "positiv", "expected_passage": "Art. 1", "anchor": "§ 10 Absatz 3",
            "expected_defect": "falscher Absatz", "expected_category": "referenz",
            "expected_severity": "niedrig", "requires_context": "none",
            "forbidden_claim": None, "repaired_by": None, "split": "dev",
            "origin": "injected", "derived_from": None,
            "injection": [{"in": "gesetzentwurf", "old": "Absatz 2", "new": "Absatz 3"}],
            "story": "Synthetischer Fehler.", "source": "Synthetisch eingefügt."}
    return case | overrides


def test_lint_allows_origin_and_injection_only_on_synthetic_drafts(tmp_path):
    case = _synthetic_case(tmp_path)
    assert lint.check_case(case, tmp_path, {}) == []
    assert lint.check_case(case | {"injection": None}, tmp_path, {}) == [
        "L-SYN1-I01: injection exactly when origin is injected"]
    assert lint.check_case(case | {"repaired_by": "21/90101"}, tmp_path, {}) == [
        "L-SYN1-I01: synthetic case with repaired_by"]
    (tmp_path / "21-537.txt").write_text("x", encoding="utf-8")
    real = case | {"text": {"file": "21-537.txt", "sha256": _sha(b"x")}}
    assert "L-SYN1-I01: unknown field origin" in lint.check_case(real, tmp_path, {})


def test_lint_checks_the_archive_and_the_paragraphs_cases_need_from_it(tmp_path):
    days = _archive(tmp_path)
    case = _synthetic_case(tmp_path, requires_context="bestandsrecht",
                           bestandsrecht=[{"id": "wehrpflg/__2", "rolle": "geaendert"},
                                          {"id": "svg_2025/__16", "rolle": "verwiesen"}])
    pin = tmp_path / "synthetic" / "bestandsrecht" / "21-90001" / "WPflG-2.txt"
    pin.parent.mkdir(parents=True)
    pin.write_text("§ 2 Alt\nAnderer Wortlaut.", encoding="utf-8")
    manifest = {"21/90001": {"gii_archiv": "2025-09-29", "bestandsrecht": [
        {"id": "wehrpflg/__2", "file": "synthetic/bestandsrecht/21-90001/WPflG-2.txt"}]}}
    (tmp_path / "gii" / "2025-09-29" / "stray.xml").write_text("<x/>", encoding="utf-8")

    errors, warnings = lint.check_archive(manifest, [case], days, tmp_path)
    assert errors == ["L-SYN1-I01: svg_2025/__16 not in the archive of 2025-09-29",
                      "gii/2025-09-29/stray.xml: archive file listed for no day"]
    assert warnings == ["inputs.yaml: 21/90001 wehrpflg/__2: oracle text differs from the "
                        "archive of 2025-09-29"]
    manifest["21/90001"]["gesetzentwurf"] = {"file": "synthetic/21-90001.txt"}
    _, warnings = lint.check_archive(manifest, [case], days, tmp_path)
    assert warnings == []
    errors, _ = lint.check_archive({"21/90001": {"gii_archiv": "2026-01-01"}}, [], days, tmp_path)
    assert errors[0] == "inputs.yaml: 21/90001 gii_archiv 2026-01-01 not in gii-archiv.yaml"


def test_provide_without_text_freeze_reads_every_unit_from_the_loader(tmp_path, monkeypatch):
    calls, loaded = [], []
    monkeypatch.setattr(bestandsrecht_model, "run_query", _fake_call(calls))
    day = archive.load("2025-09-29", _archive(tmp_path), tmp_path)

    def load_law(slug):
        loaded.append(slug)
        return day.load_law(slug)

    kwargs = {"freeze_dir": tmp_path / "frozen", "entries": day.entries, "load_law": load_law,
              "freeze_texts": False, "log": tmp_path / "log.json"}
    for _ in range(2):
        ctx = bestandsrecht.provide("Titel", DRAFT, **kwargs)
    assert loaded == ["wehrpflg", "wehrpflg"] and len(calls) == 1
    assert ctx.fetched[0].text.startswith("(1) Erster Absatz.")
    logged = json.loads((tmp_path / "log.json").read_text(encoding="utf-8"))
    assert [u["reason"] for u in logged["unresolved"]] == ["no candidate"]


def test_a_draft_without_an_archive_day_is_fed_no_existing_law(tmp_path, monkeypatch):
    from tests.test_eval_harness import LEKTOR, _fake_query

    selections, sent = [], []
    monkeypatch.setattr(bestandsrecht_model, "run_query", _fake_call(selections))
    _fake_query(monkeypatch, [], sent)
    document = {"doc": "21/537", "split": "dev", "titel": "Titel", "file": "21-537.txt",
                "sha256": "h"}
    provide = run.retrieval(tmp_path / "out", document, None)
    assert provide is run.no_context
    record = run.run_one(LEKTOR, document, DRAFT, "claude-x", "tag", provide=provide)
    assert record["input_set"] == "entwurf+abgerufen"
    assert record["bestandsrecht"]["decision"] == "keine"
    assert record["bestandsrecht"]["reason"] == run.NO_ARCHIVE_DAY
    assert [i["typ"] for i in record["inputs"]] == ["gesetzentwurf"]
    assert selections == [] and "<geltende-fassung" not in sent[0][0]


def _commit(sha, author, message="scrape"):
    return {"sha": sha, "commit": {"message": f"{message} {author}",
                                   "author": {"date": author}, "committer": {"date": "2020-05-02"}}}


def test_the_days_commit_is_the_last_scrape_by_author_date_on_or_before_it():
    commits = [_commit("d", "2025-09-30T04:00:00Z"), _commit("c", "2025-09-29T04:01:13Z"),
               _commit("b", "2025-09-28T04:00:00Z"), _commit("a", "2018-12-31T23:00:00Z", "init")]
    assert pin.choose_commit(commits, "2025-09-29")["sha"] == "c"
    assert pin.choose_commit(list(reversed(commits)), "2025-09-29")["sha"] == "c"
    assert pin.choose_commit(commits, "2019-01-01") is None  # "init" is no scrape


def test_the_tree_gives_each_laws_xml_and_skips_images():
    tree = [{"path": "wehrpflg", "type": "tree"},
            {"path": "wehrpflg/BJNR006510956.xml", "type": "blob"},
            {"path": "abbv/bgbl1_2010_j0856_0010.jpg", "type": "blob"},
            {"path": "abbv/BJNR000.xml", "type": "blob"}]
    assert pin.laws_in_tree(tree) == {"wehrpflg": "data/items/wehrpflg/BJNR006510956.xml",
                                      "abbv": "data/items/abbv/BJNR000.xml"}


def test_a_day_is_only_extended_and_keeps_its_commit():
    def law(slug):
        return {"slug": slug, "quelle": f"data/items/{slug}/X.xml",
                "file": f"gii/2025-09-29/{slug}.xml", "sha256": slug}
    entry = {"commit": "c0ffee", "gesetze": [law("wehrpflg")]}
    merged = pin.merge_day(entry, "c0ffee", [law("svg_2025"), law("wehrpflg"), law("asg")])
    assert [p["slug"] for p in merged["gesetze"]] == ["wehrpflg", "asg", "svg_2025"]
    assert pin.merge_day(None, "beef", [law("b"), law("a")]) == {
        "commit": "beef", "gesetze": [law("a"), law("b")]}
    with pytest.raises(ValueError):
        pin.merge_day(entry, "beef", [])


def test_the_manifest_is_written_in_its_layout_and_reads_back(tmp_path):
    days = _archive(tmp_path, slugs=("wehrpflg", "svg_2025"))
    path = tmp_path / "gii-archiv.yaml"
    path.write_text(pin.dump_manifest(days), encoding="utf-8")
    assert archive.load_manifest(path) == days
    assert "  - {slug: wehrpflg, quelle: data/items/wehrpflg/BJNR000.xml" in path.read_text()


def test_needed_laws_come_from_the_cases_and_the_oracle_pins():
    cases = [{"doc": "21/1", "bestandsrecht": [{"id": "wehrpflg/__2", "rolle": "geaendert"}]},
             {"doc": "21/2", "bestandsrecht": [{"id": "svg_2025/__16", "rolle": "verwiesen"}]}]
    entry = {"bestandsrecht": [{"id": "usg_2020/__19"}]}
    assert pin.needed_slugs("21/1", entry, cases) == {"wehrpflg", "usg_2020"}
    slugs = {"svg", "svg_2025", "sgb_5", "svgx"}
    assert pin.slug_candidates("SVG", slugs) == ["svg", "svg_2025"]
    assert pin.slug_candidates("SGB V", slugs) == ["sgb_5"]
    assert pin.slug_candidates(None, slugs) == []


def test_selection_skips_a_draft_without_an_archive_day_and_ignores_its_old_sample(
        tmp_path, monkeypatch):
    from eval.harness import report, selection

    case = {"id": "L-C2", "doc": "21/1853", "split": "dev", "requires_context": "bestandsrecht",
            "bestandsrecht": [{"id": "wehrpflg/__2", "rolle": "geaendert"}]}
    manifest = {"21/1853": {"titel": "T", "gesetzentwurf": {"file": "21-1853.txt",
                                                           "sha256": "h"}}}
    out = tmp_path / "select"
    (out / "samples").mkdir(parents=True)
    (out / "samples" / "21-1853.json").write_text(json.dumps(
        {"doc": "21/1853", "status": "ok", "ids": ["wehrpflg/__2"], "references": [],
         "unbelegt": [], "unresolved": [], "blocks": [], "call": {}}), encoding="utf-8")
    monkeypatch.setattr(report, "load_cases", lambda *a, **k: [case])
    monkeypatch.setattr(selection, "load_manifest", lambda: manifest)
    monkeypatch.setattr(harness_config, "run_dir", lambda *a: out)
    monkeypatch.setattr(selection, "select_one", lambda *a: pytest.fail("selected"))

    assert selection.main(["--force"]) == 0
    summary = json.loads((out / "summary-beschlussempfehlungen-all.json").read_text(encoding="utf-8"))
    assert [r["verdict"] for r in summary["rows"]] == ["not_run"]
