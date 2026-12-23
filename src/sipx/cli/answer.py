"""``sipx answer``: answer calls and list how each one went."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import time
from collections import deque
from dataclasses import dataclass
from typing import cast

from sipx import AsyncUserAgent, Call, IncomingCall, Registration, SipError
from sipx.cli.audio import Audio, read_wav
from sipx.cli.job import Job
from sipx.cli.text import Line, clean, clock
from sipx.managed import refresh_delay
from sipx.rtp import RtpSession

_KEEPALIVE = 25.0  # seconds; TLS brings the calls over this connection
_KEPT = 100  # calls in the list
_STATES = {"ringing": "yellow", "in call": "green", "answered": "green"}


@dataclass(slots=True, eq=False)
class _Entry:
    at: str
    caller: str
    started: float
    state: str = "ringing"
    seconds: float | None = None
    why: str = ""
    digits: str = ""


class AnswerJob(Job):
    """Answers every call until stopped."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.pcm = read_wav(args.play) if args.play else b""
        self.entries: deque[_Entry] = deque(maxlen=_KEPT)
        self.registration: Registration | None = None
        self.where = ""
        self._handlers: set[asyncio.Task[object]] = set()
        self._refreshed = 0.0

    async def run(self, ua: AsyncUserAgent) -> int:
        if ua.settings.listen_address is not None:
            host, port = ua.transport.local_address
            self.where = f"answering on {host}:{port}"
        elif not self.args.aor:
            raise ValueError("answer over TLS needs --aor or --tls-cert")
        ua.on_call(self._incoming)
        try:
            if not self.args.aor:
                self.say([self.where])
                await asyncio.Event().wait()
            async with ua.register(keepalive=_KEEPALIVE) as registration:
                self._registered(registration)
                registration.on_change(self._registered)
                await asyncio.Event().wait()
        finally:  # end the calls while the agent can still send
            handlers = list(self._handlers)
            for task in handlers:
                task.cancel()
            await asyncio.gather(*handlers, return_exceptions=True)
        return 0

    def _registered(self, registration: Registration) -> None:
        self.registration = registration
        self._refreshed = asyncio.get_running_loop().time()
        self.where = f"registered as {clean(self.args.aor)}"
        if registration.error is not None:
            self.where = f"not registered: {clean(registration.error)}"
        self.say([self.where])

    async def _incoming(self, call: IncomingCall) -> None:
        now = asyncio.get_running_loop().time()
        caller = clean(call.caller.uri)
        entry = _Entry(time.strftime("%H:%M:%S"), caller, now)
        self.entries.append(entry)
        task = cast("asyncio.Task[object]", asyncio.current_task())
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)
        try:
            await call.ring()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self.args.ring):
                    await call.wait_cancelled()
            if not call.cancelled:
                async with RtpSession() as rtp, call.answer(rtp) as active:
                    await self._talk(entry, active, rtp)
        except SipError as error:
            entry.state, entry.why = "failed", clean(error)
        except asyncio.CancelledError:
            self._stopped(entry)
            with contextlib.suppress(SipError):
                await call.reject(480)  # refused if it was answered
            raise
        finally:
            if call.cancelled:
                entry.state, entry.why = "cancelled", "while ringing, 487"
            self.say(self._line(entry, now))

    def _stopped(self, entry: _Entry) -> None:
        if entry.state == "in call":
            entry.seconds = asyncio.get_running_loop().time() - entry.started
            entry.state = "answered"
        else:
            entry.state = "refused"
        entry.why = "sipx stopped"

    async def _talk(self, entry: _Entry, call: Call, rtp: RtpSession) -> None:
        entry.state = "in call"
        entry.started = asyncio.get_running_loop().time()
        self.say(self._line(entry, entry.started))
        audio = Audio(rtp, self.pcm)
        async with asyncio.TaskGroup() as group:
            tasks = [
                group.create_task(audio.send()),
                group.create_task(audio.listen()),
                group.create_task(self._digits(entry, call)),
            ]
            report = await call.wait()
            for task in tasks:
                task.cancel()
        entry.state, entry.seconds = "answered", report.duration
        entry.why = f"ended by {report.ended_by}"
        if report.ended_by == "remote":
            entry.why = "caller hung up"

    async def _digits(self, entry: _Entry, call: Call) -> None:
        with contextlib.suppress(SipError):  # the call ended
            while True:
                entry.digits = (entry.digits + await call.receive_dtmf())[-32:]

    def _line(self, entry: _Entry, now: float) -> Line:
        color = _STATES.get(entry.state, "yellow")
        seconds = entry.seconds
        if seconds is None and entry.state == "in call":
            seconds = now - entry.started
        line: Line = [
            (f"{entry.at}  ", "muted"),
            f"{entry.caller:<28}  ",
            (f"{entry.state:<9}", color),
        ]
        if seconds is not None:
            line.append(f"  {clock(seconds)}")
        if entry.why:
            line.append((f"  {entry.why}", "muted"))
        if entry.digits:
            line += [("  dtmf ", "muted"), clean(entry.digits)]
        return line

    # -- the live screen -------------------------------------------------------

    def lines(self, width: int, height: int) -> list[Line]:
        if not self.where:
            return [[("● ", "yellow"), "starting"]]
        now = asyncio.get_running_loop().time()
        found = self.registration
        color, renews = "green", ""
        if self.args.aor and found is None:
            return [[("● ", "yellow"), "registering"]]
        if found is not None:
            color = "red" if found.error else "green"
            left = self._refreshed + refresh_delay(found.expires or 0) - now
            if not found.error:
                renews = f"  renews in {max(0, round(left / 60))} min"
        head: Line = [("● ", color), self.where, (f"{renews}    q quits", "muted")]
        shown = list(self.entries)[-max(1, height - 4) :]
        return [head, [], *(["  ", *self._line(entry, now)] for entry in shown)]

    def summary(self) -> list[Line]:
        return [self._line(entry, 0.0) for entry in self.entries]
