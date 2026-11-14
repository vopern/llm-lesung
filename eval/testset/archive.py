"""The existing law as it read on a draft's date: a pinned per-day archive.

GII serves only the current text. For each day a draft of the test set is dated,
``gii-archiv.yaml`` names one commit of the QuantLaw mirror of GII (the last on
its ``data`` branch with an author date on or before that day) and only the laws
the drafts of that day reference, each pinned by sha256 under
``texts/gii/<day>/<slug>.xml``. A draft opts in with ``gii_archiv: "<day>"`` in
``inputs.yaml``; its existing law is then resolved and read from that day alone.
"""

import hashlib
from dataclasses import dataclass
from pathlib import Path

import yaml

from backend.gii import index
from backend.gii import law as gii_law

DIR = Path(__file__).parent
TEXTS = DIR / "texts"
MANIFEST = DIR / "gii-archiv.yaml"
DAY_KEYS = {"commit", "gesetze"}
LAW_KEYS = {"slug", "quelle", "file", "sha256"}
ARCHIVE_DIR = "gii"
REPO = "QuantLaw/gesetze-im-internet"
# Reason ``resolve`` records for a reference to a law the day does not hold.
NOT_IN_ARCHIVE = "not in archive"


def load_manifest(path: Path = MANIFEST) -> dict[str, dict]:
    """Days as ``YYYY-MM-DD`` strings (YAML would read them as dates)."""
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {str(day): entry for day, entry in data.items()}


def url(commit: str, quelle: str) -> str:
    return f"https://raw.githubusercontent.com/{REPO}/{commit}/{quelle}"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class Day:
    """One day of the archive, ready for ``bestandsrecht.provide``."""

    datum: str
    commit: str
    laws: dict[str, gii_law.Law]  # by slug

    @property
    def entries(self) -> list[index.Entry]:
        """One list entry per law as GII's Teillisten give it (amtliche
        Abkürzung, else the juris one; Langtitel), from the law's own metadata,
        so ``index.candidates`` finds exactly the archived laws."""
        return [index.Entry(law.slug, law.amtabk or next(iter(law.jurabk), law.slug),
                            law.langue or law.kurzue or "")
                for law in self.laws.values()]

    def load_law(self, slug: str) -> gii_law.Law:
        if slug not in self.laws:
            raise KeyError(f"{slug}: {NOT_IN_ARCHIVE} {self.datum}")
        return self.laws[slug]

    def meta(self) -> dict:
        return {"datum": self.datum, "commit": self.commit}


def load(datum: str, manifest: dict[str, dict] | None = None, texts: Path = TEXTS) -> Day:
    """Parse every law pinned for ``datum``; a missing or changed file raises."""
    manifest = load_manifest() if manifest is None else manifest
    entry = manifest[datum]
    laws = {}
    for pin in entry["gesetze"] or []:
        path = texts / pin["file"]
        if _sha256(path) != pin["sha256"]:
            raise SystemExit(f"{pin['file']}: sha256 mismatch — run make eval-fetch")
        laws[pin["slug"]] = gii_law.parse(pin["slug"], path.read_bytes())
    return Day(datum, entry["commit"], laws)
