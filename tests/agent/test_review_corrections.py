"""Protocol corrections found in review: routes, guards, tags, retransmission."""

import asyncio
import contextlib
import socket

import pytest

from sipx import AsyncUserAgent, Request, Response, TransportError, new_tag
from sipx.core.message import parse_message


def settings(**extra) -> dict:
    return dict(
        local_address=("127.0.0.1", 0),
        aor="sip:alice@example.com",
        **extra,
    )


def target(ua: AsyncUserAgent) -> str:
    host, port = ua.transport.local_address
    return f"sip:bob@{host}:{port};transport={ua.settings.transport}"


@contextlib.contextmanager
def udp():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.setblocking(False)
        yield sock


async def receive(sock: socket.socket) -> tuple[Request | Response, tuple[str, int]]:
    async with asyncio.timeout(1):
        data, source = await asyncio.get_running_loop().sock_recvfrom(sock, 65535)
    return parse_message(data), source


def uri_of(sock: socket.socket) -> str:
    return f"sip:127.0.0.1:{sock.getsockname()[1]}"


async def test_a_strict_router_gets_the_requests_of_the_dialog() -> None:
    with udp() as proxy, udp() as callee:
        async with AsyncUserAgent(**settings()) as ua:
            pending = asyncio.create_task(ua._invite(uri_of(proxy)))
            invite, source = await receive(proxy)
            answer = Response.for_request(
                invite,
                200,
                to_tag="callee",
                headers=[
                    ("Record-Route", f"<{uri_of(proxy)}>"),
                    ("Contact", f"<{uri_of(callee)}>"),
                ],
            )
            proxy.sendto(answer.to_bytes(), source)
            ack, _ = await receive(proxy)
            assert ack.method == "ACK" and str(ack.uri) == uri_of(proxy)
            assert ack.headers["Route"] == f"<{uri_of(callee)}>"
            bye = asyncio.create_task(ua._bye(await pending))
            assert (await receive(proxy))[0].method == "BYE"
            bye.cancel()


async def test_an_ack_sent_again_goes_where_the_first_one_went() -> None:
    with udp() as proxy, udp() as callee:
        async with AsyncUserAgent(**settings()) as ua:
            pending = asyncio.create_task(ua._invite(uri_of(proxy)))
            invite, source = await receive(proxy)
            answer = Response.for_request(
                invite,
                200,
                to_tag="callee",
                headers=[("Contact", f"<{uri_of(callee)}>")],
            )
            for _ in range(2):  # the second one says the ACK was lost
                proxy.sendto(answer.to_bytes(), source)
                assert (await receive(callee))[0].method == "ACK"
            await pending


@pytest.mark.parametrize("first", ["INVITE", "UPDATE"])
async def test_an_offer_waits_for_the_answer_to_the_one_before(first: str) -> None:
    entered, release = asyncio.Event(), asyncio.Event()
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        async def slow(request: Request) -> Response:
            if request.to_tag is None:
                return Response.for_request(request, 200, to_tag=new_tag())
            entered.set()
            await release.wait()
            return Response.for_request(request, 200)

        server.on("INVITE")(slow)
        server.on("UPDATE")(slow)
        dialog = ua._dialog_for(await ua._invite(target(server)))
        pending = asyncio.create_task(ua.send(dialog.create_request(first)))
        await asyncio.wait_for(entered.wait(), 1)
        for method in ("UPDATE", "INVITE"):
            request = dialog.create_request(method)
            refused = await asyncio.wait_for(ua.send(request), 1)
            assert refused.status_code == 500
            assert 0 <= int(refused.headers["Retry-After"]) <= 10
        release.set()
        assert (await pending).status_code == 200
        after = await ua.send(dialog.create_request("UPDATE"))
        assert after.status_code == 200


async def test_a_2xx_over_tcp_is_sent_until_the_ack(monkeypatch) -> None:
    sent: list[Request | Response] = []
    ended = asyncio.Event()
    async with (
        AsyncUserAgent(**settings(transport="tcp", t1=0.01)) as server,
        AsyncUserAgent(**settings(transport="tcp")) as ua,
    ):
        server.on("INVITE")(lambda request: asyncio.sleep(0, 200))
        send = server.transport.send

        async def record(data: bytes, remote: tuple[str, int]) -> None:
            sent.append(message := parse_message(data))
            if isinstance(message, Request) and message.method == "BYE":
                ended.set()
            if sum(isinstance(m, Response) and m.is_success for m in sent) == 2:
                raise TransportError("send failed")  # must not end the wait
            await send(data, remote)

        monkeypatch.setattr(server.transport, "send", record)
        await ua._invite(target(server), ack=False)
        await asyncio.wait_for(ended.wait(), 3)
    assert sum(isinstance(m, Response) and m.is_success for m in sent) > 3


@pytest.mark.parametrize(
    ("method", "sender", "status"),
    [
        ("MESSAGE", "<sip:a@example.com>;tag=1", 500),
        ("OPTIONS", "<sip:a@example.com", 400),
        ("PRACK", "<sip:a@example.com>;tag=1", 400),
        ("CANCEL", "<sip:a@example.com>;tag=1", 481),
    ],
)
async def test_every_final_response_has_a_to_tag(
    method: str, sender: str, status: int
) -> None:
    async with AsyncUserAgent(**settings()) as ua:

        @ua.on("MESSAGE")
        async def broken(request: Request) -> None:
            raise RuntimeError("a bug in the application")

        with udp() as peer:
            request = (
                f"{method} sip:bob@example.com SIP/2.0\r\n"
                f"Via: SIP/2.0/UDP 127.0.0.1;rport;branch=z9hG4bKx\r\n"
                f"From: {sender}\r\nTo: <sip:bob@example.com>\r\n"
                f"Call-ID: 1\r\nCSeq: 1 {method}\r\nMax-Forwards: 70\r\n"
                "Content-Length: 0\r\n\r\n"
            )
            peer.sendto(request.encode(), ua.transport.local_address)
            response, _ = await receive(peer)
    assert response.status_code == status
    assert response.to_tag


async def test_a_call_whose_ack_cannot_be_sent_leaves_no_dialog() -> None:
    with udp() as callee:
        async with AsyncUserAgent(**settings()) as ua:
            pending = asyncio.create_task(ua.call(uri_of(callee), b"v=0\r\n"))
            invite, source = await receive(callee)
            contact = ("Contact", f"<{uri_of(callee)};transport=tcp>")
            answer = Response.for_request(
                invite, 200, to_tag="callee", headers=[contact]
            )
            callee.sendto(answer.to_bytes(), source)
            with pytest.raises(TransportError):
                await pending
            assert ua.dialogs == {} and ua._sdp == {}


async def test_a_redirect_skips_contacts_on_another_transport() -> None:
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings(max_redirects=1)) as ua,
    ):
        moved = target(server).replace("bob", "carol")

        @server.on("MESSAGE")
        async def on_message(request: Request) -> Response:
            if request.uri.user == "carol":
                return Response.for_request(request, 200, to_tag=new_tag())
            contacts = f"<sip:x@127.0.0.1;transport=tcp>;q=1, <{moved}>;q=0.5"
            return Response.for_request(
                request, 302, to_tag=new_tag(), headers=[("Contact", contacts)]
            )

        assert (await ua.message(target(server), "hi")).status_code == 200


@pytest.mark.parametrize("via", ["outbound_proxy", "Route"])
async def test_a_redirect_through_a_proxy_may_name_any_transport(via: str) -> None:
    with udp() as proxy:
        route = uri_of(proxy)
        options = {"outbound_proxy": route} if via == "outbound_proxy" else {}
        headers = [("Route", f"<{route};lr>")] if via == "Route" else []
        async with AsyncUserAgent(**settings(max_redirects=1), **options) as ua:
            pending = asyncio.create_task(
                ua.message("sip:bob@example.com", "hi", headers=headers)
            )
            for status, contacts in (
                (302, [("Contact", "<sip:carol@example.com;transport=tcp>")]),
                (200, []),
            ):
                request, source = await receive(proxy)
                answer = Response.for_request(
                    request, status, to_tag=new_tag(), headers=contacts
                )
                proxy.sendto(answer.to_bytes(), source)
            assert request.uri.user == "carol"
            assert (await pending).status_code == 200


async def test_a_fork_whose_ack_cannot_be_sent_leaves_no_dialog() -> None:
    async with AsyncUserAgent(**settings()) as ua:
        invite = ua.build_request("INVITE", "sip:bob@127.0.0.1")
        invite.headers.add("Via", "SIP/2.0/UDP 127.0.0.1;branch=z9hG4bKx")
        contact = ("Contact", "<sip:bob@127.0.0.1;transport=tcp>")
        late = Response.for_request(invite, 200, to_tag="fork", headers=[contact])
        await ua._end_fork(invite, late)
        assert ua.dialogs == {}


@pytest.mark.parametrize(
    ("ours", "parameter", "options"),
    [
        ("udp", "tcp", {}),
        ("tcp", "udp", {}),
        ("udp", "tls", {}),
        ("udp", "UDP", None),
        ("tcp", "tcp", None),
        ("udp", "tcp", {"outbound_proxy": "sip:127.0.0.1"}),
    ],
)
async def test_a_uri_for_another_transport_is_refused(
    ours: str, parameter: str, options: dict | None
) -> None:
    ua = AsyncUserAgent(**settings(transport=ours), **(options or {}))
    uri = f"sip:bob@127.0.0.1;transport={parameter}"
    request = ua.build_request("OPTIONS", uri)
    if options == {}:
        with pytest.raises(TransportError, match="transport"):
            await ua._destination(request)
    else:  # the same transport, or a proxy that takes it from here
        assert await ua._destination(request) == ("127.0.0.1", 5060)
