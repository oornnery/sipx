"""The folder the workbench opens: its files, environments and variables."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from sipx.cli.send import MADE, VARIABLE, load_env

FOLDERS = {"scenarios": ".py", "requests": ".sip", "templates": "", "envs": ".toml"}
"""The folders shown, and the kind of file each one has (any, for templates)."""
KINDS = (".py", ".sip", ".toml")
_SECRET = ("password", "secret", "token")


def inside(root: Path, path: Path) -> bool:
    """``path`` is a file of the project, not a link out of it."""
    return path.is_file() and path.resolve().is_relative_to(root.resolve())


def files(root: Path) -> dict[str, tuple[Path, ...]]:
    """The files of each folder that exists, relative to ``root``."""
    found = {}
    for folder, kind in FOLDERS.items():
        if (root / folder).is_dir():
            found[folder] = tuple(
                path.relative_to(root)
                for path in sorted((root / folder).rglob("*"))
                if path.suffix in ((kind,) if kind else KINDS) and inside(root, path)
            )
    return found


def environments(root: Path) -> tuple[str, ...]:
    found = (root / "envs").glob("*.toml")
    return tuple(sorted(path.stem for path in found if inside(root, path)))


def environment(root: Path, name: str) -> dict[str, str]:
    """The variables of ``envs/<name>.toml``.

    Raises:
        ValueError: not flat TOML.
        OSError: no such file.
    """
    if not name:
        return {}
    if name not in environments(root):
        raise FileNotFoundError(f"no envs/{name}.toml here")
    return load_env(str(root / "envs" / f"{name}.toml"))


def create(root: Path, folder: str, name: str, suffix: str, text: str) -> Path:
    """Write a new file, never over another one; returns its relative path.

    Raises:
        ValueError: ``name`` is not a plain file name.
        OSError: the file is there already, or cannot be written.
    """
    stem = name.strip().removesuffix(suffix)
    if not stem or stem.startswith(".") or not stem.replace("-", "_").isidentifier():
        raise ValueError("the name takes letters, digits, - and _")
    path = Path(folder) / f"{stem}{suffix}"
    (root / folder).mkdir(parents=True, exist_ok=True)
    with (root / path).open("x", encoding="utf-8") as file:
        file.write(text)
    return path


@dataclass(frozen=True)
class Variable:
    """A ``{{name}}`` of a request, its value and where that comes from."""

    name: str
    value: str
    origin: str
    missing: bool = False


def variables(text: str, env_name: str, env: Mapping[str, str]) -> list[Variable]:
    """The variables ``text`` uses, in order."""
    found = []
    for name in dict.fromkeys(VARIABLE.findall(text)):
        # {{transport}} is always what the request goes out on
        if name in env and name != "transport":
            hidden = any(word in name.lower() for word in _SECRET)
            value = "••••••" if hidden else env[name]
            found.append(Variable(name, value, f"{env_name}.toml"))
        elif name in MADE:
            found.append(Variable(name, _made(name, env), "made on each send"))
        else:
            where = f"not in {env_name}.toml" if env_name else "no environment"
            found.append(Variable(name, "", where, missing=True))
    return found


def _made(name: str, env: Mapping[str, str]) -> str:
    return env.get("transport", "udp").upper() if name == "transport" else "…"


def has_password() -> bool:
    return bool(os.environ.get("SIPX_PASSWORD"))
