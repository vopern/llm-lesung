"""Entry point: ``python -m eval.harness <run|report|html|select|review|combine|batches>``.

``run`` costs money (one call per document, a batched one per batch plus one);
``report``, ``html`` and ``batches`` are offline. ``--task lektor|exploit`` picks
the pass. ``select`` scores the Bestandsrecht selection (one cheap call per
document not yet sampled). ``review`` runs the reviewer over a Lektor run's
samples, ``combine`` the combining call over a batched run's batch findings (one
call per document each).
"""

import sys

from . import batches, combine, html, report, review, run, selection

_COMMANDS = {"run": run.main, "report": report.main, "html": html.main,
             "select": selection.main, "review": review.main, "combine": combine.main,
             "batches": batches.main}


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in _COMMANDS:
        print(f"usage: python -m eval.harness {{{'|'.join(_COMMANDS)}}} [options]")
        return 2
    return _COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
