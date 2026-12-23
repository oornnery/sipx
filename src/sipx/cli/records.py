"""What ``run --json`` and ``send --json`` print, and the text of a trace file."""

from __future__ import annotations

import contextlib
import json
import sys

from sipx.cli.text import Ends, address


class Records:
    """``--json``: a line for each message and each result, as they happen."""

    def __init__(self) -> None:
        self._out = sys.stdout  # a scenario's own prints go elsewhere

    def message(
        self, scenario: str, at: float, sent: bool, text: str, ends: Ends
    ) -> None:
        local, remote = map(address, ends)
        self._write(
            "message",
            scenario,
            at=round(at, 3),
            sent=sent,
            local=local,
            remote=remote,
            text=text,
        )

    def result(
        self,
        scenario: str,
        seconds: float,
        *,
        failure: list[str],
        printed: list[str] | None = None,
    ) -> None:
        self._write(
            "result",
            scenario,
            passed=not failure,
            seconds=round(seconds, 3),
            failure=failure,
            printed=printed or [],
        )

    def _write(self, kind: str, scenario: str, **values: object) -> None:
        record = {"type": kind, "scenario": scenario, **values}
        # nobody reads any more: the call still has to end with its BYE
        with contextlib.suppress(OSError):
            print(json.dumps(record), file=self._out, flush=True)


def traced(at: float, sent: bool, text: str) -> str:
    """One message as the trace files have it."""
    return f"--- {at:.3f} {'sent' if sent else 'received'}\n{text}\n"
