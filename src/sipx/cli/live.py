"""The live screen of a :class:`Job`, drawn by tuitela below the prompt.

tuitela is the ``tui`` extra; :func:`available` says whether to use it. The
job runs on the event loop of the screen, which reads its state ten times a
second. ``q`` and Ctrl-C cancel the job, so a call ends with BYE or CANCEL
before the screen closes; a second one closes it at once.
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
from sipx.cli.text import Line, emit

_REFRESH = 0.1  # seconds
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
        raise Quit(state.set(result=message.result))

    @update.on(Resize)
    def resized(state: State, size: Resize) -> State:
        return state.set(width=size.width, height=size.height)

    @update.every(_REFRESH)
    def tick(state: State) -> State:
        return state.set(frame=state.frame + 1)

    @update.key("q", "ctrl+c")
    def stop(state: State) -> State:
        if state.stopping:
            raise Quit(state.set(result=job.stopped()))
        for task in tasks:
            task.cancel()
        return state.set(stopping=True)

    @update.on(Key)
    def pressed(state: State, key: Key) -> State:
        job.key(key.name)
        return state.set(frame=state.frame + 1)

    def view(state: State) -> Any:
        if state.result is None:
            for line in job.lines(state.width, state.height):
                yield _text(Text, line)

    return App(
        State(),
        update,
        view,
        init=session,
        inline=True,
        background=False,
        keys=AppKeys(quit=(), theme=None, help=None, palette=None),
    )


def _text(text: Any, line: Line) -> Any:
    parts = [p if isinstance(p, str) else (p[0], _STYLES[p[1]]) for p in line]
    return text(*parts or [" "], wrap=False)


def show(job: Job, work: Callable[[], Awaitable[int]]) -> int:
    """Run ``work`` under the live screen of ``job``; returns its exit code."""
    job.live = True
    result = screen(job, work).run().result
    emit(job.summary())
    if isinstance(result, Exception):
        raise result
    return result
