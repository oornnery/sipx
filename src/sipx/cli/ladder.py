"""The SIP ladder of one call: who sent what, and when."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from sipx import EventHooks, Request, Response
from sipx.cli.text import Line, clean

_MARGIN = 10  # the time column
_MAX_WIDTH = 64


@dataclass(slots=True)
class _Row:
    seconds: float
    sent: bool
    text: str
    color: str


class Ladder:
    """Records the messages of an agent through its event hooks."""

    def __init__(self, peer: str) -> None:
        self.peer = clean(peer)
        self.media = ""
        """Text of the audio row, set once the call is up."""
        self._media_at = 0
        self._rows: list[_Row] = []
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
        self._media_at = len(self._rows)

    def _sent(self, message: Request | Response) -> None:
        self._add(message, sent=True)

    def _received(self, message: Request | Response) -> None:
        self._add(message, sent=False)

    def _add(self, message: Request | Response, *, sent: bool) -> None:
        now = asyncio.get_running_loop().time()
        if self._start is None:
            self._start = now
        text, color = _label(message)
        self._rows.append(_Row(now - self._start, sent, text, color))

    def lines(self, width: int = 80, last: int | None = None) -> list[Line]:
        """The ladder at most ``width`` wide, or only its ``last`` rows."""
        inner = min(width - _MARGIN - 3, _MAX_WIDTH)
        rows = [_arrow(row, inner) for row in self._rows]
        if self.media:
            text = f" {self.media} ".center(inner, "═")
            rows.insert(self._media_at, _between("", text, "muted"))
        if last is not None:
            rows = rows[-last:] if last > 0 else []
        peer = self.peer[: inner - 4]
        return [[" " * _MARGIN, f"sipx{peer:>{inner - 2}}"], *rows]


def _arrow(row: _Row, inner: int) -> Line:
    text = f" {row.text[: inner - 6]} ".center(inner - 2, "─")
    drawn = f"─{text}▶" if row.sent else f"◀{text}─"
    return _between(f"{row.seconds:.3f}", drawn, row.color)


def _between(time: str, drawn: str, color: str) -> Line:
    return [(f"{time:>{_MARGIN - 1}} │", "muted"), (drawn, color), ("│", "muted")]


def _label(message: Request | Response) -> tuple[str, str]:
    notes = []
    if message.headers.get("Content-Type", "").lower().startswith("application/sdp"):
        notes.append("SDP")
    if isinstance(message, Request):
        text, color = message.method, "muted" if message.method == "ACK" else "blue"
        if {"Authorization", "Proxy-Authorization"} & {*message.headers}:
            notes.append("auth")
    else:
        text = f"{message.status_code} {message.reason}"
        color = _status_color(message.status_code)
    return clean(f"{text} ({', '.join(notes)})" if notes else text), color


def _status_color(status: int) -> str:
    if status == 100:
        return "muted"
    if status < 200 or status in (401, 407):
        return "yellow"
    return "green" if status < 300 else "red"
