import asyncio
import math
import time
from array import array
from itertools import pairwise

import pytest

from sipx.core.codec import create_codec
from sipx.core.errors import SipTimeoutError, TransportError
from sipx.core.media import peak
from sipx.core.rtp.rtcp import (
    ReceiverReport,
    ReportBlock,
    build_rtcp,
    compact_ntp,
    ntp_timestamp,
)
from sipx.core.sdp import Codec, NegotiatedAudio
from sipx.rtp import RtpSession

TONE = array("h", (int(8000 * math.sin(i / 5)) for i in range(160 * 4))).tobytes()
ALAW = create_codec("PCMA")


async def pair(**options):
    a = await RtpSession(("127.0.0.1", 0), **options).open()
    b = await RtpSession(("127.0.0.1", 0), a.local_address, **options).open()
    return a, b


async def test_audio_round_trip_and_latching() -> None:
    a, b = await pair(jitter_depth=2, ptime=20)
    async with a, b:
        await b.play(TONE)
        frames = [await a.receive_audio(timeout=1) for _ in range(4)]
        assert a.remote == b.local_address  # latched
        assert not any(f.concealed for f in frames)
        decoded = array("h", b"".join(f.pcm for f in frames))
        assert (
            max(abs(x - y) for x, y in zip(array("h", TONE), decoded, strict=True))
            < 400
        )
        assert a.stats.received == 4 and a.stats.lost == 0
        assert b.sent_packets == 4

        for _ in range(3):  # the latched address reaches b
            a.send_audio(bytes(320))
        assert (await b.receive_audio(timeout=1)).duration == 0.02


async def test_short_burst_is_played() -> None:
    # Two packets never fill a buffer of three; they must still come out.
    a, b = await pair(jitter_depth=3, ptime=20)
    async with a, b:
        b.send_audio(TONE[:320])
        b.send_audio(TONE[320:640])
        frames = [await a.receive_audio(timeout=1) for _ in range(2)]
        assert not any(f.concealed for f in frames)


async def test_dtmf_round_trip() -> None:
    a, b = await pair(ptime=10)
    async with a, b:
        await b.send_dtmf("5", duration=40)
        await b.send_dtmf("#", duration=40)
        assert await a.receive_dtmf(timeout=1) == "5"
        assert await a.receive_dtmf(timeout=1) == "#"
        assert a._digits.empty()  # end packets were not counted again


async def test_a_press_during_audio_keeps_one_timestamp() -> None:
    a, b = await pair(ptime=10)
    seen = []
    a.on_packet = seen.append
    async with a, b:
        await asyncio.gather(b.play(bytes(160 * 8)), b.send_dtmf("5", duration=40))
        assert await a.receive_dtmf(timeout=1) == "5"
        assert a._digits.empty()
        assert len({p.timestamp for p in seen if p.payload_type == 101}) == 1
        audio = [p.timestamp for p in seen if p.payload_type == 0]
        steps = [(y - x) % 2**32 for x, y in pairwise(audio)]
        assert all(0 < step < 2**31 for step in steps)


async def test_a_cancelled_press_does_not_swallow_the_next() -> None:
    a, b = await pair(ptime=10)
    async with a, b:
        pressing = asyncio.create_task(b.send_dtmf("1", duration=500))
        assert await a.receive_dtmf(timeout=1) == "1"
        pressing.cancel()
        await b.send_dtmf("2", duration=40)
        assert await a.receive_dtmf(timeout=1) == "2"


async def test_a_press_too_long_for_one_event_is_refused_before_sending() -> None:
    a, b = await pair()
    async with a, b:
        with pytest.raises(ValueError, match="duration"):
            await b.send_dtmf("1", duration=8192)
        assert b.sent_packets == 0


async def test_dtmf_packets_are_not_counted_as_lost() -> None:
    a, b = await pair(ptime=20)
    async with a, b:
        b.send_audio(bytes(320))
        await b.send_dtmf("1", duration=60)
        b.send_audio(bytes(320))
        await a.receive_dtmf(timeout=1)
        await a.receive_audio(timeout=1)
        await a.receive_audio(timeout=1)
        assert a.stats.received == b.sent_packets
        assert a.stats.lost == 0


async def test_comfort_noise_reaches_on_packet_and_is_not_loss() -> None:
    a, b = await pair(jitter_depth=1)
    seen = []
    a.on_packet = seen.append
    async with a, b:
        b.send_audio(bytes(320))
        cn = b.send_packet(13, bytes([40]), advance=160)  # RFC 3389 noise level
        b.send_audio(bytes(320))
        await a.receive_audio(timeout=1)
        await a.receive_audio(timeout=1)
        assert [p.payload_type for p in seen] == [0, 13, 0]
        assert seen[1] == cn
        assert seen[2].timestamp - seen[0].timestamp == 320  # advance applied
        assert a.stats.received == 3 and a.stats.lost == 0


async def test_timeouts_and_garbage() -> None:
    a, b = await pair()
    async with a, b:
        b._transport.sendto(b"junk", a.local_address)
        with pytest.raises(SipTimeoutError):
            await a.receive_audio(timeout=0.1)
        with pytest.raises(SipTimeoutError):
            await a.receive_dtmf(timeout=0.05)
        assert a.parse_errors == 1


async def test_configure_from_negotiation() -> None:
    async with RtpSession(("127.0.0.1", 0)) as rtp:
        with pytest.raises(ValueError):
            rtp.send_audio(bytes(320))  # no remote yet
        rtp.configure(
            NegotiatedAudio(
                Codec(8, "PCMA", 8000), None, "127.0.0.1", 9, "sendrecv", 30
            )
        )
        assert (rtp.codec, rtp.payload_type, rtp.ptime) == ("PCMA", 8, 30)
        assert rtp.remote == ("127.0.0.1", 9)
        with pytest.raises(ValueError):
            await rtp.send_dtmf("1")
    with pytest.raises(ValueError):
        await RtpSession(("127.0.0.1", 0), codec="G729").open()


async def test_the_peer_may_switch_between_the_agreed_codecs() -> None:
    caller = await RtpSession(("127.0.0.1", 0), jitter_depth=1).open()
    callee = await RtpSession(("127.0.0.1", 0), jitter_depth=1).open()
    async with caller, callee:
        caller.accept(callee.answer(caller.offer()))  # both list PCMU and PCMA
        assert callee.codec == "PCMU"
        caller.send_audio(TONE[:320])
        caller.send_packet(8, ALAW.encode(TONE[320:640]), advance=160)
        caller.send_audio(TONE[640:960])
        frames = [await callee.receive_audio(timeout=1) for _ in range(3)]
        assert not any(f.concealed for f in frames)
        decoded = array("h", b"".join(f.pcm for f in frames))
        sent = array("h", TONE[:960])
        assert max(abs(x - y) for x, y in zip(sent, decoded, strict=True)) < 400
        assert callee.stats.received == 3 and callee.stats.lost == 0


async def test_only_the_agreed_payload_numbers_are_decoded() -> None:
    a, b = await pair(jitter_depth=1)
    async with a, b:
        dynamic = Codec(96, "PCMA", 8000)
        host, port = b.local_address
        a.configure(
            NegotiatedAudio(dynamic, None, host, port, "sendrecv", 20, (dynamic,))
        )
        b.send_packet(0, bytes(160), advance=160)  # PCMU was not agreed
        b.send_packet(96, ALAW.encode(TONE[:320]), advance=160)
        frame = await a.receive_audio(timeout=1)
        assert peak(frame.pcm) > 5000


async def test_either_g711_codec_is_understood_before_any_sdp() -> None:
    a, b = await pair(jitter_depth=1)
    async with a, b:
        b.send_packet(8, ALAW.encode(TONE[:320]), advance=160)
        assert peak((await a.receive_audio(timeout=1)).pcm) > 5000


async def test_stranger_is_ignored_after_latch() -> None:
    a, b = await pair(jitter_depth=1)
    async with a, b:
        b.send_audio(bytes(320))
        await a.receive_audio(timeout=1)
        async with RtpSession(("127.0.0.1", 0), a.local_address) as c:
            c.send_audio(bytes(320))
            await asyncio.sleep(0.05)
        assert a.remote == b.local_address
        assert a.stats.received == 1


async def test_the_sdp_address_is_still_heard_after_a_latch() -> None:
    # Both sides latch at once: the peer first sends from another address of its
    # host, then from the one it announced, because that is where we sent to.
    a, b = await pair(jitter_depth=1)
    async with a, b, RtpSession(("127.0.0.1", 0), a.local_address) as c:
        a.configure(
            NegotiatedAudio(
                Codec(0, "PCMU", 8000), 101, *c.local_address, "sendrecv", 20
            )
        )
        c.telephone_event = b.telephone_event = 101
        b.remote = a.local_address
        await b.send_dtmf("1", duration=20)
        assert await a.receive_dtmf(timeout=1) == "1"
        assert a.remote == b.local_address
        await c.send_dtmf("2", duration=20)
        assert await a.receive_dtmf(timeout=1) == "2"


async def test_a_new_sdp_address_is_latched_again() -> None:
    a, b = await pair(jitter_depth=1)
    async with a, b, RtpSession(("127.0.0.1", 0), a.local_address) as c:
        b.send_audio(bytes(320))
        await a.receive_audio(timeout=1)
        same = NegotiatedAudio(
            Codec(0, "PCMU", 8000), None, "10.0.0.1", 4000, "sendrecv", 20
        )
        a.configure(same)  # the peer's private address: latch onto c next
        c.send_audio(bytes(320))
        await a.receive_audio(timeout=1)
        assert a.remote == c.local_address
        a.configure(same)  # a hold re-offer: the latched source stays
        assert a.remote == c.local_address and not a.latch


async def test_rtcp_reports_and_round_trip() -> None:
    a, b = await pair(rtcp_interval=0.05)
    async with a, b:
        assert a.local_address[1] % 2 == 0  # RTP even, RTCP on the next port
        for _ in range(10):
            b.send_audio(bytes(320))
            await asyncio.sleep(0.02)
            a.send_audio(bytes(320))  # a latched onto b by now
        await asyncio.sleep(0.3)
        assert b.peer_report is not None and b.peer_report.ssrc == b.ssrc
        assert b.peer_report.highest_sequence  # a reported what it received
        assert b.round_trip is not None and 0 <= b.round_trip < 0.5


async def test_rtcp_mux_shares_the_rtp_port() -> None:
    a, b = await pair(rtcp_mux=True, rtcp_interval=0.05)
    async with a, b:
        for _ in range(5):
            b.send_audio(bytes(320))
            await asyncio.sleep(0.02)
        frame = await a.receive_audio(timeout=1)  # RTCP did not reach the codec
        assert not frame.concealed
        await asyncio.sleep(0.2)
        assert a.peer_report is not None or b.peer_report is not None
        assert a.parse_errors == b.parse_errors == 0


async def test_offer_answer_and_echo() -> None:
    caller = await RtpSession(("127.0.0.1", 0)).open()
    callee = await RtpSession(("127.0.0.1", 0)).open()
    async with caller, callee:
        answer = callee.answer(caller.offer(codecs=["PCMA", "PCMU"]))
        agreed = caller.accept(answer)
        assert agreed.codec.name == "PCMA" == caller.codec == callee.codec
        assert caller.remote == callee.local_address
        echo = asyncio.create_task(callee.echo())
        caller.send_audio(TONE[:320])
        back = await caller.receive_audio(timeout=1)
        assert peak(back.pcm) > 5000
    await asyncio.wait_for(echo, 1)  # closing ends the echo loop


async def test_session_without_dtmf_neither_offers_nor_accepts_events() -> None:
    plain = RtpSession(("127.0.0.1", 0), telephone_event=None)
    dtmf = RtpSession(("127.0.0.1", 0))
    async with plain, dtmf:
        assert b"telephone-event" not in plain.offer()
        assert b"telephone-event" not in plain.answer(dtmf.offer())
        assert plain.telephone_event is None
        assert b"telephone-event" in dtmf.offer()


async def test_offer_needs_a_reachable_address() -> None:
    async with RtpSession(("0.0.0.0", 0)) as rtp:
        with pytest.raises(ValueError, match="call offer"):
            rtp.accept(b"")
        with pytest.raises(ValueError, match="wildcard"):
            rtp.offer()
        assert b"c=IN IP4 192.0.2.1" in rtp.offer("192.0.2.1")


async def test_receive_audio_raises_once_closed() -> None:
    rtp = await RtpSession(("127.0.0.1", 0)).open()
    waiting = asyncio.create_task(rtp.receive_audio())
    await asyncio.sleep(0)
    await rtp.close()
    with pytest.raises(TransportError):
        await asyncio.wait_for(waiting, 1)


async def test_raw_echo_reflects_packets_untouched() -> None:
    callee = await RtpSession(("127.0.0.1", 0)).open()  # latches onto the caller
    caller = await RtpSession(("127.0.0.1", 0), callee.local_address).open()
    back = []
    caller.on_packet = back.append
    async with caller, callee:
        echo = asyncio.create_task(callee.echo(raw=True))
        await asyncio.sleep(0)
        sent = [
            caller.send_packet(0, b"\x01" * 160, marker=True, advance=160),
            caller.send_packet(13, bytes([40]), advance=480),  # comfort noise
            caller.send_packet(0, b"\x02" * 160),
        ]
        for _ in range(50):
            if len(back) == 3:
                break
            await asyncio.sleep(0.01)
        assert [(p.payload_type, p.payload, p.marker) for p in back] == [
            (p.payload_type, p.payload, p.marker) for p in sent
        ]
        assert [p.timestamp - back[0].timestamp for p in back] == [0, 160, 640]
        assert {p.ssrc for p in back} == {callee.ssrc}
    await asyncio.wait_for(echo, 1)
    assert callee.on_packet is None  # restored


async def test_the_timestamp_runs_on_between_two_play_calls() -> None:
    a, b = await pair(ptime=20)
    seen = []
    a.on_packet = seen.append
    async with a, b:
        await b.play(bytes(320 * 2))
        await b.play(bytes(320))  # at once: no silence to account for
        await asyncio.sleep(0.2)
        await b.play(bytes(320 * 2))
        for _ in range(5):
            await a.receive_audio(timeout=1)
    steps = [(y.timestamp - x.timestamp) % 2**32 for x, y in pairwise(seen)]
    assert [steps[0], steps[1], steps[3]] == [160, 160, 160]
    assert 1600 <= steps[2] < 3200  # 200 ms of silence on top of the packet
    assert not any(p.marker for p in seen)


async def test_receive_dtmf_raises_once_closed() -> None:
    rtp = await RtpSession(("127.0.0.1", 0)).open()
    waiting = asyncio.create_task(rtp.receive_dtmf())
    await asyncio.sleep(0)
    await rtp.close()
    with pytest.raises(TransportError):
        await asyncio.wait_for(waiting, 1)


async def test_an_overstated_delay_is_no_round_trip_at_all() -> None:
    async with RtpSession(("127.0.0.1", 0)) as rtp:
        now = compact_ntp(ntp_timestamp(time.time()))
        # The peer says it held our report for a minute, 0 s after we sent it.
        block = ReportBlock(rtp.ssrc, 0, 0, 0, 0, now, 60 * 65536)
        report = build_rtcp((ReceiverReport(1, (block,)),))
        rtp._rtcp_datagram(report, ("127.0.0.1", 9))
        assert rtp.round_trip == 0


async def test_session_binds_on_open_only() -> None:
    rtp = RtpSession(("127.0.0.1", 0))
    assert rtp.is_closed
    with pytest.raises(RuntimeError, match="not open"):
        _ = rtp.local_address
    await rtp.open()
    with pytest.raises(RuntimeError, match="already open"):
        await rtp.open()
    assert not rtp.is_closed and rtp.local_address[1] > 0
    await rtp.close()
    assert rtp.is_closed


async def test_audio_iterates_for_a_time_or_until_closed() -> None:
    a, b = await pair(jitter_depth=1, ptime=20)
    async with a, b:
        await b.play(TONE)
        frames = [frame async for frame in a.audio(0.3)]
        assert len(frames) == 4 and peak(b"".join(f.pcm for f in frames)) > 6000

        async def count() -> int:
            return len([frame async for frame in a.audio()])

        reading = asyncio.create_task(count())
        await b.play(TONE)
        await asyncio.sleep(0.1)
        await a.close()
        assert await asyncio.wait_for(reading, 1) == 4


async def test_sending_on_a_closed_session_says_so() -> None:
    async with RtpSession(("127.0.0.1", 0), ("127.0.0.1", 9)) as rtp:
        rtp.send_audio(bytes(320))
    with pytest.raises(RuntimeError, match="not open"):
        rtp.send_audio(bytes(320))


async def test_configure_again_moves_the_stream_to_the_new_port() -> None:
    a, b = await pair(jitter_depth=1)
    c = RtpSession(("127.0.0.1", 0), codec="PCMA", jitter_depth=1)
    async with a, b, c:
        b.send_audio(bytes(320))
        await a.receive_audio(timeout=1)  # latched onto b
        local = a.local_address
        a.configure(
            NegotiatedAudio(
                Codec(8, "PCMA", 8000), 96, *c.local_address, "sendonly", 20
            )
        )
        assert (a.payload_type, a.telephone_event, a.direction) == (8, 96, "sendonly")
        assert a.local_address == local  # same socket
        seen = []
        c.on_packet = seen.append
        a.send_audio(bytes(320))
        assert not (await c.receive_audio(timeout=1)).concealed
        assert [p.payload_type for p in seen] == [8]
