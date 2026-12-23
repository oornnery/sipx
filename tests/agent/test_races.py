"""Messages that cross, and hooks that fail or take their time, during a call.

The other side is a UDP socket that sends exactly what the test says.
"""

import asyncio
import contextlib

import pytest

from sipx import (
    AsyncUserAgent,
    DialogError,
    IncomingCall,
    Request,
    Response,
    TransactionError,
    TransportError,
)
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

    def answer(
        self, request, status: int, *headers, tag: str = "peer", body: bytes = b""
    ) -> None:
        to_tag = None if request.to_tag else tag
        response = Response.for_request(
            request, status, to_tag=to_tag, headers=headers, body=body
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
        extra: str = "",
        body: bytes = b"",
    ) -> None:
        branch = branch or f"{method}{cseq}"
        content = f"{extra}\r\n" if extra else ""
        content += "Content-Type: application/sdp\r\n" if body else ""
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


@pytest.mark.parametrize("path", ["hook", "timeout", "cancelled", "fork"])
async def test_the_bye_of_an_unwanted_2xx_counts_the_prack(path: str) -> None:
    def broken(response: Response) -> None:
        if path == "hook" and str(response.cseq) == "1 INVITE":
            raise KeyError("a bug in the application")

    async with agent(event_hooks={"response": [broken]}) as (peer, ua):
        limit = 0.1 if path == "timeout" else None
        placing = asyncio.create_task(ua.call(peer.uri, SDP, timeout=limit))
        invite = await peer.next("INVITE")
        reliable = (peer.contact, ("Require", "100rel"), ("RSeq", "1"))
        peer.answer(invite, 183, *reliable, tag="late")
        prack = await peer.next("PRACK")
        peer.answer(prack, 200)
        if path == "cancelled":
            placing.cancel()
        if path in ("timeout", "cancelled"):
            await peer.next("CANCEL")
        if path == "fork":
            peer.answer(invite, 200, peer.contact)
            await placing
        peer.answer(invite, 200, peer.contact, tag="late")
        bye = await peer.next("BYE")
        assert bye.to_tag == "late"
        assert bye.cseq.number > prack.cseq.number
        await asyncio.gather(placing, return_exceptions=True)


async def test_answering_keeps_the_cseq_of_the_early_dialog() -> None:
    async with agent() as (peer, ua):

        @ua.on_call
        async def incoming(invite: IncomingCall) -> None:
            await invite.progress(SDP, reliable=True)
            (early,) = ua.dialogs.values()
            await ua.send(early.create_request("UPDATE"))
            await (await invite.answer()).bye()

        peer.request(ua, "INVITE", 1, extra="Supported: 100rel", body=SDP)
        progress = await peer.next(183)
        rack = f"RAck: {progress.headers['RSeq']} 1 INVITE"
        to = progress.headers["To"]
        peer.request(ua, "PRACK", 2, to=to, extra=rack)
        update = await peer.next("UPDATE")
        peer.answer(update, 200)
        while (await peer.next(200)).cseq.method != "INVITE":
            pass
        peer.request(ua, "ACK", 1, to=to)
        bye = await peer.next("BYE")
        assert bye.cseq.number == update.cseq.number + 1


@pytest.mark.parametrize(
    ("status", "challenge", "credentials"),
    [
        (401, "WWW-Authenticate", "Authorization"),
        (407, "Proxy-Authenticate", "Proxy-Authorization"),
    ],
)
async def test_the_ack_carries_the_credentials_of_the_invite(
    status: int, challenge: str, credentials: str
) -> None:
    async with agent(auth=("alice", "secret")) as (peer, ua):
        placing = asyncio.create_task(ua.call(peer.uri, SDP))
        first = await peer.next("INVITE")
        peer.answer(first, status, (challenge, 'Digest realm="x", nonce="n"'))
        assert credentials not in (await peer.next("ACK")).headers
        invite = await peer.next("INVITE")
        peer.answer(invite, 200, peer.contact)
        ack = await peer.next("ACK")
        assert ack.cseq.number == invite.cseq.number
        assert ack.headers.get_all(credentials) == invite.headers.get_all(credentials)
        assert ack.headers[credentials].startswith("Digest ")
        await placing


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


@pytest.mark.parametrize("acked", [True, False])
async def test_a_bye_after_answering_waits_for_the_ack(acked: bool) -> None:
    async with agent(t1=0.01) as (peer, ua):
        ended = asyncio.get_running_loop().create_future()

        @ua.on_call
        async def incoming(invite: IncomingCall) -> None:
            call = await invite.answer(SDP)
            await call.bye()
            ended.set_result(call.report)

        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        await asyncio.sleep(0.1)
        assert peer.requests() == []
        if acked:
            peer.request(ua, "ACK", 1, to=to)
        peer.answer(await peer.next("BYE"), 200)  # 64*T1 is 0.64 s
        assert (await asyncio.wait_for(ended, 2)).ended_by == "local"


async def test_a_bye_right_behind_the_200_waits_for_the_ack() -> None:
    answering, go_on = asyncio.Event(), asyncio.Event()
    calls = []

    async def slow(response: Response) -> None:
        if response.status_code == 200 and str(response.cseq) == "2 INVITE":
            answering.set()
            await go_on.wait()

    async with agent(event_hooks={"outgoing_response": [slow]}) as (peer, ua):

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            calls.append(await call.answer(SDP))

        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        peer.request(ua, "ACK", 1, to=to)
        peer.request(ua, "INVITE", 2, to=to, body=SDP)
        await asyncio.wait_for(answering.wait(), 2)
        go_on.set()  # the 200 goes out in the next step, the BYE in the one after
        hanging_up = asyncio.create_task(calls[0].bye())
        await peer.next(200)
        await asyncio.sleep(0.05)
        assert peer.requests() == []
        peer.request(ua, "ACK", 2, to=to)
        peer.answer(await peer.next("BYE"), 200)
        await asyncio.wait_for(hanging_up, 2)


async def test_a_bye_that_waits_for_the_ack_ends_with_the_call() -> None:
    async with agent() as (peer, ua):
        ended = asyncio.get_running_loop().create_future()

        @ua.on_call
        async def incoming(invite: IncomingCall) -> None:
            call = await invite.answer(SDP)
            with pytest.raises(DialogError):
                await call.bye()
            ended.set_result(call.report)

        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        peer.request(ua, "BYE", 2, to=to)
        assert (await asyncio.wait_for(ended, 0.4)).ended_by == "remote"  # under T1


async def test_a_hook_on_the_ack_can_hang_up() -> None:
    calls = []

    async def hang_up(request: Request) -> None:
        if request.method == "ACK":
            await calls[0].bye()

    async with agent(event_hooks={"incoming_request": [hang_up]}) as (peer, ua):

        @ua.on_call
        async def incoming(invite: IncomingCall) -> None:
            calls.append(await invite.answer(SDP))

        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        peer.request(ua, "ACK", 1, to=to)
        peer.answer(await peer.next("BYE"), 200)


async def test_closing_the_agent_ends_the_wait_of_its_calls() -> None:
    async with agent() as (peer, ua):
        placing = asyncio.create_task(ua.call(peer.uri, SDP))
        peer.answer(await peer.next("INVITE"), 200, peer.contact)
        waiting = asyncio.create_task((await placing).wait())
        await asyncio.sleep(0)
        await ua.aclose()
        report = await asyncio.wait_for(waiting, 1)
        assert report.ended_by == "local"


async def test_a_cancel_during_the_hook_on_the_200_wins() -> None:
    answering, go_on = asyncio.Event(), asyncio.Event()

    async def slow(response: Response) -> None:
        if response.status_code == 200 and response.cseq.method == "INVITE":
            answering.set()
            await go_on.wait()

    async with agent(event_hooks={"outgoing_response": [slow]}) as (peer, ua):
        result = asyncio.get_running_loop().create_future()

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            with pytest.raises(TransactionError, match="cancelled"):
                await call.answer(SDP)
            result.set_result(call)

        peer.request(ua, "INVITE", 1, branch="same", body=SDP)
        await asyncio.wait_for(answering.wait(), 2)
        peer.request(ua, "CANCEL", 1, branch="same")
        await peer.next(487)
        go_on.set()
        call = await asyncio.wait_for(result, 2)
        assert call.cancelled
        assert call.report.status_code == 487
        assert ua.dialogs == {}
        assert peer.finals() == [487]


async def test_a_cancelled_invite_keeps_one_tag_and_fills_the_via() -> None:
    async with agent() as (peer, ua):

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            await call.ring()
            await call.wait_cancelled()

        peer.request(ua, "INVITE", 1, branch="same", body=SDP)
        ringing = await peer.next(180)
        peer.request(ua, "CANCEL", 1, branch="same")
        async with asyncio.timeout(2):
            while len(answers := {m.status_code: m for m in peer.got}) < 4:
                await peer.inbox.get()
        assert set(answers) == {100, 180, 487, 200}
        assert answers[200].cseq.method == "CANCEL"
        assert answers[487].to_tag == answers[200].to_tag == ringing.to_tag
        for answer in answers.values():
            assert (answer.via.received, answer.via.rport) == ("127.0.0.1", peer.port)


async def test_a_cancelled_reinvite_changes_nothing() -> None:
    asked, go_on = asyncio.Event(), asyncio.Event()
    call = asyncio.get_running_loop().create_future()

    async def slow(offer: bytes) -> bytes:
        asked.set()
        await go_on.wait()
        return SDP

    async with agent() as (peer, ua):

        @ua.on_call
        async def incoming(invite: IncomingCall) -> None:
            call.set_result(await invite.answer(SDP, on_offer=slow))
            await call.result().wait()

        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        peer.request(ua, "ACK", 1, to=to)
        changed = create_audio_offer("127.0.0.1", 40002).to_bytes()
        peer.request(ua, "INVITE", 2, to=to, branch="same", body=changed)
        await asyncio.wait_for(asked.wait(), 2)
        peer.request(ua, "CANCEL", 2, to=to, branch="same")
        refused = await peer.next(487)
        go_on.set()
        assert refused.headers["To"] == to
        peer.request(ua, "INFO", 3, to=to)
        await peer.next(501)  # the handler is done by now
        assert peer.finals(2) == [487]
        assert [m.status_code for m in peer.got if m.cseq.method == "CANCEL"] == [200]
        assert call.result().remote_sdp == SDP
        assert [d.state for d in ua.dialogs.values()] == ["confirmed"]


async def test_a_reliable_provisional_stops_with_its_invite() -> None:
    async with agent(t1=0.02) as (peer, ua):
        stopped = asyncio.get_running_loop().create_future()

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            with pytest.raises(TransactionError):
                await call.progress(SDP, reliable=True)
            stopped.set_result(None)

        peer.request(
            ua, "INVITE", 1, branch="same", extra="Supported: 100rel", body=SDP
        )
        await peer.next(183)
        peer.request(ua, "CANCEL", 1, branch="same")
        await peer.next(487)
        await asyncio.wait_for(stopped, 2)
        await asyncio.sleep(0.1)
        after = [m.status_code for m in peer.got]
        assert 183 not in after[after.index(487) :]


async def test_a_bye_during_the_hook_on_a_200_leaves_no_dialog() -> None:
    answering, go_on = asyncio.Event(), asyncio.Event()

    async def slow(response: Response) -> None:
        if response.status_code == 200 and str(response.cseq) == "2 INVITE":
            answering.set()
            await go_on.wait()

    async with agent(event_hooks={"outgoing_response": [slow]}) as (peer, ua):

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            await (await call.answer(SDP)).wait()

        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        peer.request(ua, "ACK", 1, to=to)
        peer.request(ua, "INVITE", 2, to=to, body=SDP)
        await asyncio.wait_for(answering.wait(), 2)
        peer.request(ua, "BYE", 3, to=to)
        await peer.next(200)
        go_on.set()
        await peer.next(487)
        assert peer.finals(2) == [487]
        assert ua.dialogs == ua._sdp == {}


@pytest.mark.parametrize("method", ["INVITE", "UPDATE"])
async def test_a_bye_during_on_offer_leaves_no_dialog(method: str) -> None:
    asked, go_on = asyncio.Event(), asyncio.Event()

    async def slow(offer: bytes) -> bytes:
        asked.set()
        await go_on.wait()
        return SDP

    async with agent() as (peer, ua):

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            await (await call.answer(SDP, on_offer=slow)).wait()

        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        peer.request(ua, "ACK", 1, to=to)
        peer.request(ua, method, 2, to=to, body=SDP)
        await asyncio.wait_for(asked.wait(), 2)
        peer.request(ua, "BYE", 3, to=to)
        await peer.next(200)
        go_on.set()
        assert (await peer.next(487)).cseq.method == method
        assert ua.dialogs == ua._sdp == {}


async def test_a_hook_that_raises_on_the_200_refuses_the_call() -> None:
    def broken(response: Response) -> None:
        if response.status_code == 200:
            raise KeyError("a bug in the application")

    async with agent(event_hooks={"outgoing_response": [broken]}) as (peer, ua):
        result = asyncio.get_running_loop().create_future()

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            with pytest.raises(TransactionError, match="not sent"):
                await call.answer(SDP)
            result.set_result(call.to_tag)

        peer.request(ua, "INVITE", 1, body=SDP)
        refused = await peer.next(500)
        assert refused.to_tag == await asyncio.wait_for(result, 2)
        assert ua.dialogs == {}
        assert peer.finals() == [500]
