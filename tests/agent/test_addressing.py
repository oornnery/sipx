"""Which address a request goes to, and which one the agent advertises."""

import asyncio
import socket

from sipx import AsyncUserAgent, Response, new_tag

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


async def test_udp_resolves_for_the_family_of_its_socket(monkeypatch) -> None:
    await options_by_name(monkeypatch, "udp")


async def test_tcp_tries_the_next_address_when_one_fails(monkeypatch) -> None:
    await options_by_name(monkeypatch, "tcp")  # nothing listens on ::1
