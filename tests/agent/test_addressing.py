"""Which address a request goes to, and which one the agent advertises."""

import asyncio
import socket

import pytest

from sipx import AsyncUserAgent, Response, TransportError, new_tag
from sipx.core.message import Request, parse_message

LOCAL = ("127.0.0.1", 0)


def dual_stack(monkeypatch, loop: asyncio.AbstractEventLoop) -> None:
    """``dual.test`` is ``::1`` first, then ``127.0.0.1``."""
    real = loop.getaddrinfo

    async def getaddrinfo(host, port, *, family=0, **kwargs):
        if host != "dual.test":
            return await real(host, port, family=family, **kwargs)
        both = [
            (socket.AF_INET6, socket.SOCK_DGRAM, 17, "", ("::1", port, 0, 0)),
            (socket.AF_INET, socket.SOCK_DGRAM, 17, "", ("127.0.0.1", port)),
        ]
        return [info for info in both if family in (0, info[0])]

    monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo)


async def answer(request) -> Response:
    return Response.for_request(request, 200, to_tag=new_tag())


async def options_by_name(monkeypatch, transport: str) -> None:
    dual_stack(monkeypatch, asyncio.get_running_loop())
    async with (
        AsyncUserAgent(local_address=LOCAL, transport=transport) as server,
        AsyncUserAgent(local_address=LOCAL, transport=transport) as client,
    ):
        server.on("OPTIONS")(answer)
        port = server.transport.local_address[1]
        async with asyncio.timeout(10):  # Windows takes 2 s to refuse
            response = await client.options(f"sip:dual.test:{port}")
        assert response.status_code == 200


async def test_tcp_contact_keeps_the_listening_port() -> None:
    async with (
        AsyncUserAgent(local_address=LOCAL, transport="tcp") as server,
        AsyncUserAgent(local_address=LOCAL, transport="tcp") as client,
    ):
        server.on("OPTIONS")(answer)
        host, port = server.transport.local_address
        await client.options(f"sip:{host}:{port};transport=tcp")
        listening = client.transport.local_address[1]
        assert f"@127.0.0.1:{listening};" in client._contact("<sip:alice@x>")


class Peer(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.received: asyncio.Queue[Request | Response] = asyncio.Queue()

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        self.received.put_nowait(parse_message(data))


async def test_a_call_from_a_tel_address_is_answered_and_ended_with_it() -> None:
    loop = asyncio.get_running_loop()
    async with AsyncUserAgent(local_address=LOCAL) as server:

        @server.on_call
        async def incoming(call) -> None:
            await (await call.answer()).bye()

        transport, peer = await loop.create_datagram_endpoint(Peer, local_addr=LOCAL)
        here = f"127.0.0.1:{transport.get_extra_info('sockname')[1]}"

        def request(method: str, to: str) -> bytes:
            return (
                f"{method} sip:bob@127.0.0.1 SIP/2.0\r\n"
                f"Via: SIP/2.0/UDP {here};branch=z9hG4bK{method}\r\n"
                f"From: <tel:+15551234> ;tag=1\r\nTo: {to}\r\nCall-ID: c\r\n"
                f"CSeq: 1 {method}\r\nMax-Forwards: 70\r\n"
                f"Contact: <sip:a@{here}>\r\nContent-Length: 0\r\n\r\n"
            ).encode()

        address = server.transport.local_address
        transport.sendto(request("INVITE", "<tel:+5511>"), address)
        async with asyncio.timeout(5):
            while not isinstance(message := await peer.received.get(), Request):
                if message.status_code == 200:
                    transport.sendto(request("ACK", message.headers["To"]), address)
        transport.sendto(Response.for_request(message, 200).to_bytes(), address)
        transport.close()

    assert message.method == "BYE"
    assert message.headers["To"] == "<tel:+15551234>;tag=1"
    assert message.headers["From"].startswith("<tel:+5511>;tag=")


async def test_udp_resolves_for_the_family_of_its_socket(monkeypatch) -> None:
    await options_by_name(monkeypatch, "udp")


async def test_tcp_tries_the_next_address_when_one_fails(monkeypatch) -> None:
    await options_by_name(monkeypatch, "tcp")  # nothing listens on ::1


async def test_tcp_keeps_to_the_address_that_answered(monkeypatch) -> None:
    dual_stack(monkeypatch, asyncio.get_running_loop())
    async with (
        AsyncUserAgent(transport="tcp", local_address=LOCAL) as server,
        AsyncUserAgent(transport="tcp", local_address=None) as ua,
    ):
        server.on("OPTIONS")(answer)
        dialled: list[str] = []
        dial = ua.transport._dial

        async def counted(remote):
            dialled.append(remote[0])
            return await dial(remote)

        monkeypatch.setattr(ua.transport, "_dial", counted)
        uri = f"sip:dual.test:{server.transport.local_address[1]}"
        for _ in range(3):
            assert (await ua.options(uri)).is_success
    assert dialled == ["::1", "127.0.0.1"]


async def test_a_message_answers_a_tel_caller_through_our_domain() -> None:
    received = asyncio.get_running_loop().create_future()
    async with AsyncUserAgent(local_address=LOCAL) as registrar:
        host, port = registrar.transport.local_address

        @registrar.on("MESSAGE")
        async def on_message(request: Request) -> int:
            received.set_result(request)
            return 200

        aor = f"sip:alice@{host}:{port}"
        async with AsyncUserAgent(aor, local_address=LOCAL) as ua:
            invite = ua.build_request("INVITE", aor, headers={"From": "<tel:+1-555>"})
            assert invite.headers["From"].startswith("<tel:+1-555>;tag=")
            answer = await ua.message(invite.from_address.uri, "call you back")
            assert answer.status_code == 200
            assert str(ua.build_request("MESSAGE", "tel:+1-555").uri) == str(
                (await received).uri
            )
    uri = (await received).uri
    assert (uri.user, uri.host, uri.port) == ("+1555", host, port)
    assert uri.get_parameter("user") == "phone"


@pytest.mark.parametrize(
    ("settings", "host"),
    [
        ({"outbound_proxy": "sip:proxy.test:5070;lr"}, "proxy.test"),
        ({"aor": '"Alice" <sip:alice@example.com>'}, "example.com"),
        ({}, None),
    ],
)
def test_the_domain_of_a_tel_number(settings, host) -> None:
    ua = AsyncUserAgent(local_address=LOCAL, **settings)
    if host is None:
        with pytest.raises(ValueError, match="needs settings"):
            ua.build_request("MESSAGE", "tel:+1555")
    else:
        assert ua.build_request("MESSAGE", "tel:+1555").uri.host == host


def test_the_to_of_a_tel_target_keeps_its_context() -> None:
    ua = AsyncUserAgent("sip:alice@example.com", local_address=LOCAL)
    request = ua.build_request("MESSAGE", "tel:123;phone-context=+1")
    assert request.to_address.uri == request.uri
    assert request.uri.get_parameter("phone-context") == "+1"
    request = ua.build_request("MESSAGE", "sip:bob@example.com;transport=tcp;x=1")
    assert request.headers["To"] == "<sip:bob@example.com;x=1>"  # §19.1.1


async def test_a_tel_target_does_not_leave_a_sips_domain_in_the_clear() -> None:
    async with AsyncUserAgent("sips:alice@127.0.0.1", local_address=LOCAL) as ua:
        with pytest.raises(TransportError, match="sips"):
            await ua.message("tel:+1555", "hello")
    async with AsyncUserAgent("sip:alice@127.0.0.1", local_address=LOCAL) as ua:
        with pytest.raises(TransportError, match="sips"):
            await ua.message("sips:bob@invalid", "hello")
