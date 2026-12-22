import pytest

from sipx.core.errors import TransactionError
from sipx.core.message import Request, Response
from sipx.core.message.uri import URI
from sipx.core.transaction import (
    ClientTransactionMachine,
    Deliver,
    Send,
    ServerTransactionMachine,
    TimedOut,
    client_key,
    make_ack,
    server_key,
)


def make_request(method: str = "OPTIONS") -> Request:
    return Request(
        method,
        URI.parse("sip:bob@example.com"),
        [
            ("Via", "SIP/2.0/UDP 192.0.2.1:5060;branch=z9hG4bK-abc"),
            ("Max-Forwards", "70"),
            ("Route", "<sip:proxy.example.com;lr>"),
            ("From", "<sip:alice@example.com>;tag=a"),
            ("To", "<sip:bob@example.com>"),
            ("Call-ID", "call-1"),
            ("CSeq", f"7 {method}"),
        ],
    )


def reply(request: Request, status: int) -> Response:
    return Response.for_request(request, status, to_tag=None if status < 200 else "b")


def sends(actions: list) -> list:
    return [a.message for a in actions if isinstance(a, Send)]


def test_non_invite_client_retransmits_with_backoff_then_times_out() -> None:
    request = make_request()
    tx = ClientTransactionMachine(request)
    assert tx.start(0.0) == [Send(request)]
    times = []
    now = 0.0
    while not tx.terminated:
        now = tx.next_deadline
        actions = tx.poll(now)
        if actions and isinstance(actions[0], Send):
            times.append(now)
    assert actions == [TimedOut()]
    assert now == 32.0
    gaps = [b - a for a, b in zip([0.0, *times], times, strict=False)]
    assert gaps[:5] == [0.5, 1.0, 2.0, 4.0, 4.0]


def test_non_invite_client_final_then_k() -> None:
    request = make_request()
    tx = ClientTransactionMachine(request)
    tx.start(0)
    trying = reply(request, 100)
    assert tx.receive(trying, 0.1) == [Deliver(trying)]
    assert tx.state == "proceeding"
    # Proceeding retransmits every T2.
    first = tx.next_deadline
    tx.poll(first)
    assert tx.next_deadline == first + 4.0
    ok = reply(request, 200)
    assert tx.receive(ok, 1) == [Deliver(ok)]
    assert tx.state == "completed"
    assert tx.receive(ok, 1.5) == []  # retransmission absorbed
    assert tx.next_deadline == 6.0  # K = T4
    assert tx.poll(6.0) == []
    assert tx.terminated


def test_reliable_transport_has_no_retransmits_and_zero_waits() -> None:
    request = make_request()
    tx = ClientTransactionMachine(request, reliable=True)
    tx.start(0)
    assert tx.next_deadline == 32.0
    tx.receive(reply(request, 200), 1)
    assert tx.next_deadline == 1
    tx.poll(1)
    assert tx.terminated


def test_invite_client_non_2xx_sends_ack() -> None:
    request = make_request("INVITE")
    tx = ClientTransactionMachine(request)
    tx.start(0)
    assert tx.poll(0.5) == [Send(request)]  # timer A
    ringing = reply(request, 180)
    assert tx.receive(ringing, 0.6) == [Deliver(ringing)]
    assert tx.next_deadline is None  # A and B stop in Proceeding
    busy = reply(request, 486)
    actions = tx.receive(busy, 1)
    ack = sends(actions)[0]
    assert ack is tx.ack
    assert ack.method == "ACK"
    assert actions[1] == Deliver(busy)
    assert tx.receive(busy, 2) == [Send(ack)]
    assert tx.poll(33) == []
    assert tx.terminated


def test_invite_client_2xx_enters_accepted() -> None:
    request = make_request("INVITE")
    tx = ClientTransactionMachine(request)
    tx.start(0)
    ok = reply(request, 200)
    assert tx.receive(ok, 1) == [Deliver(ok)]
    assert tx.state == "accepted"
    assert tx.receive(ok, 2) == [Deliver(ok)]  # dialog layer re-ACKs
    assert tx.poll(1 + 32) == []
    assert tx.terminated


def test_invite_client_timer_b() -> None:
    tx = ClientTransactionMachine(make_request("INVITE"))
    tx.start(0)
    actions = tx.poll(32)
    assert actions[-1] == TimedOut()
    assert tx.terminated
    assert tx.receive(reply(tx.request, 200), 33) == []


def test_make_ack_fields() -> None:
    request = make_request("INVITE")
    response = reply(request, 486)
    ack = make_ack(request, response)
    assert ack.uri == request.uri
    assert ack.cseq.number == 7 and ack.cseq.method == "ACK"
    assert ack.headers["To"].endswith("tag=b")
    assert ack.via.branch == request.via.branch
    assert ack.headers.get_all("Route") == ("<sip:proxy.example.com;lr>",)


def test_start_twice_and_ack_rejected() -> None:
    tx = ClientTransactionMachine(make_request())
    tx.start(0)
    with pytest.raises(TransactionError):
        tx.start(0)
    with pytest.raises(TransactionError):
        ClientTransactionMachine(make_request("ACK"))
    with pytest.raises(TransactionError):
        ServerTransactionMachine(make_request("ACK"))
    with pytest.raises(ValueError):
        ClientTransactionMachine(make_request(), t1=5, t2=4)


def test_non_invite_server() -> None:
    request = make_request()
    tx = ServerTransactionMachine(request)
    assert tx.receive(request, 0) == []  # Trying absorbs
    trying = reply(request, 100)
    assert tx.respond(trying, 0.1) == [Send(trying)]
    assert tx.receive(request, 0.2) == [Send(trying)]
    ok = reply(request, 200)
    assert tx.respond(ok, 0.3) == [Send(ok)]
    assert tx.receive(request, 0.4) == [Send(ok)]
    with pytest.raises(TransactionError):
        tx.respond(ok, 0.5)
    assert tx.next_deadline == pytest.approx(32.3)
    tx.poll(40)
    assert tx.terminated


def test_invite_server_non_2xx_waits_for_ack() -> None:
    request = make_request("INVITE")
    tx = ServerTransactionMachine(request)
    busy = reply(request, 486)
    tx.respond(busy, 0)
    assert tx.poll(0.5) == [Send(busy)]  # timer G
    assert tx.poll(1.5) == [Send(busy)]
    assert tx.receive(request, 1.6) == [Send(busy)]
    ack = make_ack(request, busy)
    assert tx.receive(ack, 2) == []
    assert tx.state == "confirmed"
    assert tx.next_deadline == 7.0  # I = T4
    tx.poll(7)
    assert tx.terminated


def test_invite_server_timer_h() -> None:
    request = make_request("INVITE")
    tx = ServerTransactionMachine(request, reliable=True)
    tx.respond(reply(request, 500), 0)
    assert tx.poll(32) == [TimedOut()]


def test_invite_server_2xx_accepted_absorbs() -> None:
    request = make_request("INVITE")
    tx = ServerTransactionMachine(request)
    tx.respond(reply(request, 180), 0)
    tx.respond(reply(request, 200), 1)
    assert tx.state == "accepted"
    assert tx.receive(request, 2) == []
    tx.poll(33)
    assert tx.terminated


def test_keys() -> None:
    invite = make_request("INVITE")
    ack = make_ack(invite, reply(invite, 486))
    assert server_key(ack) == server_key(invite)
    assert server_key(invite) == ("z9hG4bK-abc", "192.0.2.1:5060", "INVITE")
    assert client_key(reply(invite, 200)) == ("z9hG4bK-abc", "INVITE")
    cancel = Request("CANCEL", invite.uri, invite.headers.copy())
    cancel.headers["CSeq"] = "7 CANCEL"
    assert client_key(cancel) != client_key(invite)
    legacy = make_request()
    legacy.headers["Via"] = "SIP/2.0/UDP host;branch=1234"
    with pytest.raises(TransactionError):
        server_key(legacy)
