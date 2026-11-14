"""Document parsing and batch preparation import neither the model call, the
prompt, the schema, the global analysis nor any source module."""

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "backend/analysis/batched_analysis"
# what each part may import from the project, beside its own modules
ALLOWED = {
    "document_parsing": {"backend.bill_inputs", "backend.text"},
    "batch_preparation": {"backend.bill_inputs", "backend.text",
                          "backend.analysis.batched_analysis.document_parsing"},
}


def _module(path: Path) -> str:
    return ".".join(path.relative_to(PACKAGE.parents[2]).with_suffix("").parts).removesuffix(".__init__")


def _imports(path: Path) -> set[str]:
    """Every module ``path`` imports, relative imports resolved."""
    package = _module(path) if path.name == "__init__.py" else _module(path).rsplit(".", 1)[0]
    out = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.rsplit(".", node.level - 1)[0] if node.level > 1 else package
                out |= ({f"{base}.{node.module}"} if node.module
                        else {f"{base}.{a.name}" for a in node.names})
            else:
                out.add(node.module)
    return out


def _project(name: str) -> bool:
    return name.split(".")[0] in {"backend", "eval", "agentic"}


@pytest.mark.parametrize("part", sorted(ALLOWED))
def test_part_imports_only_what_it_may(part):
    root = PACKAGE / part
    own = _module(root / "__init__.py")
    files = sorted(root.rglob("*.py"))
    assert files
    for path in files:
        for name in _imports(path):
            if not _project(name) or name == own or name.startswith(own + "."):
                continue
            assert any(name == ok or name.startswith(ok + ".") for ok in ALLOWED[part]), (path.name, name)
            # batch preparation reads the contract, never a parser's internals
            assert ".document_parsing.rule_based" not in name and ".document_parsing.parser" not in name, \
                (path.name, name)


def test_the_scan_sees_relative_imports():
    imports = _imports(PACKAGE / "batch_preparation/units/artikel_units.py")
    assert "backend.analysis.batched_analysis.document_parsing" in imports
    assert "backend.analysis.batched_analysis.batch_preparation.committee_alignment" in imports
