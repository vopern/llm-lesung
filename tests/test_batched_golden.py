"""Batches for the synthetic drafts 21/90001–90003 equal the S2c research split
(keys, spans, existing §§ fed and dropped per batch), at its limits, but for the
committee text read beside the Artikel: 21/90003's Maßgabe (its Bempf has no
synopsis) and every Bempf's Bericht entries.

Rebuilt offline from the pinned texts, the frozen Bestandsrecht selection and
the draft's law archive day; skipped where those gitignored files are absent or
the selection would need a model call."""

import hashlib
import json
from pathlib import Path

import pytest
import yaml

from backend.analysis.batched_analysis.batch_preparation import (
    BatchLimits,
    prepare_batches,
)
from backend.analysis.batched_analysis.document_parsing import get_parser

ROOT = Path(__file__).resolve().parents[1]
TEXTS = ROOT / "eval/testset/texts"
FROZEN = ROOT / "data/eval/bestandsrecht"
GOLDEN = json.loads((Path(__file__).parent / "batched_golden.json").read_text(encoding="utf-8"))


def _read(file: str, digest: str) -> str:
    path = TEXTS / file
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        pytest.skip(f"{file}: not fetched or changed")
    return path.read_text(encoding="utf-8")


def _existing(titel: str, text: str, doc: str, day: str, monkeypatch):
    from backend import bestandsrecht
    from eval.testset import archive

    freeze = FROZEN / doc.replace("/", "-")
    if not (freeze / "selection.json").is_file():
        pytest.skip(f"{doc}: no frozen selection")

    def no_call(*args, **kwargs):
        pytest.skip(f"{doc}: the frozen selection's key no longer matches")
    monkeypatch.setattr(bestandsrecht, "select", no_call)
    try:
        archived = archive.load(day, archive.load_manifest())
    except (FileNotFoundError, KeyError) as exc:
        pytest.skip(f"{doc}: archive day {day} not fetched ({exc})")
    context = bestandsrecht.provide(titel, text, freeze_dir=freeze, entries=archived.entries,
                                    load_law=archived.load_law, no_candidate=archive.NOT_IN_ARCHIVE,
                                    freeze_texts=False)
    return context.existing_sections()


@pytest.mark.parametrize("doc", sorted(GOLDEN))
def test_batches_equal_the_research_split(doc, monkeypatch):
    if not TEXTS.is_dir():
        pytest.skip("test-set texts not fetched")
    entry = yaml.safe_load((ROOT / "eval/testset/inputs.yaml").read_text(encoding="utf-8"))[doc]
    text = _read(entry["gesetzentwurf"]["file"], entry["gesetzentwurf"]["sha256"])
    bempfs = [(b["doc"], _read(b["file"], b["sha256"])) for b in entry["beschlussempfehlungen"]]
    existing = _existing(entry["titel"], text, doc, str(entry["gii_archiv"]), monkeypatch)
    parser = get_parser()
    golden = GOLDEN[doc]
    draft = parser.parse_draft(text, doc)
    prepared = prepare_batches(draft, [parser.parse_bempf(t, n, draft) for n, t in bempfs],
                               existing, BatchLimits(*golden["limits"]))
    got = [{"key": b.key, "spans": [[s.doc, s.start, s.end, s.focus] for s in b.spans],
            "existing_fed": b.existing_fed, "existing_dropped": b.existing_dropped}
           for b in prepared.batches]
    assert [b["key"] for b in got] == [b["key"] for b in golden["batches"]]
    for mine, theirs in zip(got, golden["batches"]):
        assert mine == theirs, mine["key"]
