"""The rule-based document parser: entries, pages, citations, explanations, and
the shapes real drafts take (split headings, stray quotes, other Begründung
layouts, laws without Artikel, renumbering committees)."""

import re
from pathlib import Path

import pytest

from backend.analysis.batched_analysis.document_parsing import (
    Node,
    get_parser,
    locate,
    structure_check,
)
from backend.analysis.batched_analysis.document_parsing.rule_based.citations import (
    citations,
)
from backend.analysis.batched_analysis.document_parsing.rule_based import structure
from backend.analysis.batched_analysis.document_parsing.rule_based.pages import (
    pages,
    strip_furniture,
)
from tests import batched_fixtures as fx

TEXTS = Path(__file__).resolve().parents[1] / "eval/testset/texts/synthetic"
PARSER = get_parser("rule_based")


def _ids(text: str) -> dict[str, Node]:
    doc = fx.draft(text)
    fx.check_entries(doc)
    return doc.by_id


def test_unknown_parser_is_refused():
    with pytest.raises(ValueError, match="rule_based"):
        get_parser("llm_based")


def test_fixture_draft_structure():
    doc = fx.draft()
    fx.check_entries(doc)
    assert doc.id == "E" and doc.typ == "gesetzentwurf" and doc.drucksache == "21/9999"
    assert [n.id for n in doc.entries] == ["E/vorblatt", "E/eingang", "E/art1", "E/art2", "E/begr"]
    assert {"E/art1/nr1", "E/art1/nr2", "E/art1/nr2/§3a", "E/art1/nr2/§3a/abs1",
            "E/art1/nr2/§3a/abs2"} <= set(doc.by_id)
    # the quoted list item "(1)" is not an Änderungsbefehl, the "1." inside the Begründung neither
    assert not any(i.startswith("E/art1/nr3") for i in doc.by_id)
    assert {"E/begr/A/I", "E/begr/B/art1/nr1", "E/begr/B/art1/nr2/§3a", "E/begr/B/art2"} <= set(doc.by_id)
    assert {"E/vorblatt/A", "E/vorblatt/B"} <= set(doc.by_id)
    assert [n.id for n in doc.regelungstext()] == ["E/art1", "E/art2"]


def test_fixture_bempf_structure():
    doc = fx.bempf()
    fx.check_entries(doc)
    assert doc.id == "BE9998" and doc.typ == "beschlussempfehlung"
    assert [n.id for n in doc.entries] == ["BE9998/vorblatt", "BE9998/beschluss", "BE9998/bericht"]
    assert {"BE9998/beschluss/art1/nr1", "BE9998/beschluss/art1/nr2",
            "BE9998/bericht/B/art1", "BE9998/vorblatt/D"} <= set(doc.by_id)
    assert doc.explanations == {}  # a Bericht explains the draft: across documents


def test_explanations_map_zu_headings_to_provisions():
    doc = fx.draft()
    assert doc.explanations["E/begr/B/art1/nr1"] == "E/art1/nr1"
    assert doc.explanations["E/begr/B/art1/nr2/§3a"] == "E/art1/nr2/§3a"
    assert doc.explanation_of("E/art1/nr2/§3a").id == "E/begr/B/art1/nr2/§3a"
    assert doc.explanation_of("E/art1/nr2/§3a/abs1") is None  # no "Zu Absatz 1"
    assert doc.explains("E/begr/B/art1/nr1") == "E/art1/nr1"
    assert doc.explains("E/begr/A/I") is None


def test_a_zu_nummer_out_of_order_stays_inside_the_entry_before_it():
    """"Zu Nummer 1" under "Zu Nummer 2", explaining a numbered text Nummer 2
    inserts, is part of Nummer 2's Begründung, not a second Nummer 1."""
    text = fx.DRAFT.replace("Der neue § 3a regelt die Meldung.\n",
                            "Der neue § 3a regelt die Meldung.\nZu Nummer 1\nDie erste Meldeart.\n")
    doc = fx.draft(text)
    fx.check_entries(doc)
    nummern = [c.id for c in doc.by_id["E/begr/B/art1"].children]
    assert nummern == ["E/begr/B/art1/nr1", "E/begr/B/art1/nr2"]
    assert "Die erste Meldeart." in doc.text[doc.by_id["E/begr/B/art1/nr2"].start:
                                             doc.by_id["E/begr/B/art1/nr2"].end]


def test_ascending_keeps_the_longest_rising_run():
    def run(keys):
        return [i for i, _, _ in structure.ascending([(i, key, "") for i, key in enumerate(keys)])]
    # "2" and "9" nested under 5
    assert run(["1", "2", "3", "5", "2", "9", "6", "6a", "7"]) == [0, 1, 2, 3, 6, 7, 8]
    # equal runs (1 3 74 75 / 1 3 4 75): the entry the nested heading sits in wins
    assert run(["1", "3", "74", "4", "75"]) == [0, 1, 2, 4]
    # a nested run from 1 under Nummer 2: the outer 3 and 4 are the ones after it
    assert run(["1", "2", "1", "2", "3", "4", "6", "7", "3", "4", "5", "6"]) == [0, 1, 8, 9, 10, 11]


def test_pages_from_headers():
    p = pages(fx.DRAFT)
    assert p.page(0) == 1
    assert p.page(fx.DRAFT.index("Artikel 1")) == 2
    assert p.page(fx.DRAFT.index("Artikel 2")) == 3
    assert "[Seite 2]" in strip_furniture(fx.DRAFT)


def test_citations_found():
    found = {c.text: c for c in citations(fx.DRAFT)}
    assert found["§ 7 des Musterverordnungsgesetzes"].law == "des Musterverordnungsgesetzes"
    assert found["§ 2 Absatz 1"].absatz == "1" and found["§ 2 Absatz 1"].internal
    assert any(c.text == "Absatz 1" and c.paragraph is None for c in citations(fx.DRAFT))
    assert fx.draft().citations == citations(fx.DRAFT)


def test_locate_quote():
    draft, bempf = fx.draft(), fx.bempf()
    assert draft.locate("die Angabe „30 Tage“ durch die Angabe „60 Tage“") == ("E/art1/nr1", 2)
    assert draft.locate("die Angabe „31 Tage“ durch") is None
    assert locate([draft, bempf], "die Angabe „60 Tage“ durch die Angabe „45 Tage“")[0] == "BE9998"
    # a long quote whose tail is wrong is found by its first 60 characters
    long = "In § 2 Absatz 1 wird die Angabe „30 Tage“ durch die Angabe „60 Tage“ ersetzt, und zwar überall im ganzen Gesetz und in jeder Fassung"
    assert draft.locate(long) == ("E/art1/nr1", 2)
    assert draft.quote_range(long, prefix=False) is None


def test_artikel_headings_split_by_pypdf_or_with_a_footnote_mark():
    text = fx.HEAD + ("Artikel 1*\nÄnderung des A-Gesetzes\nText.\n"
                      "A\nrtikel 2\nÄnderung des B-Gesetzes\nText.\n"
                      "Ar\ntikel 3\nInkrafttreten\nDieses Gesetz tritt in Kraft.\n")
    arts = fx.draft(text).regelungstext()
    assert [a.id for a in arts] == ["E/art1", "E/art2", "E/art3"]
    assert arts[1].label == "Artikel 2 Änderung des B-Gesetzes"


def test_a_stray_opening_quote_does_not_hide_the_following_nummern():
    text = fx.HEAD + """Artikel 1
Das Beispielgesetz wird wie folgt geändert:
1. § 8b wird wie folgt geändert:
„1a. „ das Mutterunternehmen ein Institut ist;
2. das Mutterunternehmen eine Holding ist;“.
2. § 8c Absatz 1 Satz 4 wird durch den folgenden Satz ersetzt:
„Die Bundesanstalt entscheidet.“
3. § 9 wird aufgehoben.
Artikel 2
Inkrafttreten
"""
    by = _ids(text)
    assert {"E/art1/nr1", "E/art1/nr2", "E/art1/nr3"} <= set(by)
    assert "E/art1/nr4" not in by


def test_begruendung_without_teil_headings_of_the_usual_names():
    text = fx.HEAD + """Artikel 1
Änderung des Beispielgesetzes
Text.
Artikel 2
Inkrafttreten
Text.
Begründung
A. Allgemeines
Die Länder wollen das.
Zu Artikel 1
Erläuterung eins.
Zu Artikel 2
Erläuterung zwei.
"""
    by = _ids(text)
    assert {"E/begr/A", "E/begr/B", "E/begr/B/art1", "E/begr/B/art2"} <= set(by)
    assert by["E/begr/B"].start == text.index("Zu Artikel 1")


NEW_LAW = fx.HEAD + """Artikel 1
Gesetz über das Beispielamt
§ 1
Errichtung
(1) Das Amt wird errichtet.
(2) Es hat seinen Sitz in Bonn.
§ 2
Aufgaben
(1) Das Amt nimmt Aufgaben nach § 1 Absatz 1 wahr:
1. Beratung,
2. Prüfung.
(2) Das Nähere regelt eine Verordnung.
Artikel 2
Inkrafttreten
Dieses Gesetz tritt in Kraft.
Begründung
A. Allgemeiner Teil
I. Zielsetzung
Ziel.
B. Besonderer Teil
Zu Artikel 1 (Gesetz über das Beispielamt)
Zu § 1 (Errichtung)
Zu Absatz 1
Errichtung.
Zu Absatz 2
Sitz.
Zu § 2 (Aufgaben)
Zu Absatz 1
Zu Nummer 1
Beratung.
Zu Nummer 2
Prüfung.
Zu § 2 Absatz 2
Verordnung.
Zu Artikel 2
Inkrafttreten.
"""


def test_an_artikel_writing_a_new_law_is_explained_zu_paragraph_first():
    doc = fx.draft(NEW_LAW)
    fx.check_entries(doc)
    by = doc.by_id
    assert [n.id for n in by["E/begr/B/art1"].children] == ["E/begr/B/art1/§1", "E/begr/B/art1/§2"]
    assert {"E/begr/B/art1/§1/abs1", "E/begr/B/art1/§1/abs2", "E/begr/B/art1/§2/abs1"} <= set(by)
    assert doc.explanation_of("E/art1/§2").id == "E/begr/B/art1/§2"
    assert doc.explanation_of("E/art1/§2/abs1").id == "E/begr/B/art1/§2/abs1"


LAW_WITHOUT_ARTIKEL = fx.HEAD + """§ 1
Ziel
(1) Dieses Gesetz regelt das Amt.
(2) Es gilt bundesweit.
§ 2
Inkrafttreten
Die Regelung nach § 1 Absatz 2 tritt in Kraft.
Begründung
A. Allgemeiner Teil
Ziel.
B. Besonderer Teil
Zu § 1
Erläuterung eins.
Zu § 2
Erläuterung zwei.
"""


def test_a_law_without_artikel_has_its_paragraphs_as_parts():
    doc = fx.draft(LAW_WITHOUT_ARTIKEL)
    fx.check_entries(doc)
    assert [n.id for n in doc.regelungstext()] == ["E/§1", "E/§2"]
    assert {"E/§1/abs1", "E/§1/abs2", "E/begr/B/§1", "E/begr/B/§2"} <= set(doc.by_id)
    assert doc.explanation_of("E/§1").id == "E/begr/B/§1"
    assert doc.explanation_of("E/§1/abs2") is None
    assert doc.explains("E/begr/B/§2") == "E/§2"


def test_synopsis_keys_follow_the_draft_numbers_when_the_committee_inserts_an_artikel():
    be = """Beschlussempfehlung und Bericht
Beschlussempfehlung
Der Bundestag wolle beschließen, den Gesetzentwurf in der aus der nachstehenden Zusammenstellung ersichtlichen Fassung anzunehmen.
Zusammenstellung
Entwurf Beschlüsse des Ausschusses
Artikel 1 Artikel 1
Änderung des A-Gesetzes Änderung des A-Gesetzes
Artikel 2
Änderung des C-Gesetzes
Artikel 2 Artikel 3
Inkrafttreten Inkrafttreten
Bericht der Abgeordneten Muster
A. Allgemeiner Teil
I. Überweisung
"""
    doc = PARSER.parse_bempf(be, "21/1")
    fx.check_entries(doc)
    synopse = next(n for n in doc.entries if n.kind == "synopse")
    assert synopse.rough
    assert [c.id for c in synopse.children] == ["BE1/synopse/art1", "BE1/synopse/neu2", "BE1/synopse/art2"]
    assert be[synopse.children[2].start:].startswith("Artikel 2 Artikel 3")


SYNOPSIS_WITH_INSERTIONS = """Beschlussempfehlung und Bericht
Beschlussempfehlung
Der Bundestag wolle beschließen, den Gesetzentwurf in der aus der nachstehenden Zusammenstellung ersichtlichen Fassung anzunehmen.
Zusammenstellung
Entwurf Beschlüsse des Ausschusses
Artikel 1 Artikel 1
Änderung des Beispielgesetzes Änderung des Beispielgesetzes
Artikel 1a
Änderung des C-Gesetzes
Artikel 2 Artikel 3
Inkrafttreten Inkrafttreten
Artikel 4
Änderung des D-Gesetzes
Bericht der Abgeordneten Muster
A. Allgemeiner Teil
I. Überweisung
"""


def _synopsis_keys(doc) -> list[str]:
    return [c.id.rsplit("/", 1)[1] for c in doc.by_id[f"{doc.id}/synopse"].children]


def test_with_the_draft_a_one_column_artikel_the_draft_lacks_is_inserted():
    with_draft = PARSER.parse_bempf(SYNOPSIS_WITH_INSERTIONS, "21/3", fx.draft())
    fx.check_entries(with_draft)
    assert _synopsis_keys(with_draft) == ["art1", "neu1a", "art2", "neu4"]
    # without the draft, an unclaimed number is taken for the draft's
    assert _synopsis_keys(PARSER.parse_bempf(SYNOPSIS_WITH_INSERTIONS, "21/3")) == ["art1", "art1a", "art2", "art4"]


# A Bempf without a synopsis: numbered Maßgaben, one with its verb on the next
# line, an Entschließung beside them, a Bericht explaining them by number.
MASSGABEN = """Beschlussempfehlung und Bericht
des Ausschusses
A. Problem
Beispielamt.
Beschlussempfehlung
Der Bundestag wolle beschließen,
a) den Gesetzentwurf mit folgenden Maßgaben, im Übrigen unverändert anzunehmen:
1. Artikel 1 wird wie folgt geändert:
a) § 1 Absatz 2 wird wie folgt gefasst:
„(2) Es hat seinen Sitz in Berlin.“
b) In § 2 Absatz 1 wird die Angabe „§ 1 Absatz 1“ durch die Angabe „§ 1“ ersetzt.
2. In Artikel 2 wird die Angabe „in Kraft“ durch die
Angabe „am 1. Januar 2027 in Kraft“ ersetzt.
b) folgende Entschließung anzunehmen:
Der Bundestag begrüßt das Amt.
Bericht der Abgeordneten Muster
I. Überweisung
Der Gesetzentwurf wurde überwiesen.
III. Begründung
1. Begründung zum Änderungsantrag
Zu Nummer 1 (Änderungen des Artikels 1 – Gesetz über das Beispielamt)
Zu Buchstabe a (§ 1)
Der Sitz wird verlegt.
Zu Buchstabe b (§ 2)
Redaktionell.
Zu Nummer 2
Das Inkrafttreten wird festgelegt.
2. Begründung der Fraktionen im Ausschuss:
Die Fraktion begrüßt das Amt.
"""


def test_maßgaben_and_their_bericht_entries_are_keyed_by_the_artikel_they_change():
    doc = PARSER.parse_bempf(MASSGABEN, "21/5", fx.draft(NEW_LAW))
    fx.check_entries(doc)
    kids = lambda node_id: [c.id.rsplit("/", 1)[1] for c in doc.by_id[node_id].children]  # noqa: E731
    assert kids("BE5/beschluss") == ["art1", "art2", "weitere"]
    assert kids("BE5/beschluss/art1") == ["a", "b"]
    assert doc.by_id["BE5/beschluss/weitere"].label == "b) folgende Entschließung anzunehmen:"
    # "Zu Nummer 2" names no Artikel: Maßgabe 2 changes Artikel 2
    assert kids("BE5/bericht") == ["art1", "art2", "weitere"]
    assert kids("BE5/bericht/art1") == ["a", "b"]
    assert MASSGABEN[doc.by_id["BE5/bericht/weitere"].start:].startswith("2. Begründung der Fraktionen")


BERICHT_HEAD = """Beschlussempfehlung und Bericht
Beschlussempfehlung
Der Bundestag wolle beschließen, den Gesetzentwurf in der aus der nachstehenden Zusammenstellung ersichtlichen Fassung anzunehmen.
Zusammenstellung
Entwurf Beschlüsse des Ausschusses
Artikel 1 Artikel 1
Bericht der Abgeordneten Muster
A. Allgemeiner Teil
I. Überweisung
Überwiesen.
II. Beratungsverlauf
Abgelehnt wurde der Änderungsantrag:
I. In Artikel 1 wird § 2 gestrichen.
II. Artikel 2 wird aufgehoben.
III. Abstimmung
Angenommen.
B. Besonderer Teil
"""


def _kids(doc, node_id: str) -> list[str]:
    return [c.id.rsplit("/", 1)[1] for c in doc.by_id[node_id].children]


def test_a_bericht_explains_a_new_law_by_its_paragraphs_and_anlagen():
    be = BERICHT_HEAD + """Zu Artikel 1 (Gesetz über das Beispielamt)
Zu § 1 (Errichtung)
Klargestellt.
Zu § 2 (Aufgaben)
Zu Nummer 3
Ergänzt.
Zu Nummer 4
Ergänzt.
Zu § 5 Absatz 1
Redaktionell.
Zu § 5 Absatz 2
Redaktionell.
Zu Anlage 1 (Methodik)
Zu Nummer 2.1
Berichtigt.
Zu Artikel 2 (Inkrafttreten)
Verschoben.
"""
    doc = PARSER.parse_bempf(be, "21/7", fx.draft(NEW_LAW))
    fx.check_entries(doc)
    # the draft's Artikel 1 writes a new law: "Zu Nummer" inside "Zu § 2" heads nothing
    assert _kids(doc, "BE7/bericht/B") == ["art1", "art2"]
    assert _kids(doc, "BE7/bericht/B/art1") == ["§1", "§2", "§5", "anlage1"]
    # without the draft, the Nummern of § 2 head the Artikel as before
    assert _kids(PARSER.parse_bempf(be, "21/7"), "BE7/bericht/B/art1") == ["nr3", "nr4"]


def test_a_bericht_heads_zu_artikel_nummer_as_parts_of_one_artikel():
    be = BERICHT_HEAD + """Zu Artikel 1 Nummer 1 (§ 2 BspG)
Redaktionell.
Zu Artikel 1 Nummer 3 Buchstabe b (§ 4 BspG)
Zu Buchstabe b
Ergänzt.
Zu Artikel 2 § 3a – neu –
Eingefügt.
Zu Artikel 3 (Inkrafttreten)
Zu Absatz 1
Unverändert.
Zu Absatz 2
Später treten in Kraft:
Zu Artikel 1 Nummer 3
Die Prüfung braucht Vorlauf.
Zu Artikel 2 § 3a
Ebenso.
"""
    doc = PARSER.parse_bempf(be, "21/8", fx.draft())
    fx.check_entries(doc)
    assert _kids(doc, "BE8/bericht/A") == ["I", "II", "III"]  # the Änderungsantrag's I. and II. are quoted
    assert _kids(doc, "BE8/bericht/B") == ["art1", "art2", "art3"]
    assert _kids(doc, "BE8/bericht/B/art1") == ["nr1", "nr3"]
    assert _kids(doc, "BE8/bericht/B/art1/nr3") == ["b"]
    assert _kids(doc, "BE8/bericht/B/art2") == ["§3a"]
    # an Artikel already explained, named again inside the Inkrafttreten: part of it
    assert _kids(doc, "BE8/bericht/B/art3") == ["abs1", "abs2"]
    assert be[doc.by_id["BE8/bericht/B/art3/abs2"].start:].rstrip().endswith("Ebenso.")


# A synopsis that inserts Artikel 1a and renumbers draft Artikel 2 as 3; its
# Bericht names Artikel as the committee numbers them.
SYNOPSIS_BERICHT = """Beschlussempfehlung und Bericht
Beschlussempfehlung
Der Bundestag wolle beschließen, den Gesetzentwurf in der aus der nachstehenden Zusammenstellung ersichtlichen Fassung anzunehmen.
Zusammenstellung
Entwurf Beschlüsse des Ausschusses
Artikel 1 Artikel 1
Änderung des Beispielgesetzes Änderung des Beispielgesetzes
1. In § 2 Absatz 1 wird die Angabe „30 Tage“ durch die Angabe „60 Tage“ ersetzt. 1. In § 2 Absatz 1 wird die Angabe „30 Tage“ durch die Angabe „45 Tage“ ersetzt.
2. Nach § 3 wird der folgende § 3a eingefügt: 2. unverändert
Artikel 1a
Änderung des C-Gesetzes
In § 1 des C-Gesetzes wird die Angabe „Amt“ durch die Angabe „Bundesamt“ ersetzt.
Artikel 2 Artikel 3
Inkrafttreten Inkrafttreten
Bericht der Abgeordneten Muster
A. Allgemeiner Teil
I. Überweisung
Der Gesetzentwurf wurde überwiesen.
B. Besonderer Teil
Zu Artikel 1 (Beispielgesetz)
Zu Nummer 1
Die Frist wird auf 45 Tage verkürzt, wie die Sachverständigen empfahlen.
Zu Nummer 2
Die Meldung bleibt unverändert.
Zu Artikel 1a – neu – (C-Gesetz)
Das C-Gesetz wird an die neue Behördenbezeichnung angepasst.
Zu Artikel 3 (Inkrafttreten)
Redaktionelle Folgeänderung.
"""


def test_a_bericht_s_artikel_take_the_synopsis_keys():
    doc = PARSER.parse_bempf(SYNOPSIS_BERICHT, "21/9", fx.draft())
    fx.check_entries(doc)
    assert _synopsis_keys(doc) == ["art1", "neu1a", "art2"]
    # committee Artikel 3 is draft Artikel 2; the inserted Artikel 1a keeps its own key
    assert _kids(doc, "BE9/bericht/B") == ["art1", "neu1a", "art2"]
    assert _kids(doc, "BE9/bericht/B/art1") == ["nr1", "nr2"]
    assert doc.by_id["BE9/bericht/B/art2"].label.startswith("Zu Artikel 3")


def test_a_bericht_marking_the_draft_s_number_keeps_it():
    be = SYNOPSIS_BERICHT.replace("Zu Artikel 3 (Inkrafttreten)", "Zu Artikel 2 a. F. (Inkrafttreten)")
    doc = PARSER.parse_bempf(be, "21/9", fx.draft())
    assert _kids(doc, "BE9/bericht/B") == ["art1", "neu1a", "art2"]


def test_maßgabe_items_run_past_z_without_taking_a_sub_item_for_one():
    items = ("\n".join(f"{c}) § {i} wird aufgehoben." for i, c in enumerate("bcdefghijklmnopqrstuvwxyz", 2))
             + "\naa) § 27 wird aufgehoben.\n")
    be = ("Beschlussempfehlung\nDer Bundestag wolle beschließen:\n1. Artikel 1 wird wie folgt geändert:\n"
          "a) § 1 wird wie folgt geändert:\naa) Absatz 1 wird aufgehoben.\nbb) Absatz 2 wird aufgehoben.\n"
          + items + "Bericht der Abgeordneten Muster\n")
    doc = PARSER.parse_bempf(be, "21/6")
    fx.check_entries(doc)
    keys = [c.id.rsplit("/", 1)[1] for c in doc.by_id["BE6/beschluss/art1"].children]
    assert keys == list("abcdefghijklmnopqrstuvwxyz") + ["aa"]
    assert doc.by_id["BE6/beschluss/art1/aa"].label == "aa) § 27 wird aufgehoben."


VERTRAGSGESETZ = fx.HEAD + """Artikel 1
Dem in Berlin am 1. Januar 2026 unterzeichneten Abkommen wird zugestimmt.
Artikel 2
Inkrafttreten
Dieses Gesetz tritt am Tag nach der Verkündung in Kraft.
Begründung zum Vertragsgesetz
Zu Artikel 1
Auf das Abkommen ist Artikel 59 Absatz 2 Satz 1 des Grundgesetzes anzuwenden.
Zu Artikel 2
Die Bestimmung regelt das Inkrafttreten.
Abkommen zwischen der Bundesrepublik Deutschland und der Republik Muster
Artikel 1
Zweck
Die Vertragsparteien arbeiten zusammen.
Artikel 2
Begriffe
Im Sinne dieses Abkommens bedeutet der Ausdruck Behörde jede Stelle.
Artikel 3
Inkrafttreten
Das Abkommen tritt mit dem Austausch der Noten in Kraft.
Denkschrift
A. Allgemeines
Das Abkommen ordnet die Zusammenarbeit.
B. Besonderer Teil
Zu Artikel 1
Der Zweck wird bestimmt.
Zu Artikel 2
Die Begriffe werden bestimmt.
Zu Artikel 3
Das Inkrafttreten wird geregelt.
"""


def test_a_vertragsgesetz_ends_its_regelungstext_at_its_begruendung():
    doc = fx.draft(VERTRAGSGESETZ)
    fx.check_entries(doc)
    assert [n.id for n in doc.regelungstext()] == ["E/art1", "E/art2"]
    teil_b = doc.by_id["E/begr/B"]
    assert VERTRAGSGESETZ[teil_b.start:].startswith("Zu Artikel 1\nAuf das Abkommen")
    # the Denkschrift's "Zu Artikel" headings follow as repeats, never as the draft's
    assert [c.id.rsplit("/", 1)[1] for c in teil_b.children] == ["art1", "art2", "art1~2", "art2~2", "art3"]
    assert doc.explanation_of("E/art1").id == "E/begr/B/art1"


TREATY_HEAD = """\
Deutscher Bundestag Drucksache 21/9996
Gesetzentwurf
Entwurf eines Gesetzes zu dem Fortgeschrittenen Abkommen vom 1. Januar 2026
zwischen der Bundesrepublik Deutschland und der Republik Muster
A. Problem und Ziel
Ziel.
Entwurf eines Gesetzes zu dem Fortgeschrittenen Abkommen vom 1. Januar 2026
Der Bundestag hat das folgende Gesetz beschlossen:
"""

TREATY_LAW = TREATY_HEAD + """Artikel 1
Dem in Berlin am 1. Januar 2026 unterzeichneten Abkommen wird zugestimmt.
Artikel 2
Inkrafttreten
Dieses Gesetz tritt am Tag nach der Verkündung in Kraft.
Begründung zum Vertragsgesetz
Zu Artikel 1
Auf das Abkommen ist Artikel 59 Absatz 2 Satz 1 des Grundgesetzes anzuwenden. Es betrifft das
Abkommen vom 1. Januar 2026 in allen Teilen.
Zu Artikel 2
Die Bestimmung regelt das Inkrafttreten.
Schlussbemerkung
Kosten entstehen nicht.
Deutscher Bundestag – 21. Wahlperiode Drucksache 21/9996
– 7 –
Fortgeschrittenes Abkommen
zwischen der Bundesrepublik Deutschland und der Republik Muster
Präambel
Die Vertragsparteien –
Kapitel 1
Allgemeines
Artikel 1.1
Zweck
Die Vertragsparteien arbeiten zusammen.
Artikel 1.2
Begriffe
Im Sinne dieses Abkommens bedeutet der Ausdruck Behörde jede Stelle.
Kapitel 2
Schlussbestimmungen
Artikel 2.1
Inkrafttreten
Das Abkommen tritt mit dem Austausch der Noten in Kraft.
Denkschrift
A. Allgemeines
Das Abkommen ordnet die Zusammenarbeit.
B. Besonderer Teil
Zu Artikel 1.1
Der Zweck wird bestimmt.
"""


def test_a_vertragsgesetz_reads_its_treaty_and_denkschrift_apart():
    doc = fx.draft(TREATY_LAW)
    fx.check_entries(doc)
    ids = doc.by_id
    assert [n.id for n in doc.entries if n.kind != "artikel"][-3:] == ["E/begr", "E/vertrag", "E/denkschrift"]
    assert TREATY_LAW[ids["E/vertrag"].start:].startswith("Fortgeschrittenes Abkommen\nzwischen")
    assert TREATY_LAW[ids["E/denkschrift"].start:].startswith("Denkschrift")
    # the Begründung's own "Zu Artikel" entries, the wrapped "Abkommen vom" line inside them
    assert [c.id for c in ids["E/begr/B"].children] == ["E/begr/B/art1", "E/begr/B/art2"]
    assert doc.explanation_of("E/art2").id == "E/begr/B/art2"
    assert [c.id for c in ids["E/vertrag"].children] == ["E/vertrag/kap1", "E/vertrag/kap2"]
    assert [c.id for c in ids["E/vertrag/kap1"].children] == ["E/vertrag/kap1/art1.1", "E/vertrag/kap1/art1.2"]
    assert structure_check(doc)["ok"]


def test_a_treaty_title_without_page_furniture_starts_with_the_treaty_word():
    text = re.sub(r"Deutscher Bundestag – 21\. Wahlperiode Drucksache 21/9996\n– 7 –\n"
                  r"Fortgeschrittenes Abkommen\n", "Abkommen\n", TREATY_LAW)
    doc = fx.draft(text)
    assert text[doc.by_id["E/vertrag"].start:].startswith("Abkommen\nzwischen")
    assert structure_check(doc)["ok"]


def test_the_structure_check_fails_a_treaty_read_as_begruendung():
    check = structure_check(fx.draft(VERTRAGSGESETZ))
    assert not check["ok"] and check["treaty_in_begruendung"]
    assert check["reason"] == "Vertragsgesetz: treaty and Denkschrift parsed as Begründung"


def test_the_structure_check_passes_a_denkschrift_outside_the_begruendung():
    text = VERTRAGSGESETZ.replace("Abkommen zwischen", "Anlage 1\nAbkommen zwischen")
    doc = fx.draft(text)
    assert not any(n.kind == "begruendung" and n.start <= text.index("Denkschrift") < n.end
                   for n in doc.entries)
    assert structure_check(doc)["ok"]


NKR = "Anlage 2\nStellungnahme des Nationalen Normenkontrollrates\nDer NKR hat keine Einwände.\n"


@pytest.mark.parametrize("teil_a", [
    # a cost-table cell pypdf breaks into lines
    "65 Art. 1 Nr. 2 § \nAnlage 1 \nNr. 14.7 \nBspG \nB 0 0 0,00\n",
    # a heading-like line before Teil B
    "Anlage 1\nÜbersicht der Fallzahlen\n",
])
def test_an_anlage_line_in_teil_a_does_not_end_the_begruendung(teil_a):
    text = fx.DRAFT.replace("B. Besonderer Teil", teil_a + "B. Besonderer Teil") + NKR
    ids = _ids(text)
    assert [k for k in ids if k.count("/") == 1 and ids[k].kind == "anlage"] == ["E/nkr"]
    assert text[ids["E/nkr"].start:].startswith("Anlage 2\nStellungnahme")
    assert ids["E/begr"].end == ids["E/nkr"].start
    assert "E/begr/B/art2" in ids and structure_check(fx.draft(text))["ok"]


def test_the_structure_check_fails_a_begruendung_ending_before_its_teil_b():
    doc = fx.draft()
    begr = doc.by_id["E/begr"]
    cut = fx.DRAFT.index("B. Besonderer Teil")
    doc.entries = [n for n in doc.entries if n.kind != "begruendung"] + [
        Node("E/begr", "Begründung", "begruendung", begr.start, cut),
        Node("E/anlage1", "Anlage 1: Nr. 14.7", "anlage", cut, begr.end)]
    check = structure_check(doc)
    assert not check["ok"] and check["teil_b_in"] == "E/anlage1"
    assert check["reason"] == "Begründung ends before its Teil B, which lies in E/anlage1"


def test_the_structure_check_passes_a_whole_draft():
    assert structure_check(fx.draft()) == {"ok": True, "reason": None, "artikel": 2,
                                           "begruendung": True, "lost_after": None,
                                           "treaty_in_begruendung": False, "teil_b_in": None}


def test_the_structure_check_names_a_run_the_begruendung_continues():
    broken = fx.DRAFT.replace("Artikel 2\nInkrafttreten", "Arti\nkel 2\nInkrafttreten")
    check = structure_check(fx.draft(broken))
    assert not check["ok"] and check["lost_after"] == "1" and check["artikel"] == 1
    assert check["reason"] == "Artikel run stops after Artikel 1, the Begründung explains Artikel 2"


def test_the_structure_check_needs_regelungstext_and_begruendung():
    without_begruendung = fx.DRAFT[:fx.DRAFT.index("Begründung\n")]
    assert structure_check(fx.draft(without_begruendung))["reason"] == "no Begründung"
    assert structure_check(fx.draft("Kein Gesetzentwurf.\n"))["reason"] == "no Regelungstext"


@pytest.mark.parametrize("text", ["Kein Gesetzentwurf.\n", "Artikel 1\nText ohne Gliederung"])
def test_any_text_parses_into_entries_covering_it(text):
    fx.check_entries(PARSER.parse_draft(text))
    fx.check_entries(PARSER.parse_bempf(text, "21/2"))


# --- the pinned synthetic texts (gitignored; recreated by make eval-fetch) ----------

DRAFTS = {"21-90001": 21, "21-90002": 8, "21-90003": 6}
BEMPFS = {"21-90101": (21, 8), "21-90102": (10, 8), "21-90103": (0, 0)}


@pytest.mark.skipif(not TEXTS.is_dir(), reason="synthetic texts not fetched")
@pytest.mark.parametrize("name,artikel", DRAFTS.items())
def test_synthetic_drafts(name, artikel):
    text = (TEXTS / f"{name}.txt").read_text(encoding="utf-8")
    doc = PARSER.parse_draft(text, name.replace("-", "/"))
    fx.check_entries(doc)
    assert [n.id for n in doc.regelungstext()] == [f"E/art{i}" for i in range(1, artikel + 1)]
    assert len(doc.by_id["E/begr/B"].children) == artikel  # every "Zu Artikel"
    assert all(f"E/begr/B/art{i}" in doc.explanations for i in range(1, artikel + 1))


@pytest.mark.skipif(not TEXTS.is_dir(), reason="synthetic texts not fetched")
@pytest.mark.parametrize("name,counts", BEMPFS.items())
def test_synthetic_bempfs(name, counts):
    text = (TEXTS / "beschlussempfehlung" / f"{name}.txt").read_text(encoding="utf-8")
    doc = PARSER.parse_bempf(text, name.replace("-", "/"))
    fx.check_entries(doc)
    synopse, zu_artikel = counts
    assert doc.id == "BE" + name[3:]
    assert (len(doc.by_id[f"{doc.id}/synopse"].children) == synopse if synopse
            else f"{doc.id}/synopse" not in doc.by_id)
    assert len(doc.by_id[f"{doc.id}/bericht/B"].children) == zu_artikel


def test_a_quote_under_the_minimum_is_not_located():
    draft = fx.draft()
    assert draft.locate("Artikel 1") is None
    assert locate([draft], "Artikel 1") is None


def test_a_quote_is_located_in_the_spans_it_was_written_on_first():
    from backend.analysis.batched_analysis.document_parsing import Span
    draft = fx.draft()
    quote = "die Angabe „30 Tage“ durch die Angabe"
    assert locate([draft], quote)[1] == "E/art1/nr1"
    be = PARSER.parse_bempf(SYNOPSIS_BERICHT, "21/9", draft)
    synopse = be.by_id["BE9/synopse/art1"]
    # the synopsis repeats the draft's sentence: the batch that read it there finds it there
    within = [Span("BE9", synopse.start, synopse.end, False)]
    assert locate([draft, be], quote)[0] == "E"
    assert locate([draft, be], quote, within)[:2] == ("BE9", "BE9/synopse/art1")


def test_the_eu_acts_listed_after_the_last_artikel_are_an_entry_of_their_own():
    listed = fx.DRAFT.replace(
        "Dieses Gesetz tritt am Tag nach der Verkündung in Kraft.\n",
        "Dieses Gesetz tritt am Tag nach der Verkündung in Kraft.\nEU-Rechtsakte:\n"
        "1. Richtlinie (EU) 2024/1 des Europäischen Parlaments und des Rates vom 1. Januar 2024\n"
        "2. Verordnung (EU) 2024/2 des Europäischen Parlaments und des Rates vom 2. Januar 2024\n")
    doc = fx.draft(listed)
    fx.check_entries(doc)
    assert [n.id for n in doc.entries] == ["E/vorblatt", "E/eingang", "E/art1", "E/art2", "E/eu_rechtsakte", "E/begr"]
    assert listed[doc.by_id["E/art2"].start:doc.by_id["E/art2"].end].rstrip().endswith("in Kraft.")
    assert [n.id for n in doc.regelungstext()] == ["E/art1", "E/art2"]


# The draft with the Bundesrat's statement and the Gegenäußerung after its Begründung.
WITH_BUNDESRAT = fx.DRAFT + """Anlage 2
Stellungnahme des Bundesrates
Der Bundesrat hat in seiner 1000. Sitzung beschlossen, wie folgt Stellung zu nehmen:
1. Zum Gesetzentwurf allgemein
Der Bundesrat begrüßt den Entwurf.
2. Zu Artikel 1 Nummer 2 (§ 3a BspG)
In § 3a Absatz 1 ist die Angabe „§ 2 Absatz 1“ durch die Angabe „§ 2“ zu ersetzen.
Begründung:
Zu Artikel 1 Nummer 2: der Verweis ist zu eng.
3. Artikel 2 (Inkrafttreten)
Das Gesetz soll später in Kraft treten.
Anlage 3
Gegenäußerung der Bundesregierung
Die Bundesregierung äußert sich zu der Stellungnahme des Bundesrates wie folgt:
Zu Nummer 1 (Zum Gesetzentwurf allgemein)
Die Bundesregierung nimmt die Stellungnahme zur Kenntnis.
Zu Nummer 2 (Artikel 1 Nummer 2 – § 3a BspG)
Die Bundesregierung stimmt dem Vorschlag zu.
"""


def test_the_bundesrat_s_ziffern_and_the_answers_to_them_are_keyed_alike():
    doc = fx.draft(WITH_BUNDESRAT)
    fx.check_entries(doc)
    assert [c.id for c in doc.by_id["E/br"].children] == ["E/br/z1", "E/br/z2", "E/br/z3"]
    # the Ziffer's own "Zu Artikel 1 Nummer 2:" in its Begründung heads nothing
    assert WITH_BUNDESRAT[doc.by_id["E/br/z2"].start:].startswith("2. Zu Artikel 1 Nummer 2")
    assert [c.id for c in doc.by_id["E/gegenaeusserung"].children] == ["E/gegenaeusserung/z1",
                                                                        "E/gegenaeusserung/z2"]
