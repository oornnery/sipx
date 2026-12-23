import pytest

from sipx.core.errors import ParseError
from sipx.core.ext.timer import SessionExpires, expiry_delay, negotiate
from sipx.core.message import Request, parse_message


def invite(*headers: str) -> Request:
    lines = [
        "INVITE sip:bob@example.com SIP/2.0",
        "Via: SIP/2.0/UDP 192.0.2.1;branch=z9hG4bK1",
        "Max-Forwards: 70",
        "From: <sip:alice@example.com>;tag=a",
        "To: <sip:bob@example.com>",
        "Call-ID: c",
        "CSeq: 1 INVITE",
        "Contact: <sip:alice@192.0.2.1>",
        *headers,
    ]
    message = parse_message(("\r\n".join(lines) + "\r\n\r\n").encode())
    assert isinstance(message, Request)
    return message


def test_session_expires_header() -> None:
    assert SessionExpires.parse("1800;refresher=uac") == SessionExpires(1800, "uac")
    assert SessionExpires.parse("90") == SessionExpires(90)
    assert str(SessionExpires(600, "uas")) == "600;refresher=uas"
    for bad in ("0", "x", "90;refresher=me"):
        with pytest.raises(ParseError):
            SessionExpires.parse(bad)
    assert SessionExpires.of(invite("x: 300")) == SessionExpires(300)


def test_negotiate() -> None:
    supported = "Supported: timer"
    assert negotiate(invite(supported), wanted=1800) == SessionExpires(1800, "uac")
    assert negotiate(invite(), wanted=1800) == SessionExpires(1800, "uas")
    requested = invite(supported, "Session-Expires: 600;refresher=uas")
    assert negotiate(requested, wanted=1800) == SessionExpires(600, "uas")
    # Too short: 422 for a UAC that understands it, raised otherwise.
    assert negotiate(invite(supported, "Session-Expires: 60"), wanted=1800) == 90
    assert negotiate(invite("Session-Expires: 60"), wanted=1800) == SessionExpires(
        90, "uas"
    )
    assert expiry_delay(1800) == 1768
    assert expiry_delay(90) == 60


def test_negotiate_respects_the_min_se_of_the_request() -> None:
    asked = invite("Supported: timer", "Min-SE: 1800;x=y")
    assert negotiate(asked, wanted=600) == SessionExpires(1800, "uac")
    assert negotiate(invite("Min-SE: x"), wanted=600) == SessionExpires(600, "uas")


def test_huge_delta_is_refused() -> None:
    huge = "9" * 5000
    with pytest.raises(ParseError):
        SessionExpires.parse(huge)
    assert SessionExpires.of(invite(f"Session-Expires: {huge}")) is None
