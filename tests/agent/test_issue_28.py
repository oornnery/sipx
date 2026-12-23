"""Issue 28: a 2xx without Contact, and where responses go."""

import asyncio
import contextlib
import socket

import pytest

from sipx import AsyncUserAgent, DialogError, Request, Response
from sipx.core.limits import Limits
from sipx.core.message import parse_message


def settings(**extra) -> dict:
    return dict(
        local_address=("127.0.0.1", 0),
        aor="sip:alice@example.com",
        **extra,
    )


@contextlib.contextmanager
def udp(host: str = "127.0.0.1", port: int = 0):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((host, port))
        sock.setblocking(False)
        yield sock


async def receive(sock: socket.socket) -> tuple[Request | Response, tuple[str, int]]:
    async with asyncio.timeout(1):
        data, source = await asyncio.get_running_loop().sock_recvfrom(sock, 65535)
    return parse_message(data), source


TWO = [("Contact", "<sip:a@127.0.0.1>"), ("Contact", "<sip:b@127.0.0.1>")]


@pytest.mark.parametrize(
    ("contacts", "early"), [([], False), (TWO, False), (TWO, True)]
)
async def test_a_2xx_without_a_usable_contact_is_acked_and_ended(
    contacts: list[tuple[str, str]], early: bool
) -> None:
    with udp() as peer:
        uri = f"sip:bob@127.0.0.1:{peer.getsockname()[1]}"
        async with AsyncUserAgent(**settings()) as ua:
            call = asyncio.create_task(ua.call(uri))
            invite, source = await receive(peer)

            def answer(request, status: int, headers=()) -> None:
                tag = None if request.to_tag else "callee"
                response = Response.for_request(
                    request, status, to_tag=tag, headers=headers
                )
                peer.sendto(response.to_bytes(), source)

            last = invite.cseq.number
            if early:  # an early dialog that already counted a PRACK
                reliable = [("Require", "100rel"), ("RSeq", "1")]
                answer(invite, 183, [("Contact", f"<{uri}>"), *reliable])
                prack, _ = await receive(peer)
                assert prack.method == "PRACK"
                answer(prack, 200)
                last = prack.cseq.number
            answer(invite, 200, contacts)
            ack, _ = await receive(peer)
            bye, _ = await receive(peer)
            assert (ack.method, bye.method) == ("ACK", "BYE")
            assert ack.uri == bye.uri == invite.uri
            assert ack.cseq.number == invite.cseq.number
            assert bye.cseq.number == last + 1
            answer(bye, 200)
            with pytest.raises(DialogError):
                await call
            assert ua.dialogs == {}


async def test_the_contact_of_the_1xx_serves_a_2xx_without_one() -> None:
    with udp() as peer:
        uri = f"sip:bob@127.0.0.1:{peer.getsockname()[1]}"
        async with AsyncUserAgent(**settings()) as ua:
            pending = asyncio.create_task(ua._invite(uri))
            invite, source = await receive(peer)
            contact = ("Contact", f"<{uri};line=2>")
            for status, headers in ((180, [contact]), (200, [])):
                response = Response.for_request(
                    invite, status, to_tag="callee", headers=headers
                )
                peer.sendto(response.to_bytes(), source)
            ack, _ = await receive(peer)
            assert ack.method == "ACK" and ack.uri.get_parameter("line") == "2"
            assert (await pending).status_code == 200


@pytest.mark.parametrize(
    ("parameters", "expected"),
    [
        ("", "sent-by"),
        (";rport", "source"),
        (";maddr=127.0.0.2", "maddr"),
        (";maddr=proxy.invalid", "sent-by"),
    ],
)
@pytest.mark.parametrize("status", [200, 400, 503])
async def test_responses_go_where_the_via_says(
    parameters: str, expected: str, status: int
) -> None:
    limits = Limits(max_server_transactions=1)
    with udp() as source, udp() as sent_by:
        port = sent_by.getsockname()[1]
        with udp("127.0.0.2", port) as maddr:
            async with AsyncUserAgent(**settings(limits=limits)) as ua:
                if status == 503:
                    ua._server_exchanges["", "", ""] = None  # full
                length = 9 if status == 400 else 0  # 9 is more than there is
                request = (
                    "OPTIONS sip:bob@example.com SIP/2.0\r\n"
                    f"Via: SIP/2.0/UDP 127.0.0.1:{port};branch=z9hG4bKx{parameters}\r\n"
                    "From: <sip:a@example.com>;tag=1\r\nTo: <sip:bob@example.com>\r\n"
                    "Call-ID: 1\r\nCSeq: 1 OPTIONS\r\nMax-Forwards: 70\r\n"
                    f"Content-Length: {length}\r\n\r\n"
                )
                source.sendto(request.encode(), ua.transport.local_address)
                sockets = {"source": source, "sent-by": sent_by, "maddr": maddr}
                response, _ = await receive(sockets[expected])
                assert response.status_code == status


async def test_a_via_without_a_port_means_5060(monkeypatch) -> None:
    async with AsyncUserAgent(**settings()) as ua:
        sent = asyncio.get_running_loop().create_future()

        async def send(data: bytes, remote: tuple[str, int]) -> None:
            sent.set_result((parse_message(data), remote))

        monkeypatch.setattr(ua.transport, "send", send)
        request = parse_message(
            b"OPTIONS sip:bob@example.com SIP/2.0\r\n"
            b"Via: SIP/2.0/UDP pc.example.com;branch=z9hG4bKx;maddr=[::1]\r\n"
            b"From: <sip:a@example.com>;tag=1\r\nTo: <sip:bob@example.com>\r\n"
            b"Call-ID: 1\r\nCSeq: 1 OPTIONS\r\nMax-Forwards: 70\r\n"
            b"Content-Length: 0\r\n\r\n"
        )
        ua._on_request(request, ("192.0.2.7", 40000))
        response, remote = await asyncio.wait_for(sent, 1)
        assert remote == ("::1", 5060)
        assert response.via.received == "192.0.2.7"  # the source, not maddr
