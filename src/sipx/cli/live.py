"""The live screen of a :class:`Job`, drawn by tuitela below the prompt.

tuitela is the ``tui`` extra; :func:`available` says whether to use it. The
job runs on the event loop of the screen, which reads its state ten times a
second. ``q`` and Ctrl-C cancel the job, so a call ends with BYE or CANCEL
before the screen closes; a second one closes it at once. An open ladder may
keep the screen after the job ends (``Job.stays``), to read its messages.
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sipx import SipError
from sipx.cli.job import Job
from sipx.cli.ladder import WIDTH, Ladder
from sipx.cli.text import Line, clean, emit

_REFRESH = 0.1  # seconds
_WIDE = 110  # columns that fit the message beside the ladder
_PAGE = 5  # lines
_STYLES = {
    "green": "$success",
    "red": "$error",
    "yellow": "$warning",
    "blue": "$primary",
    "muted": "$muted",
}


def available() -> bool:
    """A person is at a terminal, and tuitela is installed."""
    return (
        sys.stdin.isatty()
        and sys.stdout.isatty()
        and importlib.util.find_spec("tuitela") is not None
    )


@dataclass(frozen=True)
class _Done:
    result: int | Exception


def screen(job: Job, work: Callable[[], Awaitable[int]]) -> Any:
    """The tuitela ``App`` that runs ``work`` and shows ``job``."""
    from tuitela import App, AppKeys, Key, Model, Quit, Resize, Text, Update

    tasks: list[asyncio.Future[int]] = []

    class State(Model):
        frame: int = 0
        width: int = 80
        height: int = 24
        stopping: bool = False
        result: Any = None
        closed: bool = False

    async def session() -> _Done:
        tasks.append(asyncio.ensure_future(work()))
        try:
            return _Done(await tasks[0])
        except asyncio.CancelledError:
            return _Done(job.stopped())
        except (SipError, ValueError, OSError) as error:
            return _Done(error)

    update = Update()

    @update.on(_Done)
    def done(state: State, message: _Done) -> State:
        state = state.set(result=message.result)
        if job.stays and job.show_ladder and not state.closed:
            job.ended = True
            return state
        raise Quit(state.set(closed=True))

    @update.on(Resize)
    def resized(state: State, size: Resize) -> State:
        return state.set(width=size.width, height=size.height)

    @update.every(_REFRESH)
    def tick(state: State) -> State:
        return state.set(frame=state.frame + 1)

    @update.key("q", "ctrl+c")
    def stop(state: State) -> State:
        if state.result is not None:
            raise Quit(state.set(closed=True))
        if state.stopping:
            raise Quit(state.set(result=job.stopped(), closed=True))
        for task in tasks:
            task.cancel()
        return state.set(stopping=True)

    @update.on(Key)
    def pressed(state: State, key: Key) -> State:
        state = state.set(frame=state.frame + 1)
        if job.ladder is not None and job.show_ladder:
            if key.name in ("up", "down"):
                job.ladder.move(-1 if key.name == "up" else 1)
                return state
            if key.name in ("pgup", "pgdn"):
                job.ladder.scroll += _PAGE if key.name == "pgdn" else -_PAGE
                return state
        job.key(key.name)
        return state

    def view(state: State) -> Any:
        if state.closed:
            return
        lines = job.lines(state.width, state.height)
        if isinstance(state.result, Exception):
            lines.insert(-2, [(f"  {clean(state.result)}", "red")])
        ladder = job.ladder if job.show_ladder else None
        for line in lines[:-2] if ladder else lines:
            yield styled(line)
        if ladder:
            room = state.height - len(lines) - 1
            yield Text(" ")
            yield _ladder(ladder, state.width, room)
            yield styled(lines[-1])

    return App(
        State(),
        update,
        view,
        init=session,
        inline=True,
        background=False,
        keys=AppKeys(quit=(), theme=None, help=None, palette=None),
    )


def styled(line: Line) -> Any:
    """``line`` as a tuitela ``Text``."""
    from tuitela import Text

    parts = [p if isinstance(p, str) else (p[0], _STYLES[p[1]]) for p in line]
    return Text(*parts or [" "], wrap=False)


def _ladder(ladder: Ladder, width: int, height: int) -> Any:
    """The ladder, with the message picked in it beside or below."""
    from tuitela import Col, Panel, Row, Text

    room = max(height, 6)

    def drawn(wide: int, high: int) -> Any:
        return Col(*(styled(line) for line in ladder.lines(wide, high)))

    if ladder.selected is None:
        return drawn(width, room)

    def message(wide: int, high: int) -> Any:  # 4 and 2: the border and its padding
        lines = ladder.message(wide - 4, high - 2)
        body = Col(*(Text(line or " ", wrap=False) for line in lines))
        return Panel(body, title="message", width=wide, height=high)

    if width >= _WIDE:
        half = min(width // 2, WIDTH)
        return Row(drawn(half, room), message(width - half - 1, room), gap=1)
    top = min(room // 2, len(ladder.lines()))
    return Col(drawn(width, top), message(width, room - top))


def show(job: Job, work: Callable[[], Awaitable[int]]) -> int:
    """Run ``work`` under the live screen of ``job``; returns its exit code."""
    job.live = True
    result = screen(job, work).run().result
    emit(job.summary())
    if isinstance(result, Exception):
        raise result
    return result
