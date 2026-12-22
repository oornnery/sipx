"""Reliable provisional responses and PRACK, sans-I/O.

A UAS that sends ``Require: 100rel`` and an ``RSeq`` on a 1xx wants that
response acknowledged with PRACK, typically because it carries the SDP
answer for early media. The UAC sends PRACK inside the early dialog, with
``RAck: <RSeq> <CSeq number> <CSeq method>``, for each new reliable 1xx in
RSeq order::

    if is_reliable(response) and tracker.accept(response):
        prack = make_prack(early_dialog, response)

:class:`sipx.AsyncUserAgent` does this for every INVITE it sends (and
advertises ``Supported: 100rel``). As a UAS it sends reliable 1xx through
:meth:`sipx.AsyncUserAgent.provisional` and matches each PRACK by its RAck.

RFCs observed:

 * RFC 3262: Reliability of Provisional Responses in SIP
"""

from __future__ import annotations

from dataclasses import dataclass

from sipx.core.dialog import Dialog, DialogId, dialog_id_of
from sipx.core.errors import ParseError
from sipx.core.message import Request, Response, option_tags

OPTION_TAG = "100rel"


@dataclass(frozen=True, slots=True)
class RAck:
    """The RAck header: which reliable provisional a PRACK acknowledges."""

    rseq: int
    cseq: int
    method: str

    @classmethod
    def parse(cls, value: str) -> RAck:
        """Parse ``"1 314159 INVITE"``.

        Raises:
            ParseError: not three fields or numbers out of range
                (``category == "invalid-rack"``).
        """
        parts = value.split()
        # Length is checked before int(): a peer chooses this text.
        if len(parts) != 3 or not all(
            len(n) <= 10 and n.isdecimal() for n in parts[:2]
        ):
            raise ParseError("RAck header is malformed", category="invalid-rack")
        rseq, cseq = int(parts[0]), int(parts[1])
        if not 1 <= rseq < 2**32 or not cseq < 2**32:
            raise ParseError("RAck number out of range", category="invalid-rack")
        return cls(rseq, cseq, parts[2])

    def __str__(self) -> str:
        return f"{self.rseq} {self.cseq} {self.method}"


def rseq_of(response: Response) -> int:
    """The RSeq of a reliable provisional response.

    Raises:
        ParseError: missing or not 1 to 2**32-1 (``category == "invalid-rseq"``).
    """
    value = response.headers.get("RSeq", "").strip()
    if len(value) > 10 or not value.isdecimal() or not 1 <= int(value) < 2**32:
        raise ParseError("RSeq header is missing or invalid", category="invalid-rseq")
    return int(value)


def is_reliable(response: Response) -> bool:
    """True for a 101-199 response that requires 100rel (RFC 3262 §4)."""
    return 101 <= response.status_code < 200 and OPTION_TAG in option_tags(response)


class RSeqTracker:
    """Decide which reliable provisionals to PRACK, per early dialog.

    The first one seen in a dialog is accepted; afterwards only RSeq one
    higher than the last. Retransmissions and out-of-order responses are
    rejected and must not be processed further (§4).
    """

    __slots__ = ("_last",)

    def __init__(self) -> None:
        self._last: dict[DialogId, int] = {}

    def accept(self, response: Response) -> bool:
        """``True`` when ``response`` is a reliable provisional to process and PRACK.

        Records its RSeq. ``False`` for a retransmission, an RSeq out of
        order, an unreliable response or one without a dialog.
        """
        dialog_id = dialog_id_of(response, incoming=True)
        if dialog_id is None or not is_reliable(response):
            return False
        try:
            rseq = rseq_of(response)
        except ParseError:
            return False
        last = self._last.get(dialog_id)
        if last is not None and rseq != last + 1:
            return False
        self._last[dialog_id] = rseq
        return True

    def forget(self, call_id: str) -> None:
        """Drop the state of every early dialog of ``call_id``."""
        for dialog_id in [d for d in self._last if d.call_id == call_id]:
            del self._last[dialog_id]


def make_prack(dialog: Dialog, response: Response) -> Request:
    """PRACK for reliable provisional ``response`` inside its early dialog.

    Via is left to the driver, as for any :meth:`Dialog.create_request`.

    Raises:
        ParseError: the response has no valid RSeq.
        DialogError: the dialog is terminated.
    """
    cseq = response.cseq
    rack = RAck(rseq_of(response), cseq.number, cseq.method)
    return dialog.create_request("PRACK", headers=[("RAck", str(rack))])
