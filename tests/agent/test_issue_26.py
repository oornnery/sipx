"""Issue 26: an INVITE its caller gave up on is wound down (RFC 3261 §9.1)."""

import asyncio
import contextlib
import socket

import pytest

from sipx import AsyncUserAgent, Request, Response, SipTimeoutError, new_tag
from sipx.core.message import parse_message

T1 = 0.1  # an INVITE nobody stops goes out at 0, 0.1, 0.3, 0.7, 1.5 and 3.1 s


def settings(**extra) -> dict:
    return dict(
        local_address=("127.0.0.1", 0),
        aor="sip:alice@example.com",
        **extra,
    )


class RawPeer:
    """A UDP socket that plays the callee by hand."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.remote = None

    @property
    def uri(self) -> str:
        host, port = self.sock.getsockname()
        return f"sip:bob@{host}:{port}"

    async def receive(self, timeout: float = 3) -> Request:
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(timeout):
            data, self.remote = await loop.sock_recvfrom(self.sock, 65535)
        message = parse_message(data)
        assert isinstance(message, Request)
        return message

    async def next(self, method: str) -> Request:
        """The next ``method``, past retransmissions of other requests."""
        while (request := await self.receive()).method != method:
            pass
        return request

    async def silence(self, seconds: float) -> list[str]:
        """The methods received in the next ``seconds``."""
        seen: list[str] = []
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                while True:
                    seen.append((await self.receive(seconds + 1)).method)
        return seen

    def answer(self, request: Request, status: int, **options) -> None:
        response = Response.for_request(request, status, **options)
        self.sock.sendto(response.to_bytes(), self.remote)

    @property
    def contact(self) -> tuple[str, str]:
        return ("Contact", f"<{self.uri}>")


@contextlib.contextmanager
def raw_peer():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.setblocking(False)
        yield RawPeer(sock)


async def test_a_silent_peer_gets_no_invite_after_the_timeout() -> None:
    with raw_peer() as peer:
        async with AsyncUserAgent(**settings(t1=T1)) as ua:
            with pytest.raises(SipTimeoutError):
                await ua.call(peer.uri, timeout=0.2)
            assert set(await peer.silence(0.02)) == {"INVITE"}  # before it
            assert await peer.silence(1.6) == []


async def test_a_late_provisional_gets_a_cancel() -> None:
    with raw_peer() as peer:
        async with AsyncUserAgent(**settings(t1=T1)) as ua:
            with pytest.raises(SipTimeoutError):
                await ua.call(peer.uri, timeout=0.05)
            invite = await peer.receive()
            peer.answer(invite, 180, to_tag="callee")
            cancel = await peer.receive()
            assert cancel.method == "CANCEL"
            assert cancel.via.branch == invite.via.branch
            peer.answer(cancel, 200)
            peer.answer(invite, 487, to_tag="callee")
            assert (await peer.receive()).method == "ACK"


async def test_a_ringing_peer_that_never_answers_gets_a_cancel() -> None:
    with raw_peer() as peer:
        async with AsyncUserAgent(**settings(t1=0.01)) as ua:
            call = asyncio.create_task(ua._invite(peer.uri, timeout=0.1))
            invite = await peer.receive()
            peer.answer(invite, 180, to_tag="callee")
            assert (await peer.next("CANCEL")).call_id == invite.call_id
            with pytest.raises(SipTimeoutError):
                await call  # no 487 within 64*T1
            async with asyncio.timeout(1):
                while ua._client_exchanges:  # noqa: ASYNC110 - 64*T1 of the CANCEL
                    await asyncio.sleep(0.01)


@pytest.mark.parametrize("ringing", [False, True])
async def test_a_late_2xx_is_acked_and_ended(ringing: bool) -> None:
    with raw_peer() as peer:
        async with AsyncUserAgent(**settings(t1=T1)) as ua:
            call = asyncio.create_task(ua._invite(peer.uri, timeout=0.05))
            invite = await peer.receive()
            if ringing:
                peer.answer(invite, 180, to_tag="callee")
                peer.answer(await peer.receive(), 200)  # the CANCEL
            else:
                with pytest.raises(SipTimeoutError):
                    await call
            peer.answer(invite, 200, to_tag="callee", headers=[peer.contact])
            ack = await peer.next("ACK")
            assert ack.cseq.number == invite.cseq.number
            bye = await peer.next("BYE")
            peer.answer(bye, 200)
            if ringing:
                with pytest.raises(SipTimeoutError):
                    await call
            await asyncio.sleep(0.05)
            assert ua.dialogs == {}


async def test_a_late_2xx_to_a_reinvite_keeps_the_call() -> None:
    with raw_peer() as peer:
        async with AsyncUserAgent(**settings(t1=T1)) as ua:
            call = asyncio.create_task(ua._invite(peer.uri))
            invite = await peer.receive()
            peer.answer(invite, 200, to_tag="callee", headers=[peer.contact])
            response = await call
            assert (await peer.receive()).method == "ACK"
            (dialog,) = ua.dialogs.values()
            with pytest.raises(SipTimeoutError):
                await ua._reinvite(response, timeout=0.05)
            reinvite = await peer.receive()
            peer.answer(reinvite, 200, headers=[peer.contact])
            ack = await peer.next("ACK")
            assert ack.cseq.number == reinvite.cseq.number
            assert await peer.silence(0.2) == []  # no BYE
            assert list(ua.dialogs.values()) == [dialog]


async def test_a_server_that_answers_in_time_is_not_disturbed() -> None:
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            return Response.for_request(request, 200, to_tag=new_tag())

        host, port = server.transport.local_address
        response = await ua._invite(f"sip:bob@{host}:{port}", timeout=1)
        assert (await ua._bye(response)).status_code == 200
