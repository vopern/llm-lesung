"""Backfill: locating the quotes of findings that are already stored."""

import pytest

from backend import db, locate_quotes, pipeline


@pytest.fixture()
def conn():
    c = db.connect(":memory:")
    db.init_db(c)
    yield c
    c.close()


def test_run_locates_stored_quotes_and_is_idempotent(conn, monkeypatch):
    db.upsert_bill(conn, {
        "id": "1", "dokumentnummer": "21/1", "wahlperiode": 21, "titel": "T",
        "pdf_url": "https://example.org/1.pdf",
    })
    finding = {"severity": "hoch", "category": "referenz", "title": "t", "description": "d",
               "quote": "Die Frist beträgt drei Monate."}
    document = {"document_id": "1", "typ": "gesetzentwurf", "dokumentnummer": "21/1",
                "pdf_url": "https://example.org/1.pdf", "pdf_hash": "h"}
    db.store_analysis(conn, "1", "hoch", "S", "v7", "m", [document],
                      [finding, {**finding, "quote": None}])
    monkeypatch.setattr(
        pipeline.pdf_text, "get_pages",
        lambda url, cache_key=None: ["Erste Seite.", "Die Frist beträgt drei Monate."],
    )
    before = db.get_bill(conn, "1")

    assert locate_quotes.run(conn) == 0
    first = db.get_bill(conn, "1")
    assert first["findings"][0]["location"]["page"] == 2
    assert first["findings"][1]["location"] is None
    assert first["risk"] == "hoch"
    assert [f["id"] for f in first["findings"]] == [f["id"] for f in before["findings"]]

    assert locate_quotes.run(conn) == 0
    assert db.get_bill(conn, "1")["findings"] == first["findings"]


def test_run_locates_an_earlier_run_in_the_version_it_read(conn, monkeypatch):
    db.upsert_bill(conn, {
        "id": "1", "dokumentnummer": "21/1", "wahlperiode": 21, "titel": "T",
        "pdf_url": "https://example.org/1.pdf",
    })
    finding = {"severity": "hoch", "category": "referenz", "title": "t", "description": "d",
               "quote": "Die Frist beträgt drei Monate."}
    document = {"document_id": "1", "typ": "gesetzentwurf", "dokumentnummer": "21/1",
                "pdf_url": "https://example.org/1.pdf"}
    earlier = db.store_analysis(conn, "1", "hoch", "S", "v6", "m",
                                [{**document, "pdf_hash": "alt"}], [finding])
    db.store_analysis(conn, "1", "hoch", "S", "v7", "m", [{**document, "pdf_hash": "neu"}], [finding])
    pages = {"alt": ["Die Frist beträgt drei Monate."],
             "neu": ["Vorwort.", "Mehr.", "Die Frist beträgt drei Monate."]}
    monkeypatch.setattr(pipeline.pdf_text, "get_pages", lambda url, cache_key=None: pages[cache_key])

    assert locate_quotes.run(conn) == 0
    located = {r["analysis_id"]: r["quote_page"] for r in conn.execute(
        "SELECT analysis_id, quote_page FROM findings")}
    assert located[earlier] == 1
    assert db.get_bill(conn, "1")["findings"][0]["location"]["page"] == 3
