"""The SIP ladder of one call: who sent what, when, and the messages."""

from __future__ import annotations

import asyncio
import re
import textwrap
from dataclasses import dataclass

from sipx import EventHooks, Request, Response, redact
from sipx.cli.text import Line, clean
from sipx.core.message.headers import canonical_name

_STATUS = re.compile(r"SIP/2\.0 (\d{3}) ?(.*)")
_MARGIN = 10  # the time column
_MAX_WIDTH = 64
WIDTH = _MARGIN + 3 + _MAX_WIDTH
"""The widest a ladder gets."""


@dataclass(slots=True)
class Row:
    """One message."""

    seconds: float
    sent: bool
    text: str
    color: str
    message: str
    """The whole message, credentials masked."""
    local: str = ""
    remote: str = ""
    """The addresses of both sides, as ``host:port``, when they are known."""


class Ladder:
    """Records the messages of an agent through its event hooks."""

    def __init__(self, peer: str) -> None:
        self.peer = clean(peer)
        self.media = ""
        """Text of the audio row, set once the call is up."""
        self.media_at = 0
        """How many of :attr:`rows` came before the audio."""
        self.rows: list[Row] = []
        self.selected: int | None = None
        """The row a person picked on the live screen."""
        self.scroll = 0
        """Lines of its message above the ones shown."""
        self._start: float | None = None

    def hooks(self) -> EventHooks:
        """The ``event_hooks`` that fill this ladder."""
        return {
            "request": [self._sent],
            "outgoing_response": [self._sent],
            "provisional": [self._received],
            "response": [self._received],
            "incoming_request": [self._received],
        }

    def answered(self) -> None:
        """The audio row goes after the messages seen so far."""
        self.media_at = len(self.rows)

    def move(self, step: int) -> None:
        """Pick the message ``step`` below; the last one when none is picked."""
        if self.rows:
            at = len(self.rows) if self.selected is None else self.selected
            self.selected = min(max(at + step, 0), len(self.rows) - 1)
            self.scroll = 0

    def message(self, width: int, height: int) -> list[str]:
        """The part of the picked message that fits, and :attr:`scroll` kept in it."""
        if self.selected is None:
            return []
        lines = [
            part
            for line in self.rows[self.selected].message.splitlines()
            for part in textwrap.wrap(line, max(width, 1)) or [""]
        ]
        self.scroll = max(0, min(self.scroll, len(lines) - height))
        return lines[self.scroll : self.scroll + height]

    def _sent(self, message: Request | Response) -> None:
        self._add(message, sent=True)

    def _received(self, message: Request | Response) -> None:
        self._add(message, sent=False)

    def _add(self, message: Request | Response, *, sent: bool) -> None:
        now = asyncio.get_running_loop().time()
        if self._start is None:
            self._start = now
        self.rows.append(row(now - self._start, sent, redact(message)))

    def lines(self, width: int = 80, height: int | None = None) -> list[Line]:
        """The ladder as text, at most ``width`` wide.

        With ``height``, only the rows that fit: around the picked message, or
        the last ones. The picked message is marked.
        """
        inner = min(width - _MARGIN - 3, _MAX_WIDTH)
        rows = [
            arrow(row, inner, picked=at == self.selected)
            for at, row in enumerate(self.rows)
        ]
        at = len(rows) if self.selected is None else self.selected
        if self.media:
            text = f" {self.media} ".center(inner, "═")
            rows.insert(self.media_at, _between("", text, "muted"))
            at += at >= self.media_at
        if height is not None:
            shown = max(1, height - 1)
            first = max(0, min(at - shown // 2, len(rows) - shown))
            rows = rows[first : first + shown]
        peer = self.peer[: inner - 4]
        return [[" " * _MARGIN, f"sipx{peer:>{inner - 2}}"], *rows]


def row(seconds: float, sent: bool, message: str) -> Row:
    """The row of a message, given as text with its credentials masked."""
    text, color = _label(message)
    whole = "\n".join(clean(line) for line in message.splitlines())
    return Row(seconds, sent, text, color, whole)


def arrow(row: Row, inner: int, *, picked: bool = False) -> Line:
    """``row`` drawn between two lines, ``inner`` columns apart."""
    text = f" {row.text[: inner - 6]} ".center(inner - 2, "─")
    drawn = f"─{text}▶" if row.sent else f"◀{text}─"
    line = _between(f"{row.seconds:.3f}", drawn, row.color)
    return (
        [(f">{row.seconds:>{_MARGIN - 2}.3f} │", "green"), *line[1:]]
        if picked
        else line
    )


def _between(time: str, drawn: str, color: str) -> Line:
    return [(f"{time:>{_MARGIN - 1}} │", "muted"), (drawn, color), ("│", "muted")]


def _label(message: str) -> tuple[str, str]:
    first, *rest = message.splitlines() or [""]
    headers = {}
    for line in rest:
        name, colon, value = line.partition(":")
        if not colon:  # the blank line, and the body after it
            break
        headers[canonical_name(name.strip())] = value.strip().lower()
    notes = []
    if headers.get("content-type", "").startswith("application/sdp"):
        notes.append("SDP")
    if status := _STATUS.match(first):
        text = f"{status[1]} {status[2]}"
        color = _status_color(int(status[1]))
    else:
        text = first.partition(" ")[0]
        color = "muted" if text == "ACK" else "blue"
        if "authorization" in headers or "proxy-authorization" in headers:
            notes.append("auth")
    return clean(f"{text} ({', '.join(notes)})" if notes else text), color


def _status_color(status: int) -> str:
    if status == 100:
        return "muted"
    if status < 200 or status in (401, 407):
        return "yellow"
    return "green" if status < 300 else "red"
