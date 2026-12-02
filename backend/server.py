"""FastAPI web server for LLM-Lesung (Contract 4).

Serves the JSON API over the SQLite database and, in production, the built
React SPA from ``frontend/dist``. It depends only on ``db.py``, ``feedback.py``
and ``config.py``: the web layer never calls Claude or DIP, it only reads the
database the pipeline produces and lists the HTML evaluation reports placed in
``EVAL_PUBLIC_DIR``, the operator details in ``OPERATOR_FILE`` and the
hand-picked findings in ``HIGHLIGHTS_FILE``. Its one write is reader feedback, appended to files in
``FEEDBACK_DIR`` — never to the database.

Endpoints:
- ``GET /api/bills``      paginated, filterable list of bills, with the overall counts and statuses
- ``GET /api/bills/{id}`` full bill incl. findings, exploits, analyzed and related documents and its runs (404 if unknown); ``?analysis=``/``?redteam=`` pick a run
- ``GET /api/operator``   the operator details for the Impressum and the Datenschutzerklärung (or null)
- ``GET /api/highlights`` the hand-picked findings, each linked to its current match or the earlier analysis holding it
- ``GET /api/eval``       the HTML evaluation reports, with title and modification time
- ``GET /api/eval/reports/{path}``   one of those reports
- ``POST /api/feedback``  a reader's verdict on one finding or exploit
"""

import html
import json
import logging
import os
import re
import sqlite3
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from backend import config, db, feedback

# Directory holding the built frontend (Vite output). Absent in dev.
_FRONTEND_DIST = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "dist"
)

# Fields exposed for each row of the list endpoint (Contract 4).
_LIST_FIELDS = (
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
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Check the database at startup without changing it: the server never
    migrates. A file older than the code is logged; the pipeline CLIs and
    ``make push-db`` run the migrations."""
    conn = db.connect_read_only(config.DB_PATH)
    try:
        if gaps := db.schema_gaps(conn):
            log.error("Database %s lacks %s: run the pipeline or `make push-db` to migrate it",
                      config.DB_PATH, ", ".join(gaps))
    finally:
        conn.close()
    yield


app = FastAPI(title="LLM-Lesung API", lifespan=lifespan)

# CORS for local dev (Vite dev server on a different port).
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8000",
        "http://127.0.0.1:8000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Evaluation reports carry test-set content; keep them out of search indexes and,
# as far as crawlers honour it, out of training corpora.
_NOINDEX_PREFIXES = ("/api/eval", "/evaluation")


@app.middleware("http")
async def noindex_eval(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith(_NOINDEX_PREFIXES):
        response.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return response


def get_conn():
    """Per-request database connection (FastAPI dependency).

    Read-only (``db.connect_read_only``). Reads ``config.DB_PATH`` at call time
    so tests can monkeypatch it.
    """
    conn = db.connect_read_only(config.DB_PATH)
    try:
        yield conn
    finally:
        conn.close()


@app.get("/api/bills")
def api_bills(
    risk: Literal["hoch", "mittel", "niedrig"] | None = None,
    status: str | None = None,
    q: str | None = None,
    verfassung: bool = False,
    page: int = 1,
    page_size: int = 20,
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict:
    """Paginated, filterable list of bills, plus the unfiltered counts and statuses."""
    page = max(1, page)
    page_size = max(1, min(page_size, 100))  # cap page_size at 100
    q = q.strip() if q else None
    rows, total = db.list_bills(
        conn,
        risk=risk,
        status=status,
        q=q or None,
        verfassung=verfassung,
        page=page,
        page_size=page_size,
    )
    items = [{field: row[field] for field in _LIST_FIELDS} for row in rows]
    statuses, ended_statuses = db.distinct_statuses(conn)
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "counts": db.counts(conn),
        "statuses": statuses,
        "ended_statuses": ended_statuses,
    }


@app.get("/api/bills/{bill_id}")
def api_bill(
    bill_id: str,
    analysis: int | None = None,
    redteam: int | None = None,
    conn: sqlite3.Connection = Depends(get_conn),
) -> dict:
    """Full bill with findings, exploits, ``analysis_documents`` and ``related_documents``; 404 if unknown.

    Shows the current run of each pass, or the Lektor run ``analysis`` and the
    red-team run ``redteam`` (404 when not a run of this bill and pass).
    ``current`` names the current runs, ``analyses`` lists every run.
    ``analysis_trace`` and ``redteam_trace`` name files that exist only where
    the passes ran.
    """
    bill = db.get_bill(conn, bill_id, analysis, redteam)
    if bill is None:
        raise HTTPException(status_code=404, detail="Bill not found")
    bill.pop("analysis_trace", None)
    bill.pop("redteam_trace", None)
    bill["current"] = db.current_runs(conn, bill_id)
    bill["analyses"] = db.bill_analyses(conn, bill_id)
    return bill


log = logging.getLogger(__name__)


def _operator() -> dict | None:
    """The operator details from OPERATOR_FILE, or None when absent, empty or malformed."""
    try:
        with open(config.OPERATOR_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("Ignoring unreadable operator file %s: %s", config.OPERATOR_FILE, exc)
        return None
    if not isinstance(raw, dict):
        log.warning("Ignoring operator file %s: not a JSON object", config.OPERATOR_FILE)
        return None

    def text(value) -> str | None:
        return (value.strip() or None) if isinstance(value, str) else None

    address = raw.get("address")
    operator = {
        "name": text(raw.get("name")),
        "address": [line for line in map(text, address) if line]
        if isinstance(address, list) else [],
        "email": text(raw.get("email")),
    }
    return operator if any(operator.values()) else None


# Fetched only by the Impressum and the Datenschutzerklärung, which robots.txt
# keeps crawlers away from, like this endpoint.
@app.get("/api/operator")
def api_operator() -> dict | None:
    """The operator details, or null when none are set."""
    return _operator()


# --- Highlights ---------------------------------------------------------------
# Each entry carries its own copy of the finding and may name the stored one by
# ``finding_id``. It links to the finding in the bill's current analysis (by id,
# else by exactly that title and quote), else names the earlier analysis that
# holds it, else only shows the copy.

_SEVERITIES = ("hoch", "mittel", "niedrig")


def _highlight_media(raw) -> list[dict]:
    media = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url.strip().startswith(("https://", "http://")):
            continue
        entry = {key: item[key].strip() if isinstance(item.get(key), str) else None
                 for key in ("outlet", "title", "date")}
        media.append({"url": url.strip(), **entry})
    return media


def _highlight_finding(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    finding = {key: (raw[key].strip() or None) if isinstance(raw.get(key), str) else None
               for key in ("severity", "category", "title", "quote", "analyzed_at")}
    if not finding["title"]:
        return None
    if finding["severity"] not in _SEVERITIES:
        finding["severity"] = None
    return finding


def _highlights(conn: sqlite3.Connection) -> list[dict]:
    """The entries of HIGHLIGHTS_FILE whose bill is stored, in file order; [] without a usable file."""
    try:
        with open(config.HIGHLIGHTS_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as exc:
        log.warning("Ignoring unreadable highlights file %s: %s", config.HIGHLIGHTS_FILE, exc)
        return []
    if not isinstance(raw, list):
        log.warning("Ignoring highlights file %s: not a JSON array", config.HIGHLIGHTS_FILE)
        return []

    def text(value) -> str | None:
        return (value.strip() or None) if isinstance(value, str) else None

    highlights = []
    for entry in raw:
        if not isinstance(entry, dict):
            log.warning("Ignoring highlight %r: not a JSON object", entry)
            continue
        bill_id, headline = text(entry.get("bill_id")), text(entry.get("headline"))
        finding = _highlight_finding(entry.get("finding"))
        bill = db.get_bill(conn, bill_id) if bill_id and headline and finding else None
        if bill is None:
            log.warning("Ignoring highlight %r: no headline, no finding or unknown bill",
                        entry.get("bill_id"))
            continue
        finding_id, earlier = _highlight_match(conn, bill["id"], entry.get("finding_id"), finding)
        highlights.append({
            "bill_id": bill["id"],
            "dokumentnummer": bill["dokumentnummer"],
            "titel": bill["titel"],
            "risk": bill["risk"],
            "headline": headline,
            "why": text(entry.get("why")),
            "added": text(entry.get("added")),
            "media": _highlight_media(entry.get("media")),
            "finding": finding,
            "finding_id": finding_id,
            "earlier": earlier,
        })
    return highlights


def _highlight_match(
    conn: sqlite3.Connection, bill_id: str, raw_id, finding: dict
) -> tuple[int | None, dict | None]:
    """``(finding_id, earlier)`` for an entry: the current finding it links to, else
    the earlier run holding it (by id, else the newest by title and quote)."""
    wanted = raw_id if isinstance(raw_id, int) and not isinstance(raw_id, bool) else None
    matches = db.find_findings(conn, bill_id, wanted, finding["title"], finding["quote"])
    current = [m for m in matches if m["current"]]
    by_id = [m for m in current if m["id"] == wanted] or current
    if by_id:
        return by_id[0]["id"], None
    earlier = next((m for m in matches if m["id"] == wanted), matches[0] if matches else None)
    if earlier is None:
        return None, None
    location = earlier["location"]
    pdf_url = next(
        (d.get("pdf_url") for d in earlier["analysis_documents"]
         if location and d.get("document_id") == location["document_id"]),
        None,
    )
    return None, {
        "finding_id": earlier["id"],
        **{key: earlier[key] for key in ("analysis_id", "analyzed_at", "model", "prompt_version")},
        "location": location,
        "pdf_url": pdf_url,
    }


@app.get("/api/highlights")
def api_highlights(conn: sqlite3.Connection = Depends(get_conn)) -> list[dict]:
    """The hand-picked findings, each with its bill, the id of the current finding it
    matches (or null) and, failing that, the earlier analysis holding it (or null)."""
    return _highlights(conn)


# --- Reader feedback --------------------------------------------------------


class FeedbackIn(BaseModel):
    kind: Literal["finding", "exploit"]
    id: int
    verdict: Literal["up", "down"]
    text: str = Field(default="", max_length=feedback.MAX_TEXT_CHARS)


@app.post("/api/feedback", status_code=201)
def api_feedback(body: FeedbackIn, conn: sqlite3.Connection = Depends(get_conn)) -> dict:
    """Record a verdict on one finding or exploit, of any run; 404 if unknown.

    The record describes its target from the database, never from the request,
    and holds nothing about the sender.
    """
    target = db.get_feedback_target(conn, body.kind, body.id)
    if target is None:
        raise HTTPException(status_code=404, detail="Finding not found")
    record = {"kind": body.kind, "verdict": body.verdict, "text": body.text.strip(), **target}
    if not feedback.append(record):
        raise HTTPException(status_code=503, detail="Feedback is closed for this month")
    return {"ok": True}


# --- Evaluation reports -----------------------------------------------------
# Whatever HTML sits in EVAL_PUBLIC_DIR is published. Read on every request:
# `make push-eval` swaps the directory underneath.

_TITLE = re.compile(r"<title>(.*?)</title>", re.IGNORECASE | re.DOTALL)


def _eval_base() -> str:
    return os.path.realpath(config.EVAL_PUBLIC_DIR)


def _report_title(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        match = _TITLE.search(f.read(8192))
    return " ".join(html.unescape(match.group(1)).split()) if match else os.path.basename(path)


@app.get("/api/eval")
def api_eval() -> list[dict]:
    """Every HTML report in the evaluation folder, by path."""
    base = _eval_base()
    reports = []
    for root, dirs, files in os.walk(base):
        dirs.sort()
        for name in sorted(files):
            if name.endswith(".html"):
                path = os.path.join(root, name)
                modified = datetime.fromtimestamp(os.path.getmtime(path), timezone.utc)
                reports.append({"path": os.path.relpath(path, base).replace(os.sep, "/"),
                                "title": _report_title(path),
                                "modified": modified.isoformat(timespec="seconds")})
    return reports


@app.get("/api/eval/reports/{path:path}")
def api_eval_report(path: str):
    """One HTML report from the evaluation folder; nothing outside it, nothing but HTML."""
    base = _eval_base()
    candidate = os.path.realpath(os.path.join(base, path))
    if (not candidate.startswith(base + os.sep) or not candidate.endswith(".html")
            or not os.path.isfile(candidate)):
        raise HTTPException(status_code=404, detail="Report not found")
    return FileResponse(candidate, media_type="text/html")


# --- Sitemap ------------------------------------------------------------------
# The tabs plus every analyzed bill; submitted in the search consoles, not
# named in robots.txt, which cannot know the host.

_SITEMAP_PAGES = ("", "fundstuecke", "about")


def _base_url(request: Request) -> str:
    # Behind the tunnel the app is reached over plain HTTP; the client's scheme
    # arrives in X-Forwarded-Proto.
    scheme = request.headers.get("x-forwarded-proto", request.url.scheme)
    return f"{scheme}://{request.url.netloc}"


@app.api_route("/sitemap.xml", methods=["GET", "HEAD"])
def sitemap(request: Request, conn: sqlite3.Connection = Depends(get_conn)) -> Response:
    """The tabs and every analyzed bill, with the date its page last changed."""
    base = _base_url(request)
    entries = [(f"{base}/{page}", None) for page in _SITEMAP_PAGES]
    entries += [(f"{base}/bill/{b['id']}", b["lastmod"]) for b in db.sitemap_bills(conn)]
    urls = [
        f"  <url><loc>{html.escape(loc)}</loc>"
        + (f"<lastmod>{lastmod}</lastmod>" if lastmod else "")
        + "</url>"
        for loc, lastmod in entries
    ]
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "\n".join(urls) + "\n</urlset>\n")
    return Response(body, media_type="application/xml")


# --- Static frontend (production) ------------------------------------------
# Registered AFTER the API routes so /api/* always wins. Without a built
# frontend (dev) every page path is a 404.
_assets_dir = os.path.join(_FRONTEND_DIST, "assets")
if os.path.isdir(_assets_dir):
    app.mount("/assets", StaticFiles(directory=_assets_dir), name="assets")

_SITE = "LLM-Lesung"
_DEFAULT_DESCRIPTION = "Gibt KI nützliche Hinweise auf Fehler in Gesetzentwürfen?"
_HOME_TITLE = f"{_SITE} – KI-Hinweise auf vermeidbare Fehler in Gesetzentwürfen"
_DESCRIPTION_CHARS = 300
# Title and description of the SPA's routes besides /bill/{id}; the title
# matches what the page sets client-side. Other paths get the site's defaults.
_PAGES = {
    "": (None, "LLM-Lesung liest die Gesetzentwürfe des Deutschen Bundestags mit einem "
               "Sprachmodell gegen und sucht nach vermeidbaren Fehlern."),
    "fundstuecke": ("Fundstücke", "Ausgewählte Hinweise der KI auf vermeidbare Fehler in Gesetzentwürfen des Bundestags."),
    "about": ("Über das Projekt", "LLM-Lesung durchsucht Gesetzentwürfe des Deutschen Bundestags mit einem "
               "Sprachmodell nach Unstimmigkeiten – Datenquellen, Methodik und Evaluierung."),
    "evaluation": ("Evaluierung", _DEFAULT_DESCRIPTION),
    "datenschutz": ("Datenschutzerklärung", _DEFAULT_DESCRIPTION),
    "impressum": ("Impressum", _DEFAULT_DESCRIPTION),
}


def _shorten(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit].rsplit(" ", 1)[0] + " …"


def _bill_title_description(head: dict) -> tuple[str, str]:
    title = f"Drs. {head['dokumentnummer']} – {head['titel']}"
    if head["risk"] is None:
        return title, "Noch keine KI-Analyse."
    return title, _shorten(f"KI-Analyse: {head['summary'] or ''}", _DESCRIPTION_CHARS)


def _page_title_description(path: str) -> tuple[str | None, str] | None:
    """Title and description of an SPA page, or None for a bill that does not exist."""
    path = path.rstrip("/")
    bill_id = path.removeprefix("bill/")
    if bill_id == path:
        return _PAGES.get(path, (None, _DEFAULT_DESCRIPTION))
    conn = db.connect_read_only(config.DB_PATH)
    try:
        head = db.get_bill_head(conn, bill_id)
    finally:
        conn.close()
    return _bill_title_description(head) if head is not None else None


def _website_json_ld(url: str) -> str:
    """The site's name for search results, on the home page."""
    data = {"@context": "https://schema.org", "@type": "WebSite", "name": _SITE, "url": url}
    # "</" would end the script element early.
    text = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return f'<script type="application/ld+json">{text}</script>'


def _head_tags(title: str | None, description: str, url: str | None, home: bool = False) -> str:
    full_title = _HOME_TITLE if home else f"{title} · {_SITE}" if title else _SITE
    tags = [
        f"<title>{html.escape(full_title)}</title>",
        f'<meta name="description" content="{html.escape(description)}" />',
        f'<meta property="og:site_name" content="{_SITE}" />',
        '<meta property="og:locale" content="de_DE" />',
        f'<meta property="og:title" content="{html.escape(_HOME_TITLE if home else title or _SITE)}" />',
        f'<meta property="og:description" content="{html.escape(description)}" />',
        '<meta name="twitter:card" content="summary" />',
    ]
    if url:
        tags += [f'<link rel="canonical" href="{html.escape(url)}" />',
                 f'<meta property="og:url" content="{html.escape(url)}" />']
        if home:
            tags.append(_website_json_ld(url))
    return "\n    ".join(tags)


@app.api_route("/{full_path:path}", methods=["GET", "HEAD"])
def spa_fallback(full_path: str, request: Request):
    """Serve a matching static file, else index.html with the page's <head> tags.

    The ``/{full_path:path}`` route is the least specific, so it only runs
    when no /api route and no mounted asset matched. Unknown /api paths
    still 404 rather than leaking the SPA shell; an unknown bill gets the
    shell with status 404, any other path the shell with the site's defaults.
    """
    if full_path.startswith("api/") or full_path == "api":
        raise HTTPException(status_code=404, detail="Not Found")
    candidate = os.path.normpath(os.path.join(_FRONTEND_DIST, full_path))
    # Keep the served path inside the dist directory.
    if (
        full_path
        and candidate.startswith(_FRONTEND_DIST + os.sep)
        and os.path.isfile(candidate)
    ):
        return FileResponse(candidate)
    index_html = os.path.join(_FRONTEND_DIST, "index.html")
    if not os.path.isfile(index_html):
        raise HTTPException(status_code=404, detail="Not Found")
    with open(index_html, encoding="utf-8") as f:
        template = f.read()

    page = _page_title_description(full_path)
    if page is None:
        tags = _head_tags("Seite nicht gefunden", _DEFAULT_DESCRIPTION, None)
        return HTMLResponse(template.replace("<!--head-->", tags), status_code=404)
    url = f"{_base_url(request)}{request.url.path}"
    tags = _head_tags(*page, url, home=full_path.strip("/") == "")
    return HTMLResponse(template.replace("<!--head-->", tags))
