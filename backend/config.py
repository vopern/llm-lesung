"""Configuration and constants for LLM-Lesung.

Loads a `.env` file (if present) via python-dotenv and exposes the settings
the rest of the backend depends on. Every value can be overridden through an
environment variable so deployments never need code changes.
"""

import os

from dotenv import load_dotenv

load_dotenv()

# --- Claude / analysis ------------------------------------------------------
# The analysis runs via the Claude Agent SDK, which authenticates like Claude
# Code: the local `claude login` (subscription) credentials by default, or
# ANTHROPIC_API_KEY / CLAUDE_CODE_OAUTH_TOKEN from the environment if set.
# No key is read here; the SDK's bundled CLI resolves credentials itself.

# Model used by the Lektor; overridable for cheaper/experimental runs.
ANALYSIS_MODEL = os.environ.get("ANALYSIS_MODEL", "claude-sonnet-5-5")

# Reasoning effort of the analysis call (low, medium, high, xhigh, max). Set
# explicitly because the model's default depends on the model and on the CLI.
ANALYSIS_EFFORT = os.environ.get("ANALYSIS_EFFORT", "high")

# Versioned prompt tag stored with every analysis so results stay interpretable
# as the prompt evolves.
PROMPT_VERSION = "v9"

# Model of the rescue call that transcribes a response the schema rejected
# (backend/llm/structured.py). It copies text, and its result is checked
# verbatim against the response, so a cheaper model is safe.
RESCUE_MODEL = os.environ.get("RESCUE_MODEL", "claude-sonnet-5-5")

# --- Red team (docs/REDTEAM.md) ---------------------------------------------
# The adversarial second pass runs its own call with its own prompt, so it
# versions independently: iterating the attack prompt must not invalidate the
# stored Lektor analyses. Defaults to the analysis model.
REDTEAM_MODEL = os.environ.get("REDTEAM_MODEL", ANALYSIS_MODEL)

# Reasoning effort of the red-team call; defaults to the analysis effort.
REDTEAM_EFFORT = os.environ.get("REDTEAM_EFFORT", ANALYSIS_EFFORT)

# Versioned tag of the adversarial prompt, stored with every red-team result.
REDTEAM_PROMPT_VERSION = "v5"

# --- Reviewer (docs/REVIEWER.md) --------------------------------------------
# The sceptic second reading of stored findings: are they correct, and how much
# do they matter. Its own call and prompt version, like the red team; a
# stronger model than the Lektor's by default.
REVIEW_MODEL = os.environ.get("REVIEW_MODEL", "claude-opus-5-5")

# Reasoning effort of the reviewer call.
REVIEW_EFFORT = os.environ.get("REVIEW_EFFORT", "high")

# Versioned tag of the reviewer prompt, written into every review.
REVIEW_PROMPT_VERSION = "v7"

# --- Bestandsrecht selection ------------------------------------------------
# The cheap call that lists the existing §§ a draft amends or cites
# (backend/bestandsrecht/model.py). It reads the draft's Wortlaut only.
BESTANDSRECHT_MODEL = os.environ.get("BESTANDSRECHT_MODEL", "claude-haiku-5-5")

# Reasoning effort of the selection call. Listing what the draft names needs
# little reasoning; higher efforts spend most output tokens on thinking.
BESTANDSRECHT_EFFORT = os.environ.get("BESTANDSRECHT_EFFORT", "low")

# Versioned tag of the selection prompt, written into every selection trace.
BESTANDSRECHT_PROMPT_VERSION = "v3"

# Whether the pipeline feeds the selected §§ after the draft ("on"/"off"). The
# pipeline's --bestandsrecht / --no-bestandsrecht override it. Switching it never
# re-analyzes a bill by itself; --force does.
BESTANDSRECHT_CONTEXT = os.environ.get("BESTANDSRECHT_CONTEXT", "off").lower() == "on"

# --- Lektor pipelines (global, batched) -------------------------------------
# Which pipeline analyzes a bill: auto (by size), global or batched. The
# pipeline's --pipeline overrides it.
LEKTOR_PIPELINE = os.environ.get("LEKTOR_PIPELINE", "auto").lower()

# Whether auto may pick the batched pipeline ("on"/"off"); --batched /
# --no-batched override it. Switching it never re-analyzes a bill by itself.
BATCHED_ANALYSIS = os.environ.get("BATCHED_ANALYSIS", "on").lower() == "on"

# auto batches bills whose draft plus Bempfs exceed this many characters;
# unset: the one-call limit (global_analysis.MAX_INPUT_CHARS).
BATCHED_ABOVE_CHARS = (int(os.environ["BATCHED_ABOVE_CHARS"])
                       if os.environ.get("BATCHED_ABOVE_CHARS") else None)

# Above this many characters auto skips a bill (too_long): the budget bills.
BATCHED_MAX_CHARS = int(os.environ.get("BATCHED_MAX_CHARS", "4000000"))

# The batched pipeline's built-in defaults (also ``BatchedSettings``'s), each
# overridable by the variable below it.
DEFAULT_BATCH_CHARS = 120_000
DEFAULT_BATCH_WINDOW_TOKENS = 200_000
DEFAULT_BATCH_EXISTING_SECTION_CHARS = 12_000
DEFAULT_BATCH_MAX_OUTPUT_TOKENS = 128_000
DEFAULT_BATCH_CONCURRENCY = 4
DEFAULT_DOCUMENT_PARSER = "rule_based"
DEFAULT_COMBINING_MAX_FINDINGS = 10
DEFAULT_COMBINING_MIN_SHARE = 0.55

# Focus text per batch, in characters.
BATCH_CHARS = int(os.environ.get("BATCH_CHARS", DEFAULT_BATCH_CHARS))

# Input window of one batch call, in tokens.
BATCH_WINDOW_TOKENS = int(os.environ.get("BATCH_WINDOW_TOKENS", DEFAULT_BATCH_WINDOW_TOKENS))

# Characters of one existing § in a batch.
BATCH_EXISTING_SECTION_CHARS = int(os.environ.get("BATCH_EXISTING_SECTION_CHARS",
                                                  DEFAULT_BATCH_EXISTING_SECTION_CHARS))

# Output cap of one batch call, thinking included, in tokens.
BATCH_MAX_OUTPUT_TOKENS = int(os.environ.get("BATCH_MAX_OUTPUT_TOKENS",
                                             DEFAULT_BATCH_MAX_OUTPUT_TOKENS))

# Batch calls of one bill at a time (inside PIPELINE_CONCURRENCY bills).
BATCH_CONCURRENCY = int(os.environ.get("BATCH_CONCURRENCY", DEFAULT_BATCH_CONCURRENCY))

# Versioned tag of the batch preparation rules and the combining prompt, written
# into every manifest and batch trace. A bump re-analyzes nothing; --force does.
BATCHED_VERSION = "b10"

# Findings the combining call keeps per bill: the first of its ranking.
COMBINING_MAX_FINDINGS = int(os.environ.get("COMBINING_MAX_FINDINGS",
                                            DEFAULT_COMBINING_MAX_FINDINGS))

# Share of a bill's batch findings the combining call keeps at least, above
# COMBINING_MAX_FINDINGS.
COMBINING_MIN_SHARE = float(os.environ.get("COMBINING_MIN_SHARE", DEFAULT_COMBINING_MIN_SHARE))

# How documents are parsed for the batched pipeline: rule_based.
DOCUMENT_PARSER = os.environ.get("DOCUMENT_PARSER", DEFAULT_DOCUMENT_PARSER)

# How many bills the pipeline analyzes concurrently. All SQLite writes stay on
# the main thread; workers only do network I/O and the Claude call.
PIPELINE_CONCURRENCY = int(os.environ.get("PIPELINE_CONCURRENCY", "10"))

# How often a bill's processing is attempted per run before giving up.
PIPELINE_MAX_ATTEMPTS = int(os.environ.get("PIPELINE_MAX_ATTEMPTS", "2"))

# --- Storage ----------------------------------------------------------------
# Path to the SQLite database file.
DB_PATH = os.environ.get("LLM_LESUNG_DB", "./data/llm-lesung.db")

# Directory for cached Drucksache PDFs (set empty to disable caching).
PDF_CACHE_DIR = os.environ.get("PDF_CACHE_DIR", "./data/pdf-cache")

# gesetze-im-internet.de: its list of laws (``index.json``), the laws' cached
# ``xml.zip`` files (``zips/``) and the selection and paragraph texts frozen per
# bill (``frozen/<21-1853>/``).
GII_DIR = os.environ.get("GII_DIR", "./data/gii")

# One folder per pipeline run, named by its UTC start: ``errors.jsonl`` (failed
# attempts) and ``traces/`` (the message stream of every Claude call).
PIPELINE_RUNS_DIR = os.environ.get("PIPELINE_RUNS_DIR", "./data/pipeline/runs")

# Folder of HTML evaluation reports the website lists and serves; whatever is in
# it is published. In production a symlink to the release `make push-eval` swapped in.
EVAL_PUBLIC_DIR = os.environ.get("EVAL_PUBLIC_DIR", "./data/eval-public")

# Reader feedback on findings and exploits, one JSONL file per month.
FEEDBACK_DIR = os.environ.get("FEEDBACK_DIR", "./data/feedback")

# --- Website ----------------------------------------------------------------
# Operator details, JSON {"name", "address": [lines], "email"}, all optional:
# name + address make the Impressum, email the contact links. Read per request.
OPERATOR_FILE = os.environ.get("OPERATOR_FILE", "./data/operator.json")

# Hand-picked findings for the Fundstücke page, a JSON array of
# {"bill_id", "finding", "headline", "why", "added", "media": [...]}. Read per request.
HIGHLIGHTS_FILE = os.environ.get("HIGHLIGHTS_FILE", "./data/highlights.json")

# --- DIP (Bundestag Dokumentations- und Informationssystem) -----------------
# Public portal API key. Referer-locked (see DIP_HEADERS). Rotates ~yearly;
# re-scrape from https://dip.bundestag.de/dip-config.js if it stops working.
DIP_API_KEY = os.environ.get(
    "DIP_API_KEY", "SbGXhWA.3cpnNdb8rkht7iWpvSgTP8XIG88LoCrGd4"
)

# Base URL for the DIP search API (v1).
DIP_BASE_URL = "https://search.dip.bundestag.de/api/v1"


def dip_headers() -> dict[str, str]:
    """Headers required on EVERY DIP request.

    The public key is referer-locked: without the Referer header the API
    returns 401.
    """
    return {
        "Authorization": f"ApiKey {DIP_API_KEY}",
        "Referer": "https://dip.bundestag.de/",
    }
