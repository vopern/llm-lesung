"""Consecutive units into batches of at most the batch size."""

from ..units.unit import Unit
from .batch import Batch


def group(units: list[Unit], limit: int, prefix: str | None = None) -> list[Batch]:
    """Consecutive units in batches of at most ``limit`` characters (a unit larger
    than ``limit`` alone; what every unit shares is not counted, and read once,
    after the units). Keyed by ``prefix`` and a number, else by the labels of the
    first and last unit."""
    groups: list[list[Unit]] = []
    cur: list[Unit] = []
    size = 0
    for unit in units:
        n = unit.chars
        if cur and size + n > limit:
            groups.append(cur)
            cur, size = [], 0
        cur.append(unit)
        size += n
    groups += [cur] if cur else []
    batches = []
    for i, g in enumerate(groups, 1):
        spans = list(dict.fromkeys(sp for unit in g for sp in unit.spans))
        spans += [sp for sp in dict.fromkeys(sp for unit in g for sp in unit.shared)
                  if not any(o.doc == sp.doc and o.start <= sp.start and sp.end <= o.end for o in spans)]
        key = f"{prefix}{i}" if prefix else (g[0].label if len(g) == 1 else f"{g[0].label}-{g[-1].label}")
        batches.append(Batch(key, spans))
    return batches
