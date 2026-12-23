"""SIP session timers (RFC 4028), sans-I/O.

A session timer keeps a call from outliving a crashed peer. The INVITE
proposes an interval in ``Session-Expires``; the 2xx fixes it and names the
refresher (``uac`` or ``uas``). The refresher sends a re-INVITE or UPDATE
every half interval; if none arrives, the other side ends the call with BYE
shortly before the interval runs out.

* :class:`SessionExpires` parses and writes the header.
* :func:`negotiate` is the UAS decision: the value for the 2xx, or the
  ``Min-SE`` to put in a ``422 Session Interval Too Small``.
* :func:`expiry_delay` is how long the side that does not refresh waits.

:class:`~sipx.AsyncUserAgent` runs the timers; ``Settings.session_expires``
sets the interval and ``Settings.min_se`` the shortest one accepted.

RFCs observed:

 * RFC 4028: Session Timers in the Session Initiation Protocol
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from typing import Literal

from sipx.core.errors import ParseError
from sipx.core.message import Request, Response, option_tags

OPTION_TAG = "timer"
MIN_SE = 90
"""The smallest interval RFC 4028 allows (§4)."""

type Refresher = Literal["uac", "uas"]


@dataclass(frozen=True, slots=True)
class SessionExpires:
    """``Session-Expires: delta[;refresher=uac|uas]``."""

    delta: int
    refresher: Refresher | None = None

    @classmethod
    def parse(cls, value: str) -> SessionExpires:
        """Parse a header value.

        Raises:
            ParseError: the delta is not a positive integer or the
                refresher is not ``uac``/``uas``.
        """
        delta, *parameters = (part.strip() for part in value.split(";"))
        if len(delta) > 10 or not delta.isdecimal() or int(delta) == 0:
            raise ParseError("bad Session-Expires", category="header")
        refresher: Refresher | None = None
        for parameter in parameters:
            name, _, argument = parameter.partition("=")
            if name.strip().lower() != "refresher":
                continue
            match argument.strip().lower():
                case "uac":
                    refresher = "uac"
                case "uas":
                    refresher = "uas"
                case _:
                    raise ParseError("bad Session-Expires", category="header")
        return cls(int(delta), refresher)

    @classmethod
    def of(cls, message: Request | Response) -> SessionExpires | None:
        """The message's ``Session-Expires`` (or compact ``x``), if valid."""
        value = message.headers.get("Session-Expires")
        if value is None:
            return None
        try:
            return cls.parse(value)
        except ParseError:
            return None

    def __str__(self) -> str:
        if self.refresher is None:
            return str(self.delta)
        return f"{self.delta};refresher={self.refresher}"


def supports_timer(message: Request | Response) -> bool:
    """Whether ``message`` lists ``timer`` in Supported or Require."""
    return OPTION_TAG in (option_tags(message, "Supported") | option_tags(message))


def negotiate(
    request: Request, *, wanted: int, minimum: int = MIN_SE
) -> SessionExpires | int:
    """Session timer for a 2xx to ``request`` (RFC 4028 §9).

    Returns the :class:`SessionExpires` to put in the 2xx, or, when the
    requested interval is below ``minimum`` and the UAC understands
    timers, the ``Min-SE`` for a ``422`` (a UAC that does not would not
    understand the 422, so it gets ``minimum`` instead). A request without
    ``Session-Expires`` gets ``wanted``, raised to its ``Min-SE``. The
    refresher is the one the UAC asked for, else the UAC when it supports
    timers, else this side.
    """
    requested = SessionExpires.of(request)
    supported = supports_timer(request)
    floor = 0  # the request's own Min-SE: our interval must not go below it
    with contextlib.suppress(ParseError):
        value = request.headers.get("Min-SE", "").partition(";")[0]
        floor = SessionExpires.parse(value).delta
    delta = requested.delta if requested else max(wanted, minimum, floor)
    if delta < minimum:
        if supported:
            return minimum
        delta = minimum
    refresher = requested.refresher if requested else None
    if refresher is None or not supported:
        refresher = "uac" if supported else "uas"
    return SessionExpires(delta, refresher)


def expiry_delay(delta: int) -> float:
    """Seconds the side that does not refresh waits before sending BYE.

    The session ends ``min(32, delta / 3)`` seconds before it expires
    (§10), so a refresh that is late but on its way still makes it.
    """
    return delta - min(32, delta / 3)
