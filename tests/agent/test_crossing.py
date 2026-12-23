"""A CANCEL or BYE that arrives while the agent is still answering."""

import asyncio

import pytest
from tests.agent.test_races import SDP, agent

from sipx import IncomingCall, Request, Response, TransactionError
from sipx.core.sdp import create_audio_offer
from sipx.rtp import RtpSession

MOVED = create_audio_offer("127.0.0.1", 40002).to_bytes()


class Gate:
    """A hook that stops at one message until the test lets it go on."""

    def __init__(self, what: str | int, cseq: str) -> None:
        self.what, self.cseq = what, cseq
        self.reached, self.go_on = asyncio.Event(), asyncio.Event()

    async def __call__(self, message: Request | Response) -> None:
        kind = message.method if isinstance(message, Request) else message.status_code
        if (kind, str(message.cseq)) == (self.what, self.cseq):
            self.reached.set()
            await self.go_on.wait()


async def reached(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), 2)


@pytest.mark.parametrize(
    ("event", "what"), [("incoming_request", "INVITE"), ("outgoing_response", 100)]
)
async def test_a_cancel_before_the_100_ends_the_invite(event, what) -> None:
    gate, calls, errors = Gate(what, "1 INVITE"), [], []
    loop = asyncio.get_running_loop()
    loop.set_exception_handler(lambda _, context: errors.append(context))
    async with agent(event_hooks={event: [gate]}) as (peer, ua):

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            calls.append(call)

        peer.request(ua, "INVITE", 1, branch="same", body=SDP)
        await reached(gate.reached)
        serving = set(ua._tasks)
        peer.request(ua, "CANCEL", 1, branch="same")
        await peer.next(487)
        gate.go_on.set()
        await asyncio.sleep(0.05)
        failed = [t for t in serving if t.done() and not t.cancelled()]
        assert [t.exception() for t in failed if t.exception()] == []
        assert (peer.finals(), calls, errors) == ([487], [], [])


@pytest.mark.parametrize("own_offer", [False, True])
async def test_a_cancel_during_the_hook_on_the_200_keeps_the_media(own_offer) -> None:
    gate = Gate(200, "2 INVITE")
    options = {"on_offer": lambda offer: SDP} if own_offer else {}
    async with agent(event_hooks={"outgoing_response": [gate]}) as (peer, ua):
        answered = asyncio.get_running_loop().create_future()

        @ua.on_call
        async def incoming(invite: IncomingCall) -> None:
            async with RtpSession() as rtp:
                answered.set_result(await invite.answer(rtp, **options))
                await answered.result().wait()

        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        peer.request(ua, "ACK", 1, to=to)
        call = await asyncio.wait_for(answered, 2)
        for cseq, cancelled in ((2, True), (4, False)):
            peer.request(ua, "INVITE", cseq, to=to, branch=f"re{cseq}", body=MOVED)
            if cancelled:
                await reached(gate.reached)
                peer.request(ua, "CANCEL", cseq, to=to, branch=f"re{cseq}")
                await peer.next(487)
                gate.go_on.set()
                await asyncio.sleep(0.05)
                assert call.media.remote == ("127.0.0.1", 40000)
                assert call.remote_sdp == SDP
        while (await peer.next(200)).cseq.number != 4:
            pass
        if own_offer:
            assert call.remote_sdp == MOVED
        else:
            assert call.media.remote == ("127.0.0.1", 40002)


async def test_a_bye_during_the_hook_on_an_update_leaves_nothing() -> None:
    gate = Gate(200, "2 UPDATE")
    async with agent(
        event_hooks={"outgoing_response": [gate]}, session_expires=1800
    ) as (peer, ua):

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            await (await call.answer(SDP)).wait()

        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        peer.request(ua, "ACK", 1, to=to)
        peer.request(ua, "UPDATE", 2, to=to, body=MOVED)
        await reached(gate.reached)
        peer.request(ua, "BYE", 3, to=to)
        await peer.next(200)
        gate.go_on.set()
        await asyncio.sleep(0.05)
        assert ua.dialogs == ua._sdp == ua._timers == {}


@pytest.mark.parametrize("reliable", [False, True])
async def test_a_bye_before_the_answer_ends_the_invite(reliable: bool) -> None:
    async with agent() as (peer, ua):
        result = asyncio.get_running_loop().create_future()

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            if reliable:
                with pytest.raises(TransactionError):
                    await call.progress(SDP, reliable=True)
            else:
                await call.ring()
            await call.wait_cancelled()
            with pytest.raises(TransactionError):
                await call.answer(SDP)
            result.set_result(call.report)

        peer.request(ua, "INVITE", 1, extra="Supported: 100rel", body=SDP)
        to = (await peer.next(183 if reliable else 180)).headers["To"]
        peer.request(ua, "BYE", 2, to=to)
        assert (await peer.next(200)).cseq.method == "BYE"
        assert (await peer.next(487)).headers["To"] == to
        report = await asyncio.wait_for(result, 0.4)  # under T1
        assert (report.status_code, report.ended_by) == (487, "remote")
        assert ua.dialogs == {}


async def test_a_bye_for_another_dialog_does_not_end_the_invite() -> None:
    async with agent() as (peer, ua):

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            await call.ring()
            await call.wait_cancelled()

        peer.request(ua, "INVITE", 1, body=SDP)
        await peer.next(180)
        peer.request(ua, "BYE", 2, to="<sip:bob@example.com>;tag=other")
        await peer.next(481)
        assert peer.finals() == []


async def test_a_reliable_provisional_hears_of_the_cancel_at_once() -> None:
    async with agent(t1=5, t2=5) as (peer, ua):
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
        await asyncio.wait_for(stopped, 1)


@pytest.mark.parametrize(
    ("method", "error"),
    [("INVITE", ValueError), ("INVITE", KeyError), ("UPDATE", ValueError)],
)
async def test_a_handler_that_fails_after_a_bye_gets_487(method, error) -> None:
    asked, go_on = asyncio.Event(), asyncio.Event()

    async def fails(request: Request) -> int:
        if request.to_tag is None:
            return 200
        asked.set()
        await go_on.wait()
        raise error("no dialog any more")

    async with agent() as (peer, ua):
        ua.on(method)(fails)
        if method == "UPDATE":
            ua.on("INVITE")(fails)
        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        peer.request(ua, "ACK", 1, to=to)
        peer.request(ua, method, 2, to=to, body=SDP)
        await reached(asked)
        peer.request(ua, "BYE", 3, to=to)
        await peer.next(200)
        go_on.set()
        assert (await peer.next(487)).cseq.method == method


async def test_a_late_ack_does_not_undo_a_newer_offer() -> None:
    async with agent(t1=0.2) as (peer, ua):
        pairs, answered = [], asyncio.get_running_loop().create_future()

        @ua.on_call
        async def incoming(invite: IncomingCall) -> None:
            answered.set_result(await invite.answer(SDP))
            await answered.result().wait()

        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        peer.request(ua, "ACK", 1, to=to)
        call = await asyncio.wait_for(answered, 2)
        call._renegotiate = lambda offer, answer, **_: pairs.append((offer, answer))
        peer.request(ua, "INVITE", 2, to=to)  # no SDP: our 200 has the offer
        await peer.next(200)
        peer.request(ua, "INVITE", 3, to=to, body=MOVED)  # before that ACK
        while (await peer.next(200)).cseq.number != 3:
            pass
        pairs.clear()
        peer.request(ua, "ACK", 2, to=to, body=SDP)
        await asyncio.sleep(0.05)
        assert pairs == []
        peer.request(ua, "ACK", 3, to=to)
        peer.request(ua, "INVITE", 4, to=to)
        while (last := await peer.next(200)).cseq.number != 4:
            pass
        peer.request(ua, "ACK", 4, to=to, body=SDP)  # in time
        await asyncio.sleep(0.05)
        assert pairs == [(last.body, SDP)]


async def test_a_merged_invite_leaves_the_first_ones_early_dialog() -> None:
    async with agent() as (peer, ua):

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            await call.progress(SDP, reliable=True)
            await call.answer(SDP)

        extra = "Supported: 100rel"
        peer.request(ua, "INVITE", 1, branch="one", extra=extra, body=SDP)
        progress = await peer.next(183)
        peer.request(ua, "INVITE", 1, branch="two", extra=extra, body=SDP)
        await peer.next(482)
        rack = f"RAck: {progress.headers['RSeq']} 1 INVITE"
        peer.request(ua, "PRACK", 2, to=progress.headers["To"], extra=rack)
        assert (await peer.next(200)).cseq.method == "PRACK"
        assert (await peer.next(200)).cseq.method == "INVITE"


@pytest.mark.parametrize("ended", ["answer", "CANCEL"])
async def test_a_bye_handler_finds_the_invite_already_answered(ended: str) -> None:
    asked, go_on, answer = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = []
    async with agent() as (peer, ua):

        @ua.on("BYE")
        async def on_bye(request: Request) -> int:
            asked.set()
            await go_on.wait()
            return 200

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            await call.ring()
            await answer.wait()
            calls.append(await call.answer(SDP))

        peer.request(ua, "INVITE", 1, branch="same", body=SDP)
        to = (await peer.next(180)).headers["To"]
        peer.request(ua, "BYE", 2, to=to)
        await reached(asked)
        if ended == "answer":
            answer.set()
            await peer.next(200)
            peer.request(ua, "ACK", 1, to=to)
        else:
            peer.request(ua, "CANCEL", 1, branch="same")
            await peer.next(487)
        await asyncio.sleep(0.05)
        go_on.set()
        await asyncio.sleep(0.05)
        byes = [m for m in peer.got if m.cseq.method == "BYE"]
        assert [m.status_code for m in byes] == [200]
        assert [call.ended for call in calls] == [True] * len(calls)
        assert ua.dialogs == {}


async def test_a_late_ack_does_not_undo_a_newer_offer_of_the_same_sdp() -> None:
    async with agent(t1=0.2) as (peer, ua):
        pairs, answered = [], asyncio.get_running_loop().create_future()

        @ua.on_call
        async def incoming(invite: IncomingCall) -> None:
            answered.set_result(await invite.answer(SDP))
            await answered.result().wait()

        peer.request(ua, "INVITE", 1, body=SDP)
        to = (await peer.next(200)).headers["To"]
        peer.request(ua, "ACK", 1, to=to)
        call = await asyncio.wait_for(answered, 2)
        call._renegotiate = lambda offer, answer, **_: pairs.append(answer)
        for cseq in (2, 3):  # no SDP: each 200 offers our last one again
            peer.request(ua, "INVITE", cseq, to=to)
            while (await peer.next(200)).cseq.number != cseq:
                pass
        peer.request(ua, "ACK", 3, to=to, body=MOVED)
        peer.request(ua, "ACK", 2, to=to, body=SDP)
        await asyncio.sleep(0.05)
        assert pairs == [MOVED]


async def test_a_refused_invite_leaves_the_rseq_of_another() -> None:
    async with agent() as (peer, ua):
        go_on = asyncio.Event()

        @ua.on("INVITE")
        async def incoming(request: Request) -> int:
            ringing = Response.for_request(request, 183, to_tag=f"t{request.cseq}"[:2])
            await ua.provisional(request, ringing, reliable=True)
            if request.cseq.number == 2:
                return 486
            await go_on.wait()
            again = Response.for_request(request, 183, to_tag="t1")
            await ua.provisional(request, again, reliable=True)
            return 486

        rseqs = []
        for cseq in (1, 2, 1):
            if len(rseqs) < 2:
                peer.request(ua, "INVITE", cseq, extra="Supported: 100rel", body=SDP)
            else:
                go_on.set()
            progress = await peer.next(183)
            rseqs.append(rseq := int(progress.headers["RSeq"]))
            rack = f"RAck: {rseq} {cseq} INVITE"
            to = progress.headers["To"]
            peer.request(ua, "PRACK", 10 + len(rseqs), to=to, extra=rack)
            await peer.next(486 if cseq == 2 else 200)
        assert rseqs[2] == rseqs[0] + 1


async def test_nothing_is_kept_of_an_invite_that_ended_during_the_hook() -> None:
    gate = Gate("INVITE", "1 INVITE")
    hooks = {"incoming_request": [gate]}
    async with agent(event_hooks=hooks, t4=0.05) as (peer, ua):
        peer.request(ua, "INVITE", 1, branch="same", body=SDP)
        await reached(gate.reached)
        peer.request(ua, "CANCEL", 1, branch="same")
        await peer.next(487)
        peer.request(ua, "ACK", 1, branch="same")
        for _ in range(100):
            if all(key[2] != "INVITE" for key in ua._server_exchanges):
                break
            await asyncio.sleep(0.01)
        gate.go_on.set()
        await asyncio.sleep(0.05)
        assert [key for key in ua._merges.values() if key[2] == "INVITE"] == []
