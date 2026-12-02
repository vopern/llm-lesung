"""FastAPI TestClient tests for the HTTP API (Contract 4).

No network: seeds a temporary SQLite file via the db.py public functions and
points the server at it by monkeypatching ``config.DB_PATH``.
"""

import json

import pytest
from fastapi.testclient import TestClient

from backend import config, db
from backend import server
from backend.server import app


def _bill(bill_id: str, **overrides) -> dict:
    base = {
        "id": bill_id,
        "dokumentnummer": f"21/{bill_id}",
        "wahlperiode": 21,
        "titel": f"Entwurf {bill_id}",
        "urheber": "Bundesregierung",
        "datum": "2026-01-01",
        "aktualisiert": f"2026-01-{bill_id[-2:]}T10:00:00",
        "status": "Überwiesen",
        "vorgang_id": f"v{bill_id}",
        "pdf_url": f"https://example.org/{bill_id}.pdf",
        "pdf_hash": "abc",
        "text_chars": 1000,
    }
    base.update(overrides)
    return base


_EXPLOIT = {
    "muster": "schwellenwert",
    "akteur": "Ein Konzern, der die Steuer vermeiden will.",
    "titel": "Erwerb knapp unter der Schwelle",
    "schritte": ["Erwerb von 89,9 Prozent.", "Ein Mitinvestor hält den Rest."],
    "vorteil": "Die Steuer entfällt.",
    "aufwand": "mittel",
    "quote": "mindestens 90 vom Hundert",
    "fehlende_absicherung": "Eine Zurechnung abgestimmter Erwerbe fehlt.",
    "severity": "hoch",
}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = str(tmp_path / "test.db")
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(config, "OPERATOR_FILE", str(tmp_path / "operator.json"))
    monkeypatch.setattr(config, "HIGHLIGHTS_FILE", str(tmp_path / "highlights.json"))

    # Seed the database via the public db.py API.
    conn = db.connect(config.DB_PATH)
    db.init_db(conn)

    db.upsert_bill(conn, _bill("10", status="Überwiesen"))
    db.upsert_bill(conn, _bill("20", status="Beschlossen"))
    db.upsert_bill(conn, _bill("30", status="Überwiesen"))

    db.store_analysis(
        conn, "10", "hoch", "Erhebliche Mängel.", config.PROMPT_VERSION, config.ANALYSIS_MODEL,
        [{"document_id": "10", "typ": "gesetzentwurf", "dokumentnummer": "21/10",
          "datum": "2026-01-01", "pdf_url": "https://example.org/10.pdf",
          "pdf_hash": "abc", "aktualisiert": "2026-01-10T10:00:00", "text_chars": 1000}],
        [
            {
                "severity": "hoch",
                "category": "referenz",
                "title": "Falscher Verweis",
                "description": "Verweis auf § 5 geht ins Leere.",
                "quote": "gemäß § 5 Absatz 3",
                "rubric": {"impact": "major", "likelihood": "certain"},
            },
            {
                "severity": "mittel",
                "category": "datum",
                "title": "Unmögliches Datum",
                "description": "Frist endet vor Beginn.",
                "quote": None,
            },
        ],
        trace="20260101-000000/traces/21-10.jsonl",
    )
    db.store_redteam(
        conn, "10", "Ein Angriff.", config.REDTEAM_PROMPT_VERSION, config.REDTEAM_MODEL,
        [{"document_id": "10", "typ": "gesetzentwurf", "dokumentnummer": "21/10",
          "datum": "2026-01-01", "pdf_url": "https://example.org/10.pdf",
          "pdf_hash": "abc", "aktualisiert": "2026-01-10T10:00:00", "text_chars": 1000}],
        [_EXPLOIT],
        trace="20260102-000000-redteam/traces/21-10.jsonl",
    )

    db.store_analysis(
        conn,
        "20",
        "niedrig",
        "Kaum Auffälligkeiten.",
        config.PROMPT_VERSION,
        config.ANALYSIS_MODEL,
        [],
        [
            {
                "severity": "niedrig",
                "category": "unklarheit",
                "title": "Leichte Mehrdeutigkeit",
                "description": "Begriff nicht definiert.",
                "quote": "der Betreiber",
            }
        ],
    )

    db.replace_bill_documents(
        conn, "10", "beschlussempfehlung",
        [{"document_id": "900", "dokumentnummer": "21/900", "titel": "Beschlussempfehlung",
          "datum": "2026-02-01", "aktualisiert": "2026-02-02T10:00:00",
          "pdf_url": "https://example.org/900.pdf", "pdf_hash": None}],
    )

    # Bill "30" left unanalyzed (risk NULL, no findings).
    conn.close()

    with TestClient(app) as c:
        yield c


def test_list_shape_and_fields(client):
    resp = client.get("/api/bills")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body.keys()) == {"items", "total", "page", "page_size", "counts", "statuses",
                                 "ended_statuses"}
    assert body["total"] == 3
    assert body["page"] == 1
    assert body["page_size"] == 20
    assert len(body["items"]) == 3
    item = body["items"][0]
    assert set(item.keys()) == {
        "id",
        "dokumentnummer",
        "titel",
        "status",
        "risk",
        "datum",
        "aktualisiert",
        "vorgang_datum",
        "finding_count",
        "findings_hoch",
        "findings_mittel",
        "findings_niedrig",
        "findings_verfassung",
    }


def test_list_finding_count(client):
    resp = client.get("/api/bills")
    by_id = {i["id"]: i for i in resp.json()["items"]}
    assert by_id["10"]["finding_count"] == 2
    assert by_id["20"]["finding_count"] == 1
    assert by_id["30"]["finding_count"] == 0


def test_list_filter_by_risk(client):
    resp = client.get("/api/bills", params={"risk": "hoch"})
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == "10"


def test_list_filter_by_status(client):
    resp = client.get("/api/bills", params={"status": "Überwiesen"})
    body = resp.json()
    assert body["total"] == 2
    assert {i["id"] for i in body["items"]} == {"10", "30"}


def test_list_search_by_title(client):
    # Seeded titles are "Entwurf 10", "Entwurf 20", "Entwurf 30".
    resp = client.get("/api/bills", params={"q": "entwurf 2"})
    body = resp.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == "20"

    resp = client.get("/api/bills", params={"q": "kein treffer"})
    assert resp.json()["total"] == 0


def test_list_search_blank_q_ignored(client):
    resp = client.get("/api/bills", params={"q": "   "})
    assert resp.json()["total"] == 3


def test_list_search_combines_with_status(client):
    resp = client.get("/api/bills", params={"q": "Entwurf", "status": "Überwiesen"})
    body = resp.json()
    assert body["total"] == 2
    assert {i["id"] for i in body["items"]} == {"10", "30"}


def test_list_pagination(client):
    resp = client.get("/api/bills", params={"page": 2, "page_size": 2})
    body = resp.json()
    assert body["page"] == 2
    assert body["page_size"] == 2
    assert body["total"] == 3
    assert len(body["items"]) == 1


def test_list_page_size_capped(client):
    resp = client.get("/api/bills", params={"page_size": 5000})
    assert resp.json()["page_size"] == 100


def test_list_invalid_risk_rejected(client):
    resp = client.get("/api/bills", params={"risk": "kritisch"})
    assert resp.status_code == 422


def test_detail_includes_findings(client):
    resp = client.get("/api/bills/10")
    assert resp.status_code == 200
    bill = resp.json()
    assert bill["id"] == "10"
    assert bill["dokumentnummer"] == "21/10"
    assert bill["risk"] == "hoch"
    assert bill["summary"] == "Erhebliche Mängel."
    assert isinstance(bill["findings"], list)
    assert len(bill["findings"]) == 2
    finding = bill["findings"][0]
    assert set(finding.keys()) == {
        "id",
        "severity",
        "category",
        "title",
        "description",
        "quote",
        "rubric",
        "location",
    }
    assert finding["rubric"] == {"impact": "major", "likelihood": "certain"}
    assert bill["findings"][1]["rubric"] is None  # rated before the rubric


def test_detail_includes_analysis_documents(client):
    documents = client.get("/api/bills/10").json()["analysis_documents"]
    assert documents == [
        {
            "document_id": "10",
            "typ": "gesetzentwurf",
            "dokumentnummer": "21/10",
            "datum": "2026-01-01",
            "pdf_url": "https://example.org/10.pdf",
            "pdf_hash": "abc",
            "aktualisiert": "2026-01-10T10:00:00",
            "text_chars": 1000,
        }
    ]


def test_detail_never_exposes_the_local_trace_path(client):
    bill = client.get("/api/bills/10").json()
    assert "analysis_trace" not in bill
    assert "redteam_trace" not in bill


def test_detail_includes_exploits_and_the_redteam_pass(client):
    bill = client.get("/api/bills/10").json()
    assert [{k: v for k, v in e.items() if k != "id"} for e in bill["exploits"]] == [_EXPLOIT]
    assert bill["redteam_summary"] == "Ein Angriff."
    assert bill["redteam_prompt_version"] == config.REDTEAM_PROMPT_VERSION
    assert bill["redteamed_at"] is not None
    assert bill["redteam_documents"][0]["dokumentnummer"] == "21/10"
    # Exploits never enter the risk.
    assert bill["risk"] == "hoch" and len(bill["findings"]) == 2


def test_detail_exploits_empty_when_the_pass_has_not_run(client):
    bill = client.get("/api/bills/20").json()
    assert bill["exploits"] == []
    assert bill["redteamed_at"] is None
    assert bill["redteam_documents"] == []


def test_detail_analysis_documents_empty_when_unanalyzed(client):
    assert client.get("/api/bills/30").json()["analysis_documents"] == []


def test_detail_includes_related_documents(client):
    assert client.get("/api/bills/10").json()["related_documents"] == [
        {
            "document_id": "900",
            "typ": "beschlussempfehlung",
            "dokumentnummer": "21/900",
            "titel": "Beschlussempfehlung",
            "datum": "2026-02-01",
            "aktualisiert": "2026-02-02T10:00:00",
            "pdf_url": "https://example.org/900.pdf",
            "pdf_hash": None,
        }
    ]
    assert client.get("/api/bills/30").json()["related_documents"] == []


def test_list_items_omit_related_documents(client):
    items = client.get("/api/bills").json()["items"]
    assert all("related_documents" not in item for item in items)


def test_detail_unknown_404(client):
    resp = client.get("/api/bills/does-not-exist")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Bill not found"}


def _rerun_bill_10() -> dict:
    """A second Lektor and red-team run of bill 10; returns the run ids."""
    conn = db.connect(config.DB_PATH)
    lektor = db.store_analysis(conn, "10", "niedrig", "Neu.", "v-neu", "m-neu", [], [
        {"severity": "niedrig", "category": "unklarheit", "title": "Neu", "description": "d",
         "quote": None},
    ])
    redteam = db.store_redteam(conn, "10", "Neuer Angriff.", "r-neu", "m-neu", [], [])
    conn.close()
    return {"analysis": lektor, "redteam": redteam}


def test_detail_names_the_current_runs_and_lists_all_runs(client):
    first = client.get("/api/bills/10").json()
    runs = _rerun_bill_10()
    bill = client.get("/api/bills/10").json()
    assert bill["current"] == runs
    assert [(r["id"], r["pass"], r["risk"], r["finding_count"]) for r in bill["analyses"]] == [
        (runs["analysis"], "lektor", "niedrig", 1),
        (first["analysis_id"], "lektor", "hoch", 2),
        (runs["redteam"], "redteam", None, 0),
        (first["redteam_analysis_id"], "redteam", None, 1),
    ]
    assert client.get("/api/bills/30").json()["current"] == {"analysis": None, "redteam": None}
    assert client.get("/api/bills/30").json()["analyses"] == []


def test_detail_shows_an_earlier_run_of_each_pass_independently(client):
    first = client.get("/api/bills/10").json()
    runs = _rerun_bill_10()
    bill = client.get(f"/api/bills/10?analysis={first['analysis_id']}").json()
    assert (bill["analysis_id"], bill["risk"], bill["summary"]) == (
        first["analysis_id"], "hoch", "Erhebliche Mängel.")
    assert bill["findings"] == first["findings"]
    assert bill["analysis_documents"] == first["analysis_documents"]
    assert (bill["redteam_analysis_id"], bill["redteam_summary"], bill["exploits"]) == (
        runs["redteam"], "Neuer Angriff.", [])
    assert bill["current"] == runs

    bill = client.get(f"/api/bills/10?redteam={first['redteam_analysis_id']}").json()
    assert bill["exploits"] == first["exploits"]
    assert (bill["analysis_id"], bill["summary"]) == (runs["analysis"], "Neu.")
    assert "analysis_trace" not in bill and "redteam_trace" not in bill

    both = client.get(f"/api/bills/10?analysis={first['analysis_id']}"
                      f"&redteam={first['redteam_analysis_id']}").json()
    assert {k: v for k, v in both.items() if k not in ("current", "analyses")} == {
        k: v for k, v in first.items() if k not in ("current", "analyses")}


def test_detail_without_parameters_is_unchanged_apart_from_the_runs(client):
    bill = client.get("/api/bills/10").json()
    conn = db.connect(config.DB_PATH)
    stored = db.get_bill(conn, "10")
    conn.close()
    stored.pop("analysis_trace")
    stored.pop("redteam_trace")
    assert set(bill) - set(stored) == {"current", "analyses"}
    assert {k: v for k, v in bill.items() if k in stored} == stored


def test_detail_404_for_a_run_of_another_bill_or_pass(client):
    ten = client.get("/api/bills/10").json()
    twenty = client.get("/api/bills/20").json()
    for url in (
        f"/api/bills/10?analysis={twenty['analysis_id']}",
        f"/api/bills/10?analysis={ten['redteam_analysis_id']}",
        f"/api/bills/10?redteam={ten['analysis_id']}",
        "/api/bills/30?analysis=1",
    ):
        assert client.get(url).status_code == 404, url
    assert client.get("/api/bills/10?analysis=x").status_code == 422


def test_list_counts_and_statuses_ignore_the_filter(client):
    body = client.get("/api/bills", params={"risk": "hoch"}).json()
    assert body["total"] == 1
    assert body["counts"] == {
        "hoch": 1,
        "mittel": 0,
        "niedrig": 1,
        "unanalysiert": 1,
        "total": 3,
        "verfassung": 0,
    }
    assert body["statuses"] == ["Überwiesen", "Beschlossen"]
    assert body["ended_statuses"] == []


def test_meta_endpoint_gone(client):
    assert client.get("/api/meta").status_code == 404


def test_operator_null_without_file(client):
    resp = client.get("/api/operator")
    assert resp.status_code == 200
    assert resp.json() is None


def test_operator_from_file(client, tmp_path):
    (tmp_path / "operator.json").write_text(json.dumps({
        "name": " Erika Mustermann ",
        "address": ["c/o Service #12", "", "Musterstraße 1", "12345 Musterstadt"],
        "email": "kontakt@example.org",
    }), encoding="utf-8")
    assert client.get("/api/operator").json() == {
        "name": "Erika Mustermann",
        "address": ["c/o Service #12", "Musterstraße 1", "12345 Musterstadt"],
        "email": "kontakt@example.org",
    }


def test_operator_partial(client, tmp_path):
    (tmp_path / "operator.json").write_text('{"email": "kontakt@example.org"}', encoding="utf-8")
    assert client.get("/api/operator").json() == {
        "name": None, "address": [], "email": "kontakt@example.org",
    }


def test_operator_details_only_in_their_endpoint(client, tmp_path):
    (tmp_path / "operator.json").write_text(json.dumps({
        "name": "Erika Mustermann", "address": ["Musterstraße 1"], "email": "kontakt@example.org",
    }), encoding="utf-8")
    for url in ("/api/bills", "/api/bills/10", "/api/highlights"):
        text = client.get(url).text
        assert "Mustermann" not in text and "kontakt@example.org" not in text, url


@pytest.mark.parametrize("content", ["{not json", "[]", '{"name": 3, "address": "x"}', "{}"])
def test_operator_null_when_malformed_or_empty(client, tmp_path, content):
    (tmp_path / "operator.json").write_text(content, encoding="utf-8")
    assert client.get("/api/operator").json() is None


# --- Highlights -------------------------------------------------------------


def _write_highlights(tmp_path, entries) -> None:
    (tmp_path / "highlights.json").write_text(json.dumps(entries), encoding="utf-8")


def test_highlights_empty_without_file(client):
    assert client.get("/api/highlights").json() == []


@pytest.mark.parametrize("content", ["[not json", '{"bill_id": "10"}'])
def test_highlights_empty_when_malformed(client, tmp_path, content):
    (tmp_path / "highlights.json").write_text(content, encoding="utf-8")
    assert client.get("/api/highlights").json() == []


def _finding(title="Falscher Verweis", quote="gemäß § 5 Absatz 3", **extra) -> dict:
    return {"severity": "hoch", "category": "referenz", "title": title, "quote": quote,
            "analyzed_at": "2026-10-02", **extra}


def test_highlights_link_their_exact_stored_finding(client, tmp_path):
    _write_highlights(tmp_path, [
        {"bill_id": "20", "headline": " Treffer ", "why": " Darum. ", "added": "2026-10-20",
         "finding": _finding("Leichte Mehrdeutigkeit", "der Betreiber",
                             severity="niedrig", category="unklarheit"),
         "media": [{"outlet": "Zeitung", "title": "Bericht", "url": "https://example.org/a",
                    "date": "2026-10-21"},
                   {"outlet": "Kaputt", "url": "javascript:alert(1)"}]},
        {"bill_id": "10", "headline": "Ohne Extras", "finding": _finding()},
    ])
    first, second = client.get("/api/highlights").json()
    stored = client.get("/api/bills/20").json()["findings"][0]
    assert first == {
        "bill_id": "20", "dokumentnummer": "21/20", "titel": "Entwurf 20", "risk": "niedrig",
        "headline": "Treffer", "why": "Darum.", "added": "2026-10-20",
        "media": [{"url": "https://example.org/a", "outlet": "Zeitung", "title": "Bericht",
                   "date": "2026-10-21"}],
        "finding": _finding("Leichte Mehrdeutigkeit", "der Betreiber",
                            severity="niedrig", category="unklarheit"),
        "finding_id": stored["id"],
        "earlier": None,
    }
    assert second["finding_id"] is not None
    assert second["media"] == [] and second["why"] is None


def test_highlights_without_exact_match_keep_their_finding_but_no_link(client, tmp_path):
    _write_highlights(tmp_path, [
        {"bill_id": "10", "headline": "Anderer Titel", "finding": _finding("Falscher  Verweis")},
        {"bill_id": "10", "headline": "Anderes Zitat", "finding": _finding(quote="gemäß § 5")},
        {"bill_id": "10", "headline": "Kaputt",
         "finding": {"severity": "extrem", "title": "Ohne Schweregrad"}},
    ])
    title, quote, odd = client.get("/api/highlights").json()
    assert title["finding_id"] is None and title["finding"]["title"] == "Falscher  Verweis"
    assert quote["finding_id"] is None
    assert title["earlier"] is None and quote["earlier"] is None
    assert odd["finding"] == {"severity": None, "category": None, "title": "Ohne Schweregrad",
                              "quote": None, "analyzed_at": None}


def test_highlights_resolve_by_id_then_current_then_earlier(client, tmp_path):
    old = client.get("/api/bills/10").json()
    old_finding = old["findings"][0]  # Falscher Verweis
    conn = db.connect(config.DB_PATH)
    location = {"document_id": "10", "page": 4, "before": "b", "match": "m", "after": "a"}
    conn.execute("UPDATE findings SET quote_document_id = ?, quote_page = ?, quote_before = ?, "
                 "quote_match = ?, quote_after = ? WHERE id = ?",
                 (*location.values(), old_finding["id"]))
    conn.commit()
    db.store_analysis(conn, "10", "mittel", "Neu.", "v-neu", "m-neu", [], [
        {"severity": "mittel", "category": "datum", "title": "Unmögliches Datum",
         "description": "d", "quote": None},
    ])
    db.store_analysis(conn, "20", "niedrig", "Neu.", "v-neu", "m-neu", [], [])
    conn.close()
    current = client.get("/api/bills/10").json()["findings"][0]
    _write_highlights(tmp_path, [
        # (1) the id of the current finding
        {"bill_id": "10", "headline": "Id", "finding_id": current["id"], "finding": _finding("x")},
        # (2) an earlier id, but title and quote match the current analysis
        {"bill_id": "10", "headline": "Aktuell", "finding_id": old_finding["id"],
         "finding": _finding("Unmögliches Datum", None)},
        # (3) the earlier analysis holds it, by id ...
        {"bill_id": "10", "headline": "Früher", "finding_id": old_finding["id"],
         "finding": _finding("y")},
        # ... or by title and quote
        {"bill_id": "10", "headline": "Früher ohne Id", "finding": _finding()},
        # (4) nowhere; an id of another bill is ignored
        {"bill_id": "20", "headline": "Weg", "finding_id": old_finding["id"], "finding": _finding("z")},
    ])
    by_id, current_match, earlier, earlier_by_text, gone = client.get("/api/highlights").json()
    assert (by_id["finding_id"], by_id["earlier"]) == (current["id"], None)
    assert (current_match["finding_id"], current_match["earlier"]) == (current["id"], None)
    expected = {"finding_id": old_finding["id"],
                "analysis_id": old["analysis_id"], "analyzed_at": old["analyzed_at"],
                "model": config.ANALYSIS_MODEL, "prompt_version": config.PROMPT_VERSION,
                "location": location, "pdf_url": "https://example.org/10.pdf"}
    assert (earlier["finding_id"], earlier["earlier"]) == (None, expected)
    assert (earlier_by_text["finding_id"], earlier_by_text["earlier"]) == (None, expected)
    assert (gone["finding_id"], gone["earlier"]) == (None, None)


def test_highlights_drop_unknown_bills_and_entries_without_headline_or_finding(client, tmp_path):
    _write_highlights(tmp_path, [
        {"bill_id": "nope", "headline": "Unbekannt", "finding": _finding()},
        {"bill_id": "10", "headline": "  ", "finding": _finding()},
        {"bill_id": "10", "headline": "Ohne Befund"},
        {"bill_id": "10", "headline": "Befund ohne Titel", "finding": {"severity": "hoch"}},
        {"bill_id": "10", "headline": "Alter Schnipsel", "finding": "falscher verweis"},
        "kein Objekt",
        {"bill_id": "20", "headline": "Bleibt", "finding": _finding()},
    ])
    assert [h["headline"] for h in client.get("/api/highlights").json()] == ["Bleibt"]


# --- Evaluation reports -----------------------------------------------------


@pytest.fixture()
def eval_client(tmp_path, monkeypatch):
    folder = tmp_path / "eval-public"
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(config, "EVAL_PUBLIC_DIR", str(folder))
    with TestClient(app) as c:
        yield c, folder


def test_eval_without_folder(eval_client):
    client, _ = eval_client
    resp = client.get("/api/eval")
    assert resp.status_code == 200
    assert resp.json() == []
    assert resp.headers["X-Robots-Tag"].startswith("noindex")


def test_eval_lists_and_serves_html_reports(eval_client):
    client, folder = eval_client
    (folder / "runs").mkdir(parents=True)
    (folder / "runs" / "dev.html").write_text("<html><title> Lauf\n &quot;dev&quot; </title>", encoding="utf-8")
    (folder / "top.html").write_text("<p>no title</p>", encoding="utf-8")
    (folder / "notes.txt").write_text("x", encoding="utf-8")

    reports = client.get("/api/eval").json()
    assert [(r["path"], r["title"]) for r in reports] == [("top.html", "top.html"),
                                                          ("runs/dev.html", 'Lauf "dev"')]
    assert all(r["modified"] for r in reports)

    report = client.get("/api/eval/reports/runs/dev.html")
    assert report.status_code == 200
    assert report.headers["content-type"].startswith("text/html")
    assert report.headers["X-Robots-Tag"].startswith("noindex")
    assert client.get("/api/eval/reports/notes.txt").status_code == 404


def test_eval_reports_stay_inside_the_folder(eval_client, tmp_path):
    client, folder = eval_client
    folder.mkdir()
    (tmp_path / "secret.html").write_text("secret", encoding="utf-8")
    (folder / "link.html").symlink_to(tmp_path / "secret.html")

    assert client.get("/api/eval/reports/%2E%2E/secret.html").status_code == 404
    assert client.get("/api/eval/reports/link.html").status_code == 404


def test_eval_folder_behind_a_swapped_symlink(eval_client, tmp_path):
    client, folder = eval_client
    for name in ("r1", "r2"):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.html").write_text(name, encoding="utf-8")
    folder.symlink_to(tmp_path / "r1")
    assert [r["path"] for r in client.get("/api/eval").json()] == ["r1.html"]

    folder.unlink()
    folder.symlink_to(tmp_path / "r2")
    assert [r["path"] for r in client.get("/api/eval").json()] == ["r2.html"]
    assert client.get("/api/eval/reports/r2.html").text == "r2"


def test_list_verfassung_filter(client):
    # No bill in the fixture has a constitutional finding.
    assert client.get("/api/bills?verfassung=1").json()["total"] == 0
    assert client.get("/api/bills?verfassung=0").json()["total"] == 3


# --- POST /api/feedback -----------------------------------------------------


@pytest.fixture()
def feedback_dir(tmp_path, monkeypatch):
    path = tmp_path / "feedback"
    monkeypatch.setattr(config, "FEEDBACK_DIR", str(path))
    return path


def _feedback_records(feedback_dir) -> list[dict]:
    import json

    return [json.loads(line) for file in sorted(feedback_dir.glob("*.jsonl"))
            for line in file.read_text(encoding="utf-8").splitlines()]


def test_feedback_on_a_finding_is_appended_with_its_snapshot(client, feedback_dir):
    finding = client.get("/api/bills/10").json()["findings"][0]
    r = client.post("/api/feedback", json={"kind": "finding", "id": finding["id"],
                                           "verdict": "down", "text": "  § 5 gibt es.  "})
    assert r.status_code == 201
    (record,) = _feedback_records(feedback_dir)
    assert record["at"]
    assert {k: v for k, v in record.items() if k not in ("at", "analyzed_at")} == {
        "kind": "finding", "verdict": "down", "text": "§ 5 gibt es.",
        "bill_id": "10", "dokumentnummer": "21/10", "category": "referenz",
        "severity": "hoch", "title": "Falscher Verweis", "quote": "gemäß § 5 Absatz 3",
        "rubric": {"impact": "major", "likelihood": "certain"},
        "prompt_version": config.PROMPT_VERSION, "model": config.ANALYSIS_MODEL,
        "trace": "20260101-000000/traces/21-10.jsonl",
        "finding_id": finding["id"], "analysis_id": client.get("/api/bills/10").json()["analysis_id"],
        "current": True,
    }


def test_feedback_on_an_exploit_records_the_redteam_run(client, feedback_dir):
    exploit = client.get("/api/bills/10").json()["exploits"][0]
    r = client.post("/api/feedback", json={"kind": "exploit", "id": exploit["id"], "verdict": "up"})
    assert r.status_code == 201
    (record,) = _feedback_records(feedback_dir)
    assert record["title"] == _EXPLOIT["titel"] and record["category"] == _EXPLOIT["muster"]
    assert record["prompt_version"] == config.REDTEAM_PROMPT_VERSION
    assert record["trace"] == "20260102-000000-redteam/traces/21-10.jsonl"
    assert record["text"] == ""
    assert (record["exploit_id"], record["current"]) == (exploit["id"], True)


def test_feedback_on_an_earlier_run_records_that_run(client, feedback_dir):
    bill = client.get("/api/bills/10").json()
    finding, exploit = bill["findings"][0], bill["exploits"][0]
    conn = db.connect(config.DB_PATH)
    db.store_analysis(conn, "10", "niedrig", "Neu.", "v-neu", "m-neu", [], [])
    db.store_redteam(conn, "10", "Neu.", "v-neu", "m-neu", [], [])
    conn.close()
    for kind, target in (("finding", finding), ("exploit", exploit)):
        r = client.post("/api/feedback", json={"kind": kind, "id": target["id"], "verdict": "up"})
        assert r.status_code == 201
    on_finding, on_exploit = _feedback_records(feedback_dir)
    assert (on_finding["finding_id"], on_finding["analysis_id"], on_finding["current"],
            on_finding["prompt_version"]) == (finding["id"], bill["analysis_id"], False,
                                              config.PROMPT_VERSION)
    assert (on_exploit["exploit_id"], on_exploit["analysis_id"], on_exploit["current"]) == (
        exploit["id"], bill["redteam_analysis_id"], False)


def test_feedback_appends_one_line_per_submission(client, feedback_dir):
    finding = client.get("/api/bills/10").json()["findings"][0]
    for verdict in ("up", "down"):
        client.post("/api/feedback", json={"kind": "finding", "id": finding["id"], "verdict": verdict})
    assert [r["verdict"] for r in _feedback_records(feedback_dir)] == ["up", "down"]


def test_feedback_rejects_unknown_targets_and_bad_input(client, feedback_dir):
    finding = client.get("/api/bills/10").json()["findings"][0]
    ok = {"kind": "finding", "id": finding["id"], "verdict": "up"}
    assert client.post("/api/feedback", json=ok | {"id": 999999}).status_code == 404
    assert client.post("/api/feedback", json=ok | {"verdict": "maybe"}).status_code == 422
    assert client.post("/api/feedback", json=ok | {"kind": "bill"}).status_code == 422
    assert client.post("/api/feedback", json=ok | {"text": "x" * 2001}).status_code == 422
    assert not feedback_dir.exists()


def test_feedback_stops_when_the_months_file_is_full(client, feedback_dir, monkeypatch):
    from backend import feedback

    finding = client.get("/api/bills/10").json()["findings"][0]
    body = {"kind": "finding", "id": finding["id"], "verdict": "up"}
    assert client.post("/api/feedback", json=body).status_code == 201
    monkeypatch.setattr(feedback, "MAX_FILE_BYTES", 1)
    assert client.post("/api/feedback", json=body).status_code == 503
    assert len(_feedback_records(feedback_dir)) == 1


# --- SPA shell with per-page <head> -------------------------------------------


@pytest.fixture
def dist(tmp_path, monkeypatch):
    root = tmp_path / "dist"
    root.mkdir()
    (root / "index.html").write_text(
        "<html><head>\n    <!--head-->\n</head><body><div id=\"root\"></div></body></html>",
        encoding="utf-8",
    )
    (root / "robots.txt").write_text("User-agent: *\n", encoding="utf-8")
    monkeypatch.setattr(server, "_FRONTEND_DIST", str(root))
    return root


def test_bill_page_head_from_the_database(client, dist):
    resp = client.get("/bill/10", headers={"X-Forwarded-Proto": "https"})
    assert resp.status_code == 200
    page = resp.text
    assert "<title>Drs. 21/10 – Entwurf 10 · LLM-Lesung</title>" in page
    assert '<meta name="description" content="KI-Analyse: Erhebliche Mängel." />' in page
    assert '<link rel="canonical" href="https://testserver/bill/10" />' in page
    assert '<meta property="og:url" content="https://testserver/bill/10" />' in page
    assert "<!--head-->" not in page


def test_unanalyzed_bill_page_says_so(client, dist):
    assert 'content="Noch keine KI-Analyse."' in client.get("/bill/30").text


def test_bill_page_head_is_escaped(client, dist, tmp_path):
    conn = db.connect(config.DB_PATH)
    db.upsert_bill(conn, _bill("40", titel='Entwurf <script>"x"</script>'))
    conn.close()
    page = client.get("/bill/40").text
    assert "<script>" not in page
    assert "Entwurf &lt;script&gt;&quot;x&quot;&lt;/script&gt;" in page


def test_static_pages_get_fixed_titles(client, dist):
    assert ("<title>LLM-Lesung – KI-Hinweise auf vermeidbare Fehler in Gesetzentwürfen</title>"
            in client.get("/").text)
    assert "<title>Fundstücke · LLM-Lesung</title>" in client.get("/fundstuecke").text
    assert "<title>Impressum · LLM-Lesung</title>" in client.get("/impressum").text


def test_only_the_home_page_names_the_website(client, dist):
    page = client.get("/", headers={"X-Forwarded-Proto": "https"}).text
    assert ('<script type="application/ld+json">{"@context": "https://schema.org", '
            '"@type": "WebSite", "name": "LLM-Lesung", "url": "https://testserver/"}</script>'
            in page)
    assert "ld+json" not in client.get("/fundstuecke").text
    assert "ld+json" not in client.get("/nirgends").text


@pytest.mark.parametrize("path", ["/bill/does-not-exist", "/bill/10/x"])
def test_unknown_bills_are_404_with_the_shell(client, dist, path):
    resp = client.get(path)
    assert resp.status_code == 404
    assert "<title>Seite nicht gefunden · LLM-Lesung</title>" in resp.text
    assert "canonical" not in resp.text


@pytest.mark.parametrize("path", ["/nirgends", "/bill/"])
def test_other_paths_get_the_shell_with_the_site_defaults(client, dist, path):
    resp = client.get(path)
    assert resp.status_code == 200
    assert "<title>LLM-Lesung</title>" in resp.text


def test_static_files_and_api_bypass_the_shell(client, dist):
    assert client.get("/robots.txt").text == "User-agent: *\n"
    resp = client.get("/api/nothing")
    assert resp.status_code == 404
    assert resp.json() == {"detail": "Not Found"}


@pytest.mark.parametrize("path", ["/", "/bill/10", "/robots.txt", "/sitemap.xml"])
def test_pages_answer_head(client, dist, path):
    resp = client.head(path)
    assert resp.status_code == 200
    assert resp.content == b""


# --- Sitemap ------------------------------------------------------------------


def test_sitemap_lists_the_tabs_and_analyzed_bills(client):
    resp = client.get("/sitemap.xml", headers={"X-Forwarded-Proto": "https"})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/xml")
    body = resp.text
    for path in ("/", "/fundstuecke", "/about", "/bill/10", "/bill/20"):
        assert f"<loc>https://testserver{path}</loc>" in body
    assert "/bill/30" not in body  # not analyzed
    assert "/impressum" not in body and "/evaluation" not in body


def test_sitemap_lastmod_is_the_latest_page_change(client):
    conn = db.connect(config.DB_PATH)
    conn.execute("UPDATE analyses SET analyzed_at = '2026-03-01 10:00:00' WHERE pass = 'lektor'")
    conn.execute("UPDATE analyses SET analyzed_at = '2026-04-02 10:00:00' WHERE pass = 'redteam'")
    conn.execute("UPDATE bills SET aktualisiert = '2026-02-01T10:00:00+01:00' WHERE id = '10'")
    conn.execute("UPDATE bills SET aktualisiert = '2026-05-03T10:00:00+02:00' WHERE id = '20'")
    conn.commit()
    conn.close()
    body = client.get("/sitemap.xml").text
    assert "<loc>http://testserver/bill/10</loc><lastmod>2026-04-02</lastmod>" in body
    assert "<loc>http://testserver/bill/20</loc><lastmod>2026-05-03</lastmod>" in body


def test_server_start_neither_migrates_nor_creates_the_database(tmp_path, monkeypatch, caplog):
    path = tmp_path / "old.db"
    conn = db.connect(str(path))
    db.init_db(conn)
    conn.execute("ALTER TABLE findings DROP COLUMN rubric")
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "DB_PATH", str(path))
    with caplog.at_level("ERROR"), TestClient(app) as c:
        assert c.get("/api/bills").status_code == 200
    conn = db.connect(str(path))
    assert "rubric" not in {r["name"] for r in conn.execute("PRAGMA table_info(findings)")}
    conn.close()
    assert "findings.rubric" in caplog.text

    missing = tmp_path / "missing.db"
    monkeypatch.setattr(config, "DB_PATH", str(missing))
    with TestClient(app) as c:
        assert c.get("/api/bills").json()["items"] == []
    assert not missing.exists()
