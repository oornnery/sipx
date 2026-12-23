"""Event, Subscription-State and message/sipfrag, sans-I/O.

These are the header and body formats of SIP event notification. A
subscriber sends SUBSCRIBE with an ``Event`` header; the notifier answers
with NOTIFY requests that carry ``Subscription-State`` and a body in the
event package's format. REFER uses the same machinery with
``Event: refer`` and ``message/sipfrag`` bodies that report the progress of
the referred request.

:class:`sipx.AsyncUserAgent` builds on these in :meth:`~sipx.AsyncUserAgent.subscribe`
and :meth:`sipx.Call.refer`.

RFCs observed:

 * RFC 6665: SIP-Specific Event Notification
 * RFC 3515: The SIP Refer Method
 * RFC 3420: Internet Media Type message/sipfrag
"""

from __future__ import annotations

from dataclasses import dataclass

from sipx.core.errors import ParseError
from sipx.core.message.headers import is_token

ACTIVE, PENDING, TERMINATED = "active", "pending", "terminated"


def _parameters(text: str, category: str) -> tuple[str, dict[str, str]]:
    value, *rest = text.split(";")
    parameters: dict[str, str] = {}
    for item in rest:
        name, _, argument = item.partition("=")
        name = name.strip().lower()
        if not is_token(name):
            raise ParseError("header parameter is malformed", category=category)
        parameters[name] = argument.strip().strip('"')
    return value.strip(), parameters


def _seconds(value: str | None, category: str) -> int | None:
    if value is None:
        return None
    if not value.isdecimal() or len(value) > 10:
        raise ParseError("header delta-seconds is malformed", category=category)
    return int(value)


@dataclass(frozen=True, slots=True)
class Event:
    """The Event header: an event package and an optional ``id``."""

    package: str
    id: str | None = None

    @classmethod
    def parse(cls, value: str) -> Event:
        """Parse ``"presence"`` or ``"refer;id=93809824"``.

        Raises:
            ParseError: the package is not a token (``category == "invalid-event"``).
        """
        package, parameters = _parameters(value, "invalid-event")
        if not is_token(package):
            raise ParseError("Event package is malformed", category="invalid-event")
        return cls(package.lower(), parameters.get("id"))

    def matches(self, other: Event) -> bool:
        """Same package and id: the NOTIFY belongs to the subscription."""
        return self.package == other.package and self.id == other.id

    def __str__(self) -> str:
        return self.package if self.id is None else f"{self.package};id={self.id}"


@dataclass(frozen=True, slots=True)
class SubscriptionState:
    """The Subscription-State header of a NOTIFY (RFC 6665 §8.2.3).

    ``state`` is lower-cased; states other than active, pending and
    terminated are kept as given.
    """

    state: str
    expires: int | None = None
    reason: str | None = None
    retry_after: int | None = None

    @classmethod
    def parse(cls, value: str) -> SubscriptionState:
        """Parse ``"active;expires=3600"`` or ``"terminated;reason=timeout"``.

        Raises:
            ParseError: malformed (``category == "invalid-subscription-state"``).
        """
        category = "invalid-subscription-state"
        state, parameters = _parameters(value, category)
        if not is_token(state):
            raise ParseError("Subscription-State is malformed", category=category)
        return cls(
            state.lower(),
            _seconds(parameters.get("expires"), category),
            parameters.get("reason"),
            _seconds(parameters.get("retry-after"), category),
        )

    @property
    def is_terminated(self) -> bool:
        """``True`` for ``terminated``: the subscription is over."""
        return self.state == TERMINATED

    def __str__(self) -> str:
        text = self.state
        for name, value in (
            ("expires", self.expires),
            ("reason", self.reason),
            ("retry-after", self.retry_after),
        ):
            if value is not None:
                text += f";{name}={value}"
        return text


def sipfrag_status(body: bytes) -> int:
    """Status code of a ``message/sipfrag`` body such as ``SIP/2.0 180 Ringing``.

    Raises:
        ParseError: the first line is not a SIP status line
            (``category == "invalid-sipfrag"``).
    """
    line = body.split(b"\n", 1)[0].strip()
    parts = line.split(None, 2)
    if (
        len(parts) < 2
        or parts[0] != b"SIP/2.0"
        or len(parts[1]) != 3
        or not parts[1].isdigit()
    ):
        raise ParseError("sipfrag is not a status line", category="invalid-sipfrag")
    code = int(parts[1])
    if not 100 <= code <= 699:
        raise ParseError("sipfrag status out of range", category="invalid-sipfrag")
    return code


def sipfrag(status_code: int, reason: str) -> bytes:
    """A ``message/sipfrag`` body reporting ``status_code`` (RFC 3515 §2.4.5)."""
    return f"SIP/2.0 {status_code} {reason}\r\n".encode()
