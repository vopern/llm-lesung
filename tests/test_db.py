"""Round-trip tests for the SQLite storage layer (in-memory, no network)."""

import sqlite3

import pytest

from backend import db


@pytest.fixture()
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    yield c
    c.close()


def _bill(bill_id: str, **overrides) -> dict:
    base = {
        "id": bill_id,
        "dokumentnummer": f"21/{bill_id}",
        "wahlperiode": 21,
        "titel": f"Entwurf {bill_id}",
        "urheber": "Bundesregierung",
        "datum": "2026-01-01",
        "aktualisiert": "2026-01-02T10:00:00",
        "status": "Überwiesen",
        "vorgang_id": f"v{bill_id}",
        "pdf_url": f"https://example.org/{bill_id}.pdf",
        "pdf_hash": "abc",
        "text_chars": 1000,
    }
    base.update(overrides)
    return base


def test_upsert_and_get_bill(conn):
    db.upsert_bill(conn, _bill("100"))
    bill = db.get_bill(conn, "100")
    assert bill is not None
    assert bill["dokumentnummer"] == "21/100"
    assert bill["titel"] == "Entwurf 100"
    assert bill["findings"] == []
    assert bill["risk"] is None


def test_get_bill_unknown(conn):
    assert db.get_bill(conn, "nope") is None


def test_upsert_is_idempotent_update(conn):
    db.upsert_bill(conn, _bill("100", titel="Alt"))
    db.upsert_bill(conn, _bill("100", titel="Neu"))
    assert db.get_bill(conn, "100")["titel"] == "Neu"
    # only one row
    rows, total = db.list_bills(conn)
    assert total == 1


def test_upsert_preserves_analysis(conn):
    db.upsert_bill(conn, _bill("100"))
    db.store_analysis(conn, "100", "hoch", "Zusammenfassung", "v1-systematisch", "claude-opus-4-8", [], [])
    # re-upsert (e.g. metadata refresh) must not wipe analysis
    db.upsert_bill(conn, _bill("100", titel="Neuer Titel"))
    bill = db.get_bill(conn, "100")
    assert bill["risk"] == "hoch"
    assert bill["summary"] == "Zusammenfassung"
    assert bill["titel"] == "Neuer Titel"


def _finding(**overrides) -> dict:
    base = {"severity": "hoch", "category": "referenz", "title": "t", "description": "d", "quote": None}
    base.update(overrides)
    return base


def test_store_analysis_and_findings(conn):
    db.upsert_bill(conn, _bill("100"))
    findings = [
        {
            "severity": "hoch",
            "category": "referenz",
            "title": "Falscher Verweis",
            "description": "Verweis geht ins Leere.",
            "quote": "§ 5 Abs. 9",
        },
        {
            "severity": "niedrig",
            "category": "unklarheit",
            "title": "Mehrdeutig",
            "description": "Unklare Formulierung.",
            "quote": None,
        },
    ]
    db.store_analysis(conn, "100", "hoch", "S", "v", "m", [], findings)
    bill = db.get_bill(conn, "100")
    assert len(bill["findings"]) == 2
    assert bill["findings"][0]["category"] == "referenz"
    assert bill["findings"][1]["quote"] is None


def test_store_analysis_keeps_the_rubric_as_json_and_the_api_shape(conn):
    db.upsert_bill(conn, _bill("100"))
    rubric = {"impact": "major", "likelihood": "certain"}
    db.store_analysis(conn, "100", "hoch", "S", "v", "m", [],
                      [_finding(rubric=rubric), _finding(title="alt")])
    rows = conn.execute("SELECT rubric FROM findings ORDER BY id").fetchall()
    assert [r["rubric"] for r in rows] == ['{"impact": "major", "likelihood": "certain"}', None]
    first, second = db.get_bill(conn, "100")["findings"]
    assert (first["rubric"], second["rubric"]) == (rubric, None)
    assert db.get_feedback_target(conn, "finding", first["id"])["rubric"] == rubric


def test_get_bill_lists_findings_most_severe_first_keeping_stored_order_within(conn):
    db.upsert_bill(conn, _bill("100"))
    findings = [
        {"severity": sev, "category": "unklarheit", "title": title, "description": "D", "quote": None}
        for sev, title in (("niedrig", "n1"), ("mittel", "m1"), ("hoch", "h1"),
                           ("niedrig", "n2"), ("mittel", "m2"))
    ]
    db.store_analysis(conn, "100", "hoch", "S", "v", "m", [], findings)
    titles = [f["title"] for f in db.get_bill(conn, "100")["findings"]]
    assert titles == ["h1", "m1", "m2", "n1", "n2"]


def test_reanalysis_keeps_the_earlier_run_and_its_finding_ids(conn):
    db.upsert_bill(conn, _bill("100"))
    first = db.store_analysis(conn, "100", "mittel", "Alt", "v6", "m", _documents(),
                              [_finding(title="a"), _finding(title="b")])
    old_ids = [f["id"] for f in db.get_bill(conn, "100")["findings"]]
    second = db.store_analysis(conn, "100", "hoch", "Neu", "v7", "m", _documents()[:1],
                               [_finding(title="c")])

    bill = db.get_bill(conn, "100")
    assert bill["analysis_id"] == second != first
    assert (bill["risk"], bill["summary"], bill["prompt_version"]) == ("hoch", "Neu", "v7")
    assert bill["analysis_documents"] == _documents()[:1]
    assert [f["title"] for f in bill["findings"]] == ["c"]
    kept = conn.execute(
        "SELECT id FROM findings WHERE analysis_id = ? ORDER BY id", (first,)
    ).fetchall()
    assert [r["id"] for r in kept] == old_ids
    earlier = conn.execute("SELECT * FROM analyses WHERE id = ?", (first,)).fetchone()
    assert (earlier["risk"], earlier["summary"], earlier["pass"]) == ("mittel", "Alt", "lektor")


def test_store_analysis_records_the_run(conn):
    db.upsert_bill(conn, _bill("100"))
    analysis_id = db.store_analysis(conn, "100", "mittel", "OK", "v1-systematisch", "claude-opus-4-8", [], [])
    bill = db.get_bill(conn, "100")
    assert bill["analysis_id"] == analysis_id
    assert bill["risk"] == "mittel"
    assert bill["summary"] == "OK"
    assert bill["prompt_version"] == "v1-systematisch"
    assert bill["model"] == "claude-opus-4-8"
    assert bill["analyzed_at"] is not None
    assert bill["analysis_trace"] is None


def test_store_analysis_records_the_trace(conn):
    db.upsert_bill(conn, _bill("100"))
    trace = "20261001-120000/traces/21-100.jsonl"
    db.store_analysis(conn, "100", "mittel", "OK", "v", "m", [], [], trace=trace)
    assert db.get_bill(conn, "100")["analysis_trace"] == trace


def _documents() -> list[dict]:
    return [
        {
            "document_id": "100",
            "typ": "gesetzentwurf",
            "dokumentnummer": "21/100",
            "datum": "2026-01-01",
            "pdf_url": "https://example.org/100.pdf",
            "pdf_hash": "abc",
            "aktualisiert": "2026-01-02T10:00:00",
            "text_chars": 1000,
        },
        {
            "document_id": "900",
            "typ": "beschlussempfehlung",
            "dokumentnummer": "21/900",
            "datum": "2026-02-01",
            "pdf_url": "https://example.org/900.pdf",
            "pdf_hash": None,
            "aktualisiert": "2026-02-02T10:00:00",
            "text_chars": 2000,
        },
    ]


def test_analysis_documents_round_trip(conn):
    db.upsert_bill(conn, _bill("100"))
    db.store_analysis(conn, "100", "mittel", "OK", "v", "m", _documents(), [])
    assert db.get_bill(conn, "100")["analysis_documents"] == _documents()


def test_analysis_documents_empty_when_not_recorded(conn):
    db.upsert_bill(conn, _bill("100"))
    assert db.get_bill(conn, "100")["analysis_documents"] == []


def test_upsert_preserves_analysis_documents(conn):
    db.upsert_bill(conn, _bill("100"))
    db.store_analysis(conn, "100", "mittel", "OK", "v", "m", _documents(), [])
    db.upsert_bill(conn, _bill("100", pdf_hash="changed"))
    assert db.get_bill(conn, "100")["analysis_documents"] == _documents()


def test_init_db_migrates_a_bills_table_from_before_the_later_columns():
    c = db.connect(":memory:")
    # A bills table without analysis_documents, analysis_trace and the red-team columns.
    c.execute(
        "CREATE TABLE bills (id TEXT PRIMARY KEY, dokumentnummer TEXT NOT NULL, "
        "wahlperiode INTEGER NOT NULL, titel TEXT NOT NULL, urheber TEXT, datum TEXT, "
        "aktualisiert TEXT, status TEXT, vorgang_id TEXT, pdf_url TEXT NOT NULL, "
        "pdf_hash TEXT, text_chars INTEGER, risk TEXT, summary TEXT, "
        "prompt_version TEXT, model TEXT, analyzed_at TEXT)"
    )
    c.execute(
        "INSERT INTO bills (id, dokumentnummer, wahlperiode, titel, pdf_url, risk, summary, "
        "prompt_version, model, analyzed_at) VALUES ('1', '21/1', 21, 'Alt', "
        "'https://example.org/1.pdf', 'hoch', 's', 'v1', 'm', '2026-01-01 10:00:00')"
    )
    db.init_db(c)
    db.init_db(c)  # idempotent
    bill = db.get_bill(c, "1")
    assert (bill["risk"], bill["prompt_version"], bill["analyzed_at"]) == ("hoch", "v1", "2026-01-01 10:00:00")
    assert bill["analysis_documents"] == []
    assert bill["redteamed_at"] is None
    assert bill["vorgang_datum"] is None
    db.store_redteam(c, "1", "s", "v5", "m", [], [_exploit()])
    assert [{k: v for k, v in e.items() if k != "id"} for e in db.get_bill(c, "1")["exploits"]] == [_exploit()]
    c.close()


def _exploit(**overrides) -> dict:
    base = {
        "muster": "schwellenwert",
        "akteur": "Ein Konzern mit Steuerabteilung, der die Grunderwerbsteuer vermeiden will.",
        "titel": "Erwerb knapp unter der Schwelle",
        "schritte": ["Erwerb von 89,9 Prozent.", "Ein Mitinvestor hält den Rest."],
        "vorteil": "Die Steuer entfällt vollständig.",
        "aufwand": "mittel",
        "quote": "mindestens 90 vom Hundert",
        "fehlende_absicherung": "Eine Zurechnung abgestimmter Erwerbe fehlt.",
        "severity": "hoch",
    }
    base.update(overrides)
    return base


def _stored_exploits(conn) -> list[dict]:
    """Bill 100's exploits without their row ids."""
    return [{k: v for k, v in e.items() if k != "id"}
            for e in db.get_bill(conn, "100")["exploits"]]


def test_exploits_round_trip_and_rerun_keeps_the_earlier_run(conn):
    db.upsert_bill(conn, _bill("100"))
    exploits = [_exploit(), _exploit(muster="zeitfenster", severity="niedrig")]
    first = db.store_redteam(conn, "100", "s", "v5", "m", [], exploits)
    assert _stored_exploits(conn) == exploits
    old_ids = [e["id"] for e in db.get_bill(conn, "100")["exploits"]]

    second = db.store_redteam(conn, "100", "s2", "v5", "m", [], exploits[1:])
    bill = db.get_bill(conn, "100")
    assert bill["redteam_analysis_id"] == second != first
    assert bill["redteam_summary"] == "s2"
    assert _stored_exploits(conn) == exploits[1:]
    kept = conn.execute("SELECT id FROM exploits WHERE analysis_id = ? ORDER BY id", (first,))
    assert [r["id"] for r in kept] == old_ids


def test_redteam_run_without_exploits_counts_as_run(conn):
    db.upsert_bill(conn, _bill("100"))
    db.store_redteam(conn, "100", "Nichts gefunden.", "v5", "m", [], [_exploit()])
    db.store_redteam(conn, "100", "Nichts gefunden.", "v5", "m", [], [])
    bill = db.get_bill(conn, "100")
    assert bill["redteamed_at"] is not None
    assert bill["exploits"] == []


def test_exploits_empty_by_default(conn):
    db.upsert_bill(conn, _bill("100"))
    bill = db.get_bill(conn, "100")
    assert bill["exploits"] == []
    assert bill["redteamed_at"] is None
    assert bill["redteam_documents"] == []


def test_each_pass_moves_only_its_own_pointer(conn):
    db.upsert_bill(conn, _bill("100"))
    finding = {**_finding(), "location": None}
    lektor = db.store_analysis(conn, "100", "hoch", "s", "v", "m", [], [finding])
    redteam = db.store_redteam(conn, "100", "s", "v5", "m", [], [_exploit()])

    db.store_analysis(conn, "100", "niedrig", "s", "v", "m", [], [])
    bill = db.get_bill(conn, "100")
    assert bill["redteam_analysis_id"] == redteam
    assert _stored_exploits(conn) == [_exploit()]

    newer = db.store_redteam(conn, "100", "s", "v5", "m", [], [])
    bill = db.get_bill(conn, "100")
    assert bill["analysis_id"] not in (lektor, newer)
    assert bill["findings"] == []
    assert bill["exploits"] == []


def test_store_redteam(conn):
    db.upsert_bill(conn, _bill("100"))
    trace = "20261001-120000-redteam/traces/21-100.jsonl"
    db.store_redteam(conn, "100", "Zwei Angriffe.", "v5", "claude-sonnet-5", _documents()[:1], [], trace=trace)
    bill = db.get_bill(conn, "100")
    assert bill["redteam_summary"] == "Zwei Angriffe."
    assert bill["redteam_prompt_version"] == "v5"
    assert bill["redteam_model"] == "claude-sonnet-5"
    assert bill["redteamed_at"] is not None
    assert bill["redteam_documents"] == _documents()[:1]
    assert bill["redteam_trace"] == trace
    assert bill["risk"] is None


def test_the_two_passes_keep_their_own_columns(conn):
    db.upsert_bill(conn, _bill("100"))
    db.store_analysis(conn, "100", "mittel", "Lektor", "v7", "m-lektor", _documents(), [], trace="a.jsonl")
    db.store_redteam(conn, "100", "Angreifer", "v5", "m-angreifer", _documents()[:1], [], trace="r.jsonl")
    bill = db.get_bill(conn, "100")
    assert (bill["risk"], bill["summary"], bill["prompt_version"], bill["model"]) == (
        "mittel", "Lektor", "v7", "m-lektor")
    assert bill["analysis_documents"] == _documents()
    assert bill["analysis_trace"] == "a.jsonl"

    db.store_analysis(conn, "100", "hoch", "Lektor neu", "v8", "m-lektor", _documents(), [])
    bill = db.get_bill(conn, "100")
    assert (bill["redteam_summary"], bill["redteam_prompt_version"], bill["redteam_model"]) == (
        "Angreifer", "v5", "m-angreifer")
    assert bill["redteam_documents"] == _documents()[:1]
    assert bill["redteam_trace"] == "r.jsonl"


def test_upsert_preserves_the_redteam_pass(conn):
    db.upsert_bill(conn, _bill("100"))
    db.store_redteam(conn, "100", "s", "v5", "m", _documents()[:1], [_exploit()])
    db.upsert_bill(conn, _bill("100", pdf_hash="changed"))
    bill = db.get_bill(conn, "100")
    assert _stored_exploits(conn) == [_exploit()]
    assert bill["redteam_documents"] == _documents()[:1]
    assert bill["redteamed_at"] is not None


def test_cascade_delete_exploits(conn):
    db.upsert_bill(conn, _bill("100"))
    db.store_redteam(conn, "100", "s", "v5", "m", [], [_exploit()])
    conn.execute("DELETE FROM bills WHERE id = ?", ("100",))
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM exploits").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM analyses").fetchone()[0] == 0


def test_bill_ids_newest_first(conn):
    db.upsert_bill(conn, _bill("1", aktualisiert="2026-01-01T00:00:00"))
    db.upsert_bill(conn, _bill("2", aktualisiert="2026-03-01T00:00:00"))
    db.upsert_bill(conn, _bill("3", aktualisiert="2026-02-01T00:00:00"))
    assert db.bill_ids(conn) == ["2", "3", "1"]
    assert db.bill_ids(conn) == [r["id"] for r in db.list_bills(conn)[0]]
    assert db.bill_ids(conn, ["21/1", "21/2", "21/9"]) == ["2", "1"]
    assert db.dokumentnummern(conn) == {"21/1", "21/2", "21/3"}


def test_bills_ordered_by_vorgang_datum_first(conn):
    db.upsert_bill(conn, _bill("1", vorgang_datum="2026-05-01", aktualisiert="2026-01-01T00:00:00"))
    db.upsert_bill(conn, _bill("2", vorgang_datum="2026-02-01", aktualisiert="2026-06-01T00:00:00"))
    db.upsert_bill(conn, _bill("3", vorgang_datum=None, aktualisiert="2026-07-01T00:00:00"))
    assert db.bill_ids(conn) == ["1", "2", "3"]
    assert [r["id"] for r in db.list_bills(conn)[0]] == ["1", "2", "3"]


def test_cascade_delete_findings(conn):
    db.upsert_bill(conn, _bill("100"))
    db.store_analysis(conn, "100", "hoch", "s", "v", "m", [], [_finding()])
    conn.execute("DELETE FROM bills WHERE id = ?", ("100",))
    conn.commit()
    assert conn.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 0


def test_list_bills_filters_and_finding_count(conn):
    db.upsert_bill(conn, _bill("1", status="Überwiesen"))
    db.upsert_bill(conn, _bill("2", status="Verabschiedet"))
    db.upsert_bill(conn, _bill("3", status="Überwiesen"))
    db.store_analysis(conn, "1", "hoch", "s", "v1-systematisch", "m", [], [
        {"severity": "hoch", "category": "referenz", "title": "t", "description": "d", "quote": None},
        {"severity": "mittel", "category": "datum", "title": "t", "description": "d", "quote": None},
    ])
    db.store_analysis(conn, "2", "niedrig", "s", "v1-systematisch", "m", [], [])

    rows, total = db.list_bills(conn, risk="hoch")
    assert total == 1
    assert rows[0]["id"] == "1"
    assert rows[0]["finding_count"] == 2

    rows, total = db.list_bills(conn, status="Überwiesen")
    assert total == 2

    rows, total = db.list_bills(conn, risk="hoch", status="Überwiesen")
    assert total == 1

    rows, total = db.list_bills(conn, status="Verabschiedet")
    assert total == 1
    assert rows[0]["finding_count"] == 0


def test_list_bills_search_by_title(conn):
    db.upsert_bill(conn, _bill("1", titel="Gesetz zur Änderung des Glücksspielstaatsvertrags"))
    db.upsert_bill(conn, _bill("2", titel="Haushaltsgesetz 2026"))
    db.upsert_bill(conn, _bill("3", titel="Gesetz über das Glücksspielwesen"))

    rows, total = db.list_bills(conn, q="Glücksspiel")
    assert total == 2
    assert {r["id"] for r in rows} == {"1", "3"}

    # substring match anywhere in the title, ASCII case-insensitive
    rows, total = db.list_bills(conn, q="haushaltsGESETZ")
    assert total == 1
    assert rows[0]["id"] == "2"

    rows, total = db.list_bills(conn, q="Kein Treffer")
    assert total == 0


def test_list_bills_search_by_dokumentnummer(conn):
    db.upsert_bill(conn, _bill("1497"))
    db.upsert_bill(conn, _bill("1498"))
    db.upsert_bill(conn, _bill("2000", titel="Änderung von 21/1497"))

    rows, total = db.list_bills(conn, q="21/1497")
    assert {r["id"] for r in rows} == {"1497", "2000"}

    # substring match, so a prefix finds every number starting with it
    rows, total = db.list_bills(conn, q="21/149")
    assert {r["id"] for r in rows} == {"1497", "1498", "2000"}

    rows, total = db.list_bills(conn, q="21/1498")
    assert [r["id"] for r in rows] == ["1498"]


def test_list_bills_search_escapes_like_wildcards(conn):
    db.upsert_bill(conn, _bill("1", titel="Gesetz zu 100% erneuerbarer Energie"))
    db.upsert_bill(conn, _bill("2", titel="Gesetz zu 100 Punkten"))

    rows, total = db.list_bills(conn, q="100%")
    assert total == 1
    assert rows[0]["id"] == "1"

    # bare wildcard must not match everything
    rows, total = db.list_bills(conn, q="_")
    assert total == 0


def test_list_bills_search_combines_with_filters(conn):
    db.upsert_bill(conn, _bill("1", titel="Steuergesetz", status="Überwiesen"))
    db.upsert_bill(conn, _bill("2", titel="Steuergesetz II", status="Verabschiedet"))
    db.store_analysis(conn, "1", "hoch", "s", "v", "m", [], [])

    rows, total = db.list_bills(conn, q="Steuer", status="Überwiesen")
    assert total == 1
    assert rows[0]["id"] == "1"

    rows, total = db.list_bills(conn, q="Steuer", risk="hoch")
    assert total == 1

    rows, total = db.list_bills(conn, q="Steuer", risk="niedrig")
    assert total == 0


def test_list_bills_pagination(conn):
    for i in range(25):
        # zero-pad aktualisiert so ordering is deterministic
        db.upsert_bill(conn, _bill(f"{i:02d}", aktualisiert=f"2026-01-{(i % 28) + 1:02d}T00:00:00"))

    rows, total = db.list_bills(conn, page=1, page_size=10)
    assert total == 25
    assert len(rows) == 10

    rows, total = db.list_bills(conn, page=3, page_size=10)
    assert total == 25
    assert len(rows) == 5


def test_counts(conn):
    db.upsert_bill(conn, _bill("1"))
    db.upsert_bill(conn, _bill("2"))
    db.upsert_bill(conn, _bill("3"))
    db.upsert_bill(conn, _bill("4"))
    db.store_analysis(conn, "1", "hoch", "s", "v", "m", [], [])
    db.store_analysis(conn, "2", "mittel", "s", "v", "m", [], [])
    db.store_analysis(conn, "3", "niedrig", "s", "v", "m", [], [])
    c = db.counts(conn)
    assert c == {"hoch": 1, "mittel": 1, "niedrig": 1, "unanalysiert": 1, "total": 4,
                 "verfassung": 0}


def test_distinct_statuses(conn):
    db.upsert_bill(conn, _bill("1", status="Überwiesen"))
    db.upsert_bill(conn, _bill("2", status="Verabschiedet"))
    db.upsert_bill(conn, _bill("3", status="Überwiesen"))
    db.upsert_bill(conn, _bill("4", status=None))
    db.upsert_bill(conn, _bill("5", status="Für erledigt erklärt"))
    db.upsert_bill(conn, _bill("6", status="Zurückgezogen"))
    db.upsert_bill(conn, _bill("7", status="Abgelehnt"))
    db.upsert_bill(conn, _bill("8", status="Verkündet"))
    db.upsert_bill(conn, _bill("9", status="Anderer Stand"))
    assert db.distinct_statuses(conn) == (
        ["Verkündet", "Verabschiedet", "Überwiesen", "Anderer Stand", "Zurückgezogen"],
        ["Abgelehnt", "Für erledigt erklärt"],
    )


def test_list_bills_severity_counts(conn):
    """Constitutional findings stay out of the severity chips but are counted."""
    db.upsert_bill(conn, _bill("1"))
    db.upsert_bill(conn, _bill("2"))
    db.store_analysis(conn, "2", "niedrig", "s", "v1", "m", [], [])
    db.store_analysis(conn, "1", "mittel", "s", "v1", "m", [], [
        {"severity": "mittel", "category": "referenz", "title": "t", "description": "d", "quote": None},
        {"severity": "mittel", "category": "widerspruch", "title": "t", "description": "d", "quote": None},
        {"severity": "niedrig", "category": "datum", "title": "t", "description": "d", "quote": None},
        # Both non-risk-bearing categories, one of them 'hoch': it must not
        # appear in findings_hoch, or the chips would contradict risk='mittel'.
        {"severity": "hoch", "category": "verfassungsrisiko", "title": "t", "description": "d", "quote": None},
        {"severity": "niedrig", "category": "kompetenz", "title": "t", "description": "d", "quote": None},
    ])

    by_id = {r["id"]: r for r in db.list_bills(conn)[0]}

    one = by_id["1"]
    assert one["findings_hoch"] == 0
    assert one["findings_mittel"] == 2
    assert one["findings_niedrig"] == 1
    assert one["findings_verfassung"] == 2
    # finding_count keeps its old meaning: every finding, constitutional included.
    assert one["finding_count"] == 5
    # The breakdown partitions the findings exactly.
    assert (
        one["findings_hoch"] + one["findings_mittel"] + one["findings_niedrig"]
        + one["findings_verfassung"] == one["finding_count"]
    )

    # A bill with no findings reports zeros, not NULLs (LEFT JOIN).
    two = by_id["2"]
    assert two["finding_count"] == 0
    assert two["findings_hoch"] == 0
    assert two["findings_mittel"] == 0
    assert two["findings_niedrig"] == 0
    assert two["findings_verfassung"] == 0


def test_non_risk_bearing_categories_match_schema():
    """db.py duplicates the category split; this is what keeps it honest.

    ``db.py`` cannot import ``backend.analysis.schema`` without inverting the
    core/detail dependency (ARCHITECTURE D5), so the two definitions must be
    asserted equal instead.
    """
    from typing import get_args

    from backend.analysis.schema import RISK_BEARING_CATEGORIES, Category

    all_categories = set(get_args(Category))
    assert set(db._NON_RISK_BEARING_CATEGORIES) == all_categories - RISK_BEARING_CATEGORIES
    assert set(db._NON_RISK_BEARING_CATEGORIES).isdisjoint(RISK_BEARING_CATEGORIES)


def _related(doc_id: str, **overrides) -> dict:
    base = {
        "document_id": doc_id,
        "typ": "beschlussempfehlung",
        "dokumentnummer": f"21/{doc_id}",
        "titel": f"Beschlussempfehlung {doc_id}",
        "datum": "2026-03-01",
        "aktualisiert": "2026-03-02T10:00:00",
        "pdf_url": f"https://example.org/{doc_id}.pdf",
        "pdf_hash": None,
    }
    base.update(overrides)
    return base


def test_bill_documents_round_trip_ordered_chronologically(conn):
    db.upsert_bill(conn, _bill("100"))
    later = _related("9000", datum="2026-05-01")
    earlier = _related("10000", datum="2026-04-01")
    db.replace_bill_documents(conn, "100", "beschlussempfehlung", [later, earlier])
    assert db.get_bill_documents(conn, "100") == [earlier, later]
    assert db.get_bill(conn, "100")["related_documents"] == [earlier, later]


def test_related_documents_empty_by_default(conn):
    db.upsert_bill(conn, _bill("100"))
    assert db.get_bill(conn, "100")["related_documents"] == []


def test_replace_bill_documents_replaces_only_its_typ(conn):
    db.upsert_bill(conn, _bill("100"))
    other = _related("800", typ="stellungnahme")
    db.replace_bill_documents(conn, "100", "stellungnahme", [other])
    db.replace_bill_documents(conn, "100", "beschlussempfehlung", [_related("900")])
    db.replace_bill_documents(conn, "100", "beschlussempfehlung", [])
    assert db.get_bill_documents(conn, "100") == [other]


def test_bill_documents_shared_across_bills_and_kept_by_upsert(conn):
    db.upsert_bill(conn, _bill("100"))
    db.upsert_bill(conn, _bill("200"))
    shared = _related("900")
    db.replace_bill_documents(conn, "100", "beschlussempfehlung", [shared])
    db.replace_bill_documents(conn, "200", "beschlussempfehlung", [shared])
    db.upsert_bill(conn, _bill("100", pdf_hash="changed"))
    assert db.get_bill_documents(conn, "100") == [shared]
    assert db.get_bill_documents(conn, "200") == [shared]


def test_finding_location_round_trip(conn):
    db.upsert_bill(conn, _bill("100"))
    location = {"document_id": "100", "page": 14, "before": "davor ", "match": "§ 5 Abs. 9", "after": " danach"}
    base = {"severity": "hoch", "category": "referenz", "title": "t", "description": "d", "quote": "§ 5 Abs. 9"}
    db.store_analysis(conn, "100", "hoch", "s", "v", "m", [], [{**base, "location": location}, base])

    located, unlocated = db.get_bill(conn, "100")["findings"]
    assert located["location"] == location
    assert unlocated["location"] is None


def test_init_db_adds_location_columns_to_an_older_findings_table():
    c = db.connect(":memory:")
    c.execute(
        "CREATE TABLE findings (id INTEGER PRIMARY KEY AUTOINCREMENT, bill_id TEXT NOT NULL, "
        "severity TEXT NOT NULL, category TEXT NOT NULL, title TEXT NOT NULL, "
        "description TEXT NOT NULL, quote TEXT)"
    )
    db.init_db(c)
    columns = {row["name"] for row in c.execute("PRAGMA table_info(findings)")}
    assert {"quote_document_id", "quote_page", "quote_before", "quote_match", "quote_after",
            "rubric"} <= columns
    c.close()


def test_verfassung_filter_and_count(conn):
    """Bills with a constitutional finding are counted once and can be filtered."""
    for bill_id in ("1", "2", "3"):
        db.upsert_bill(conn, _bill(bill_id))
    base = {"severity": "mittel", "title": "t", "description": "d", "quote": None}
    db.store_analysis(conn, "1", "niedrig", "s", "v1", "m", [], [
        {**base, "category": "verfassungsrisiko"},
        {**base, "category": "kompetenz"},
    ])
    db.store_analysis(conn, "2", "niedrig", "s", "v1", "m", [], [{**base, "category": "referenz"}])
    db.store_analysis(conn, "3", "niedrig", "s", "v1", "m", [], [])

    assert db.counts(conn)["verfassung"] == 1
    rows, total = db.list_bills(conn, verfassung=True)
    assert total == 1
    assert [r["id"] for r in rows] == ["1"]
    assert rows[0]["findings_verfassung"] == 2
    assert db.list_bills(conn, verfassung=True, risk="hoch") == ([], 0)


def _two_runs_of_each_pass(conn) -> dict:
    """Bill 1 with an earlier and a current run of each pass, with different results."""
    db.upsert_bill(conn, _bill("1"))
    old = db.store_analysis(conn, "1", "hoch", "alt", "v6", "m", [], [
        _finding(severity="hoch", title="alt"),
        _finding(category="verfassungsrisiko", title="alt-vf"),
    ])
    new = db.store_analysis(conn, "1", "niedrig", "neu", "v7", "m", [], [
        _finding(severity="niedrig", title="neu"),
    ])
    old_r = db.store_redteam(conn, "1", "alt", "v4", "m", [], [_exploit(titel="alt")])
    new_r = db.store_redteam(conn, "1", "neu", "v5", "m", [], [_exploit(titel="neu")])
    return {"old": old, "new": new, "old_r": old_r, "new_r": new_r}


def test_reads_see_only_the_current_runs(conn):
    runs = _two_runs_of_each_pass(conn)
    bill = db.get_bill(conn, "1")
    assert (bill["analysis_id"], bill["redteam_analysis_id"]) == (runs["new"], runs["new_r"])
    assert [f["title"] for f in bill["findings"]] == ["neu"]
    assert [e["titel"] for e in bill["exploits"]] == ["neu"]
    assert (bill["summary"], bill["redteam_summary"]) == ("neu", "neu")

    (row,), total = db.list_bills(conn)
    assert (row["risk"], row["finding_count"], row["findings_hoch"], row["findings_niedrig"],
            row["findings_verfassung"]) == ("niedrig", 1, 0, 1, 0)
    assert db.list_bills(conn, risk="hoch") == ([], 0)
    assert db.list_bills(conn, verfassung=True) == ([], 0)
    assert db.counts(conn) == {"hoch": 0, "mittel": 0, "niedrig": 1, "unanalysiert": 0,
                               "total": 1, "verfassung": 0}
    assert db.get_bill_head(conn, "1") == {"dokumentnummer": "21/1", "titel": "Entwurf 1",
                                           "risk": "niedrig", "summary": "neu"}


def test_get_bill_shows_an_earlier_run_of_one_pass_and_the_current_run_of_the_other(conn):
    runs = _two_runs_of_each_pass(conn)
    location = {"document_id": "1", "page": 3, "before": "b", "match": "q", "after": "a"}
    old_finding = conn.execute(
        "SELECT id FROM findings WHERE analysis_id = ? ORDER BY id", (runs["old"],)
    ).fetchone()[0]
    db.update_finding_locations(conn, [(old_finding, location)])

    bill = db.get_bill(conn, "1", analysis_id=runs["old"])
    assert (bill["analysis_id"], bill["risk"], bill["summary"], bill["prompt_version"]) == (
        runs["old"], "hoch", "alt", "v6")
    assert [f["title"] for f in bill["findings"]] == ["alt", "alt-vf"]
    assert bill["findings"][0]["location"] == location
    assert (bill["redteam_analysis_id"], bill["redteam_summary"]) == (runs["new_r"], "neu")
    assert [e["titel"] for e in bill["exploits"]] == ["neu"]

    bill = db.get_bill(conn, "1", redteam_id=runs["old_r"])
    assert (bill["redteam_analysis_id"], bill["redteam_summary"], bill["redteam_prompt_version"]) == (
        runs["old_r"], "alt", "v4")
    assert [e["titel"] for e in bill["exploits"]] == ["alt"]
    assert (bill["analysis_id"], bill["summary"]) == (runs["new"], "neu")
    assert [f["title"] for f in bill["findings"]] == ["neu"]

    assert db.get_bill(conn, "1", analysis_id=runs["old"]).keys() == db.get_bill(conn, "1").keys()


def test_get_bill_none_for_a_run_of_another_bill_or_pass(conn):
    runs = _two_runs_of_each_pass(conn)
    db.upsert_bill(conn, _bill("2"))
    other = db.store_analysis(conn, "2", "hoch", "s", "v7", "m", [], [])
    assert db.get_bill(conn, "1", analysis_id=other) is None
    assert db.get_bill(conn, "1", analysis_id=runs["new_r"]) is None
    assert db.get_bill(conn, "1", redteam_id=runs["new"]) is None
    assert db.get_bill(conn, "1", analysis_id=999) is None


def test_bill_analyses_lists_both_passes_newest_first_with_counts(conn):
    runs = _two_runs_of_each_pass(conn)
    # A run stored later can carry an older time: the order follows analyzed_at, not the id.
    late = db.store_analysis(conn, "1", "mittel", "nachgetragen", "v5", "m", [], [])
    conn.execute("UPDATE analyses SET analyzed_at = '2026-01-01T00:00:00+00:00' WHERE id = ?", (late,))
    listed = db.bill_analyses(conn, "1")
    assert [(r["id"], r["pass"], r["risk"], r["finding_count"]) for r in listed] == [
        (runs["new"], "lektor", "niedrig", 1),
        (runs["old"], "lektor", "hoch", 2),
        (late, "lektor", "mittel", 0),
        (runs["new_r"], "redteam", None, 1),
        (runs["old_r"], "redteam", None, 1),
    ]
    assert set(listed[0]) == {"id", "pass", "analyzed_at", "model", "prompt_version", "risk",
                              "finding_count"}
    assert db.current_runs(conn, "1") == {"analysis": late, "redteam": runs["new_r"]}
    db.upsert_bill(conn, _bill("2"))
    assert db.bill_analyses(conn, "2") == []
    assert db.current_runs(conn, "2") == {"analysis": None, "redteam": None}


def test_sitemap_lists_analyzed_bills_by_their_current_runs(conn):
    _two_runs_of_each_pass(conn)
    db.upsert_bill(conn, _bill("2"))  # not analyzed
    conn.execute("UPDATE analyses SET analyzed_at = '2026-05-01 10:00:00' WHERE summary = 'alt'")
    conn.execute("UPDATE analyses SET analyzed_at = '2026-03-01 10:00:00' WHERE summary = 'neu'")
    assert db.sitemap_bills(conn) == [{"id": "1", "lastmod": "2026-03-01"}]


_LEGACY_BILLS = (
    "CREATE TABLE bills (id TEXT PRIMARY KEY, dokumentnummer TEXT NOT NULL, "
    "wahlperiode INTEGER NOT NULL, titel TEXT NOT NULL, urheber TEXT, datum TEXT, "
    "aktualisiert TEXT, status TEXT, vorgang_id TEXT, pdf_url TEXT NOT NULL, "
    "pdf_hash TEXT, text_chars INTEGER, risk TEXT, summary TEXT, prompt_version TEXT, "
    "model TEXT, analyzed_at TEXT, analysis_documents TEXT, analysis_trace TEXT, "
    "redteam_summary TEXT, redteam_prompt_version TEXT, redteam_model TEXT, "
    "redteamed_at TEXT, redteam_documents TEXT, redteam_trace TEXT)"
)


def test_init_db_migrates_results_into_runs_keeping_ids():
    c = db.connect(":memory:")
    c.execute(_LEGACY_BILLS)
    c.execute(
        "CREATE TABLE findings (id INTEGER PRIMARY KEY AUTOINCREMENT, bill_id TEXT NOT NULL "
        "REFERENCES bills(id) ON DELETE CASCADE, severity TEXT NOT NULL, category TEXT NOT NULL, "
        "title TEXT NOT NULL, description TEXT NOT NULL, quote TEXT, quote_document_id TEXT, "
        "quote_page INTEGER, quote_before TEXT, quote_match TEXT, quote_after TEXT)"
    )
    c.execute(
        "CREATE TABLE exploits (id INTEGER PRIMARY KEY AUTOINCREMENT, bill_id TEXT NOT NULL "
        "REFERENCES bills(id) ON DELETE CASCADE, muster TEXT NOT NULL, akteur TEXT NOT NULL, "
        "titel TEXT NOT NULL, schritte_json TEXT NOT NULL, vorteil TEXT NOT NULL, "
        "aufwand TEXT NOT NULL, quote TEXT NOT NULL, fehlende_absicherung TEXT NOT NULL, "
        "severity TEXT NOT NULL)"
    )
    docs = '[{"document_id": "1", "typ": "gesetzentwurf"}]'
    c.executemany(
        "INSERT INTO bills (id, dokumentnummer, wahlperiode, titel, pdf_url, aktualisiert, risk, "
        "summary, prompt_version, model, analyzed_at, analysis_documents, analysis_trace, "
        "redteam_summary, redteam_prompt_version, redteam_model, redteamed_at, "
        "redteam_documents, redteam_trace) VALUES (?, ?, 21, 't', 'u', ?, ?, ?, ?, ?, ?, ?, ?, "
        "?, ?, ?, ?, ?, ?)",
        [
            ("1", "21/1", "2026-01-03", "hoch", "S1", "v7", "m1", "2026-01-01 10:00:00", docs,
             "a/1.jsonl", "R1", "v5", "r1", "2026-01-02 10:00:00", docs, "r/1.jsonl"),
            ("2", "21/2", "2026-01-02", "niedrig", "S2", "v6", "m2", "2026-01-01 11:00:00", None,
             None, None, None, None, None, None, None),
            ("3", "21/3", "2026-01-01", None, None, None, None, None, None, None,
             "R3", "v5", "r3", "2026-01-02 12:00:00", "[]", None),
        ],
    )
    c.executemany(
        "INSERT INTO findings (id, bill_id, severity, category, title, description, quote, "
        "quote_document_id, quote_page) VALUES (?, ?, 'hoch', 'referenz', ?, 'd', 'q', ?, ?)",
        [(7, "1", "f7", "1", 3), (9, "1", "f9", None, None), (12, "2", "f12", None, None)],
    )
    c.executemany(
        "INSERT INTO exploits (id, bill_id, muster, akteur, titel, schritte_json, vorteil, "
        "aufwand, quote, fehlende_absicherung, severity) "
        "VALUES (?, ?, 'schwellenwert', 'a', ?, '[\"s\"]', 'v', 'mittel', 'q', 'f', 'hoch')",
        [(4, "1", "e4"), (5, "3", "e5")],
    )
    c.commit()

    db.init_db(c)
    db.init_db(c)  # idempotent

    one, two, three = (db.get_bill(c, b) for b in ("1", "2", "3"))
    assert (one["risk"], one["summary"], one["prompt_version"], one["model"], one["analyzed_at"],
            one["analysis_trace"]) == ("hoch", "S1", "v7", "m1", "2026-01-01 10:00:00", "a/1.jsonl")
    assert one["analysis_documents"] == [{"document_id": "1", "typ": "gesetzentwurf"}]
    assert (one["redteam_summary"], one["redteam_prompt_version"], one["redteam_model"],
            one["redteamed_at"], one["redteam_trace"]) == (
        "R1", "v5", "r1", "2026-01-02 10:00:00", "r/1.jsonl")
    assert [f["id"] for f in one["findings"]] == [7, 9]
    assert one["findings"][0]["location"]["page"] == 3
    assert [e["id"] for e in one["exploits"]] == [4]
    assert (two["risk"], two["redteamed_at"], two["redteam_analysis_id"]) == ("niedrig", None, None)
    assert [f["id"] for f in two["findings"]] == [12]
    assert (three["risk"], three["analysis_id"], three["redteam_summary"]) == (None, None, "R3")
    assert three["findings"] == [] and [e["id"] for e in three["exploits"]] == [5]
    assert c.execute("SELECT COUNT(*) FROM analyses").fetchone()[0] == 4
    columns = {row["name"] for row in c.execute("PRAGMA table_info(bills)")}
    assert not columns & {"risk", "summary", "analyzed_at", "redteamed_at", "redteam_trace"}
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    c.close()


def test_feedback_target_names_the_run_that_produced_it(conn):
    runs = _two_runs_of_each_pass(conn)
    rows = conn.execute("SELECT id, analysis_id FROM findings ORDER BY id").fetchall()
    old_finding = next(r["id"] for r in rows if r["analysis_id"] == runs["old"])
    target = db.get_feedback_target(conn, "finding", old_finding)
    assert (target["finding_id"], target["analysis_id"], target["prompt_version"],
            target["current"], target["title"]) == (old_finding, runs["old"], "v6", False, "alt")

    new_finding = db.get_bill(conn, "1")["findings"][0]["id"]
    assert db.get_feedback_target(conn, "finding", new_finding)["current"] is True

    old_exploit = conn.execute(
        "SELECT id FROM exploits WHERE analysis_id = ?", (runs["old_r"],)
    ).fetchone()["id"]
    target = db.get_feedback_target(conn, "exploit", old_exploit)
    assert (target["exploit_id"], target["analysis_id"], target["prompt_version"],
            target["current"]) == (old_exploit, runs["old_r"], "v4", False)
    assert db.get_feedback_target(conn, "exploit", 999) is None


def test_find_findings_matches_by_id_or_title_and_quote_newest_run_first(conn):
    db.upsert_bill(conn, _bill("1"))
    db.upsert_bill(conn, _bill("2"))
    old = db.store_analysis(conn, "1", "hoch", "s", "v6", "m", [], [_finding(title="a", quote="q")])
    new = db.store_analysis(conn, "1", "hoch", "s", "v7", "m", [], [_finding(title="a", quote="q"),
                                                                 _finding(title="b")])
    db.store_analysis(conn, "2", "hoch", "s", "v7", "m", [], [_finding(title="a", quote="q")])
    other_bill = db.get_bill(conn, "2")["findings"][0]["id"]

    matches = db.find_findings(conn, "1", None, "a", "q")
    assert [(m["analysis_id"], m["current"]) for m in matches] == [(new, True), (old, False)]
    assert [m["title"] for m in db.find_findings(conn, "1", None, "b", None)] == ["b"]
    assert db.find_findings(conn, "1", None, "b", "q") == []
    assert db.find_findings(conn, "1", other_bill, "x", None) == []


def test_update_finding_locations_keeps_ids(conn):
    db.upsert_bill(conn, _bill("1"))
    db.store_analysis(conn, "1", "hoch", "s", "v", "m", [], [_finding(quote="q"), _finding(quote="r")])
    first, second = db.get_bill(conn, "1")["findings"]
    location = {"document_id": "1", "page": 2, "before": "b", "match": "q", "after": "a"}
    db.update_finding_locations(conn, [(first["id"], location), (second["id"], None)])
    located, unlocated = db.get_bill(conn, "1")["findings"]
    assert (located["id"], located["location"]) == (first["id"], location)
    assert (unlocated["id"], unlocated["location"]) == (second["id"], None)


def test_lektor_runs_lists_every_run_with_its_findings(conn):
    runs = _two_runs_of_each_pass(conn)
    listed = db.lektor_runs(conn)
    assert [r["id"] for r in listed] == [runs["new"], runs["old"]]
    assert [len(r["findings"]) for r in listed] == [1, 2]


def test_backup_copies_the_database(tmp_path, monkeypatch):
    path = tmp_path / "llm-lesung.db"
    monkeypatch.setattr(db.config, "DB_PATH", str(path))
    assert db.backup(str(tmp_path / "backups")) is None
    c = db.connect(str(path))
    db.init_db(c)
    db.upsert_bill(c, _bill("1"))
    c.close()
    copy = db.backup(str(tmp_path / "backups"))
    assert db.get_bill(db.connect(copy), "1")["titel"] == "Entwurf 1"



def test_a_read_only_connection_cannot_change_the_file(tmp_path):
    path = str(tmp_path / "ro.db")
    c = db.connect(path)
    db.init_db(c)
    c.close()
    ro = db.connect_read_only(path)
    assert ro.execute("SELECT COUNT(*) AS n FROM bills").fetchone()["n"] == 0
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        ro.execute("INSERT INTO bills (id) VALUES ('1')")
    ro.close()


def test_a_missing_file_is_read_as_an_empty_database_and_not_created(tmp_path):
    path = tmp_path / "missing.db"
    ro = db.connect_read_only(str(path))
    assert db.list_bills(ro) == ([], 0)
    assert db.schema_gaps(ro) == []
    ro.close()
    assert not path.exists()


def test_schema_gaps_names_what_an_older_file_lacks():
    c = db.connect(":memory:")
    db.init_db(c)
    assert db.schema_gaps(c) == []
    c.execute("ALTER TABLE findings DROP COLUMN rubric")
    c.execute("DROP TABLE bill_documents")
    assert set(db.schema_gaps(c)) == {"findings.rubric", "bill_documents"}
    c.close()
