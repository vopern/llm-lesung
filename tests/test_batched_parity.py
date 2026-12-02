"""The batch messages for the synthetic drafts 21/90001–90003 equal, byte for
byte, the user messages of the S2c research control run, prepared at the
research's window (the current prompt is longer, so ``sizing`` gives less). A batch
carrying the Bempf is left out: its Maßgaben (21/90003, no synopsis) and every
Bericht's entries are now read with the Artikel they change or explain, which
also moves the Artikel batches' bounds; the research read them apart.

Rebuilt offline like ``test_batched_golden``; skipped where the research run's
traces or the gitignored inputs are absent."""

import json

import pytest
import yaml

from backend.analysis.batched_analysis import sizing
from backend.analysis.batched_analysis.batch_preparation import BatchLimits, prepare_batches
from backend.analysis.batched_analysis.document_parsing import get_parser
from backend.analysis.batched_analysis.processing import batch_message
from backend.bill_inputs import BillInputs

from .test_batched_golden import GOLDEN, ROOT, TEXTS, _existing, _read

RESEARCH = (ROOT / "data/agentic/runs/S2c-v7u-lektor-novorblatt-lawsplit-i120k-o64k-"
            "claude-sonnet-5-5-effort-high-w200k-b3000k-beschlussempfehlung-abgerufen/traces")
WINDOW_TOKENS = 200_000
# The Bempf of each draft.
BEMPF = {"21/90001": "BE90101", "21/90002": "BE90102", "21/90003": "BE90103"}


def _research_messages(doc: str) -> dict[str, str]:
    """The research run's batch user messages by batch key."""
    stem = doc.replace("/", "-")
    out = {}
    for path in RESEARCH.glob(f"{stem}.*.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            if entry.get("record") == "request" and entry.get("call") == "main":
                out[path.name[len(stem) + 1:-len(".jsonl")]] = entry["user_message"]
                break
    return out


@pytest.mark.parametrize("doc", sorted(GOLDEN))
def test_batch_messages_equal_the_research_run(doc, monkeypatch):
    if not TEXTS.is_dir() or not RESEARCH.is_dir():
        pytest.skip("test-set texts or research traces absent")
    entry = yaml.safe_load((ROOT / "eval/testset/inputs.yaml").read_text(encoding="utf-8"))[doc]
    text = _read(entry["gesetzentwurf"]["file"], entry["gesetzentwurf"]["sha256"])
    bempfs = tuple((b["doc"], _read(b["file"], b["sha256"])) for b in entry["beschlussempfehlungen"])
    existing = tuple(_existing(entry["titel"], text, doc, str(entry["gii_archiv"]), monkeypatch))
    inputs = BillInputs(entry["titel"], doc, text, bempfs, existing)

    window = GOLDEN[doc]["limits"][1]
    assert sizing.window_chars(inputs, WINDOW_TOKENS) < window

    parser = get_parser()
    draft = parser.parse_draft(text, doc)
    prepared = prepare_batches(draft, [parser.parse_bempf(t, n, draft) for n, t in bempfs], existing,
                               BatchLimits(120_000, window, 12_000))
    research = _research_messages(doc)
    batches = [b for b in prepared.batches if all(sp.doc != BEMPF[doc] for sp in b.spans)]
    assert batches
    for batch in batches:
        assert batch.key in research
        message = batch_message(inputs.titel, doc, prepared.texts(batch))
        assert message == research[batch.key], batch.key
