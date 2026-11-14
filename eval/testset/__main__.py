"""Entry point: ``python -m eval.testset <fetch|synth|lint|export|pin-archive>``.

``fetch`` downloads the pinned texts and law archive and generates the synthetic
drafts (``synth``); ``pin-archive`` pins each archive day's laws from GitHub; the
rest are free and offline.
"""

import sys

from . import export, fetch, lint, pin, synth

_COMMANDS = {
    "fetch": fetch.main,
    "synth": synth.main,
    "lint": lint.main,
    "export": export.main,
    "pin-archive": pin.main,
}


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in _COMMANDS:
        print(f"usage: python -m eval.testset {{{'|'.join(_COMMANDS)}}} [options]")
        return 2
    return _COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
