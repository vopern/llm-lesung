"""Locate the quotes of the stored findings — ``python -m backend.locate_quotes``.

The pipeline locates quotes as it analyzes. This CLI does the same for the
findings already stored, of every Lektor run: it reads the documents each run
recorded from the PDF cache, keyed by their ``pdf_hash`` (downloading a missing
one), and updates the findings' locations in place, so their ids stay. No
Claude call, no DIP call, idempotent.
"""

import logging
import sys

from backend import db, pipeline

log = logging.getLogger("llm_lesung.locate_quotes")


def run(conn) -> int:
    """Locate the quotes of every Lektor run's findings; returns an exit code."""
    quoted = located = 0
    for run in db.lektor_runs(conn):
        if not run["findings"] or not run["analysis_documents"]:
            continue
        findings = pipeline.locate_findings(run["findings"], run["analysis_documents"])
        db.update_finding_locations(conn, [(f["id"], f["location"]) for f in findings])
        with_quote = [f for f in findings if f.get("quote")]
        found = sum(1 for f in with_quote if f["location"])
        quoted += len(with_quote)
        located += found
        log.info("[%s] run %d: %d of %d quote(s) located",
                 run["dokumentnummer"], run["id"], found, len(with_quote))
    log.info("Summary: %d of %d quote(s) located", located, quoted)
    return 0


def main() -> int:
    """CLI entry point."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )
    conn = db.connect()
    try:
        db.init_db(conn)
        return run(conn)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
