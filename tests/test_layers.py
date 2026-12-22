"""``sipx.core`` stays sans-I/O: it imports only itself and no I/O module."""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).parents[1] / "src"
IO = {"asyncio", "socket", "ssl", "selectors", "threading", "time", "logging"}


def core_modules() -> list[tuple[str, Path]]:
    found = []
    for path in sorted((SRC / "sipx" / "core").rglob("*.py")):
        name = ".".join(path.relative_to(SRC).with_suffix("").parts)
        found.append((name.removesuffix(".__init__"), path))
    return found


def imports(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names.add(node.module)
    return names


@pytest.mark.parametrize(("module", "path"), core_modules(), ids=lambda m: str(m))
def test_core_imports_no_io_and_nothing_above_it(module: str, path: Path) -> None:
    for name in imports(path):
        where = f"{module} imports {name}"
        if name == "sipx" or name.startswith("sipx."):
            assert name.startswith("sipx.core"), where
        else:
            assert name.split(".")[0] not in IO, where
