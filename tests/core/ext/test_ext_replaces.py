import pytest

from sipx.core.dialog import Dialog
from sipx.core.errors import ParseError
from sipx.core.ext.replaces import Replaces, with_replaces
from sipx.core.message import Request, Response
from sipx.core.message.uri import URI

INVITE = Request(
    "INVITE",
    "sip:carol@example.com",
    headers=[
        ("Via", "SIP/2.0/UDP 10.0.0.1;branch=z9hG4bK1"),
        ("From", "<sip:alice@example.com>;tag=alice"),
        ("To", "<sip:carol@example.com>"),
        ("Call-ID", "ac@10.0.0.1"),
        ("CSeq", "1 INVITE"),
        ("Contact", "<sip:alice@10.0.0.1>"),
    ],
)
OK = Response.for_request(
    INVITE, 200, to_tag="carol", headers=[("Contact", "<sip:carol@10.0.0.3>")]
)


def test_parse_and_format() -> None:
    value = "ac@10.0.0.1;to-tag=carol;from-tag=alice;early-only"
    parsed = Replaces.parse(value)
    assert parsed == Replaces("ac@10.0.0.1", "carol", "alice", early_only=True)
    assert str(parsed) == value
    assert Replaces.parse(" c1 ; from-tag=b ; to-tag=a ") == Replaces("c1", "a", "b")
    for bad in ("", ";to-tag=a;from-tag=b", "c1;to-tag=a", "c1;from-tag=b"):
        with pytest.raises(ParseError):
            Replaces.parse(bad)


def test_the_transferor_names_the_dialog_the_target_holds() -> None:
    alice = Dialog.from_uac(INVITE, OK)
    carol = Dialog.from_uas(INVITE, OK)
    replaces = Replaces.for_dialog(alice)
    assert replaces == Replaces("ac@10.0.0.1", to_tag="carol", from_tag="alice")
    assert replaces.matches(carol)
    assert not replaces.matches(alice)  # the tags are the target's view


def test_with_replaces_escapes_for_refer_to() -> None:
    uri = with_replaces(
        "sip:carol@example.com;transport=tcp", Replaces("a@b", "x", "y")
    )
    assert uri.to_wire() == (
        "sip:carol@example.com;transport=tcp?Replaces=a%40b%3Bto-tag%3Dx%3Bfrom-tag%3Dy"
    )
    assert URI.parse(uri.to_wire()) == uri
