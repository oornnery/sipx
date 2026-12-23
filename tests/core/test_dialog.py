import pytest

from sipx.core.dialog import Dialog, DialogId, dialog_id_of
from sipx.core.errors import DialogError
from sipx.core.message import Request, Response
from sipx.core.message.uri import URI, NameAddress


def make_invite(**extra: str) -> Request:
    return Request(
        "INVITE",
        URI.parse("sip:bob@example.com"),
        [
            ("Via", "SIP/2.0/UDP 192.0.2.1;branch=z9hG4bK-1"),
            ("From", "<sip:alice@example.com>;tag=a"),
            ("To", "<sip:bob@example.com>"),
            ("Call-ID", "call-1"),
            ("CSeq", "5 INVITE"),
            ("Contact", "<sip:alice@192.0.2.1>"),
            *extra.items(),
        ],
    )


def make_response(request: Request, status: int, *routes: str) -> Response:
    headers = [("Contact", "<sip:bob@192.0.2.2>")]
    headers += [("Record-Route", route) for route in routes]
    return Response.for_request(request, status, to_tag="b", headers=headers)


def test_dialog_id_of() -> None:
    invite = make_invite()
    response = make_response(invite, 200)
    assert dialog_id_of(invite, incoming=True) is None
    assert dialog_id_of(response, incoming=True) == DialogId("call-1", "a", "b")
    assert dialog_id_of(response, incoming=False) == DialogId("call-1", "b", "a")


def test_uac_dialog_and_loose_routing() -> None:
    invite = make_invite()
    response = make_response(
        invite, 200, "<sip:p2.example.com;lr>", "<sip:p1.example.com;lr>"
    )
    dialog = Dialog.from_uac(invite, response)
    assert dialog.state == "confirmed"
    assert dialog.id == DialogId("call-1", "a", "b")
    assert dialog.remote_target == URI.parse("sip:bob@192.0.2.2")
    assert [r.to_wire() for r in dialog.route_set] == [
        "<sip:p1.example.com;lr>",
        "<sip:p2.example.com;lr>",
    ]
    bye = dialog.create_request("BYE")
    assert bye.uri == URI.parse("sip:bob@192.0.2.2")
    assert bye.headers.get_all("Route") == (
        "<sip:p1.example.com;lr>",
        "<sip:p2.example.com;lr>",
    )
    assert bye.cseq.number == 6
    assert bye.from_address.tag == "a" and bye.to_address.tag == "b"
    ack = dialog.create_request("ACK")
    assert ack.cseq.number == 5 and ack.cseq.method == "ACK"


def test_strict_routing() -> None:
    invite = make_invite()
    dialog = Dialog.from_uac(invite, make_response(invite, 200, "<sip:strict.example>"))
    request = dialog.create_request("BYE")
    assert request.uri == URI.parse("sip:strict.example")
    assert request.headers.get_all("Route") == ("<sip:bob@192.0.2.2>",)


def test_uas_dialog() -> None:
    invite = make_invite(**{"Record-Route": "<sip:p1;lr>, <sip:p2;lr>"})
    ringing = make_response(invite, 180)
    dialog = Dialog.from_uas(invite, ringing)
    assert dialog.state == "early"
    assert dialog.id == DialogId("call-1", "b", "a")
    assert dialog.remote_target == URI.parse("sip:alice@192.0.2.1")
    assert [r.to_wire() for r in dialog.route_set] == ["<sip:p1;lr>", "<sip:p2;lr>"]
    assert dialog.remote_cseq == 5
    dialog.confirm()
    request = dialog.create_request("BYE")
    assert request.cseq.number == 1
    assert request.from_address.tag == "b"


def test_in_dialog_requests_keep_the_peers_tel_uri() -> None:
    invite = make_invite()
    invite.headers["From"] = "<tel:+1-555>;tag=a"
    dialog = Dialog.from_uas(invite, make_response(invite, 200))
    assert dialog.create_request("BYE").headers["To"] == "<tel:+1-555>;tag=a"


def test_early_dialog_confirmed_by_2xx_with_new_routes() -> None:
    invite = make_invite()
    dialog = Dialog.from_uac(invite, make_response(invite, 180, "<sip:old;lr>"))
    assert dialog.state == "early"
    ok = make_response(invite, 200, "<sip:new;lr>")
    ok.headers["Contact"] = "<sip:bob@198.51.100.7>"
    dialog.receive_response(ok)
    assert dialog.state == "confirmed"
    assert dialog.route_set == (NameAddress.parse("<sip:new;lr>"),)
    assert dialog.remote_target == URI.parse("sip:bob@198.51.100.7")


def test_early_dialog_terminated_by_failure() -> None:
    invite = make_invite()
    dialog = Dialog.from_uac(invite, make_response(invite, 183))
    dialog.receive_response(Response.for_request(invite, 486, to_tag="b"))
    assert dialog.state == "terminated"
    with pytest.raises(DialogError):
        dialog.create_request("BYE")


def test_receive_request_cseq_and_target_refresh() -> None:
    invite = make_invite()
    dialog = Dialog.from_uas(invite, make_response(invite, 200))
    reinvite = make_invite(CSeq="6 INVITE")
    reinvite.headers["CSeq"] = "6 INVITE"
    reinvite.headers["Contact"] = "<sip:alice@203.0.113.5>"
    assert dialog.receive_request(reinvite)
    assert dialog.remote_target == URI.parse("sip:alice@203.0.113.5")
    assert not dialog.receive_request(reinvite)  # replay / out of order
    ack = Request("ACK", invite.uri, reinvite.headers.copy())
    ack.headers["CSeq"] = "6 ACK"
    assert dialog.receive_request(ack)


@pytest.mark.parametrize(
    ("status", "contact"),
    [(100, "<sip:x>"), (486, "<sip:x>"), (200, None), (200, "<sip:x>, <sip:y>")],
)
def test_responses_that_cannot_create_dialogs(status: int, contact: str | None) -> None:
    invite = make_invite()
    response = Response.for_request(invite, status, to_tag="b")
    if contact:
        response.headers["Contact"] = contact
    with pytest.raises(DialogError):
        Dialog.from_uac(invite, response)


def test_wildcard_record_route_creates_no_dialog() -> None:
    invite = make_invite()
    with pytest.raises(DialogError, match="Record-Route"):
        Dialog.from_uac(invite, make_response(invite, 200, "*"))


def test_missing_to_tag() -> None:
    invite = make_invite()
    response = Response.for_request(
        invite, 200, headers=[("Contact", "<sip:bob@192.0.2.2>")]
    )
    with pytest.raises(DialogError):
        Dialog.from_uac(invite, response)


def test_secure_flag() -> None:
    invite = make_invite()
    invite = Request("INVITE", URI.parse("sips:bob@example.com"), invite.headers)
    assert Dialog.from_uac(invite, make_response(invite, 200)).secure


@pytest.mark.parametrize(
    ("name", "value"),
    [("Contact", "<sip:bob@192.0.2.2"), ("Record-Route", "<sip:p;lr")],
)
def test_malformed_dialog_headers_are_dialog_errors(name: str, value: str) -> None:
    invite = make_invite()
    response = make_response(invite, 200)
    response.headers[name] = value
    with pytest.raises(DialogError):
        Dialog.from_uac(invite, response)
    good = Dialog.from_uac(invite, make_response(invite, 180))
    with pytest.raises(DialogError):
        good.receive_response(response)
    invite.headers[name] = value
    with pytest.raises(DialogError):
        Dialog.from_uas(invite, make_response(make_invite(), 200))
    response.headers[name] = make_response(invite, 200).headers.get(name, "<sip:a@b>")
    response.headers["To"] = "<x"
    with pytest.raises(DialogError):
        Dialog.from_uac(make_invite(), response)
