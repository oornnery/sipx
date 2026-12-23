import pytest

from sipx.core.dialog import Dialog
from sipx.core.errors import ParseError
from sipx.core.ext.prack import (
    RAck,
    RSeqTracker,
    is_reliable,
    make_prack,
    rseq_of,
)
from sipx.core.message import Request, Response

INVITE = Request(
    "INVITE",
    "sip:bob@example.com",
    headers=[
        ("Via", "SIP/2.0/UDP 10.0.0.1;branch=z9hG4bK1"),
        ("From", "<sip:alice@example.com>;tag=a"),
        ("To", "<sip:bob@example.com>"),
        ("Call-ID", "c1"),
        ("CSeq", "7 INVITE"),
        ("Contact", "<sip:alice@10.0.0.1>"),
    ],
)


def provisional(rseq: int | None, tag: str = "b", require: str = "100rel") -> Response:
    headers = [("Contact", "<sip:bob@10.0.0.2>"), ("Require", require)]
    if rseq is not None:
        headers.append(("RSeq", str(rseq)))
    return Response.for_request(INVITE, 183, to_tag=tag, headers=headers)


def test_rack() -> None:
    assert RAck.parse("1 314159 INVITE") == RAck(1, 314159, "INVITE")
    assert str(RAck(1, 2, "INVITE")) == "1 2 INVITE"
    for bad in ("", "1 2", "x 2 INVITE", "0 2 INVITE"):
        with pytest.raises(ParseError):
            RAck.parse(bad)


def test_reliability_and_rseq() -> None:
    assert is_reliable(provisional(1))
    assert is_reliable(provisional(1, require="timer, 100REL"))
    assert not is_reliable(provisional(1, require="timer"))
    with pytest.raises(ParseError):
        rseq_of(provisional(None))


def test_tracker_orders_rseq_per_dialog() -> None:
    tracker = RSeqTracker()
    assert tracker.accept(provisional(5))
    assert not tracker.accept(provisional(5))  # retransmission
    assert not tracker.accept(provisional(7))  # out of order
    assert tracker.accept(provisional(6))
    assert tracker.accept(provisional(1, tag="other"))  # another fork
    assert not tracker.accept(provisional(None))
    tracker.forget("c1")
    assert tracker.accept(provisional(5))


def test_make_prack() -> None:
    response = provisional(3)
    dialog = Dialog.from_uac(INVITE, response)
    prack = make_prack(dialog, response)
    assert prack.method == "PRACK"
    assert prack.headers["RAck"] == "3 7 INVITE"
    assert prack.cseq.number == 8
    assert str(prack.uri) == "sip:bob@10.0.0.2"


def test_huge_numbers_are_parse_errors() -> None:
    huge = "9" * 5000
    for value in (f"{huge} 1 INVITE", f"1 {huge} INVITE"):
        with pytest.raises(ParseError):
            RAck.parse(value)
    response = provisional(None)
    response.headers.add("RSeq", huge)
    with pytest.raises(ParseError):
        rseq_of(response)
