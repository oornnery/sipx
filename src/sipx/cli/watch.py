"""``sipx watch``: who is in a call, by the ``dialog`` event (RFC 4235)."""

from __future__ import annotations

import argparse
import asyncio
import time
from collections.abc import Collection
from dataclasses import dataclass, field, replace

from sipx import (
    AsyncUserAgent,
    ParseError,
    Request,
    SipError,
    StatusError,
    Subscription,
)
from sipx.cli.job import Job
from sipx.cli.text import Line, clean
from sipx.core.ext.dialoginfo import DialogEntry, parse_dialog_info
from sipx.core.message import NameAddress
from sipx.managed import refresh_delay

_COLORS = {
    "free": "green",
    "in call": "red",
    "ringing": "yellow",
    "calling": "yellow",
}


@dataclass(slots=True)
class _Row:
    name: str
    state: str = "waiting"
    peer: str = ""
    note: str = ""
    since: str = ""
    dialogs: dict[str, DialogEntry] = field(default_factory=dict)
    renews_at: float | None = None


def target_uri(name: str, aor: str | None) -> str:
    """``name`` as a URI: a bare ``1002`` is at the domain of ``aor``."""
    if name.startswith(("sip:", "sips:", "tel:")):
        return name
    if "@" in name:
        return f"sip:{name}"
    if aor is None:
        raise ValueError(f"{name}: a bare name needs --aor")
    home = NameAddress.parse(aor).uri
    return str(replace(home, user=name, password=None, parameters=(), headers=()))


def call_state(dialogs: Collection[DialogEntry]) -> tuple[str, str]:
    """What the calls of one extension add up to, and with whom."""
    up = [d for d in dialogs if d.state == "confirmed"]
    pending = [d for d in dialogs if d.state in ("trying", "proceeding", "early")]
    for entry in up:
        return "in call", entry.remote or ""
    for entry in pending:
        state = "calling" if entry.direction == "initiator" else "ringing"
        return state, entry.remote or ""
    return "free", ""


class WatchJob(Job):
    """Follows the calls of some extensions until stopped."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.rows = [_Row(clean(name)) for name in args.names]
        self.uris = [target_uri(name, args.aor) for name in args.names]

    async def run(self, ua: AsyncUserAgent) -> int:
        async with asyncio.TaskGroup() as group:
            tasks = [
                group.create_task(self._watch(ua, uri, row))
                for uri, row in zip(self.uris, self.rows, strict=True)
            ]
        return 0 if any(task.result() for task in tasks) else 1

    async def _watch(self, ua: AsyncUserAgent, uri: str, row: _Row) -> bool:
        """Follow ``uri``; ``False`` when it could not be watched at all."""
        try:
            async with ua.subscribe(uri, "dialog", expires=3600) as subscription:
                async for notify in subscription:
                    self._renews(row, subscription)
                    self._notified(row, notify)
        except StatusError as error:
            response = error.response
            note = clean(f"{response.status_code} {response.reason}")
            self._set(row, "no answer", note=note)
            return False
        except (SipError, ValueError) as error:
            self._set(row, "no answer", note=clean(error))
            return False
        reason = subscription.state.reason if subscription.state else None
        self._set(row, "ended", note=clean(reason or ""))
        return True

    def _renews(self, row: _Row, subscription: Subscription) -> None:
        now = asyncio.get_running_loop().time()
        row.renews_at = now + refresh_delay(subscription.expires or 0)

    def _notified(self, row: _Row, notify: Request) -> None:
        if not notify.body:
            return
        try:
            info = parse_dialog_info(notify.body)
        except ParseError as error:
            row.note = clean(error)
            return
        if info.state == "full":
            row.dialogs.clear()
        row.dialogs |= {entry.id: entry for entry in info.dialogs}
        for entry in info.dialogs:
            if entry.state == "terminated":
                row.dialogs.pop(entry.id, None)
        state, peer = call_state(row.dialogs.values())
        self._set(row, state, peer=clean(peer.partition(":")[2] or peer))

    def _set(self, row: _Row, state: str, *, peer: str = "", note: str = "") -> None:
        if (row.state, row.peer, row.note) == (state, peer, note):
            return
        if row.state != state:
            row.since = time.strftime("%H:%M")
        row.state, row.peer, row.note = state, peer, note
        self.say([f"{time.strftime('%H:%M:%S')}  ", *self._line(row)])

    def _line(self, row: _Row) -> Line:
        color = _COLORS.get(row.state, "muted")
        mark = "●" if row.state in _COLORS else "○"
        name = max([12, *(len(r.name) for r in self.rows)])
        return [
            f"{row.name:<{name}}  ",
            (f"{mark} {row.state:<11}", color),
            f" {row.peer:<18} ",
            (f"{row.note or row.since}", "muted"),
        ]

    # -- the live screen -------------------------------------------------------

    def lines(self, width: int, height: int) -> list[Line]:
        now = asyncio.get_running_loop().time()
        renewals = [row.renews_at - now for row in self.rows if row.renews_at]
        keys = "q quits"
        if renewals:
            keys = f"renews in {max(0, round(min(renewals) / 60))} min   q quits"
        return [*self.summary()[: height - 3], [], [(f"  {keys}", "muted")]]

    def summary(self) -> list[Line]:
        name = max([12, *(len(row.name) for row in self.rows)])
        head = f"  {'extension':<{name}}  {'state':<14}{'with':<19}since"
        return [[(head, "muted")], *(["  ", *self._line(r)] for r in self.rows)]
