"""``python -m backend.analysis.batched_analysis view <manifest.json> [-o out.html]``:
render a batch manifest as its diagram."""

import argparse
import json
import sys
from pathlib import Path

from .batch_preparation.batch_diagram import render


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.analysis.batched_analysis")
    commands = parser.add_subparsers(dest="command", required=True)
    view = commands.add_parser("view", help="render a batch manifest as HTML")
    view.add_argument("manifest", type=Path)
    view.add_argument("-o", "--output", type=Path,
                      help="the HTML file (default: the manifest's name with .html)")
    args = parser.parse_args(argv)
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    out = args.output or args.manifest.with_suffix(".html")
    out.write_text(render(manifest), encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
