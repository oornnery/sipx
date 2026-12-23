"""``sipx call``: place a call, watch it and report how it went."""

from __future__ import annotations

import argparse
import asyncio
import json
from typing import Any

from sipx import AsyncUserAgent, Call, CallReport, SipError
from sipx.cli.audio import DIGITS, Audio, meter, read_wav
from sipx.cli.job import Job
from sipx.cli.ladder import Ladder
from sipx.cli.text import Line, clean, clock, emit
from sipx.rtp import RtpSession

DEFAULT_DURATION = 10.0  # seconds, where nobody is there to hang up
_ENDED_BY = {"local": "us", "remote": "them"}


class CallJob(Job):
    """One outgoing call."""

    ladder: Ladder

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.target = clean(args.uri)
        self.pcm = read_wav(args.play) if args.play else b""
        self.ladder = Ladder(self.target)
        self.show_ladder = args.ladder
        self.stays = args.duration is None
        self.rtp: RtpSession | None = None
        self.audio: Audio | None = None
        self.call: Call | None = None
        self.report: CallReport | None = None
        self.held = False
        self.cancelled = False
        self.note = ""
        self._ua: AsyncUserAgent | None = None
        self._since = 0.0
        self._holding: asyncio.Task[object] | None = None

    async def run(self, ua: AsyncUserAgent) -> int:
        self._ua, self._since = ua, asyncio.get_running_loop().time()
        try:
            async with RtpSession() as rtp:
                self.rtp = rtp
                async with ua.call(self.args.uri, rtp) as self.call:
                    await self._talk(ua, self.call, rtp)
        except SipError as error:
            self.report = self.report or error.report
            raise
        finally:
            self._finish()
        return 0

    async def _talk(self, ua: AsyncUserAgent, call: Call, rtp: RtpSession) -> None:
        self._since = asyncio.get_running_loop().time()
        self.ladder.answered()
        self.ladder.media = f"RTP {rtp.codec}"
        if self.args.dtmf and rtp.telephone_event is None:
            raise ValueError("peer did not negotiate telephone-event")
        self.audio = audio = Audio(rtp, self.pcm)
        audio.press(self.args.dtmf)
        tasks = [ua.spawn(audio.send()), ua.spawn(audio.listen())]
        ended = asyncio.ensure_future(call.wait())
        dialed = asyncio.ensure_future(audio.dialed())
        duration = self.args.duration
        if duration is None and not self.live:
            duration = DEFAULT_DURATION
        try:
            await asyncio.wait(
                {ended, dialed, tasks[0]}, return_when=asyncio.FIRST_COMPLETED
            )
            await asyncio.wait({ended}, timeout=duration)
        finally:
            for task in (*tasks, ended, dialed):
                task.cancel()
            await asyncio.gather(*tasks, ended, dialed, return_exceptions=True)

    def _finish(self) -> None:
        if self.call is not None:
            self.report = self.call.report
        report = self.report
        if self.ladder.media and report is not None:
            self.ladder.media += f"  {report.duration:.1f} s"
        if self.live:
            return
        if self.args.json:
            print(json.dumps(self._json(), indent=2))
            return
        if self.show_ladder:
            emit([*self.ladder.lines(), []])
        if self.call is not None and report is not None:
            text = clean(f"{report.status_code} {report.reason}")
            print(f"{text}, {report.duration:.1f} s, ended by {report.ended_by}")

    def _json(self) -> dict[str, Any]:
        found: dict[str, Any] = {"status_code": None}
        if (report := self.report) is not None:
            found = {
                "status_code": report.status_code,
                "reason": report.reason,
                "setup_seconds": round(report.setup_seconds, 3),
                "duration": round(report.duration, 3),
                "ended_by": report.ended_by,
                "end_reason": report.end_reason,
            }
        if self.call is not None and (rtp := self.rtp) is not None:
            found |= {
                "codec": rtp.codec,
                "sent": rtp.sent_packets,
                "received": rtp.stats.received,
                "lost": max(0, rtp.stats.lost),
                "jitter_ms": round(rtp.stats.jitter_ms, 1),
            }
        return found

    # -- the live screen -------------------------------------------------------

    def key(self, key: str) -> None:
        if key == "l":
            self.show_ladder = not self.show_ladder
        elif self.audio is None or self.rtp is None or self._ua is None:
            return
        elif key == "h" and (self._holding is None or self._holding.done()):
            self._holding = self._ua.spawn(self._hold())
        elif key.upper() in DIGITS:
            if self.rtp.telephone_event is None:
                self.note = "the peer takes no DTMF"
            else:
                self.audio.press(key.upper())

    async def _hold(self) -> None:
        if self.call is None:
            return
        try:
            response = await (self.call.resume() if self.held else self.call.hold())
        except SipError as error:
            self.note = clean(error)
            return
        if response.is_success:
            self.held, self.note = not self.held, ""
        else:
            self.note = clean(f"{response.status_code} {response.reason}")

    def stopped(self) -> int:
        self.cancelled = self.call is None
        return 1 if self.cancelled else 0

    def lines(self, width: int, height: int) -> list[Line]:
        elapsed = clock(asyncio.get_running_loop().time() - self._since)
        if self.ended:
            keys = [("↑↓", "message"), ("pgup pgdn", "scroll"), ("q", "close")]
            head = self._result() or [[("✗ ", "red"), self.target]]
            return [*head, [], _keys(keys)]
        if self.audio is None or self.rtp is None:
            state, body, keys = ("calling", "yellow"), [], [("q", "cancel")]
        else:
            state = ("on hold", "yellow") if self.held else ("in call", "green")
            body = self._media(self.audio, self.rtp)
            hold = "resume" if self.held else "hold"
            keys = [("0-9*#", "digit"), ("h", hold), ("q", "hang up")]
        keys.insert(-1, ("l", "ladder"))
        if self.show_ladder:
            keys.insert(-1, ("↑↓", "message"))
        text, color = state
        lines: list[Line] = [
            [("● ", color), text, f"  {self.target}  ", (elapsed, "muted")],
            *body,
        ]
        if self.note:
            lines.append([("  " + self.note, "red")])
        return [*lines, [], _keys(keys)]

    def _media(self, audio: Audio, rtp: RtpSession) -> list[Line]:
        lost, jitter = max(0, rtp.stats.lost), rtp.stats.jitter_ms
        lines: list[Line] = [
            [
                *(("  codec   ", "muted"), f"{rtp.codec} {rtp.ptime} ms"),
                *(("     lost ", "muted"), str(lost)),
                *(("     jitter ", "muted"), f"{jitter:.1f} ms"),
            ],
            [("  out     ", "muted"), *meter(audio.sent)],
            [("  in      ", "muted"), *meter(audio.heard)],
        ]
        if audio.digits:
            sent = " ".join(audio.digits[-20:])
            lines.append([("  dtmf    ", "muted"), sent, ("  sent", "green")])
        return lines

    def summary(self) -> list[Line]:
        self.ladder.selected = None
        lines = [*self.ladder.lines(), []] if self.show_ladder else []
        return lines + self._result()

    def _result(self) -> list[Line]:
        """How the call went; nothing when an error says it."""
        report = self.report
        if self.cancelled:
            return [[("✗ ", "yellow"), "cancelled before an answer"]]
        if self.call is None or report is None:
            return []
        lines: list[Line] = []
        by = _ENDED_BY.get(report.ended_by, report.ended_by)
        lines.append(
            [
                ("✓ ", "green"),
                clean(f"{report.status_code} {report.reason}"),
                f"   setup {report.setup_seconds:.1f} s"
                f"   talked {report.duration:.1f} s"
                f"   ended by {by} ({clean(report.end_reason)})",
            ]
        )
        if (rtp := self.rtp) is not None:
            text = (
                f"  audio: sent {rtp.sent_packets}, received {rtp.stats.received}, "
                f"lost {max(0, rtp.stats.lost)}, jitter {rtp.stats.jitter_ms:.1f} ms"
            )
            lines.append([(text, "muted")])
        return lines


def _keys(keys: list[tuple[str, str]]) -> Line:
    shown: Line = ["  "]
    for name, what in keys:
        shown += [name, (f" {what}   ", "muted")]
    return shown
