"""Coloured lines, for a live screen, a terminal or a pipe."""

from __future__ import annotations

import os
import sys
from collections.abc import Iterable

from sipx.transport import Address

type Part = str | tuple[str, str]
"""Text, or text and a colour of :data:`ANSI`."""
type Line = list[Part]
type Ends = tuple[Address | None, Address]
"""This side's address, when it is known, and the other one's."""

ANSI = {"green": "32", "red": "31", "yellow": "33", "blue": "36", "muted": "2"}


def clean(text: object) -> str:
    """``text`` without control characters: a peer must not drive the terminal."""
    return "".join(c if c.isprintable() else "?" for c in str(text))


def address(end: Address | None) -> str:
    """``end`` as ``host:port``, nothing when it is not known."""
    if end is None:
        return ""
    host = f"[{end[0]}]" if ":" in end[0] else end[0]
    return f"{host}:{end[1]}"


def ansi(line: Line, *, color: bool) -> str:
    """``line`` as text, with escape codes when ``color``."""
    out = []
    for part in line:
        text, style = (part, "") if isinstance(part, str) else part
        out.append(f"\x1b[{ANSI[style]}m{text}\x1b[0m" if color and style else text)
    return "".join(out).rstrip()


def emit(lines: Iterable[Line]) -> None:
    """Print ``lines``, in colour on a terminal unless ``NO_COLOR`` is set."""
    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    for line in lines:
        print(ansi(line, color=color), flush=True)


def clock(seconds: float) -> str:
    """``75`` as ``01:15``."""
    return f"{int(seconds) // 60:02}:{int(seconds) % 60:02}"
