"""Batch preparation: links to existing §§, units, grouping, full coverage, window
fit, existing §§ fed and dropped, the coverage check, manifest and diagram."""

from itertools import pairwise

import pytest

from backend.analysis.batched_analysis.batch_preparation import (
    Batch,
    BatchLimits,
    ExistingLawLinks,
    IncompleteCoverage,
    PreparedBatches,
    build_batches,
    committee_alignment,
    prepare_batches,
)
from backend.analysis.batched_analysis.batch_preparation.batch_diagram import (
    describe,
    render,
    short,
)
from backend.analysis.batched_analysis.batch_preparation.batch_manifest import (
    manifest,
    summary_line,
)
from backend.analysis.batched_analysis.batch_preparation.batches.existing_sections import (
    section_chars,
    touched,
)
from backend.analysis.batched_analysis.batch_preparation.coverage_check import (
    total_chars,
    uncovered,
)
from backend.analysis.batched_analysis.document_parsing import Span, get_parser
from tests import batched_fixtures as fx
from tests.test_batched_parsing import MASSGABEN, NEW_LAW, SYNOPSIS_BERICHT, SYNOPSIS_WITH_INSERTIONS


def _prepare(batch_chars=1_000_000, window=None, draft=None, bempfs=None, existing=None,
             section_chars_limit=12_000) -> PreparedBatches:
    draft = draft or fx.draft()
    bempfs = [fx.bempf()] if bempfs is None else bempfs
    existing = fx.existing() if existing is None else existing
    return prepare_batches(draft, bempfs, existing, BatchLimits(batch_chars, window, section_chars_limit))


def _no_gap(prepared: PreparedBatches) -> None:
    assert uncovered(prepared.documents, prepared.batches) == {d.id: [] for d in prepared.documents}


# --- links to existing §§ -----------------------------------------------------------


def test_citations_resolve_to_entries_and_existing_sections():
    links = ExistingLawLinks(fx.draft(), fx.existing())
    targets = {(src, c.text): t for c, src, t in links.citations}
    # § 2 in Artikel 1 of the amending law: the existing § 2
    assert targets[("E/art1/nr1", "§ 2 Absatz 1")].law == "bspg/__2"
    # the new § 3a cites "Absatz 1": its own Absatz 1
    assert targets[("E/art1/nr2/§3a/abs2", "Absatz 1")].node == "E/art1/nr2/§3a/abs1"
    # an unretrieved law stays unresolved, with the reason
    assert "nicht abgerufen" in targets[("E/art1/nr2/§3a/abs2", "§ 7 des Musterverordnungsgesetzes")].note


def test_belege_are_located_in_the_draft():
    links = ExistingLawLinks(fx.draft(), fx.existing())
    assert any(k.rolle == "geaendert" and k.entry == "E/art1/nr1" and k.quelle == "abruf"
               for k in links.links["bspg/__2"])
    assert links.links["bspg/__3"][0].entry == "E/art1/nr2"
    assert links.cited([(0, len(fx.DRAFT))]) == ["bspg/__2", "bspg/__3"]
    nr1 = fx.draft().by_id["E/art1/nr1"]
    assert links.cited([(nr1.start, nr1.end)]) == ["bspg/__2"]


def test_a_law_without_artikel_resolves_its_own_paragraphs():
    from tests.test_batched_parsing import LAW_WITHOUT_ARTIKEL

    links = ExistingLawLinks(fx.draft(LAW_WITHOUT_ARTIKEL), ())
    targets = {(src, c.text): t for c, src, t in links.citations}
    assert targets[("E/§2", "§ 1 Absatz 2")].node == "E/§1/abs2"


def test_an_abbreviation_the_draft_introduces_names_the_law():
    text = fx.DRAFT.replace("Anzeigen nach § 7 des Musterverordnungsgesetzes",
                            "Anzeigen nach § 3 BspG")
    links = ExistingLawLinks(fx.draft(text), fx.existing())
    targets = {(src, c.text): t for c, src, t in links.citations}
    assert targets[("E/art1/nr2/§3a/abs2", "§ 3 BspG")].law == "bspg/__3"
    assert any(k.quelle == "zitat" and k.entry == "E/art1/nr2/§3a/abs2" for k in links.links["bspg/__3"])


# --- committee alignment -------------------------------------------------------------


def test_cuts_anchor_a_short_first_line_with_the_next_one():
    draft = fx.draft()
    art = draft.by_id["E/art1"]
    p3a = draft.by_id["E/art1/nr2/§3a"]  # first line "„§ 3a": too short alone
    # the draft's own Artikel stands in for a synopsis: its lines repeat the draft
    cuts = committee_alignment.cuts(draft, draft, art, [draft.by_id["E/art1/nr1"], p3a], art)
    assert cuts[1] is not None and cuts[1][0] == p3a.start


def test_cuts_anchor_at_the_occurrence_nearest_the_pieces_share():
    """A piece's first line listed earlier in the synopsis entry (an
    Inhaltsübersicht naming each § with its title) is not taken for the piece."""
    draft = fx.draft()
    art = draft.by_id["E/art1"]
    p3a = draft.by_id["E/art1/nr2/§3a"]
    text = fx.DRAFT.replace("Das Beispielgesetz vom 1. Januar 2000",
                            "Inhaltsübersicht\n„§ 3a Meldung\nDas Beispielgesetz vom 1. Januar 2000")
    synopsis_doc = fx.draft(text)
    cuts = committee_alignment.cuts(draft, synopsis_doc, synopsis_doc.by_id["E/art1"],
                                    [draft.by_id["E/art1/nr1"], p3a], art)
    assert cuts[1] is not None and cuts[1][0] == text.index("„§ 3a\nMeldung")


def _bempf_spans(batch: Batch, doc_id: str) -> list[tuple[int, int]]:
    return [(sp.start, sp.end) for sp in batch.spans if sp.doc == doc_id]


def test_without_a_synopsis_the_maßgaben_and_their_bericht_are_read_with_their_artikel():
    prepared = _prepare(window=100_000)
    be = prepared.bempfs[0]
    massgabe, bericht = be.by_id["BE9998/beschluss/art1"], be.by_id["BE9998/bericht/B/art1"]
    art = prepared.batches[0]
    assert art.key == "art1-art2"
    assert Span("BE9998", massgabe.start, massgabe.end, False) in art.spans
    assert Span("BE9998", bericht.start, bericht.end, False) in art.spans
    own = [sp for b in prepared.batches if b.key.startswith("BE9998") for sp in b.spans]
    assert not any(sp.start < n.end and n.start < sp.end for sp in own for n in (massgabe, bericht))
    _no_gap(prepared)


def test_with_a_synopsis_the_maßgaben_stay_with_the_bempf():
    draft = fx.draft()
    be = fx.bempf(SYNOPSIS_WITH_INSERTIONS, "21/3")
    assert committee_alignment.amendments(draft.by_id["E/art1"], [be]) == []
    assert committee_alignment.aligned(be, draft.regelungstext()) == {"BE3/synopse/art1", "BE3/synopse/art2"}


def _synopsis_bericht():
    draft = fx.draft()
    return draft, get_parser().parse_bempf(SYNOPSIS_BERICHT, "21/9", draft)


def test_with_a_synopsis_the_bericht_is_read_with_its_artikel():
    draft, be = _synopsis_bericht()
    prepared = build_batches(draft, [be], (), BatchLimits(1_000_000, 100_000))
    n = be.by_id
    art = prepared.batches[0]
    assert art.key == "art1-art2"
    # committee Artikel 3 explains draft Artikel 2: read with it, as context
    for entry in ("BE9/bericht/B/art1", "BE9/bericht/B/art2"):
        assert Span("BE9", n[entry].start, n[entry].end, False) in art.spans
    own = [b for b in prepared.batches if b.key.startswith("BE9")]
    assert len(own) == 1
    # the inserted Artikel is checked with its Bericht entry beside it; Teil A stays the Bempf's
    assert Span("BE9", n["BE9/synopse/neu1a"].start, n["BE9/synopse/neu1a"].end, True) in own[0].spans
    assert Span("BE9", n["BE9/bericht/B/neu1a"].start, n["BE9/bericht/B/neu1a"].end, False) in own[0].spans
    assert any(sp.focus and sp.start <= n["BE9/bericht/A"].start < sp.end for sp in own[0].spans)
    assert not any(sp.focus and sp.start < n["BE9/bericht/B/art1"].end and n["BE9/bericht/B/art1"].start < sp.end
                   for b in prepared.batches for sp in b.spans if sp.doc == "BE9")
    _no_gap(prepared)


def test_a_split_artikel_reads_the_bericht_entries_of_its_nummern():
    draft, be = _synopsis_bericht()
    prepared = build_batches(draft, [be], (), BatchLimits(400, 950))
    art1 = [b for b in prepared.batches if b.key.startswith("art1")]
    assert [b.key for b in art1] == ["art1_nr1", "art1_nr2"]
    texts = [prepared.texts(b).bempfs[0][1] for b in art1]
    assert "auf 45 Tage verkürzt" in texts[0] and "Die Meldung bleibt" not in texts[0]
    assert "Die Meldung bleibt" in texts[1] and "auf 45 Tage verkürzt" not in texts[1]
    _no_gap(prepared)


def test_a_split_artikel_reads_the_maßgaben_items_of_its_paragraphs():
    """Each piece gets the items naming its §§, of the Maßgabe and of the Bericht."""
    draft = fx.draft(NEW_LAW)
    be = fx.bempf(MASSGABEN, "21/5")
    prepared = build_batches(draft, [be], (), BatchLimits(400, 800))
    batches = {b.key: b for b in prepared.batches}
    n = be.by_id
    # beside each piece, the Inkrafttreten Artikel 2 with its Maßgabe and Bericht entry
    inkrafttreten = [(n["BE5/beschluss/art2"].start, n["BE5/beschluss/art2"].end),
                     (n["BE5/bericht/art2"].start, n["BE5/bericht/art2"].end)]
    assert _bempf_spans(batches["art1_p1"], "BE5") == [
        (n["BE5/beschluss/art1"].start, n["BE5/beschluss/art1/b"].start),
        (n["BE5/bericht/art1"].start, n["BE5/bericht/art1/b"].start)] + inkrafttreten
    assert _bempf_spans(batches["art1_p2"], "BE5") == [
        (n["BE5/beschluss/art1/b"].start, n["BE5/beschluss/art1"].end),
        (n["BE5/bericht/art1/b"].start, n["BE5/bericht/art1"].end)] + inkrafttreten
    assert _bempf_spans(batches["art2"], "BE5") == [
        (n["BE5/beschluss/art2"].start, n["BE5/beschluss/art2"].end),
        (n["BE5/bericht/art2"].start, n["BE5/bericht/art2"].end)]
    _no_gap(prepared)


def test_an_artikel_split_into_nummern_reads_the_maßgaben_items_by_nummer():
    prepared = build_batches(fx.draft(), [fx.bempf()], fx.existing(), BatchLimits(400, 1000))
    art1 = [b for b in prepared.batches if b.key.startswith("art1")]
    texts = [prepared.texts(b).bempfs[0][1] for b in art1]
    assert "In Nummer 1 wird die Angabe" in texts[0] and "Nummer 2 bleibt unverändert" not in texts[0]
    assert "Nummer 2 bleibt unverändert" in texts[1]


# --- batches -------------------------------------------------------------------------


def test_one_batch_per_part_when_everything_fits():
    prepared = _prepare(window=100_000)
    assert [b.key for b in prepared.batches] == ["art1-art2", "E-allgemein1", "BE9998-1"]
    art = prepared.batches[0]
    begr = prepared.draft.by_id["E/begr/B/art1"]
    assert Span("E", begr.start, begr.end, False) in art.spans
    assert art.existing_fed == ["bspg/__2", "bspg/__3"] and not art.existing_dropped
    assert all(b.section_limit == 12_000 for b in prepared.batches)


def test_no_text_is_dropped_even_where_the_structure_is_not_recognised():
    """Begründung under headings that match no draft part, a Bericht Teil B
    starting with prose: still read, beside its part where one explains it."""
    text = NEW_LAW.replace("Zu Artikel 2\nInkrafttreten.\n", "Zu Artikel 2\nInkrafttreten.\nZu Nummer 7\nWaise.\n")
    be = fx.BEMPF.replace("B. Besonderer Teil\n", "B. Besonderer Teil\nSoweit der Ausschuss Änderungen empfiehlt:\n")
    for limit in (1_000_000, 300, 120):
        prepared = _prepare(limit, draft=fx.draft(text), bempfs=[fx.bempf(be, "21/9990")], existing=())
        _no_gap(prepared)
        focus = sorted((sp.doc, sp.start, sp.end) for b in prepared.batches for sp in b.spans if sp.focus)
        assert all(a[0] != b[0] or a[2] <= b[1] for a, b in pairwise(focus)), limit
    prepared = _prepare(draft=fx.draft(text), bempfs=[fx.bempf(be, "21/9990")], existing=())
    orphan = text.index("Zu Nummer 7")
    owner = next(b for b in prepared.batches
                 if any(sp.doc == "E" and sp.start <= orphan < sp.end for sp in b.spans))
    assert any(sp.focus and sp.start == prepared.draft.by_id["E/art2"].start for sp in owner.spans)


def test_no_batch_exceeds_the_window():
    """A long Artikel, a long Begründung and a long committee text: every batch
    with its existing §§ fits the window, and still no text is dropped."""
    filler = "".join(f"Satz {i} der Regelung mit etwas Text, der Platz braucht.\n" for i in range(3000))
    text = fx.DRAFT.replace("Dieses Gesetz tritt am Tag nach der Verkündung in Kraft.\n",
                            "Dieses Gesetz tritt am Tag nach der Verkündung in Kraft.\n" + filler)
    text = text.replace("Die Vorschrift regelt das Inkrafttreten.\n", "Die Vorschrift regelt das Inkrafttreten.\n" + filler)
    be = fx.BEMPF.replace("Die Frist wird angepasst.\n", "Die Frist wird angepasst.\n" + filler)
    window = 50_000
    prepared = _prepare(30_000, window, draft=fx.draft(text), bempfs=[fx.bempf(be)])
    _no_gap(prepared)
    keys = [b.key for b in prepared.batches]
    assert any(".r" in k for k in keys) and any("-rest" in k or "BE" in k for k in keys)
    for b in prepared.batches:
        assert total_chars(b, prepared) <= window, b.key
        texts = prepared.texts(b)
        sent = len(texts.draft) + sum(len(t) for _, t in texts.bempfs)
        assert sent + section_chars(texts.existing, None) <= window, b.key


def test_existing_sections_fill_the_room_the_text_leaves():
    """Every batch's text and the existing §§ it carries fit the window; what it
    touches but cannot carry is listed as dropped, never lost silently."""
    for window in (100_000, 1000, 800, 600):
        prepared = build_batches(fx.draft(), [fx.bempf()], fx.existing(), BatchLimits(1_000_000, window))
        for b in prepared.batches:
            assert total_chars(b, prepared) <= window, (window, b.key)
            assert sorted(b.existing_fed + b.existing_dropped) == sorted(touched(prepared.links, b.spans))
    assert not any(b.existing_dropped for b in _prepare(window=100_000).batches)
    assert any(b.existing_dropped for b in
               build_batches(fx.draft(), [fx.bempf()], fx.existing(), BatchLimits(1_000_000, 700)).batches)


def test_a_part_splits_where_its_existing_sections_would_not_fit_beside_it():
    """With a window, the existing §§ a part amends or cites count toward its
    size: an Artikel whose text fits but whose §§ do not is split, and each piece,
    with the heads it is read with, carries the §§ it touches. Without a window it
    stays whole."""
    draft = fx.draft()
    assert draft.by_id["E/art1"].end - draft.by_id["E/art1"].start < 900
    batches = [b for b in build_batches(draft, [], fx.existing(), BatchLimits(400, 900)).batches
               if b.key.startswith("art1")]
    assert [b.key for b in batches] == ["art1_nr1", "art1_nr2"]
    assert all(b.existing_fed for b in batches) and not any(b.existing_dropped for b in batches)
    assert [b.key for b in _prepare(700, bempfs=[]).batches if b.key.startswith("art1")] == ["art1"]


def test_existing_sections_are_clipped_to_the_per_section_limit():
    prepared = _prepare(window=100_000, section_chars_limit=20)
    art = prepared.batches[0]
    texts = prepared.texts(art)
    assert [s.id for s in texts.existing] == ["bspg/__2", "bspg/__3"]
    assert [s.text for s in texts.existing] == [fx.LAW_2[:20], fx.LAW_3[:20]]
    assert prepared.check["existing_truncated"] == ["bspg/__2", "bspg/__3"]


def test_batch_texts_join_spans_per_document():
    prepared = _prepare(window=100_000)
    art = prepared.batches[0]
    texts = prepared.texts(art)
    draft_spans = [sp for sp in art.spans if sp.doc == "E"]
    assert texts.draft == "\n".join(fx.DRAFT[sp.start:sp.end] for sp in draft_spans)
    assert texts.bempfs == [] or texts.bempfs[0][0] == "21/9998"
    bempf_only = prepared.batches[-1]
    t = prepared.texts(bempf_only)
    assert t.draft == "" and t.existing == []
    assert t.bempfs == [("21/9998", "\n".join(fx.BEMPF[sp.start:sp.end] for sp in bempf_only.spans))]


def test_no_existing_sections_without_context():
    prepared = prepare_batches(fx.draft(), [fx.bempf()], None, BatchLimits(1_000_000, 100_000))
    assert prepared.existing == () and not any(b.existing_fed or b.existing_dropped for b in prepared.batches)
    assert prepared.check["ok"] and prepared.check["existing"] == 0


# --- coverage check ------------------------------------------------------------------


def test_a_batch_over_the_window_fails_before_any_call():
    filler = "".join(f"Satz {i} ohne einen einzigen Zeilenumbruch, " for i in range(400)) + "\n"
    text = fx.DRAFT.replace("Dieses Gesetz tritt am Tag nach der Verkündung in Kraft.\n", filler)
    with pytest.raises(IncompleteCoverage) as caught:
        _prepare(500, 900, draft=fx.draft(text), bempfs=[], existing=())
    check = caught.value.prepared.check
    assert not check["ok"] and check["over_window"]
    assert "over window" in str(caught.value)


def test_gaps_and_double_focus_are_found():
    draft = fx.draft()
    n = len(draft.text)
    prepared = PreparedBatches(draft, [], (), BatchLimits(1_000_000, None), ExistingLawLinks(draft, ()),
                               [Batch("a", [Span("E", 0, n // 2 + 10)]), Batch("b", [Span("E", n // 2, n - 50)]),
                                Batch("c", [Span("E", 0, 20, False)])])
    c = prepared.check
    assert c["focus_overlaps"] == {"E": [[n // 2, n // 2 + 10, ["a", "b"]]]}
    assert c["focus_overlap_chars"] == 10
    assert c["uncovered"]["E"][0][1] == n and not c["ok"]
    from backend.analysis.batched_analysis.batch_preparation import coverage_check

    with pytest.raises(IncompleteCoverage):
        coverage_check.ensure(prepared)


# --- manifest and diagram ------------------------------------------------------------


def test_manifest_of_clean_batches_passes_its_check():
    prepared = _prepare(window=100_000)
    m = manifest(prepared, "Titel")
    c = m["check"]
    assert c["ok"] and c["uncovered_chars"] == 0 and c["focus_overlap_chars"] == 0
    assert c["existing_bookkeeping_ok"] and c["existing"] == 2 and not c["existing_never_fed"]
    assert {d["id"] for d in m["documents"]} == {"E", "BE9998"}
    assert m["documents"][0]["entries"][0]["children"] is not None
    assert all(sp["end"] > sp["start"] for b in m["batches"] for sp in b["spans"])
    assert {u["id"]: u["cited_from"] for u in m["existing"]} == {
        "bspg/__2": ["E/art1/nr1", "E/art1/nr2/§3a/abs1"],  # the beleg, and the new § 3a citing § 2
        "bspg/__3": ["E/art1/nr2"]}
    assert (m["batch_chars"], m["window_chars"], m["existing_section_chars"]) == (1_000_000, 100_000, 12_000)
    assert "3 batches, ok" in summary_line(m)


def test_existing_sections_that_fit_nowhere_are_named():
    prepared = build_batches(fx.draft(), [fx.bempf()], fx.existing(), BatchLimits(1_000_000, 700))
    m = manifest(prepared)
    dropped = {sid for b in m["batches"] for sid in b["existing_dropped"]}
    assert dropped
    never = set(m["check"]["existing_never_fed"])
    assert never == {u["id"] for u in m["existing"] if not u["fed_in"]} and never <= {"bspg/__2", "bspg/__3"}
    assert all(set(u["dropped_in"]) | set(u["fed_in"]) for u in m["existing"] if u["id"] in dropped)


def test_render_draws_every_document_and_batch():
    prepared = build_batches(fx.draft(), [fx.bempf()], fx.existing(), BatchLimits(400, 700))
    m = manifest(prepared)
    page = render(m)
    assert page.startswith("<!doctype html>") and page.count("<svg") == len(m["documents"])
    assert all(b["key"] in page for b in m["batches"]) and "bspg/__2" in page
    assert 'class="outline"' in page and page.count('class="card"') == len(m["batches"])


def test_batches_are_described_in_the_reader_s_terms():
    m = manifest(_prepare(window=100_000))
    draft = m["documents"][0]
    art1 = next(n for n in draft["entries"] if n["id"] == "E/art1")
    assert short(art1) == "Art. 1" and short(art1["children"][1]) == "Nr. 2"
    nr1, nr2 = art1["children"][0], art1["children"][1]
    assert describe(draft, [(nr1["start"], nr2["end"])]) == ["Art. 1 › Nr. 1 – Nr. 2"]
    assert describe(draft, [(art1["start"], art1["start"] + 5)]) == ["Art. 1 (Überschrift, 5 Z.)"]


def test_every_other_artikel_reads_the_inkrafttreten_artikel_last():
    draft, be = _synopsis_bericht()
    prepared = build_batches(draft, [be], (), BatchLimits(400, 950))
    n, d = be.by_id, draft.by_id
    shared = [Span("E", d["E/art2"].start, d["E/art2"].end, False),
              Span("BE9", n["BE9/synopse/art2"].start, n["BE9/synopse/art2"].end, False),
              Span("BE9", n["BE9/bericht/B/art2"].start, n["BE9/bericht/B/art2"].end, False)]
    batches = {b.key: b for b in prepared.batches}
    for key in ("art1_nr1", "art1_nr2"):
        spans = batches[key].spans
        at = [spans.index(sp) for sp in shared]
        own = max(i for i, sp in enumerate(spans) if sp.doc == "E" and sp.focus and sp.start < d["E/art2"].start)
        assert at == sorted(at) and at[0] > own
    # the Inkrafttreten Artikel's own batch reads it as its focus, once
    assert Span("E", d["E/art2"].start, d["E/art2"].end, True) in batches["art2"].spans
    assert shared[0] not in batches["art2"].spans
    _no_gap(prepared)


def test_grouped_artikel_read_the_inkrafttreten_artikel_once():
    draft, be = _synopsis_bericht()
    new = draft.text.replace("Artikel 2\nInkrafttreten", "Artikel 2\nÄnderung\nText.\nArtikel 3\nInkrafttreten")
    new = new.replace("Zu Artikel 2 (Inkrafttreten)", "Zu Artikel 2\nÄnderung.\nZu Artikel 3 (Inkrafttreten)")
    three = fx.draft(new)
    prepared = build_batches(three, [], (), BatchLimits(1_000_000, 100_000))
    art3 = three.by_id["E/art3"]
    batch = next(b for b in prepared.batches if b.key.startswith("art1"))
    assert batch.key == "art1-art3"
    assert sum(1 for sp in batch.spans if (sp.start, sp.end) == (art3.start, art3.end)) == 1


def test_a_bundesrat_ziffer_is_read_with_its_artikel_and_the_answer_to_it():
    from tests.test_batched_parsing import WITH_BUNDESRAT
    draft = fx.draft(WITH_BUNDESRAT)
    prepared = build_batches(draft, [], (), BatchLimits(1_000_000, 100_000))
    d = draft.by_id
    batches = {b.key: b for b in prepared.batches}
    art = batches["art1-art2"]
    for entry in ("E/br/z2", "E/gegenaeusserung/z2", "E/br/z3"):
        assert Span("E", d[entry].start, d[entry].end, False) in art.spans
    # who speaks: each document's opening lines before its first Ziffer
    assert Span("E", d["E/br"].start, d["E/br/z1"].start, False) in art.spans
    text = prepared.texts(art).draft
    assert text.index("Stellungnahme des Bundesrates") < text.index("2. Zu Artikel 1 Nummer 2") \
        < text.index("Gegenäußerung der Bundesregierung") < text.index("stimmt dem Vorschlag zu")
    # a Ziffer on the draft as a whole stays with the general parts, never twice as focus
    general = [sp for b in prepared.batches if b.key.startswith("E-allgemein") for sp in b.spans]
    assert any(sp.focus and sp.start <= d["E/br/z1"].start < sp.end for sp in general)
    assert not any(sp.focus and sp.start < d["E/br/z2"].end and d["E/br/z2"].start < sp.end
                   for b in prepared.batches for sp in b.spans)
    _no_gap(prepared)


def test_a_split_artikel_reads_each_ziffer_with_the_piece_it_names():
    from tests.test_batched_parsing import WITH_BUNDESRAT
    draft = fx.draft(WITH_BUNDESRAT)
    prepared = build_batches(draft, [], (), BatchLimits(400, 1200))
    texts = {b.key: prepared.texts(b).draft for b in prepared.batches if b.key.startswith("art1")}
    assert list(texts) == ["art1_nr1", "art1_nr2"]
    assert "2. Zu Artikel 1 Nummer 2" in texts["art1_nr2"] and "2. Zu Artikel 1 Nummer 2" not in texts["art1_nr1"]
    _no_gap(prepared)
