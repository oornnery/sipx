"""Scenarios: SIP tests as plain coroutines, run by ``sipx run``.

A scenario gets an open :class:`~sipx.AsyncUserAgent` and the variables of
``--env`` and ``--var``. It passes when it returns and fails when it raises::

    from sipx.bench import scenario
    from sipx.rtp import RtpSession


    @scenario
    async def call_ivr(ua, env):
        async with RtpSession() as rtp, ua.call(env.ivr, rtp) as call:
            await rtp.send_dtmf("4")
        assert call.report.setup_seconds < 2
"""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable, Mapping

from sipx.agent import AsyncUserAgent

_MARK = "__sipx_scenario__"


class Env:
    """The variables of a run, as attributes: ``env.ivr``. All are text."""

    def __init__(self, values: Mapping[str, str]) -> None:
        self._values = dict(values)

    def __getattr__(self, name: str) -> str:
        if not name.startswith("_") and name in self._values:
            return self._values[name]
        raise AttributeError(f"no value for env.{name}: use --var or --env")


type Scenario = Callable[[AsyncUserAgent, Env], Awaitable[object]]


def scenario[S: Scenario](function: S) -> S:
    """Mark ``async def name(ua, env)`` as a scenario.

    Raises:
        TypeError: not a coroutine function.
    """
    found: object = function  # the check would narrow S away
    if not inspect.iscoroutinefunction(found):
        raise TypeError(f"a scenario is an async def, not {function!r}")
    setattr(function, _MARK, True)
    return function


def is_scenario(value: object) -> bool:
    """Whether ``value`` was marked by :func:`scenario`."""
    return inspect.isfunction(value) and hasattr(value, _MARK)
