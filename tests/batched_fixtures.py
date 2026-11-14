"""A small draft, Bempf and existing §§ for the batched-analysis tests."""

from itertools import pairwise

from backend.analysis.batched_analysis.document_parsing import (
    ParsedDocument,
    get_parser,
)
from backend.bill_inputs import Beleg, ExistingSection

DRAFT = """\
Deutscher Bundestag Drucksache 21/9999
21. Wahlperiode 01.01.2026
Gesetzentwurf
der Bundesregierung
Entwurf eines Gesetzes zur Änderung des Beispielgesetzes
A. Problem und Ziel
Das Beispielgesetz (BspG) soll geändert werden.
B. Lösung
Änderung des § 3 BspG.
Drucksache 21/9999 – 2 – Deutscher Bundestag – 21. Wahlperiode
Entwurf eines Gesetzes zur Änderung des Beispielgesetzes
Vom ...
Der Bundestag hat das folgende Gesetz beschlossen:
Artikel 1
Änderung des Beispielgesetzes
Das Beispielgesetz vom 1. Januar 2000 (BGBl. I S. 1) wird wie folgt geändert:
1. In § 2 Absatz 1 wird die Angabe „30 Tage“ durch die Angabe „60 Tage“ ersetzt.
2. Nach § 3 wird der folgende § 3a eingefügt:
„§ 3a
Meldung
(1) Die Meldung erfolgt nach § 2 Absatz 1.
(2) Absatz 1 gilt entsprechend für Anzeigen nach § 7 des Musterverordnungsgesetzes.“
Deutscher Bundestag – 21. Wahlperiode – 3 – Drucksache 21/9999
Artikel 2
Inkrafttreten
Dieses Gesetz tritt am Tag nach der Verkündung in Kraft.
Begründung
A. Allgemeiner Teil
I. Zielsetzung
Die Frist wird verlängert.
B. Besonderer Teil
Zu Artikel 1 (Änderung des Beispielgesetzes)
Zu Nummer 1
Die Frist wird auf 90 Tage verlängert.
Zu Nummer 2
Zu § 3a
Der neue § 3a regelt die Meldung.
Zu Artikel 2 (Inkrafttreten)
Die Vorschrift regelt das Inkrafttreten.
"""

BEMPF = """\
Deutscher Bundestag Drucksache 21/9998
21. Wahlperiode 02.02.2026
Beschlussempfehlung und Bericht
des Ausschusses
A. Problem
Änderung des Beispielgesetzes.
B. Lösung
Annahme in geänderter Fassung.
C. Alternativen
Keine.
D. Kosten
Keine.
Beschlussempfehlung
Der Bundestag wolle beschließen, den Gesetzentwurf mit folgenden Maßgaben anzunehmen:
Artikel 1 wird wie folgt geändert:
1. In Nummer 1 wird die Angabe „60 Tage“ durch die Angabe „45 Tage“ ersetzt.
2. Nummer 2 bleibt unverändert.
Bericht der Abgeordneten Muster
A. Allgemeiner Teil
I. Überweisung
Der Gesetzentwurf wurde überwiesen.
II. Beratungsverlauf
Der Ausschuss hat den Gesetzentwurf in zwei Sitzungen beraten und eine öffentliche Anhörung
durchgeführt. Die Sachverständigen begrüßten die längere Frist, hielten 60 Tage aber für zu lang.
Der Ausschuss empfiehlt deshalb eine Frist von 45 Tagen.
B. Besonderer Teil
Zu Artikel 1 (Beispielgesetz)
Die Frist wird angepasst.
"""

# A draft head for texts built in a test.
HEAD = """\
Deutscher Bundestag Drucksache 21/9997
Gesetzentwurf
Entwurf eines Gesetzes zur Änderung des Beispielgesetzes
A. Problem und Ziel
Ziel.
Entwurf eines Gesetzes zur Änderung des Beispielgesetzes
Der Bundestag hat das folgende Gesetz beschlossen:
"""

LAW_2 = "(1) Die Meldung ist binnen 30 Tagen zu erstatten.\n(2) Das Nähere regelt eine Verordnung."
LAW_3 = "(1) Die Behörde prüft die Meldung."
NAMES = ("Beispielgesetz", "BspG")


def existing() -> tuple[ExistingSection, ...]:
    """§§ 2 and 3 BspG as the retrieval gives them: § 2 amended, § 3 cited."""
    b2 = Beleg("geaendert", "In § 2 Absatz 1 wird die Angabe „30 Tage“ durch die Angabe „60 Tage“ ersetzt")
    b3 = Beleg("verwiesen", "Nach § 3 wird der folgende § 3a eingefügt")
    return (ExistingSection("bspg/__2", "BspG", "§ 2", "Frist", "Stand 2025", "20250101000000", LAW_2,
                            "geaendert", NAMES, (b2,), "h2"),
            ExistingSection("bspg/__3", "BspG", "§ 3", "Prüfung", "Stand 2025", "20250101000000", LAW_3,
                            "verwiesen", NAMES, (b3,), "h3"))


def draft(text: str = DRAFT) -> ParsedDocument:
    return get_parser().parse_draft(text, "21/9999")


def bempf(text: str = BEMPF, drucksache: str = "21/9998") -> ParsedDocument:
    return get_parser().parse_bempf(text, drucksache)


def check_entries(doc: ParsedDocument) -> None:
    """The contract every parser meets: the top level covers the text; at every
    level children are contiguous and end with their parent; ids are unique paths
    under the document; explanations map Begründung entries to provisions."""
    nodes, length = doc.entries, len(doc.text)
    assert nodes[0].start == 0 and nodes[-1].end == length
    for a, b in pairwise(nodes):
        assert a.end == b.start
    ids = [n.id for top in nodes for n in top.walk()]
    assert len(ids) == len(set(ids))
    for top in nodes:
        for node in top.walk():
            assert 0 <= node.start < node.end <= length
            assert node.id.startswith(doc.id + "/")
            if node.children:
                assert node.start <= node.children[0].start
                assert node.children[-1].end == node.end
                for a, b in zip(node.children, node.children[1:]):
                    assert a.end == b.start
                for child in node.children:
                    assert child.id.rsplit("/", 1)[0] == node.id
    for begr, provision in doc.explanations.items():
        assert begr in doc.by_id and provision in doc.by_id and begr != provision
        assert doc.by_id[provision].start < doc.by_id[begr].start
    for c in doc.citations:
        assert 0 <= c.start < c.end <= length
