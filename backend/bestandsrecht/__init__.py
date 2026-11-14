"""Which existing §§ the analysis of a draft needs to read, and their text.

``select`` hands the draft's Wortlaut to the model selector and flags the
entries whose ``beleg`` does not stand in that Wortlaut (``in_wortlaut``); they
are kept, the flag only shows how faithfully the selector quotes. ``resolve``
finds each in GII (``wehrpflg/__3``).
``provide`` does both, fetches the texts, freezes the selection and the texts
per bill and logs what it selected, resolved, could not resolve and fetched,
with the blocks the units become. ``Context.existing_sections`` hands the units
to the analysis as plain data: which are read in full, which only as the
headings of a long cited range. What of them a call reads is the analysis's
decision; ``log_fit`` adds it to the log.
"""

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path

from backend import config, gii
from backend.bestandsrecht import model
from backend.bill_inputs import Beleg, CitedRange, ExistingBlock, ExistingSection, existing_blocks
from backend.bestandsrecht.reference import Reference, Resolved, Unresolved
from backend.bestandsrecht.resolve import Resolution, live_law, resolve
from backend.gii import index as gii_index
from backend.gii.law import Law
from backend.text import squash

# Page headers and footers pypdf puts between the lines of a provision.
_FURNITURE = re.compile(
    r"^[ \t]*(?:"
    r"Drucksache \d+/\d+ *[–-] *\d+ *[–-] *Deutscher Bundestag *[–-] *\d+\. Wahlperiode"
    r"|Deutscher Bundestag *[–-] *\d+\. Wahlperiode *[–-] *\d+ *[–-] *Drucksache \d+/\d+"
    r"|Anlage \d+"
    r"|Vorabfassung - wird durch die lektorierte Fassung ersetzt\."
    r")[ \t]*\n?",
    re.MULTILINE,
)
_START = re.compile(r"das\s+folgende\s+Gesetz\s+beschlossen[^:]{0,80}:")
_END = re.compile(r"^[ \t]*Begründung[ \t]*$", re.MULTILINE)


def wortlaut(text: str) -> str:
    """The draft's Wortlaut: from the enacting clause to the Begründung, without
    page furniture. Falls back to the start and the end of ``text``."""
    start = _START.search(text)
    text = text[start.end():] if start else text
    end = _END.search(text)
    return _FURNITURE.sub("", text[:end.start()] if end else text)


@dataclass(frozen=True)
class Selected:
    references: list[Reference]
    unbelegt: list[Reference]  # those whose beleg is not in the Wortlaut
    call: dict  # prompt version, model, effort, cost, usage


# A beleg may skip what the selector shortened: the numbering between two lines
# of a Befehl, the wording an "Angabe" is replaced by. Its words must still stand
# in the Wortlaut in their order, each at most this many squashed characters
# after the previous one.
_GAP = 200
_EDGES = "\"'.,:;()"


def in_wortlaut(beleg: str, haystack: str) -> bool:
    """Whether ``beleg`` stands in ``haystack`` (a squashed Wortlaut): verbatim,
    or word by word in order with gaps of at most ``_GAP`` characters."""
    words: list[str] = []
    for w in beleg.split():
        w = squash(w).strip(_EDGES)
        if words and words[-1].strip("§") == "":
            words[-1] += w  # "§ 6" is one word: "6" alone also stands in "16"
        elif w:
            words.append(w)
    if not words:
        return False
    if squash(beleg) in haystack:
        return True
    ends = set()
    start = haystack.find(words[0])
    while start != -1:
        ends.add(start + len(words[0]))
        start = haystack.find(words[0], start + 1)
    for word in words[1:]:
        reached = set()
        for end in ends:
            limit = end + _GAP + len(word)
            i = haystack.find(word, end, limit)
            while i != -1:
                reached.add(i + len(word))
                i = haystack.find(word, i + 1, limit)
        if not reached:
            return False
        ends = reached
    return True


def select(titel: str, text: str, trace: Path | None = None,
           model_name: str | None = None, effort: str | None = None) -> Selected:
    draft = wortlaut(text)
    refs, call = model.references(titel, draft, trace, model_name, effort)
    return Selected(refs, _unbelegt(refs, draft), call)


def _unbelegt(refs: list[Reference], draft: str) -> list[Reference]:
    haystack = squash(draft)
    return [r for r in refs if not in_wortlaut(r.beleg, haystack)]


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _frozen_selection(titel: str, text: str, freeze_dir: Path, trace: Path | None,
                      model_name: str | None, effort: str | None) -> Selected:
    """``select``, answered from ``freeze_dir/selection.json`` while the draft's
    Wortlaut, the title and the selection settings are unchanged."""
    key = {"titel_sha256": _sha256(titel), "wortlaut_sha256": _sha256(wortlaut(text)),
           "prompt_version": config.BESTANDSRECHT_PROMPT_VERSION,
           "model": model_name or config.BESTANDSRECHT_MODEL,
           "effort": effort or config.BESTANDSRECHT_EFFORT}
    path = freeze_dir / "selection.json"
    if path.exists():
        stored = json.loads(path.read_text(encoding="utf-8"))
        if stored.get("key") == key:
            refs = [Reference(**r) for r in stored["references"]]
            return Selected(refs, _unbelegt(refs, wortlaut(text)),
                            stored["call"] | {"frozen": True})
    selected = select(titel, text, trace, model_name, effort)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"key": key,
                                "references": [asdict(r) for r in selected.references],
                                "call": selected.call}, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    return selected


@dataclass(frozen=True)
class Fetched:
    """The frozen text of one unit, as fed to the Lektor."""

    id: str
    gesetz: str  # the law's amtliche Abkürzung, else its slug
    enbez: str
    titel: str
    stand: str | None  # GII's "zuletzt geändert durch …"
    builddate: str | None  # GII's build of the law, YYYYMMDDhhmmss
    text: str
    sha256: str


# A cited range of more units than this ("Die §§ 3 bis 50 gelten …") is fed as
# the headings of its units, not their wording; a § the draft amends, or cites
# on its own or in a short range, is always fed in full.
RANGE_IN_FULL_MAX = 5


@dataclass(frozen=True)
class Context:
    selected: Selected
    resolution: Resolution
    fetched: list[Fetched]

    def rolle(self, paragraph_id: str) -> str:
        """``geaendert`` when any reference amends the unit, else ``verwiesen``."""
        return _rollen(self.resolution).get(paragraph_id, "verwiesen")

    def blocks(self) -> list[ExistingBlock]:
        """Every block of the fetched units (``bill_inputs.existing_blocks``)."""
        return existing_blocks(self.existing_sections())

    def summary(self) -> dict:
        """The selection call and its counts, for trace headers and samples."""
        call = self.selected.call
        return {
            "references": len(self.selected.references),
            "unbelegt": len(self.selected.unbelegt),
            "unresolved": len(self.resolution.unresolved),
            "selection": {k: call.get(k) for k in
                          ("prompt_version", "model", "effort", "cost_usd", "frozen")},
        }

    def existing_sections(self) -> list[ExistingSection]:
        """Every fetched unit as plain data, in fetch order, with the names its
        law is cited by and the draft passages the selection quotes for it.

        A unit some reference names on its own, in a short range or as amended
        is read in full (``in_full``). A long cited range is read as its units'
        headings, placed after its first unit (``ranges``); its units that no
        other reference names are read only there.
        """
        names: dict[str, list[str]] = {}  # slug -> names
        belege: dict[str, list[Beleg]] = {}  # unit id -> belege
        span: dict[Reference, list[str]] = {}  # reference -> its unit ids
        units = {f.id: f for f in self.fetched}
        for r in self.resolution.resolved:
            slug = r.id.split("/", 1)[0]
            unit = units.get(r.id)
            for name in (r.reference.gesetz, r.reference.abk,
                         unit.gesetz if unit is not None else None):
                if name and name not in names.setdefault(slug, []):
                    names[slug].append(name)
            beleg = Beleg(r.reference.rolle, r.reference.beleg, r.reference.von)
            if not any(b.text == beleg.text and b.rolle == beleg.rolle
                       for b in belege.get(r.id, [])):
                belege.setdefault(r.id, []).append(beleg)
            span.setdefault(r.reference, []).append(r.id)
        ranges: dict[str, list[str]] = {}  # long cited range -> its unit ids
        in_full = set()
        for ref, ids in span.items():
            if ref.rolle == "verwiesen" and len(ids) > RANGE_IN_FULL_MAX:
                slug = ids[0].split("/", 1)[0]
                ranges.setdefault(f"{slug}/{ref.paragraph}", list(dict.fromkeys(ids)))
            else:
                in_full.update(ids)
        starts = {ids[0]: key for key, ids in ranges.items()}
        return [ExistingSection(f.id, f.gesetz, f.enbez, f.titel, f.stand, f.builddate, f.text,
                                self.rolle(f.id), tuple(names.get(f.id.split("/", 1)[0], ())),
                                tuple(belege.get(f.id, ())), f.sha256, url=gii.url(f.id),
                                in_full=f.id in in_full,
                                ranges=tuple(CitedRange(key, key.split("/", 1)[1],
                                                        tuple(ranges[key]))
                                             for key in ranges if starts.get(f.id) == key))
                for f in self.fetched]


def _rollen(resolution: Resolution) -> dict[str, str]:
    rollen: dict[str, str] = {}
    for r in resolution.resolved:
        if rollen.get(r.id) != "geaendert":
            rollen[r.id] = r.reference.rolle
    return rollen


def fetch(paragraph_id: str, resolution: Resolution) -> Fetched:
    """The unit's text from the law ``resolve`` loaded."""
    slug, unit_id = paragraph_id.split("/", 1)
    law = resolution.laws[slug]
    unit = next(u for u in law.units if u.id == unit_id)
    return Fetched(paragraph_id, law.amtabk or slug, unit.enbez, unit.titel, law.stand,
                   law.builddate, unit.text, _sha256(unit.text))


def _frozen(freeze_dir: Path, paragraph_id: str, resolution: Resolution) -> Fetched:
    """The unit's text as first fetched for this bill; never fetched again."""
    path = freeze_dir / f"{paragraph_id}.json"
    if path.exists():
        return Fetched(**json.loads(path.read_text(encoding="utf-8")))
    fetched = fetch(paragraph_id, resolution)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(asdict(fetched), ensure_ascii=False, indent=1), encoding="utf-8")
    return fetched


def _resolved(r: Resolved) -> dict:
    return {"id": r.id, "enbez": r.enbez, **asdict(r.reference)}


def _unresolved(u: Unresolved) -> dict:
    return {**asdict(u.reference), "reason": u.reason}


def record(selected: Selected, resolution: Resolution,
           fetched: list[Fetched] | None = None) -> dict:
    """What a selection found, as logged by ``provide`` and stored by the eval.

    With ``fetched``, also each unit's size and every block with its form and size.
    """
    out = {
        "call": selected.call,
        "ids": resolution.ids,
        "resolved": [_resolved(r) for r in resolution.resolved],
        "unresolved": [_unresolved(u) for u in resolution.unresolved],
        "references": [asdict(r) for r in selected.references],
        "unbelegt": [asdict(r) for r in selected.unbelegt],
    }
    if fetched is not None:
        rollen = _rollen(resolution)
        out["fetched"] = [{k: v for k, v in asdict(f).items() if k != "text"}
                          | {"rolle": rollen.get(f.id), "chars": len(f.text)} for f in fetched]
        out["blocks"] = [{"key": b.key, "form": b.form, "rolle": b.rolle, "chars": len(b.text),
                          "ids": list(b.ids)}
                         for b in Context(selected, resolution, fetched).blocks()]
    return out


def log_fit(log: Path, fit: dict) -> None:
    """Add what of the existing law the analysis read to the log ``provide`` wrote."""
    logged = json.loads(log.read_text(encoding="utf-8")) if log.exists() else {}
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps(logged | {"fit": fit}, ensure_ascii=False, indent=1),
                   encoding="utf-8")


def provide(titel: str, text: str, *, freeze_dir: Path, log: Path | None = None,
            trace: Path | None = None, model_name: str | None = None,
            effort: str | None = None, entries: list[gii_index.Entry] | None = None,
            load_law: Callable[[str], Law] = live_law,
            no_candidate: str = "no candidate", freeze_texts: bool = True) -> Context:
    """Select, resolve and fetch the existing law a draft needs.

    The selection is frozen under ``freeze_dir`` (one bill's folder) and reused
    while the draft and the selection settings are unchanged; with
    ``freeze_texts`` a unit fetched once is read from there ever after, without
    it every run reads the unit from ``load_law`` (a pinned archive).
    ``entries``, ``load_law`` and ``no_candidate`` go to ``resolve``, which runs
    every time. ``log`` receives ``record`` as JSON, ``trace`` the selection
    call's message stream.
    """
    selected = _frozen_selection(titel, text, freeze_dir, trace, model_name, effort)
    resolution = resolve(selected.references, entries, load_law, no_candidate)
    fetched = [_frozen(freeze_dir, pid, resolution) if freeze_texts else fetch(pid, resolution)
               for pid in resolution.ids]
    if log is not None:
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(json.dumps(record(selected, resolution, fetched),
                                  ensure_ascii=False, indent=1), encoding="utf-8")
    return Context(selected, resolution, fetched)
