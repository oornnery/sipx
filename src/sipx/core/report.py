"""How a call went: :class:`CallReport`, the record of its end."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

type EndedBy = Literal["local", "remote", "timeout", "error"]


@dataclass(frozen=True, slots=True, kw_only=True)
class CallReport:
    """The final report of one call, outgoing or incoming.

    Times are seconds on the event loop's clock (``loop.time()``).

    Attributes:
        status_code: final response to the INVITE, ``200`` for an answered
            call; ``None`` when there was none to report: nobody answered,
            or the setup failed before the response was kept.
        reason: its reason phrase, ``""`` when there was none.
        setup_seconds: from the INVITE to its final response.
        answered_at: when the call was answered, ``None`` if it never was.
        ended_at: when it ended.
        ended_by: ``"local"`` (this side), ``"remote"`` (the peer),
            ``"timeout"`` (nobody answered, no ACK, session timer) or
            ``"error"``.
        end_reason: the ``Reason`` header (RFC 3326) of the BYE, CANCEL or
            refusal when there was one, else short text such as ``"BYE"``.
    """

    status_code: int | None
    reason: str
    setup_seconds: float
    answered_at: float | None
    ended_at: float
    ended_by: EndedBy
    end_reason: str

    @property
    def duration(self) -> float:
        """Seconds connected; ``0.0`` for a call that was never answered."""
        if self.answered_at is None:
            return 0.0
        return self.ended_at - self.answered_at
