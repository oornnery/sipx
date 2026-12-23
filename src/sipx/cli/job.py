"""What a command with a live screen is: a coroutine and the lines that show it."""

from __future__ import annotations

from sipx import AsyncUserAgent
from sipx.cli.ladder import Ladder
from sipx.cli.text import Line, emit


class Job:
    """One run of ``call``, ``answer`` or ``watch``.

    :meth:`run` does the work and never draws. Without a live screen it says
    what happens through :meth:`say`; with one, :meth:`lines` is drawn several
    times a second, and :meth:`summary` stays on the terminal afterwards.
    """

    live = False
    ladder: Ladder | None = None
    show_ladder = False
    """Whether the live screen shows :attr:`ladder`."""
    stays = False
    """Whether an open ladder keeps the live screen after the work is done."""
    ended = False
    """The work is done and the live screen is still there."""

    async def run(self, ua: AsyncUserAgent) -> int:
        """Do the work and return the exit code."""
        raise NotImplementedError

    def lines(self, width: int, height: int) -> list[Line]:
        """The screen now; the last line says the keys, and the ladder goes above it."""
        raise NotImplementedError

    def summary(self) -> list[Line]:
        """What is left on the terminal when the live screen closes."""
        raise NotImplementedError

    def key(self, key: str) -> None:
        """A key was pressed on the live screen."""

    def stopped(self) -> int:
        """The exit code when the user ended it from the live screen."""
        return 0

    def say(self, *lines: Line) -> None:
        """Print ``lines``, unless a live screen shows them."""
        if not self.live:
            emit(lines)
