"""Pin each archive day's laws in ``gii-archiv.yaml``.

For every day a draft of ``inputs.yaml`` names under ``gii_archiv``: the commit
is the day's existing one, else the last ``scrape`` commit on the QuantLaw
mirror's ``data`` branch with an author date on or before the day (committer
dates before 2020-05 are those of a history rewrite). The laws are the union over
that day's drafts of

- the laws their frozen selection (``data/eval/bestandsrecht/<21-1234>/``)
  resolves to, resolved by the shipped resolver against the laws as they read at
  the commit — candidates are today's GII list plus the archive's slugs that
  spell a reference's abbreviation;
- the laws of their cases' ``bestandsrecht`` paragraphs;
- the laws of their oracle pins.

A law the commit does not hold stays unpinned and is listed. Days and laws are
only added, never removed; each new law is written to ``texts/gii/<day>/`` and
pinned by sha256. Downloads are cached under ``data/eval/gii-archiv/<commit>/``.
GitHub is read through ``gh api``. ``--select`` makes the selection call (one
cheap call, traced beside the selection as ``selection.trace.jsonl``) for a
draft without a valid frozen selection; without it
such a draft contributes only its cases' and oracle pins' laws.

    uv run python -m eval.testset pin-archive [--only 21/1853,21/1855] [--select] [--dry-run]
"""

import argparse
import hashlib
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import httpx

from backend import bestandsrecht
from backend import config as backend_config
from backend.bestandsrecht.reference import Reference
from backend.bestandsrecht.resolve import resolve
from backend.gii import index
from backend.gii import law as gii_law

from . import archive
from .lint import PATHS, TEXTS, load, load_manifest

HEADER = """\
# The existing law as it read on the days the test set's drafts are dated: per day the
# last commit of the QuantLaw mirror of gesetze-im-internet.de (branch data, author date
# on or before the day) and only the laws the drafts of that day reference, each pinned
# under texts/gii/<day>/<slug>.xml. A draft opts in with gii_archiv: <day> in inputs.yaml.
# Pinned by: uv run python -m eval.testset pin-archive; fetched by: ... fetch; checked by: ... lint
"""
# Every commit before this committer date carries the history rewrite's date.
REWRITE = "2020-05-03"
CACHE = Path("data/eval/gii-archiv")
_TIMEOUT = 120.0


def choose_commit(commits: list[dict], day: str) -> dict | None:
    """The ``scrape`` commit with the latest author date on or before ``day``
    (``YYYY-MM-DD``, UTC), from GitHub API commit objects."""
    eligible = [c for c in commits if c["commit"]["message"].startswith("scrape")
                and c["commit"]["author"]["date"][:10] <= day]
    return max(eligible, key=lambda c: c["commit"]["author"]["date"], default=None)


def laws_in_tree(tree: list[dict]) -> dict[str, str]:
    """``{slug: quelle}`` from a recursive tree listing of ``data/items``."""
    return {e["path"].split("/")[0]: f"data/items/{e['path']}" for e in tree
            if e["type"] == "blob" and e["path"].endswith(".xml") and e["path"].count("/") == 1}


def merge_day(entry: dict | None, commit: str, pins: list[dict]) -> dict:
    """The day's entry with ``pins`` added after its laws, new slugs only; a day
    keeps its commit."""
    if entry is None:
        return {"commit": commit, "gesetze": sorted(pins, key=lambda p: p["slug"])}
    if entry["commit"] != commit:
        raise ValueError(f"commit {commit} differs from the day's {entry['commit']}")
    have = {p["slug"] for p in entry["gesetze"] or []}
    new = sorted((p for p in pins if p["slug"] not in have), key=lambda p: p["slug"])
    return {"commit": commit, "gesetze": list(entry["gesetze"] or []) + new}


def dump_manifest(days: dict[str, dict]) -> str:
    """``gii-archiv.yaml`` in its layout: days in order, one flow line per law."""
    out = [HEADER]
    for day in sorted(days):
        entry = days[day]
        out.append(f'"{day}":\n  commit: {entry["commit"]}\n  gesetze:\n')
        out += [f"  - {{slug: {p['slug']}, quelle: {p['quelle']}, file: {p['file']}, "
                f"sha256: {p['sha256']}}}\n" for p in entry["gesetze"] or []]
    return "".join(out)


def slug_candidates(abk: str | None, slugs: set[str]) -> list[str]:
    """Archive slugs that spell ``abk``: "SGB V" → ``sgb_5``, "SVG" → ``svg``/``svg_2025``."""
    if not abk:
        return []
    wanted = index.abk_key(abk).replace(" ", "_")
    return sorted(s for s in slugs if re.sub(r"_(?:19|20)\d\d$", "", s) == wanted)


def needed_slugs(doc: str, entry: dict, cases: list[dict]) -> set[str]:
    """The laws of the draft's cases' ``bestandsrecht`` paragraphs and of its oracle pins."""
    ids = [p["id"] for c in cases if c.get("doc") == doc
           for p in c.get("bestandsrecht") or [] if isinstance(p, dict)]
    ids += [ex["id"] for ex in entry.get("bestandsrecht") or []]
    return {str(i).split("/")[0] for i in ids}


def _gh(path: str) -> object:
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True, check=False)
    if out.returncode != 0:
        raise SystemExit(f"gh api {path}: {out.stderr.strip()}")
    return json.loads(out.stdout)


def find_commit(day: str) -> dict:
    """The day's commit from GitHub, paging back from a committer date safely after it."""
    after = (date.fromisoformat(day) + timedelta(days=2)).isoformat()
    until = max(after, REWRITE)
    seen: list[dict] = []
    for page in range(1, 50):
        batch = _gh(f"repos/{archive.REPO}/commits?sha=data&per_page=100&page={page}"
                    f"&until={until}T00:00:00Z")
        seen += batch
        if choose_commit(batch, day) is not None or not batch:
            break
    found = choose_commit(seen, day)
    if found is None:
        raise SystemExit(f"{day}: no scrape commit on or before it")
    return found


def tree(commit: str) -> dict[str, str]:
    data = _gh(f"repos/{archive.REPO}/git/trees/{commit}:data/items?recursive=1")
    if data.get("truncated"):
        raise SystemExit(f"{commit}: tree listing truncated")
    return laws_in_tree(data["tree"])


def download(commit: str, slug: str, quelle: str) -> bytes:
    path = CACHE / commit / f"{slug}.xml"
    if path.is_file():
        return path.read_bytes()
    resp = httpx.get(archive.url(commit, quelle), timeout=_TIMEOUT, follow_redirects=True)
    resp.raise_for_status()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(resp.content)
    return resp.content


def frozen_references(doc: str, entry: dict, select: bool) -> list[Reference] | None:
    """The draft's frozen selection while its key holds; with ``select`` a missing
    or stale one is made (one call). None when there is none."""
    from eval.harness import config as harness_config  # the harness owns the freeze

    stem = doc.replace("/", "-")
    freeze_dir = harness_config.RETRIEVED_DIR / stem
    text = (TEXTS / entry["gesetzentwurf"]["file"]).read_text(encoding="utf-8")
    key = {"titel_sha256": _sha(entry["titel"].encode()),
           "wortlaut_sha256": _sha(bestandsrecht.wortlaut(text).encode()),
           "prompt_version": backend_config.BESTANDSRECHT_PROMPT_VERSION,
           "model": backend_config.BESTANDSRECHT_MODEL,
           "effort": backend_config.BESTANDSRECHT_EFFORT}
    path = freeze_dir / "selection.json"
    stored = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    if stored.get("key") == key:
        return [Reference(**r) for r in stored["references"]]
    if not select:
        return None
    ctx = bestandsrecht.provide(entry["titel"], text, freeze_dir=freeze_dir,
                                trace=freeze_dir / "selection.trace.jsonl",
                                entries=[])
    return ctx.selected.references


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pin_day(day: str, docs: list[str], manifest: dict, cases: list[dict], days: dict,
            refs: dict[str, list[Reference] | None], live: list[index.Entry],
            dry_run: bool) -> tuple[dict | None, list[str]]:
    """The day's merged entry and the report lines."""
    commit = days[day]["commit"] if day in days else find_commit(day)["sha"]
    laws = tree(commit)
    slugs = set(laws)
    loaded: dict[str, gii_law.Law] = {}

    def load_law(slug: str) -> gii_law.Law:
        if slug not in laws:
            raise KeyError(f"{slug}: {archive.NOT_IN_ARCHIVE}")
        if slug not in loaded:
            loaded[slug] = gii_law.parse(slug, download(commit, slug, laws[slug]))
        return loaded[slug]

    report, wanted, missing = [], set(), set()
    for doc in docs:
        need = needed_slugs(doc, manifest[doc], cases)
        wanted |= need & slugs
        missing |= need - slugs
        selected = refs.get(doc)
        if selected is None:
            report.append(f"  {doc}: no frozen selection, cases and oracle laws only")
            continue
        extra = {s for r in selected for s in slug_candidates(r.abk, slugs)}
        entries = [e for e in live if e.slug in slugs]
        entries += [index.Entry(s, next(r.abk for r in selected
                                        if s in slug_candidates(r.abk, slugs)), "")
                    for s in sorted(extra - {e.slug for e in entries})]
        with ThreadPoolExecutor(8) as pool:  # download candidates in parallel
            cands = {s for r in selected for s in index.candidates(entries, r.abk, r.gesetz)}
            list(pool.map(lambda s: _try(load_law, s), sorted(cands)))
        resolution = resolve(selected, entries, load_law, archive.NOT_IN_ARCHIVE)
        wanted |= set(resolution.laws)
        reasons: dict[str, int] = {}
        for u in resolution.unresolved:
            reasons[u.reason] = reasons.get(u.reason, 0) + 1
        report.append(f"  {doc}: {len(selected)} references, {len(resolution.laws)} laws, "
                      f"unresolved {reasons or 0}")
    if missing:
        report.append(f"  not in archive (cases/oracle): {', '.join(sorted(missing))}")
    pins = []
    for slug in sorted(wanted):
        if day in days and any(p["slug"] == slug for p in days[day]["gesetze"] or []):
            continue
        data = download(commit, slug, laws[slug])
        file = f"{archive.ARCHIVE_DIR}/{day}/{slug}.xml"
        pins.append({"slug": slug, "quelle": laws[slug], "file": file, "sha256": _sha(data)})
        if not dry_run:
            (TEXTS / file).parent.mkdir(parents=True, exist_ok=True)
            (TEXTS / file).write_bytes(data)
    report.insert(0, f"{day} {commit[:12]}: {len(pins)} new laws")
    return merge_day(days.get(day), commit, pins), report


def _try(load_law, slug: str) -> None:
    try:
        load_law(slug)
    except Exception:  # noqa: BLE001 — resolve records the reason
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.testset pin-archive")
    parser.add_argument("--only", help="comma-separated Drucksachen or days")
    parser.add_argument("--select", action="store_true",
                        help="make the selection call for drafts without a valid frozen one")
    parser.add_argument("--dry-run", action="store_true", help="report, write nothing")
    args = parser.parse_args(argv)

    manifest = load_manifest()
    cases = [c for path in PATHS for c in load(path)]
    only = set(args.only.split(",")) if args.only else None
    by_day: dict[str, list[str]] = {}
    for doc, entry in manifest.items():
        day = entry.get("gii_archiv")
        if day and (only is None or doc in only or str(day) in only):
            by_day.setdefault(str(day), []).append(doc)
    refs = {doc: frozen_references(doc, manifest[doc], args.select)
            for docs in by_day.values() for doc in docs}
    live = index.load()
    days = archive.load_manifest()
    for day in sorted(by_day):
        entry, report = pin_day(day, by_day[day], manifest, cases, days, refs, live,
                                args.dry_run)
        print("\n".join(report))
        days[day] = entry
        if not args.dry_run:  # write after every day, so an interruption keeps what is pinned
            archive.MANIFEST.write_text(dump_manifest(days), encoding="utf-8")
    return 0

