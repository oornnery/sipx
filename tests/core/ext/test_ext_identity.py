import pytest

from sipx.core.errors import ParseError
from sipx.core.ext.identity import (
    asserted_identities,
    diversions,
    history_info,
    preferred_identities,
    privacy,
)
from sipx.core.message import Request
from sipx.core.message.uri import TelURI


def request(*headers: tuple[str, str]) -> Request:
    return Request(
        "INVITE",
        "sip:bob@example.com",
        headers=[
            ("Via", "SIP/2.0/UDP 192.0.2.1;branch=z9hG4bK1"),
            ("From", "<sip:alice@example.com>;tag=a"),
            ("To", "<sip:bob@example.com>"),
            ("Call-ID", "c"),
            ("CSeq", "1 INVITE"),
            *headers,
        ],
    )


def test_asserted_identity_and_privacy() -> None:
    message = request(
        ("P-Asserted-Identity", '"Alice" <sip:alice@example.com>, <tel:+15551234>'),
        ("P-Preferred-Identity", "<sip:alice@example.com>"),
        ("Privacy", "id; Header"),
    )
    sip, tel = asserted_identities(message)
    assert str(sip) == '"Alice" <sip:alice@example.com>'
    assert isinstance(tel.uri, TelURI) and tel.uri.number == "+15551234"
    assert str(preferred_identities(message)[0]) == "<sip:alice@example.com>"
    with pytest.raises(ParseError):
        asserted_identities(request(("P-Asserted-Identity", "<sip:a@b>x")))
    assert privacy(message) == {"id", "header"}
    assert privacy(request()) == frozenset()


def test_history_info() -> None:
    message = request(
        ("History-Info", "<sip:bob@example.com>;index=1"),
        (
            "History-Info",
            "<sip:bob@example.com?Reason=SIP%3Bcause%3D302>;index=1.1;rc=1, "
            "<sip:carol@example.com>;index=1.1.1;mp=1.1",
        ),
    )
    first, second, third = history_info(message)
    assert (first.index, first.cause, first.tag) == ("1", None, None)
    assert (second.index, second.cause, second.tag) == ("1.1", 302, ("rc", "1"))
    assert third.tag == ("mp", "1.1")
    with pytest.raises(ParseError):
        history_info(request(("History-Info", "<sip:x@example.com>")))


def test_diversion() -> None:
    message = request(
        ("Diversion", "<sip:bob@example.com>;reason=unconditional;counter=1"),
        ("Diversion", '<sip:carol@example.com>;reason="user-busy"'),
    )
    newest, older = diversions(message)
    assert (newest.reason, newest.counter) == ("unconditional", 1)
    assert (older.reason, older.counter) == ("user-busy", None)


def test_huge_diversion_counter() -> None:
    def diverted(digits: int) -> Request:
        value = f"<sip:bob@example.com>;counter={'9' * digits}"
        return request(("Diversion", value))

    assert diversions(diverted(1500))[0].counter is None
    with pytest.raises(ParseError):  # over the name-address limit
        diversions(diverted(5000))
