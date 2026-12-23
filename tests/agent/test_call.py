import asyncio
import contextlib
import math
from array import array

import pytest

from sipx import (
    AsyncUserAgent,
    Call,
    DialogError,
    IncomingCall,
    IncomingRefer,
    NameAddress,
    ParseError,
    Request,
    Response,
    SipTimeoutError,
    StatusError,
    TransactionError,
    TransportError,
)
from sipx.core.dtmf import DTMF
from sipx.core.ext.replaces import Replaces
from sipx.core.sdp import create_audio_answer, create_audio_offer, parse_sdp
from sipx.rtp import RtpSession

OFFER = create_audio_offer("127.0.0.1", 40000).to_bytes()
ANSWER = create_audio_answer(
    create_audio_offer("127.0.0.1", 40000), "127.0.0.1", 50000
).to_bytes()


@contextlib.asynccontextmanager
async def agents(**options):
    local = {"local_address": ("127.0.0.1", 0), "aor": "sip:alice@example.com"}
    async with (
        AsyncUserAgent(**local) as callee,
        AsyncUserAgent(**local, **options) as caller,
    ):
        host, port = callee.transport.local_address
        yield callee, caller, f"sip:bob@{host}:{port}"


async def test_call_answered_and_hung_up_by_the_caller() -> None:
    answered: asyncio.Future[Call] = asyncio.get_running_loop().create_future()
    seen: list[IncomingCall] = []

    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            seen.append(call)
            await call.ring()
            active = await call.answer(ANSWER)
            answered.set_result(active)
            await active.wait()

        call = await caller.call(uri, OFFER)
        active = await answered
        assert [r.status_code for r in call.response.history] == [100, 180]
        assert call.remote_sdp == ANSWER and call.local_sdp == OFFER
        assert active.remote_sdp == OFFER and active.local_sdp == ANSWER
        assert seen[0].offer == OFFER and seen[0].caller.uri.user == "alice"
        bye = await call.bye()
        await asyncio.wait_for(active.wait(), 2)
    assert bye.status_code == 200
    assert call.ended and active.ended
    assert caller.dialogs == {} and callee.dialogs == {}


async def test_callee_hangs_up_and_context_manager_skips_bye() -> None:
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            active = await call.answer(ANSWER)
            await asyncio.sleep(0.05)
            await active.bye()

        async with caller.call(uri, OFFER) as call:
            await asyncio.wait_for(call.wait(), 2)
        assert call.ended


async def test_context_manager_sends_bye() -> None:
    answered: asyncio.Future[Call] = asyncio.get_running_loop().create_future()
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            answered.set_result(await call.answer(ANSWER))

        async with caller.call(uri, OFFER):
            active = await answered
        await asyncio.wait_for(active.wait(), 2)


@pytest.mark.parametrize(
    ("behaviour", "status"), [("reject", 486), ("return", 480), ("raise", 500)]
)
async def test_unanswered_calls(behaviour: str, status: int) -> None:
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            await call.ring()
            if behaviour == "reject":
                await call.reject()
            elif behaviour == "raise":
                raise ValueError("handler bug")

        with pytest.raises(StatusError) as error:
            await caller.call(uri, OFFER)
    response = error.value.response
    assert isinstance(response, Response)
    assert response.status_code == status
    assert 180 in [r.status_code for r in response.history]
    assert callee.dialogs == {}


async def test_early_media_in_a_reliable_183() -> None:
    early: list[Response] = []
    pracks = []
    hooks = {"provisional": [early.append]}
    async with agents(event_hooks=hooks) as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            pracks.append(await call.progress(ANSWER, reliable=True))
            await call.answer(ANSWER)

        call = await caller.call(uri, OFFER)
        await call.bye()
    (progress,) = [r for r in early if r.status_code == 183]
    assert progress.body == ANSWER and "RSeq" in progress.headers
    assert pracks[0] is not None and pracks[0].method == "PRACK"


async def test_cancelled_incoming_call() -> None:
    ringing, done = asyncio.Event(), asyncio.Event()
    outcome: list[object] = []
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            await call.ring()
            ringing.set()
            await call.wait_cancelled()
            assert call.cancelled
            try:
                await call.answer(ANSWER)
            except TransactionError as error:
                outcome.append(error)
            done.set()

        placing = asyncio.create_task(caller.call(uri, OFFER))
        await ringing.wait()
        await asyncio.sleep(0.05)
        placing.cancel()  # cancelling the task sends CANCEL (RFC 3261 §9.1)
        with pytest.raises(asyncio.CancelledError):
            await placing
        await asyncio.wait_for(done.wait(), 2)
    assert isinstance(outcome[0], TransactionError)
    assert callee.dialogs == {}


async def test_respond_with_a_hand_built_response() -> None:
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            response = call.response(200, body=ANSWER)
            response.headers.add("X-Room", "7")
            active = await call.respond(response)
            assert active is not None
            with pytest.raises(TransactionError):
                await call.reject()

        call = await caller.call(uri, OFFER)
        assert call.response.headers["X-Room"] == "7"
        await call.bye()


async def test_reject_needs_a_final_status() -> None:
    async with agents() as (callee, caller, uri):
        errors: list[Exception] = []

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            try:
                await call.reject(200)
            except ValueError as error:
                errors.append(error)
            await call.reject(603)

        with pytest.raises(StatusError):
            await caller.call(uri)
    assert len(errors) == 1


async def test_hold_and_resume_through_the_call() -> None:
    answered: asyncio.Future[Call] = asyncio.get_running_loop().create_future()
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            answered.set_result(await call.answer(ANSWER))

        call = await caller.call(uri, OFFER)
        await answered
        held = await call.hold()
        assert held.is_success
        assert b"a=sendonly" in call.local_sdp
        assert b"a=recvonly" in call.remote_sdp
        assert (await call.resume()).is_success
        assert b"a=sendrecv" in call.local_sdp
        await call.bye()


@pytest.mark.parametrize("late_offer", [False, True])
async def test_our_hold_lasts_until_resume(late_offer: bool) -> None:
    answered: asyncio.Future[Call] = asyncio.get_running_loop().create_future()
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            answered.set_result(await call.answer(ANSWER))

        call = await caller.call(uri, OFFER)
        active = await answered
        await call.hold()
        if late_offer:  # the offer comes in the 200, our answer in the ACK
            active.on_offer(lambda offer: ANSWER)
            await call.reinvite()
        else:
            await active.reinvite(ANSWER)
        assert parse_sdp(ANSWER).media[0].direction == "sendrecv"
        assert b"a=sendonly" in call.local_sdp
        await call.resume()
        await active.reinvite(ANSWER)
        assert b"a=sendrecv" in call.local_sdp
        await call.bye()


async def test_a_bye_handler_still_ends_the_call() -> None:
    answered: asyncio.Future[Call] = asyncio.get_running_loop().create_future()
    byes: list[str] = []
    async with agents() as (callee, caller, uri):

        @callee.on("BYE")
        async def on_bye(request: Request) -> Response:
            byes.append(request.headers.get("Reason", ""))
            return Response.for_request(request, 200)

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            answered.set_result(await call.answer(ANSWER))

        call = await caller.call(uri, OFFER)
        active = await answered
        await call.bye(headers=[("Reason", "SIP;cause=200")])
        await asyncio.wait_for(active.wait(), 2)
    assert byes == ["SIP;cause=200"]
    assert callee.dialogs == {}


async def test_attended_transfer_replaces_the_consultation_call() -> None:
    local = {"local_address": ("127.0.0.1", 0)}
    taken_over: asyncio.Future[IncomingCall] = (
        asyncio.get_running_loop().create_future()
    )
    legs: list[Call] = []
    async with (
        AsyncUserAgent("sip:alice@x", **local) as alice,
        AsyncUserAgent("sip:bob@x", **local) as bob,
        AsyncUserAgent("sip:carol@x", **local) as carol,
    ):

        def uri_of(ua: AsyncUserAgent, user: str) -> str:
            host, port = ua.transport.local_address
            return f"sip:{user}@{host}:{port}"

        @bob.on_call
        @carol.on_call
        async def answer(call: IncomingCall) -> None:
            if call.replaces is not None:
                taken_over.set_result(call)
            legs.append(await call.answer(ANSWER))

        @bob.on("REFER")
        async def transferee(request: Request) -> Response:
            target = NameAddress.parse(request.headers["Refer-To"]).uri
            bob.spawn(bob.call(target, OFFER))  # carries the Replaces header
            return Response.for_request(request, 202)

        to_bob = await alice.call(uri_of(bob, "bob"), OFFER)
        to_carol = await alice.call(uri_of(carol, "carol"), OFFER)
        await to_bob.refer(uri_of(carol, "carol"), replaces=to_carol)

        incoming = await asyncio.wait_for(taken_over, 2)
        assert incoming.request.headers["Replaces"].startswith(
            to_carol.dialog.id.call_id
        )
        assert incoming.replaces is legs[1].dialog  # carol's leg with alice
        assert "?" not in str(incoming.request.uri)  # header left the Request-URI
        await asyncio.wait_for(to_carol.wait(), 2)  # carol hung it up
        await to_bob.bye()


@pytest.mark.parametrize(
    ("carol_answers", "follows", "reported"),
    [(True, True, 200), (False, True, 486), (True, False, 603)],
)
async def test_transferee_follows_the_refer(
    carol_answers: bool, follows: bool, reported: int
) -> None:
    local = {"local_address": ("127.0.0.1", 0)}
    followed: list[Call] = []
    async with (
        AsyncUserAgent("sip:alice@x", **local) as alice,
        AsyncUserAgent("sip:bob@x", **local) as bob,
        AsyncUserAgent("sip:carol@x", **local) as carol,
    ):
        host, port = carol.transport.local_address

        @bob.on_call
        async def answer(call: IncomingCall) -> None:
            active = await call.answer(ANSWER)

            @active.on_refer
            async def transferred(refer: IncomingRefer) -> None:
                assert str(refer.target) == f"sip:carol@{host}:{port}"
                if follows:
                    with contextlib.suppress(StatusError):
                        followed.append(await refer.follow(OFFER))

            await active.wait()

        @carol.on_call
        async def ring(call: IncomingCall) -> None:
            if carol_answers:
                await call.answer(ANSWER)
            else:
                await call.reject(486)

        to_bob = await alice.call(uri_of_bob(bob), OFFER)
        transfer = await to_bob.refer(f"sip:carol@{host}:{port}")
        assert transfer.response is not None
        assert transfer.response.status_code == 202
        assert await transfer.wait(2) == reported
        await asyncio.sleep(0.1)  # the 200 to the final NOTIFY reaches bob
        assert len(followed) == (reported == 200)
        await to_bob.bye()


async def test_refer_without_on_refer_is_declined() -> None:
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            await (await call.answer(ANSWER)).wait()

        async with caller.call(uri, OFFER) as call:
            assert "REFER" in call.response.headers["Allow"]
            with pytest.raises(StatusError) as refused:
                await call.refer("sip:carol@127.0.0.1")
    assert refused.value.response.status_code == 603


def uri_of_bob(bob: AsyncUserAgent) -> str:
    host, port = bob.transport.local_address
    return f"sip:bob@{host}:{port}"


@pytest.mark.parametrize(
    ("replaces", "status"),
    [
        ("nope;to-tag=a;from-tag=b", 481),
        ("garbage", 400),
        (None, 486),  # the live dialog, but early-only
    ],
)
async def test_replaces_that_cannot_be_honoured(
    replaces: str | None, status: int
) -> None:
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            await call.answer(ANSWER)

        call = await caller.call(uri, OFFER)
        if replaces is None:
            replaces = str(Replaces.for_dialog(call.dialog, early_only=True))
        response = await caller._invite(
            uri, headers=[("Replaces", replaces)], body=OFFER
        )
        assert response.status_code == status
        assert not call.ended
        await call.bye()


async def test_replaces_does_not_take_over_an_early_dialog() -> None:
    refused: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            await call.ring()
            replaces = (
                f"{call.request.call_id};to-tag={call.request.from_address.tag}"
                f";from-tag={call.to_tag}"
            )
            response = await callee._invite(
                uri_of_bob(caller), headers=[("Replaces", replaces)], body=OFFER
            )
            refused.set_result(response.status_code)
            await call.answer(ANSWER)

        call = await caller.call(uri, OFFER)
        assert await refused == 481
        await call.bye()


async def test_dtmf_over_info_both_formats_and_bad_body() -> None:
    answered: asyncio.Future[Call] = asyncio.get_running_loop().create_future()
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            active = await call.answer(ANSWER)
            answered.set_result(active)
            await active.wait()

        call = await caller.call(uri, OFFER)
        active = await answered
        assert (await call.send_dtmf("5")).status_code == 200
        bare = await call.info(b"#", content_type=DTMF)
        assert bare.status_code == 200
        assert await active.receive_dtmf(timeout=1) == "5"
        assert await active.receive_dtmf(timeout=1) == "#"
        broken = await call.info(b"Duration=160", content_type="application/dtmf-relay")
        assert broken.status_code == 400
        with pytest.raises(SipTimeoutError):
            await active.receive_dtmf(timeout=0.05)
        waiting = asyncio.create_task(active.receive_dtmf())
        await call.bye()
        with pytest.raises(DialogError):
            await asyncio.wait_for(waiting, 2)


async def test_receive_dtmf_takes_info_and_telephone_events() -> None:
    heard: list[str] = []
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            async with RtpSession() as rtp, call.answer(rtp) as active:
                assert active.media is rtp
                heard.append(await active.receive_dtmf(timeout=2))
                heard.append(await active.receive_dtmf(timeout=2))

        async with RtpSession() as rtp, caller.call(uri, rtp) as call:
            await rtp.send_dtmf("4")  # RFC 4733
            await call.send_dtmf("9")  # INFO
            await asyncio.wait_for(call.wait(), 2)  # the callee hangs up
    assert heard == ["4", "9"]


async def test_receive_dtmf_outlives_its_media_session() -> None:
    class ClosedMedia:
        async def receive_dtmf(self) -> str:
            raise TransportError("the session is closed")

    answered: asyncio.Future[Call] = asyncio.get_running_loop().create_future()
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            active = await call.answer(ANSWER)
            answered.set_result(active)
            await active.wait()

        call = await caller.call(uri, OFFER)
        active = await answered
        active.media = ClosedMedia()
        waiting = asyncio.create_task(active.receive_dtmf())
        await asyncio.sleep(0.05)
        await call.send_dtmf("7")  # INFO
        assert await asyncio.wait_for(waiting, 2) == "7"
        with pytest.raises(SipTimeoutError):
            await active.receive_dtmf(timeout=0.05)
        waiting = asyncio.create_task(active.receive_dtmf())
        await call.bye()
        with pytest.raises(DialogError):
            await asyncio.wait_for(waiting, 2)


async def test_media_session_does_offer_answer_and_accept() -> None:
    tone = array("h", (int(8000 * math.sin(n / 5)) for n in range(160))).tobytes()
    heard: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            async with RtpSession(jitter_depth=1) as rtp, call.answer(rtp) as active:
                frame = await rtp.receive_audio(timeout=2)
                heard.set_result(max(array("h", frame.pcm)))
                await active.wait()

        async with (
            RtpSession(jitter_depth=1) as rtp,
            caller.call(uri, rtp) as call,
        ):
            assert b"c=IN IP4 127.0.0.1" in call.local_sdp  # not 0.0.0.0
            assert rtp.remote is not None
            rtp.send_audio(tone)
            assert await asyncio.wait_for(heard, 2) > 6000


async def test_media_session_answers_with_the_codecs_asked_for() -> None:
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            async with RtpSession() as rtp, call.answer(rtp, codecs=["PCMA"]) as active:
                await active.wait()

        offer = create_audio_offer("127.0.0.1", 40000)  # PCMU first
        async with caller.call(uri, offer.to_bytes()) as call:
            audio = parse_sdp(call.remote_sdp).audio
            assert audio is not None and audio.formats[0] == "8"  # PCMA


async def test_media_session_offers_in_the_200_when_the_invite_has_none() -> None:
    accepted: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            async with RtpSession() as rtp, call.answer(rtp) as active:
                accepted.set_result(active.remote_sdp)
                await active.wait()

        response = await caller._invite(uri, ack=False)  # late offer (RFC 3264 §4)
        offer = parse_sdp(response.body)
        answer = create_audio_answer(offer, "127.0.0.1", 50000).to_bytes()
        await caller._ack(response, body=answer)
        assert await asyncio.wait_for(accepted, 2) == answer
        await caller._bye(response)


async def test_media_session_refusing_the_offer_answers_488() -> None:
    refused: list[Exception] = []
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            async with RtpSession() as rtp:
                try:
                    await call.answer(rtp)
                except ParseError as error:
                    refused.append(error)

        offer = OFFER.replace(b"RTP/AVP", b"RTP/SAVP")  # SRTP only: not supported
        with pytest.raises(StatusError) as error:
            await caller.call(uri, offer)
    assert error.value.response.status_code == 488
    assert refused


async def test_media_session_refusing_the_answer_hangs_up() -> None:
    answered: asyncio.Future[Call] = asyncio.get_running_loop().create_future()
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            active = await call.answer(b"not sdp")
            answered.set_result(active)

        async with RtpSession() as rtp:
            with pytest.raises(ParseError):
                await caller.call(uri, rtp)
        active = await answered
        await asyncio.wait_for(active.wait(), 2)
    assert caller.dialogs == {}


async def test_on_offer_answers_the_peers_reinvite_and_update() -> None:
    answered: asyncio.Future[Call] = asyncio.get_running_loop().create_future()
    offers: list[bytes] = []

    def refuse_empty(offer: bytes) -> bytes:  # a plain function works too
        offers.append(offer)
        if not offer:
            raise ValueError("no offer to answer")
        return ANSWER

    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            answered.set_result(await call.answer(ANSWER, on_offer=refuse_empty))

        call = await caller.call(uri, OFFER)

        @call.on_offer
        async def caller_side(offer: bytes) -> bytes:
            return OFFER

        active = await answered
        refreshed = await call.reinvite(OFFER)
        assert refreshed.status_code == 200 and refreshed.body == ANSWER
        assert (await call.update()).status_code == 488
        assert offers == [OFFER, b""]
        held = await active.hold()
        assert held.status_code == 200 and held.body == OFFER
        assert call.remote_sdp == active.local_sdp
        await call.bye()
