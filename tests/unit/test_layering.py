"""Inner layers never import outer ones (AGENTS.md section 3)."""

from __future__ import annotations

import ast
from pathlib import Path

PKG = Path(__file__).resolve().parents[2] / "src" / "trigrep"

ALLOWED = {
    "domain": {"domain"},
    "application": {"domain", "application"},
    "adapters": {"domain", "application", "adapters"},
    "entrypoints": {"domain", "application", "entrypoints", "bootstrap", "settings"},
}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
    return {n for n in names if n.startswith("trigrep")}


def test_layers() -> None:
    violations = []
    for layer, allowed in ALLOWED.items():
        for path in (PKG / layer).rglob("*.py"):
            for name in _imports(path):
                parts = name.split(".")
                target = parts[1] if len(parts) > 1 else ""
                if target and target not in allowed:
                    violations.append(f"{path.relative_to(PKG)} imports {name}")
    assert violations == []


def test_domain_has_no_io_modules() -> None:
    banned = {"subprocess", "mmap", "os", "pathlib", "socket", "asyncio"}
    for path in (PKG / "domain").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                found = {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module:
                found = {node.module.split(".")[0]}
            else:
                continue
            assert not found & banned, f"{path.name} imports {found & banned}"
