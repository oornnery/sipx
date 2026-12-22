"""Messages that cross, and hooks that fail or take their time, during a call.

The other side is a UDP socket that sends exactly what the test says.
"""

import asyncio
import contextlib

import pytest

from sipx import AsyncUserAgent, IncomingCall, Request, Response, TransportError
from sipx.core.message import parse_message
from sipx.core.sdp import create_audio_offer

LOCAL = ("127.0.0.1", 0)
SDP = create_audio_offer("127.0.0.1", 40000).to_bytes()
BOB = "<sip:bob@example.com>"


class Peer(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.got: list[Request | Response] = []
        self.inbox: asyncio.Queue[Request | Response] = asyncio.Queue()

    def connection_made(self, transport) -> None:
        self.transport = transport
        self.port = transport.get_extra_info("sockname")[1]
        self.uri = f"sip:peer@127.0.0.1:{self.port}"
        self.contact = ("Contact", f"<{self.uri}>")

    def datagram_received(self, data: bytes, addr) -> None:
        self.remote = addr
        self.got.append(message := parse_message(data))
        self.inbox.put_nowait(message)

    async def next(self, what: str | int) -> Request | Response:
        """The next message with that method or status; others are skipped."""
        async with asyncio.timeout(2):
            while True:
                message = await self.inbox.get()
                if what == getattr(message, "status_code", None) or (
                    isinstance(message, Request) and message.method == what
                ):
                    return message

    def answer(self, request, status: int, *headers, body: bytes = b"") -> None:
        tag = None if request.to_tag else "peer"
        response = Response.for_request(
            request, status, to_tag=tag, headers=headers, body=body
        )
        self.transport.sendto(response.to_bytes(), self.remote)

    def request(
        self,
        ua: AsyncUserAgent,
        method: str,
        cseq: int,
        *,
        to: str = BOB,
        branch: str = "",
        body: bytes = b"",
    ) -> None:
        branch = branch or f"{method}{cseq}"
        content = "Content-Type: application/sdp\r\n" if body else ""
        head = (
            f"{method} sip:bob@127.0.0.1 SIP/2.0\r\n"
            f"Via: SIP/2.0/UDP 127.0.0.1:{self.port};rport;branch=z9hG4bK{branch}\r\n"
            f"From: <sip:peer@example.com>;tag=peer\r\nTo: {to}\r\n"
            f"Call-ID: races\r\nCSeq: {cseq} {method}\r\nMax-Forwards: 70\r\n"
            f"Contact: <{self.uri}>\r\n{content}Content-Length: {len(body)}\r\n\r\n"
        )
        self.transport.sendto(head.encode() + body, ua.transport.local_address)

    def requests(self) -> list[tuple[str, int]]:
        return [(m.method, m.cseq.number) for m in self.got if isinstance(m, Request)]

    def finals(self, cseq: int = 1) -> list[int]:
        """Distinct final responses to the INVITE with that CSeq."""
        found = [
            m.status_code
            for m in self.got
            if isinstance(m, Response)
            and m.is_final
            and (m.cseq.method, m.cseq.number) == ("INVITE", cseq)
        ]
        return list(dict.fromkeys(found))


@contextlib.asynccontextmanager
async def agent(**options):
    loop = asyncio.get_running_loop()
    transport, peer = await loop.create_datagram_endpoint(Peer, local_addr=LOCAL)
    try:
        async with AsyncUserAgent(
            "sip:alice@example.com", local_address=LOCAL, **options
        ) as ua:
            yield peer, ua
    finally:
        transport.close()


async def test_a_later_provisional_with_a_bad_contact_does_not_end_the_call() -> None:
    async with agent() as (peer, ua):
        placing = asyncio.create_task(ua.call(peer.uri, SDP))
        invite = await peer.next("INVITE")
        peer.answer(invite, 180, peer.contact)
        peer.answer(invite, 183, peer.contact, peer.contact)
        peer.answer(invite, 200, peer.contact)
        call = await asyncio.wait_for(placing, 2)
        assert not call.ended
        await peer.next("ACK")


@pytest.mark.parametrize("answered", [False, True])
async def test_an_invite_whose_provisional_hook_raises_is_ended(answered: bool) -> None:
    def broken(response: Response) -> None:
        raise KeyError("a bug in the application")

    async with agent(event_hooks={"provisional": [broken]}) as (peer, ua):
        placing = asyncio.create_task(ua.call(peer.uri, SDP))
        invite = await peer.next("INVITE")
        peer.answer(invite, 180, peer.contact)
        with pytest.raises(KeyError):
            await asyncio.wait_for(placing, 2)
        await peer.next("CANCEL")
        if answered:  # the 200 crossed the CANCEL
            peer.answer(invite, 200, peer.contact)
            await peer.next("ACK")
            await peer.next("BYE")


@pytest.mark.parametrize("event", ["response", "request"])
async def test_a_2xx_is_acked_and_ended_when_a_hook_raises(event: str) -> None:
    def broken(message: Request | Response) -> None:
        if event == "response" or message.method == "ACK":
            raise KeyError("a bug in the application")

    async with agent(event_hooks={event: [broken]}) as (peer, ua):
        placing = asyncio.create_task(ua.call(peer.uri, SDP))
        peer.answer(await peer.next("INVITE"), 200, peer.contact)
        with pytest.raises(KeyError):
            await asyncio.wait_for(placing, 2)
        await peer.next("ACK")
        await peer.next("BYE")
        assert ua.dialogs == {}


async def test_an_unreachable_invite_is_not_sent_again() -> None:
    async with agent(t1=0.02) as (peer, ua):
        placing = asyncio.create_task(ua.call(peer.uri, SDP))
        invite = await peer.next("INVITE")
        ua._unreachable(("127.0.0.1", peer.port))
        with pytest.raises(TransportError):
            await asyncio.wait_for(placing, 2)
        sent = len(peer.got)
        await asyncio.sleep(0.15)
        assert len(peer.got) == sent
        peer.answer(invite, 180, peer.contact)  # it was reachable after all
        await peer.next("CANCEL")


async def test_each_2xx_waits_for_its_own_ack() -> None:
    async with agent(t1=0.01, t2=0.02) as (peer, ua):

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            await (await call.answer(SDP)).wait()

        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        peer.request(ua, "INVITE", 2, to=to, body=SDP)  # the first ACK is late
        while (await peer.next(200)).cseq.number != 2:
            pass
        peer.request(ua, "ACK", 1, to=to)
        peer.request(ua, "ACK", 2, to=to)
        await asyncio.sleep(0.8)  # 64*T1 is 0.64 s
        assert peer.requests() == []  # no BYE
        assert [d.state for d in ua.dialogs.values()] == ["confirmed"]
