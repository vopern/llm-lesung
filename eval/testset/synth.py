"""Generate the synthetic drafts of ``cases-synthetic.yaml`` from the pinned real texts.

``synthetic.yaml`` names, per synthetic Drucksache, its real source and the map
from every real Drucksache number of the procedure to a synthetic one. The
source's pinned Gesetzentwurf and Beschlussempfehlungen (``inputs.yaml``) are
copied under ``texts/synthetic/`` with every mapped number replaced, then every
``injection`` of the document's cases is applied: each ``old`` must occur exactly
once in the copied text and must not overlap another injection. The results are
checked against the sha256 the synthetic entries in ``inputs.yaml`` pin;
``--pin`` writes the new hashes there and into the cases instead (after an
injection was edited). Needs the source texts: run ``fetch`` first.

    uv run python -m eval.testset synth [--pin]
"""

import argparse
import hashlib
import re
import sys
from pathlib import Path

import yaml

from eval.testset.lint import DIR, MANIFEST, TEXTS, load, load_manifest

RECIPE = DIR / "synthetic.yaml"
CASES = DIR / "cases-synthetic.yaml"
_NUMBER = re.compile(r"(?<![\d/])(\d{1,2}/\d{1,5})(?!\d)")


def load_recipe(path: Path = RECIPE) -> dict[str, dict]:
    return {str(k): v for k, v in (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).items()}


def swap(text: str, id_map: dict[str, str]) -> str:
    """Every Drucksache number of ``id_map`` replaced, never part of a longer number."""
    return _NUMBER.sub(lambda m: id_map.get(m[1], m[1]), text)


def build(doc: str, recipe: dict, manifest: dict[str, dict], cases: list[dict],
          texts: Path = TEXTS) -> dict[str, str]:
    """``{file: text}`` of one synthetic draft and its Beschlussempfehlungen."""
    entry, source = manifest[doc], manifest[recipe["source"]]
    id_map = {str(k): str(v) for k, v in recipe["id_map"].items()}
    target = {"gesetzentwurf": entry["gesetzentwurf"]["file"]}
    origin = {"gesetzentwurf": source["gesetzentwurf"]["file"]}
    synthetic_be = {str(p["doc"]): p["file"] for p in entry.get("beschlussempfehlungen") or []}
    for pin in source.get("beschlussempfehlungen") or []:
        mapped = id_map[str(pin["doc"])]
        if mapped in synthetic_be:
            target[mapped], origin[mapped] = synthetic_be[mapped], pin["file"]
    base = {key: swap((texts / file).read_text(encoding="utf-8"), id_map)
            for key, file in origin.items()}
    out = dict(base)
    for case in cases:
        if case["doc"] != doc:
            continue
        for edit in case.get("injection") or []:
            key = "gesetzentwurf" if edit["in"] == "gesetzentwurf" else next(
                k for k in out if k != "gesetzentwurf")
            if base[key].count(edit["old"]) != 1:
                raise ValueError(f"{case['id']}: old occurs {base[key].count(edit['old'])}x "
                                 f"in the source of {target[key]}: {edit['old'][:40]!r}")
            if out[key].count(edit["old"]) != 1:
                raise ValueError(f"{case['id']}: old overlaps another injection: "
                                 f"{edit['old'][:40]!r}")
            out[key] = out[key].replace(edit["old"], edit["new"])
    return {target[key]: text for key, text in out.items()}


def _pins(path: Path, hashes: dict[str, str]) -> None:
    """Rewrite ``file: <f>, sha256: "<h>"`` for every file in ``hashes``."""
    text = path.read_text(encoding="utf-8")
    for file, digest in hashes.items():
        text = re.sub(r"(file: %s, sha256: )\"?[0-9a-f]*\"?" % re.escape(file),
                      lambda m: f'{m[1]}"{digest}"', text)
    path.write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m eval.testset synth")
    parser.add_argument("--pin", action="store_true",
                        help="write the new hashes into inputs.yaml and the cases")
    args = parser.parse_args(argv)
    recipe, manifest, cases = load_recipe(), load_manifest(), load(CASES)
    pinned = {p["file"]: p["sha256"] for entry in manifest.values()
              for p in [entry["gesetzentwurf"], *(entry.get("beschlussempfehlungen") or [])]}
    hashes, errors = {}, []
    for doc in sorted(recipe):
        try:
            built = build(doc, recipe[doc], manifest, cases)
        except (ValueError, FileNotFoundError, KeyError) as exc:
            errors.append(f"{doc}: {exc}")
            continue
        for file, text in built.items():
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            hashes[file] = digest
            if not args.pin and pinned.get(file) != digest:
                errors.append(f"{file}: generated text does not match the pinned sha256")
                continue
            path = TEXTS / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    if args.pin and not errors:
        _pins(MANIFEST, hashes)
        _pins(CASES, hashes)
    for e in errors:
        print(e, file=sys.stderr)
    print(f"{len(recipe)} synthetic drafts, {len(hashes)} texts, {len(errors)} errors")
    return 1 if errors else 0
