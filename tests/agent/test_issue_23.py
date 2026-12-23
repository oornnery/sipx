"""Issue 23: the media follows a re-INVITE or UPDATE."""

import asyncio
import contextlib

import pytest

from sipx import AsyncUserAgent, Call, IncomingCall
from sipx.core.sdp import parse_sdp
from sipx.rtp import RtpSession

HOST = "127.0.0.1"
FRAME = bytes(320)


class Heard:
    """The payload types a session received since the last look."""

    def __init__(self, session: RtpSession) -> None:
        self._types: list[int] = []
        session.on_packet = lambda packet: self._types.append(packet.payload_type)

    async def of(self, sender: RtpSession) -> list[int]:
        """What arrives when ``sender`` sends two packets."""
        self._types.clear()
        for _ in range(2):
            sender.send_audio(FRAME)
        await asyncio.sleep(0.03)
        return list(self._types)


@contextlib.asynccontextmanager
async def established(ours: RtpSession, theirs: RtpSession, **answer):
    """A call from ``theirs`` to ``ours``: (their call, our call)."""
    local = {"local_address": (HOST, 0), "aor": "sip:alice@example.com"}
    async with AsyncUserAgent(**local) as callee, AsyncUserAgent(**local) as caller:
        answered: asyncio.Future[Call] = asyncio.get_running_loop().create_future()

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            answered.set_result(await call.answer(ours, **answer))

        host, port = callee.transport.local_address
        call = await caller.call(f"sip:bob@{host}:{port}", theirs)
        active = await answered
        await asyncio.sleep(0.03)  # the ACK
        yield call, active


@pytest.mark.parametrize("method", ["reinvite", "update"])
async def test_our_media_follows_the_offer_of_the_peer(method: str) -> None:
    async with RtpSession() as ours, RtpSession() as old, RtpSession() as new:
        at_old, at_new = Heard(old), Heard(new)
        async with established(ours, old) as (call, _):
            offer = getattr(call, method)
            old.send_audio(FRAME)
            assert await at_old.of(ours) == [0, 0]

            response = await offer(new.offer(HOST, codecs=["PCMA"]))
            assert response.status_code == 200
            new.accept(response.body)
            old.send_audio(FRAME)  # one more from the old port does not win it back
            await asyncio.sleep(0.03)
            assert await at_new.of(ours) == [8, 8]
            assert await at_old.of(ours) == []

            held = await offer(new.offer(HOST, direction="sendonly"))
            assert parse_sdp(held.body).media[0].direction == "recvonly"
            assert await at_new.of(ours) == []
            await ours.send_dtmf("5", duration=20)
            assert await at_new.of(ours) == []

            assert (await offer(new.offer(HOST))).status_code == 200
            assert await at_new.of(ours) == [0, 0]


async def test_other_ways_to_stop_our_media() -> None:
    async with RtpSession() as ours, RtpSession() as theirs:
        heard = Heard(theirs)
        async with established(ours, theirs) as (call, _):
            offer = theirs.offer(HOST)
            # The hold of RFC 2543, still in use (RFC 3264 §8.4).
            await call.reinvite(
                offer.replace(b"c=IN IP4 127.0.0.1", b"c=IN IP4 0.0.0.0")
            )
            theirs.send_audio(FRAME)
            assert await heard.of(ours) == []
            await call.reinvite(offer)
            assert await heard.of(ours) == [0, 0]
            port = theirs.local_address[1]
            refused = offer.replace(f"m=audio {port}".encode(), b"m=audio 0")
            assert (await call.reinvite(refused)).status_code == 200
            assert await heard.of(ours) == []


async def test_the_codecs_chosen_at_the_answer_still_hold() -> None:
    async with (
        RtpSession() as ours,
        RtpSession() as theirs,
        established(ours, theirs, codecs=["PCMA"]) as (call, _),
    ):
        response = await call.reinvite(theirs.offer(HOST))
        codecs = parse_sdp(response.body).media[0].codecs()
        assert [c.name for c in codecs] == ["PCMA", "telephone-event"]
        assert ours.codec == "PCMA"


@pytest.mark.parametrize("method", ["reinvite", "update"])
async def test_our_media_follows_the_answer_of_the_peer(method: str) -> None:
    async with RtpSession() as ours, RtpSession() as old, RtpSession() as new:
        at_old, at_new = Heard(old), Heard(new)
        async with established(old, ours) as (call, peer):
            peer.on_offer(lambda offer: new.answer(offer, HOST))
            offer = getattr(call, method)
            assert (await offer(ours.offer(HOST))).status_code == 200
            assert await at_new.of(ours) == [0, 0]
            assert await at_old.of(ours) == []

            peer.on_offer(lambda offer: new.answer(offer, HOST, direction="sendonly"))
            assert (await offer(ours.offer(HOST))).status_code == 200
            assert await at_new.of(ours) == []


async def test_our_media_follows_an_offer_in_the_2xx() -> None:
    async with RtpSession() as ours, RtpSession() as old, RtpSession() as new:
        at_new = Heard(new)
        async with established(old, ours) as (call, peer):
            peer.on_offer(lambda _: new.offer(HOST, codecs=["PCMA"]))
            assert (await call.reinvite()).status_code == 200
            assert await at_new.of(ours) == [8, 8]


async def test_our_media_follows_an_answer_in_the_ack() -> None:
    async with RtpSession() as ours, RtpSession() as old, RtpSession() as new:
        at_new = Heard(new)
        async with established(ours, old) as (call, _):
            call.on_offer(lambda offer: new.answer(offer, HOST))
            assert (await call.reinvite()).status_code == 200
            await asyncio.sleep(0.03)
            assert await at_new.of(ours) == [0, 0]
