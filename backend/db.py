"""SQLite storage layer for LLM-Lesung (Contract 1).

Plain stdlib ``sqlite3``, no ORM. One database file holds the bills, every run
of both passes (``analyses``), their AI findings and the exploits of the
adversarial pass. Runs, findings and exploits are written once and never
deleted; a bill points at its current run of each pass. All public functions
take an open connection so callers control transaction/lifecycle. The web
server and the analysis pipeline share only this database file.
"""

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from backend import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS bills (
  id            TEXT PRIMARY KEY,        -- DIP drucksache id
  dokumentnummer TEXT NOT NULL,          -- e.g. "21/6916"
  wahlperiode   INTEGER NOT NULL,
  titel         TEXT NOT NULL,
  urheber       TEXT,                    -- initiator, e.g. "Bundesregierung"
  datum         TEXT,                    -- ISO date of the Drucksache
  aktualisiert  TEXT,                    -- DIP 'aktualisiert' timestamp
  status        TEXT,                    -- vorgang 'beratungsstand', may be NULL
  vorgang_datum TEXT,                    -- vorgang 'datum': ISO date of its newest document
  vorgang_id    TEXT,
  pdf_url       TEXT NOT NULL,
  pdf_hash      TEXT,                    -- DIP-provided pdf_hash
  text_chars    INTEGER,                 -- length of extracted text
  analysis_id   INTEGER REFERENCES analyses(id),         -- current Lektor run; NULL = not analyzed
  redteam_analysis_id INTEGER REFERENCES analyses(id)  -- current red-team run; NULL = pass not run
);

-- One row per run of either pass; a run that found nothing still has its row.
CREATE TABLE IF NOT EXISTS analyses (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  bill_id        TEXT NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
  pass           TEXT NOT NULL,          -- 'lektor'|'redteam'
  risk           TEXT,                   -- 'hoch'|'mittel'|'niedrig'; set for 'lektor', NULL for 'redteam'
  summary        TEXT,                   -- 1-3 sentence German summary
  prompt_version TEXT NOT NULL,
  model          TEXT NOT NULL,
  analyzed_at    TEXT NOT NULL,
  analysis_documents TEXT,               -- JSON array: the documents this run read
  analysis_trace TEXT,                   -- trace of the call, relative to PIPELINE_RUNS_DIR; NULL = none
  CHECK ((pass = 'lektor') = (risk IS NOT NULL))
);

CREATE INDEX IF NOT EXISTS idx_analyses_bill_id ON analyses(bill_id, pass);

CREATE TABLE IF NOT EXISTS findings (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  bill_id     TEXT NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
  analysis_id INTEGER REFERENCES analyses(id),  -- the Lektor run that produced it
  severity    TEXT NOT NULL,             -- 'hoch'|'mittel'|'niedrig'
  category    TEXT NOT NULL,             -- see analysis.schema.Category (6 craft + verfassungsrisiko|kompetenz)
  title       TEXT NOT NULL,             -- short German headline
  description TEXT NOT NULL,             -- German explanation
  quote       TEXT,                      -- verbatim excerpt from the bill, may be NULL
  rubric      TEXT,                      -- JSON: the model's rating (analysis.rubric.Rubric), severity derived from it; NULL = rated before the rubric
  -- where the quote stands in the documents the analysis read; all NULL when not located:
  quote_document_id TEXT,                -- DIP drucksache id
  quote_page  INTEGER,                   -- 1-based page of the PDF
  quote_before TEXT,                     -- document text before the quote
  quote_match TEXT,                      -- the quote as the document spells it
  quote_after TEXT                       -- document text after the quote
);

CREATE INDEX IF NOT EXISTS idx_findings_bill_id ON findings(bill_id);

-- Attacks the adversarial pass found; never part of a bill's risk.
CREATE TABLE IF NOT EXISTS exploits (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  bill_id     TEXT NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
  analysis_id INTEGER REFERENCES analyses(id),  -- the red-team run that produced it
  muster      TEXT NOT NULL,             -- see analysis.schema.Muster
  akteur      TEXT NOT NULL,             -- role, interest and capability
  titel       TEXT NOT NULL,             -- short German headline
  schritte_json TEXT NOT NULL,           -- JSON array: the attack as a sequence of steps
  vorteil     TEXT NOT NULL,             -- what is extracted, in the bill's own currency
  aufwand     TEXT NOT NULL,             -- 'niedrig'|'mittel'|'hoch'
  quote       TEXT NOT NULL,             -- verbatim excerpt from the bill
  fehlende_absicherung TEXT NOT NULL,    -- the sentence that would have stopped it
  severity    TEXT NOT NULL              -- 'hoch'|'mittel'|'niedrig'
);

CREATE INDEX IF NOT EXISTS idx_exploits_bill_id ON exploits(bill_id);

-- Related Drucksachen DIP currently lists for a bill's Vorgang (e.g.
-- Beschlussempfehlungen); which of them an analysis read is analysis_documents.
CREATE TABLE IF NOT EXISTS bill_documents (
  bill_id        TEXT NOT NULL REFERENCES bills(id) ON DELETE CASCADE,
  document_id    TEXT NOT NULL,          -- DIP drucksache id
  typ            TEXT NOT NULL,          -- 'beschlussempfehlung'
  dokumentnummer TEXT NOT NULL,
  titel          TEXT,
  datum          TEXT,
  aktualisiert   TEXT,
  pdf_url        TEXT NOT NULL,
  pdf_hash       TEXT,
  PRIMARY KEY (bill_id, document_id)
);
"""

# The categories that do not count toward a bill's risk: the complement of
# RISK_BEARING_CATEGORIES in backend/analysis/schema.py. Duplicated rather than
# imported because backend/analysis/ is a detail module and this is the shared
# core, so importing it would invert the dependency (ARCHITECTURE D5). A test in
# tests/test_db.py asserts the two stay in sync.
_NON_RISK_BEARING_CATEGORIES = ("verfassungsrisiko", "kompetenz")

# Result columns a database file older than the ``analyses`` table carries on
# ``bills``; ``init_db`` moves them into runs and drops them. Each maps the
# bills column to the ``analyses`` column it becomes.
_LEGACY_LEKTOR_COLUMNS = {
    "risk": "risk",
    "summary": "summary",
    "prompt_version": "prompt_version",
    "model": "model",
    "analyzed_at": "analyzed_at",
    "analysis_documents": "analysis_documents",
    "analysis_trace": "analysis_trace",
}
_LEGACY_REDTEAM_COLUMNS = {
    "redteam_summary": "summary",
    "redteam_prompt_version": "prompt_version",
    "redteam_model": "model",
    "redteamed_at": "analyzed_at",
    "redteam_documents": "analysis_documents",
    "redteam_trace": "analysis_trace",
}

# Columns of the findings table added after its first release; ``init_db``
# adds the ones a database file lacks. Each maps a key of a finding's
# ``location`` to its column and type.
_LOCATION_COLUMNS = {
    "document_id": ("quote_document_id", "TEXT"),
    "page": ("quote_page", "INTEGER"),
    "before": ("quote_before", "TEXT"),
    "match": ("quote_match", "TEXT"),
    "after": ("quote_after", "TEXT"),
}

# Columns of the bills table that ``upsert_bill`` writes on insert/refresh.
# The run pointers are moved only by ``store_analysis`` and ``store_redteam``.
_BILL_COLUMNS = [
    "id",
    "dokumentnummer",
    "wahlperiode",
    "titel",
    "urheber",
    "datum",
    "aktualisiert",
    "status",
    "vorgang_datum",
    "vorgang_id",
    "pdf_url",
    "pdf_hash",
    "text_chars",
]

# Newest first: the Vorgang's last document, then DIP's last change to the
# Drucksache (bills without a ``vorgang_datum`` come last).
_NEWEST_FIRST = "b.vorgang_datum DESC, b.aktualisiert DESC, b.datum DESC, b.id DESC"

# A bill with its current run of each pass under the column names the bill
# row carried before runs had a table of their own.
_BILL_SELECT = """
SELECT b.*,
       a.risk, a.summary, a.prompt_version, a.model, a.analyzed_at,
       a.analysis_documents, a.analysis_trace,
       r.summary AS redteam_summary, r.prompt_version AS redteam_prompt_version,
       r.model AS redteam_model, r.analyzed_at AS redteamed_at,
       r.analysis_documents AS redteam_documents, r.analysis_trace AS redteam_trace
"""
_BILL_FROM = """
FROM bills b
LEFT JOIN analyses a ON a.id = b.analysis_id
LEFT JOIN analyses r ON r.id = b.redteam_analysis_id
"""


def connect(db_path: str | None = None) -> sqlite3.Connection:
    """Open a connection to the SQLite database.

    Creates the parent directory for the DB file, enables ``dict``-like row
    access, and turns on foreign-key enforcement (needed for the
    ``ON DELETE CASCADE`` of findings and exploits). Pass ``":memory:"`` for an in-memory database
    (used by tests).
    """
    path = db_path if db_path is not None else config.DB_PATH
    if path != ":memory:":
        parent = os.path.dirname(os.path.abspath(path))
        os.makedirs(parent, exist_ok=True)
    # check_same_thread=False: FastAPI runs sync dependencies and endpoints in
    # different threadpool threads; each connection still serves one request at
    # a time, so cross-thread use is sequential and safe.
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def connect_read_only(db_path: str | None = None) -> sqlite3.Connection:
    """A connection that cannot change the database: the web server's.

    The file is opened with SQLite's ``mode=ro``. A missing file is served as an
    empty database (in memory, with the schema), so the site runs before the
    first pipeline run; nothing is created on disk.
    """
    path = db_path if db_path is not None else config.DB_PATH
    if path == ":memory:" or not os.path.exists(path):
        conn = connect(":memory:")
        init_db(conn)
        return conn
    conn = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True,
                           check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def schema_gaps(conn: sqlite3.Connection) -> list[str]:
    """The tables and columns ``init_db`` would create that ``conn``'s database
    lacks — what a database file older than the code is missing."""
    reference = connect(":memory:")
    try:
        init_db(reference)
        tables = [r["name"] for r in reference.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        gaps = []
        for table in tables:
            have = _columns(conn, table)
            if not have:
                gaps.append(table)
            else:
                gaps += [f"{table}.{c}" for c in sorted(_columns(reference, table) - have)]
        return gaps
    finally:
        reference.close()


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}


def init_db(conn: sqlite3.Connection) -> None:
    """Create the tables if they do not already exist.

    ``CREATE TABLE IF NOT EXISTS`` never adds columns to an existing table, so
    columns newer than a database file are added here, and a file whose bills
    still carry their results is migrated (see ``_migrate_to_analyses``).
    """
    conn.executescript(SCHEMA)
    if "vorgang_datum" not in _columns(conn, "bills"):
        conn.execute("ALTER TABLE bills ADD COLUMN vorgang_datum TEXT")
    columns = _columns(conn, "findings")
    for column, sql_type in _LOCATION_COLUMNS.values():
        if column not in columns:
            conn.execute(f"ALTER TABLE findings ADD COLUMN {column} {sql_type}")
    if "rubric" not in columns:
        conn.execute("ALTER TABLE findings ADD COLUMN rubric TEXT")
    for table in ("findings", "exploits"):
        if "analysis_id" not in _columns(conn, table):
            conn.execute(
                f"ALTER TABLE {table} ADD COLUMN analysis_id INTEGER REFERENCES analyses(id)"
            )
    conn.commit()
    if "analysis_id" not in _columns(conn, "bills"):
        _migrate_to_analyses(conn)


def _migrate_to_analyses(conn: sqlite3.Connection) -> None:
    """Move every bill's results into ``analyses`` rows, in one transaction.

    One ``lektor`` run per analyzed bill, one ``redteam`` run per bill the pass
    ran on; findings and exploits are linked to them with their ids unchanged,
    and the result columns are dropped from ``bills``.
    """
    conn.execute("BEGIN")
    try:
        columns = _columns(conn, "bills")
        for column in {**_LEGACY_LEKTOR_COLUMNS, **_LEGACY_REDTEAM_COLUMNS}:
            if column not in columns:
                conn.execute(f"ALTER TABLE bills ADD COLUMN {column} TEXT")
        conn.execute("ALTER TABLE bills ADD COLUMN analysis_id INTEGER REFERENCES analyses(id)")
        conn.execute(
            "ALTER TABLE bills ADD COLUMN redteam_analysis_id INTEGER REFERENCES analyses(id)"
        )
        runs = (
            ("lektor", _LEGACY_LEKTOR_COLUMNS, "risk", "analysis_id", "findings"),
            ("redteam", _LEGACY_REDTEAM_COLUMNS, "redteamed_at", "redteam_analysis_id", "exploits"),
        )
        for pass_, legacy, marker, pointer, rows in runs:
            conn.execute(
                f"INSERT INTO analyses (bill_id, pass, {', '.join(legacy.values())}) "
                f"SELECT id, ?, {', '.join(legacy)} FROM bills "
                f"WHERE {marker} IS NOT NULL ORDER BY id",
                (pass_,),
            )
            conn.execute(
                f"UPDATE bills SET {pointer} = (SELECT a.id FROM analyses a "
                "WHERE a.bill_id = bills.id AND a.pass = ?)",
                (pass_,),
            )
            conn.execute(
                f"UPDATE {rows} SET analysis_id = "
                f"(SELECT b.{pointer} FROM bills b WHERE b.id = {rows}.bill_id)"
            )
        for column in {**_LEGACY_LEKTOR_COLUMNS, **_LEGACY_REDTEAM_COLUMNS}:
            conn.execute(f"ALTER TABLE bills DROP COLUMN {column}")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def backup(dest_dir: str = os.path.join("data", "backups")) -> str | None:
    """Copy the database file to ``dest_dir/llm-lesung-<UTC stamp>.db``; returns its path.

    ``None``, writing nothing, when there is no database file yet.
    """
    if not os.path.exists(config.DB_PATH):
        return None
    os.makedirs(dest_dir, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = os.path.join(dest_dir, f"llm-lesung-{stamp}.db")
    conn = connect(config.DB_PATH)
    try:
        conn.execute("VACUUM INTO ?", (path,))
    finally:
        conn.close()
    return path


def upsert_bill(conn: sqlite3.Connection, bill: dict) -> None:
    """Insert or update the DIP-sourced columns of a bill.

    The run pointers are left untouched so an unchanged re-fetch never wipes an
    existing analysis. Missing keys default to ``None``.
    """
    values = [bill.get(col) for col in _BILL_COLUMNS]
    placeholders = ", ".join("?" for _ in _BILL_COLUMNS)
    columns = ", ".join(_BILL_COLUMNS)
    updates = ", ".join(
        f"{col}=excluded.{col}" for col in _BILL_COLUMNS if col != "id"
    )
    conn.execute(
        f"INSERT INTO bills ({columns}) VALUES ({placeholders}) "
        f"ON CONFLICT(id) DO UPDATE SET {updates}",
        values,
    )
    conn.commit()


_EXPLOIT_COLUMNS = [
    "muster",
    "akteur",
    "titel",
    "vorteil",
    "aufwand",
    "quote",
    "fehlende_absicherung",
    "severity",
]


def _insert_run(
    conn: sqlite3.Connection,
    bill_id: str,
    pass_: str,
    risk: str | None,
    summary: str,
    prompt_version: str,
    model: str,
    documents: list[dict],
    trace: str | None,
) -> int:
    cursor = conn.execute(
        "INSERT INTO analyses (bill_id, pass, risk, summary, prompt_version, model, "
        "analyzed_at, analysis_documents, analysis_trace) "
        "VALUES (?, ?, ?, ?, ?, ?, datetime('now'), ?, ?)",
        (
            bill_id,
            pass_,
            risk,
            summary,
            prompt_version,
            model,
            json.dumps(documents, ensure_ascii=False),
            trace,
        ),
    )
    return cursor.lastrowid


def store_analysis(
    conn: sqlite3.Connection,
    bill_id: str,
    risk: str,
    summary: str,
    prompt_version: str,
    model: str,
    documents: list[dict],
    findings: list[dict],
    trace: str | None = None,
) -> int:
    """Store a Lektor run with its findings and make it the bill's current one.

    ``documents`` lists the documents the run read (``analysis_documents``),
    ``trace`` the trace file of the call; ``analyzed_at`` is now (UTC). A
    finding's optional ``location`` (``document_id``, ``page``, ``before``,
    ``match``, ``after``) says where its quote stands, its optional ``rubric``
(a dict) is stored as JSON. Earlier runs and their
    findings are kept. One transaction; returns the run's id.
    """
    with conn:
        analysis_id = _insert_run(
            conn, bill_id, "lektor", risk, summary, prompt_version, model, documents, trace
        )
        location_columns = [column for column, _ in _LOCATION_COLUMNS.values()]
        columns = ["bill_id", "analysis_id", "severity", "category", "title", "description", "quote",
                   "rubric"]
        columns += location_columns
        conn.executemany(
            f"INSERT INTO findings ({', '.join(columns)}) "
            f"VALUES ({', '.join('?' for _ in columns)})",
            [
                (
                    bill_id,
                    analysis_id,
                    f.get("severity"),
                    f.get("category"),
                    f.get("title"),
                    f.get("description"),
                    f.get("quote"),
                    json.dumps(f["rubric"], ensure_ascii=False) if f.get("rubric") else None,
                    *((f.get("location") or {}).get(key) for key in _LOCATION_COLUMNS),
                )
                for f in findings
            ],
        )
        conn.execute("UPDATE bills SET analysis_id = ? WHERE id = ?", (analysis_id, bill_id))
    return analysis_id


def store_redteam(
    conn: sqlite3.Connection,
    bill_id: str,
    summary: str,
    prompt_version: str,
    model: str,
    documents: list[dict],
    exploits: list[dict],
    trace: str | None = None,
) -> int:
    """Store a red-team run with its exploits and make it the bill's current one.

    Like ``store_analysis``; the bill's Lektor run is not touched. A run
    without exploits is stored too. One transaction; returns the run's id.
    """
    with conn:
        analysis_id = _insert_run(
            conn, bill_id, "redteam", None, summary, prompt_version, model, documents, trace
        )
        columns = ", ".join(_EXPLOIT_COLUMNS)
        placeholders = ", ".join("?" for _ in _EXPLOIT_COLUMNS)
        conn.executemany(
            f"INSERT INTO exploits (bill_id, analysis_id, schritte_json, {columns}) "
            f"VALUES (?, ?, ?, {placeholders})",
            [
                [bill_id, analysis_id, json.dumps(e.get("schritte"), ensure_ascii=False)]
                + [e.get(col) for col in _EXPLOIT_COLUMNS]
                for e in exploits
            ],
        )
        conn.execute(
            "UPDATE bills SET redteam_analysis_id = ? WHERE id = ?", (analysis_id, bill_id)
        )
    return analysis_id


def update_finding_locations(
    conn: sqlite3.Connection, locations: list[tuple[int, dict | None]]
) -> None:
    """Set where each finding's quote stands: ``(finding_id, location or None)`` pairs."""
    sets = ", ".join(f"{column} = ?" for column, _ in _LOCATION_COLUMNS.values())
    conn.executemany(
        f"UPDATE findings SET {sets} WHERE id = ?",
        [
            (*((location or {}).get(key) for key in _LOCATION_COLUMNS), finding_id)
            for finding_id, location in locations
        ],
    )
    conn.commit()


_RELATED_COLUMNS = [
    "document_id",
    "typ",
    "dokumentnummer",
    "titel",
    "datum",
    "aktualisiert",
    "pdf_url",
    "pdf_hash",
]


def replace_bill_documents(
    conn: sqlite3.Connection, bill_id: str, typ: str, documents: list[dict]
) -> None:
    """Replace a bill's related documents of one ``typ``; other types are kept."""
    conn.execute(
        "DELETE FROM bill_documents WHERE bill_id = ? AND typ = ?", (bill_id, typ)
    )
    columns = ", ".join(_RELATED_COLUMNS)
    placeholders = ", ".join("?" for _ in _RELATED_COLUMNS)
    conn.executemany(
        f"INSERT INTO bill_documents (bill_id, {columns}) VALUES (?, {placeholders})",
        [
            [bill_id] + [{**d, "typ": typ}.get(col) for col in _RELATED_COLUMNS]
            for d in documents
        ],
    )
    conn.commit()


def get_bill_documents(conn: sqlite3.Connection, bill_id: str) -> list[dict]:
    """A bill's related documents, ordered by ``typ``, then chronologically."""
    rows = conn.execute(
        f"SELECT {', '.join(_RELATED_COLUMNS)} FROM bill_documents WHERE bill_id = ? "
        "ORDER BY typ, datum, dokumentnummer",
        (bill_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _like_escape(term: str) -> str:
    """Escape LIKE wildcards in a user-supplied search term (ESCAPE '\\')."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_bills(
    conn: sqlite3.Connection,
    risk: str | None = None,
    status: str | None = None,
    q: str | None = None,
    verfassung: bool = False,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[dict], int]:
    """Return a page of bills (with finding counts) and the total match count.

    Each row carries the bill's current runs (see ``get_bill``),
    ``finding_count`` (all findings of the current Lektor run) plus the breakdown the
    list page shows: ``findings_hoch``/``findings_mittel``/``findings_niedrig``
    over the risk-bearing categories only, so they reconcile with ``risk``, and
    ``findings_verfassung`` for the categories excluded from it.

    Filtered optionally by ``risk``, ``status``, a substring ``q`` of the
    title or the Drucksache number (SQLite LIKE — case-insensitive for ASCII
    only, so umlauts match case-sensitively) and/or ``verfassung`` (only bills with a finding in the
    categories excluded from ``risk``). Ordered newest first (by ``vorgang_datum``, then
    ``aktualisiert`` and ``datum``). Returns ``(rows, total)``.
    """
    where = []
    params: list = []
    if risk is not None:
        where.append("a.risk = ?")
        params.append(risk)
    if status is not None:
        where.append("b.status = ?")
        params.append(status)
    if q:
        pattern = f"%{_like_escape(q)}%"
        where.append("(b.titel LIKE ? ESCAPE '\\' OR b.dokumentnummer LIKE ? ESCAPE '\\')")
        params.extend([pattern, pattern])
    cats = ", ".join("?" for _ in _NON_RISK_BEARING_CATEGORIES)
    if verfassung:
        where.append(
            "EXISTS (SELECT 1 FROM findings v WHERE v.bill_id = b.id "
            f"AND v.analysis_id = b.analysis_id AND v.category IN ({cats}))"
        )
        params.extend(_NON_RISK_BEARING_CATEGORIES)
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    total = conn.execute(
        f"SELECT COUNT(*) {_BILL_FROM} {where_sql}", params
    ).fetchone()[0]

    page = max(1, page)
    offset = (page - 1) * page_size
    # Placeholders for the non-risk-bearing category names, repeated once per
    # aggregate below. They precede the WHERE params because sqlite3 binds
    # positionally and the SELECT list comes first.
    cat_params = list(_NON_RISK_BEARING_CATEGORIES) * 4
    rows = conn.execute(
        f"""
        {_BILL_SELECT},
               COUNT(f.id) AS finding_count,
               SUM(CASE WHEN f.category NOT IN ({cats})
                         AND f.severity = 'hoch' THEN 1 ELSE 0 END) AS findings_hoch,
               SUM(CASE WHEN f.category NOT IN ({cats})
                         AND f.severity = 'mittel' THEN 1 ELSE 0 END) AS findings_mittel,
               SUM(CASE WHEN f.category NOT IN ({cats})
                         AND f.severity = 'niedrig' THEN 1 ELSE 0 END) AS findings_niedrig,
               SUM(CASE WHEN f.category IN ({cats})
                        THEN 1 ELSE 0 END) AS findings_verfassung
        {_BILL_FROM}
        LEFT JOIN findings f ON f.bill_id = b.id AND f.analysis_id = b.analysis_id
        {where_sql}
        GROUP BY b.id
        ORDER BY {_NEWEST_FIRST}
        LIMIT ? OFFSET ?
        """,
        cat_params + params + [page_size, offset],
    ).fetchall()
    return [dict(r) for r in rows], total


def bill_ids(conn: sqlite3.Connection, dokumentnummern: list[str] | None = None) -> list[str]:
    """Every bill's id, newest first (the order of ``list_bills``).

    ``dokumentnummern`` keeps the bills with one of these Drucksachennummern.
    """
    where, params = "", []
    if dokumentnummern is not None:
        where = f"WHERE dokumentnummer IN ({', '.join('?' * len(dokumentnummern))})"
        params = list(dokumentnummern)
    rows = conn.execute(
        f"SELECT id FROM bills b {where} ORDER BY {_NEWEST_FIRST}", params
    ).fetchall()
    return [r["id"] for r in rows]


def dokumentnummern(conn: sqlite3.Connection) -> set[str]:
    """Every stored bill's Drucksachennummer."""
    return {r["dokumentnummer"] for r in conn.execute("SELECT dokumentnummer FROM bills")}


def sitemap_bills(conn: sqlite3.Connection) -> list[dict]:
    """Every analyzed bill's ``id`` and ``lastmod``, newest first.

    ``lastmod`` is the latest date (``YYYY-MM-DD``) among the current analysis,
    the current adversarial pass and DIP's ``aktualisiert`` — what changes the bill's page.
    The columns store different timestamp formats, so only their dates are compared.
    """
    rows = conn.execute(
        "SELECT b.id, MAX(substr(a.analyzed_at, 1, 10), substr(COALESCE(r.analyzed_at, ''), 1, 10),"
        f" substr(COALESCE(b.aktualisiert, ''), 1, 10)) AS lastmod {_BILL_FROM}"
        "WHERE b.analysis_id IS NOT NULL ORDER BY lastmod DESC, b.id DESC"
    ).fetchall()
    return [dict(r) for r in rows]


def get_bill_head(conn: sqlite3.Connection, bill_id: str) -> dict | None:
    """What a bill page's ``<head>`` shows: number, title, risk, summary."""
    row = conn.execute(
        f"SELECT b.dokumentnummer, b.titel, a.risk, a.summary {_BILL_FROM} WHERE b.id = ?",
        (bill_id,),
    ).fetchone()
    return dict(row) if row else None


def get_bill(
    conn: sqlite3.Connection,
    bill_id: str,
    analysis_id: int | None = None,
    redteam_id: int | None = None,
) -> dict | None:
    """Return a bill with ``findings``, ``exploits`` and ``related_documents``, or ``None``.

    Shows the bill's current run of each pass, or the Lektor run
    ``analysis_id`` and the red-team run ``redteam_id`` when given; ``None``
    when a given id is not a run of this bill and pass. The Lektor run's
    fields keep their names (``risk``, ``summary``, ``analyzed_at``, ...), the
    red-team run's are ``redteam_*`` (``redteamed_at`` for its time);
    ``analysis_id`` and ``redteam_analysis_id`` name the runs shown (``None`` =
    not run). Findings and exploits are those of these runs.
    ``analysis_documents`` and ``redteam_documents`` are parsed into lists
    (``[]`` when none recorded), and each exploit's ``schritte`` likewise.
    Each finding carries ``location``: where its quote stands, or ``None``.
    """
    joins, params = [], []
    for alias, pointer, run_id, run_pass in (
        ("a", "analysis_id", analysis_id, "lektor"),
        ("r", "redteam_analysis_id", redteam_id, "redteam"),
    ):
        if run_id is None:
            joins.append(f"LEFT JOIN analyses {alias} ON {alias}.id = b.{pointer}")
        else:
            joins.append(f"JOIN analyses {alias} ON {alias}.id = ? AND {alias}.bill_id = b.id "
                         f"AND {alias}.pass = '{run_pass}'")
            params.append(run_id)
    row = conn.execute(
        f"{_BILL_SELECT} FROM bills b {' '.join(joins)} WHERE b.id = ?", (*params, bill_id)
    ).fetchone()
    if row is None:
        return None
    bill = dict(row)
    if analysis_id is not None:
        bill["analysis_id"] = analysis_id
    if redteam_id is not None:
        bill["redteam_analysis_id"] = redteam_id
    for key in ("analysis_documents", "redteam_documents"):
        bill[key] = json.loads(bill[key]) if bill.get(key) else []
    location_columns = ", ".join(column for column, _ in _LOCATION_COLUMNS.values())
    finding_rows = conn.execute(
        f"SELECT id, severity, category, title, description, quote, rubric, {location_columns} "
        "FROM findings WHERE bill_id = ? AND analysis_id IS ? "
        # most severe first; within a severity the order the run stored them in
        "ORDER BY CASE severity WHEN 'hoch' THEN 0 WHEN 'mittel' THEN 1 ELSE 2 END, id",
        (bill_id, bill["analysis_id"]),
    ).fetchall()
    bill["findings"] = [
        {
            **{key: f[key] for key in ("id", "severity", "category", "title", "description", "quote")},
            "rubric": json.loads(f["rubric"]) if f["rubric"] else None,
            "location": _location(f),
        }
        for f in finding_rows
    ]
    exploit_rows = conn.execute(
        f"SELECT id, schritte_json, {', '.join(_EXPLOIT_COLUMNS)} "
        "FROM exploits WHERE bill_id = ? AND analysis_id IS ? ORDER BY id",
        (bill_id, bill["redteam_analysis_id"]),
    ).fetchall()
    bill["exploits"] = [
        {"id": e["id"], **{col: e[col] for col in _EXPLOIT_COLUMNS},
         "schritte": json.loads(e["schritte_json"])}
        for e in exploit_rows
    ]
    bill["related_documents"] = get_bill_documents(conn, bill_id)
    return bill


def current_runs(conn: sqlite3.Connection, bill_id: str) -> dict:
    """The bill's current run of each pass: ``{"analysis": id, "redteam": id}`` (``None`` = not run)."""
    row = conn.execute(
        "SELECT analysis_id, redteam_analysis_id FROM bills WHERE id = ?", (bill_id,)
    ).fetchone()
    return {"analysis": row[0] if row else None, "redteam": row[1] if row else None}


def bill_analyses(conn: sqlite3.Connection, bill_id: str) -> list[dict]:
    """A bill's runs of both passes, Lektor first, each pass newest first.

    Each carries ``id``, ``pass``, ``analyzed_at``, ``model``,
    ``prompt_version``, ``risk`` (``None`` for red-team runs) and
    ``finding_count``: its findings, or for a red-team run its exploits.
    """
    rows = conn.execute(
        "SELECT a.id, a.pass, a.analyzed_at, a.model, a.prompt_version, a.risk, "
        "CASE a.pass WHEN 'lektor' "
        "  THEN (SELECT COUNT(*) FROM findings f WHERE f.analysis_id = a.id) "
        "  ELSE (SELECT COUNT(*) FROM exploits e WHERE e.analysis_id = a.id) END AS finding_count "
        "FROM analyses a WHERE a.bill_id = ? "
        "ORDER BY a.pass = 'redteam', a.analyzed_at DESC, a.id DESC",
        (bill_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _location(row: sqlite3.Row) -> dict | None:
    """Where a finding row's quote stands, or ``None`` when not located."""
    if row["quote_page"] is None:
        return None
    return {key: row[column] for key, (column, _) in _LOCATION_COLUMNS.items()}


def get_feedback_target(conn: sqlite3.Connection, kind: str, target_id: int) -> dict | None:
    """What a piece of feedback is about: one finding or exploit plus the run that produced it.

    ``kind`` is ``"finding"`` or ``"exploit"``. The result is self-contained,
    so a record stays readable without the database; ``current`` says whether
    the run is the bill's current one, and ``trace`` names the trace of the
    call (relative to ``PIPELINE_RUNS_DIR``), which holds that call's full input.
    """
    if kind == "finding":
        sql = (
            "SELECT b.id AS bill_id, b.dokumentnummer, f.id AS finding_id, f.category, "
            "f.severity, f.rubric, f.title, f.quote, x.id AS analysis_id, x.prompt_version, x.model, "
            "x.analyzed_at, x.analysis_trace AS trace, x.id IS b.analysis_id AS current "
            "FROM findings f JOIN analyses x ON x.id = f.analysis_id "
            "JOIN bills b ON b.id = f.bill_id WHERE f.id = ?"
        )
    else:
        sql = (
            "SELECT b.id AS bill_id, b.dokumentnummer, e.id AS exploit_id, "
            "e.muster AS category, e.severity, e.titel AS title, e.quote, "
            "x.id AS analysis_id, x.prompt_version, x.model, x.analyzed_at, "
            "x.analysis_trace AS trace, x.id IS b.redteam_analysis_id AS current "
            "FROM exploits e JOIN analyses x ON x.id = e.analysis_id "
            "JOIN bills b ON b.id = e.bill_id WHERE e.id = ?"
        )
    row = conn.execute(sql, (target_id,)).fetchone()
    if row is None:
        return None
    target = {**dict(row), "current": bool(row["current"])}
    if target.get("rubric"):
        target["rubric"] = json.loads(target["rubric"])
    return target


def lektor_runs(conn: sqlite3.Connection) -> list[dict]:
    """Every Lektor run, newest bill first: ``id``, ``bill_id``, ``dokumentnummer``,
    ``analysis_documents`` (parsed), ``analysis_trace`` and ``findings`` (``id``,
    ``quote``, in stored order)."""
    runs = conn.execute(
        "SELECT a.id, a.bill_id, b.dokumentnummer, a.analysis_documents, a.analysis_trace "
        "FROM analyses a "
        "JOIN bills b ON b.id = a.bill_id WHERE a.pass = 'lektor' "
        f"ORDER BY {_NEWEST_FIRST}, a.id DESC"
    ).fetchall()
    result = []
    for run in runs:
        findings = conn.execute(
            "SELECT id, quote FROM findings WHERE analysis_id = ? ORDER BY id", (run["id"],)
        ).fetchall()
        result.append({
            **dict(run),
            "analysis_documents": json.loads(run["analysis_documents"] or "[]"),
            "findings": [dict(f) for f in findings],
        })
    return result


def find_findings(
    conn: sqlite3.Connection,
    bill_id: str,
    finding_id: int | None,
    title: str,
    quote: str | None,
) -> list[dict]:
    """A bill's findings, from any Lektor run, with id ``finding_id`` or exactly ``title`` and ``quote``.

    Newest run first. Each carries ``id``, ``title``, ``quote``, ``location``
    and its run's ``analysis_id``, ``analyzed_at``, ``model``,
    ``prompt_version``, ``analysis_documents`` (parsed) and ``current``.
    """
    location_columns = ", ".join(column for column, _ in _LOCATION_COLUMNS.values())
    rows = conn.execute(
        f"SELECT f.id, f.title, f.quote, {location_columns}, a.id AS analysis_id, "
        "a.analyzed_at, a.model, a.prompt_version, a.analysis_documents, "
        "a.id IS b.analysis_id AS current "
        "FROM findings f JOIN analyses a ON a.id = f.analysis_id JOIN bills b ON b.id = f.bill_id "
        "WHERE f.bill_id = ? AND (f.id IS ? OR (f.title = ? AND f.quote IS ?)) "
        "ORDER BY a.analyzed_at DESC, a.id DESC, f.id",
        (bill_id, finding_id, title, quote),
    ).fetchall()
    return [
        {
            **{key: r[key] for key in ("id", "title", "quote", "analysis_id", "analyzed_at",
                                       "model", "prompt_version")},
            "location": _location(r),
            "analysis_documents": json.loads(r["analysis_documents"] or "[]"),
            "current": bool(r["current"]),
        }
        for r in rows
    ]


def counts(conn: sqlite3.Connection) -> dict:
    """Aggregate bill counts by the current run's risk plus ``unanalysiert`` and ``total``.

    ``verfassung`` counts the bills whose current run has a finding in the
    categories excluded from ``risk``; it overlaps the risk counts.
    """
    result = {"hoch": 0, "mittel": 0, "niedrig": 0, "unanalysiert": 0, "total": 0}
    cats = ", ".join("?" for _ in _NON_RISK_BEARING_CATEGORIES)
    result["verfassung"] = conn.execute(
        "SELECT COUNT(DISTINCT b.id) FROM findings f "
        "JOIN bills b ON b.id = f.bill_id AND f.analysis_id = b.analysis_id "
        f"WHERE f.category IN ({cats})",
        _NON_RISK_BEARING_CATEGORIES,
    ).fetchone()[0]
    for row in conn.execute(
        f"SELECT a.risk, COUNT(*) AS n {_BILL_FROM} GROUP BY a.risk"
    ).fetchall():
        risk, n = row["risk"], row["n"]
        if risk in ("hoch", "mittel", "niedrig"):
            result[risk] = n
        else:
            result["unanalysiert"] += n
        result["total"] += n
    return result


# DIP's Beratungsstand values in procedural order, latest step first. Parallel outcomes
# (consent law vs. objection law, the entry paths) stand side by side.
STATUS_STEPS = (
    "Verkündet",
    "Bundesrat hat zugestimmt",
    "Bundesrat hat Vermittlungsausschuss nicht angerufen",
    "Im Vermittlungsverfahren",
    "Verabschiedet",
    "Beschlussempfehlung liegt vor",
    "Überwiesen",
    "Dem Bundestag zugeleitet - Noch nicht beraten",
    "Noch nicht beraten",
    "1. Durchgang im Bundesrat abgeschlossen",
)
# Procedures that ended without a law.
ENDED_STATUSES = (
    "Abgelehnt",
    "Bundesrat hat Zustimmung versagt",
    "Für erledigt erklärt",
)


def distinct_statuses(conn: sqlite3.Connection) -> tuple[list[str], list[str]]:
    """Return the distinct non-NULL bill statuses as (in process, ended).

    In-process statuses follow ``STATUS_STEPS``; values it does not know follow them
    alphabetically. Ended ones follow ``ENDED_STATUSES``.
    """
    present = {
        r["status"]
        for r in conn.execute("SELECT DISTINCT status FROM bills WHERE status IS NOT NULL")
    }
    steps = [s for s in STATUS_STEPS if s in present]
    ended = [s for s in ENDED_STATUSES if s in present]
    unknown = sorted(present - set(steps) - set(ended))
    return steps + unknown, ended
