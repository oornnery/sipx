import pytest

from sipx.core.errors import ParseError
from sipx.core.rtp.packet import (
    JitterBuffer,
    ReceiveStats,
    RtpPacket,
    sequence_newer,
)


def packet(sequence: int, timestamp: int = 0, payload: bytes = b"x") -> RtpPacket:
    return RtpPacket(0, sequence, timestamp, 0x1234, payload)


def test_packet_round_trip_with_csrc_extension_marker() -> None:
    original = RtpPacket(
        96, 65535, 0xFFFFFFFF, 1, b"abc", True, (7, 8), (0xBEDE, b"\x01\x02\x03\x04")
    )
    assert RtpPacket.parse(original.to_bytes()) == original


def test_packet_padding_is_stripped() -> None:
    data = bytearray(packet(1).to_bytes() + b"\x00\x00\x03")
    data[0] |= 0x20
    assert RtpPacket.parse(bytes(data)).payload == b"x"


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x40" + bytes(11),  # version 1
        b"\x81" + bytes(11),  # CSRC count past the end
        b"\x90" + bytes(11),  # extension flag without extension
        b"\xa0" + bytes(11) + b"\x09",  # padding longer than the packet
    ],
)
def test_packet_rejects_malformed(data: bytes) -> None:
    with pytest.raises(ParseError):
        RtpPacket.parse(data)


def test_sequence_newer_wraps() -> None:
    assert sequence_newer(1, 0)
    assert sequence_newer(0, 65535)
    assert not sequence_newer(65535, 0)
    assert not sequence_newer(5, 5)


def test_receive_stats_loss_reorder_duplicate_wrap() -> None:
    stats = ReceiveStats()
    for sequence in (65534, 65535, 1, 0, 1, 3):
        stats.update(packet(sequence), 0.0)
    assert stats.cycles == 1
    assert stats.expected == 6  # 65534..3
    assert stats.received == 5
    assert stats.duplicates == 1
    assert stats.reordered == 1
    assert stats.lost == 1


def test_receive_stats_jitter() -> None:
    steady = ReceiveStats()
    for i in range(50):
        steady.update(packet(i, i * 160), i * 0.02)
    assert steady.jitter == pytest.approx(0, abs=1e-9)

    shaky = ReceiveStats()
    for i in range(50):
        shaky.update(packet(i, i * 160), i * 0.02 + (0.01 if i % 2 else 0))
    assert 50 < shaky.jitter < 80  # converges towards 80 units (10 ms)
    assert shaky.jitter_ms == shaky.jitter / 8


def test_jitter_buffer_reorders_and_conceals() -> None:
    buffer = JitterBuffer(depth=3)
    for sequence in (65535, 1, 0):
        assert buffer.push(packet(sequence))
    assert not buffer.push(packet(1))  # duplicate
    out = [buffer.pop() for _ in range(3)]
    assert [f.packet.sequence_number for f in out if f and f.packet] == [65535, 0, 1]
    assert buffer.pop() is None  # underrun, refilling

    buffer = JitterBuffer(depth=2)
    buffer.push(packet(10))
    buffer.push(packet(12))
    frames = [buffer.pop() for _ in range(2)]
    assert not buffer.push(packet(9))  # late
    frames.append(buffer.pop())
    assert [f.concealed for f in frames if f] == [False, True, False]
    assert buffer.dropped == 1


def test_jitter_buffer_flush_plays_short_burst() -> None:
    buffer = JitterBuffer(depth=3)
    buffer.push(packet(7))
    assert buffer.pop() is None
    assert buffer.pop(flush=True).packet.sequence_number == 7  # type: ignore[union-attr]
    assert buffer.pop(flush=True) is None  # nothing left to play


def test_jitter_buffer_caps_size() -> None:
    buffer = JitterBuffer(depth=1, max_packets=2)
    for sequence in range(4):
        buffer.push(packet(sequence))
    assert len(buffer) == 2
    assert buffer.pop().packet.sequence_number == 2  # type: ignore[union-attr]


@pytest.mark.parametrize("jump", [500, -500, 30000])
def test_jitter_buffer_restarts_on_a_sequence_jump(jump: int) -> None:
    buffer = JitterBuffer(depth=2)
    for sequence in range(100, 110):
        buffer.push(packet(sequence))
    for _ in range(5):
        buffer.pop()
    start = (110 + jump) & 0xFFFF
    for offset in range(20):
        assert buffer.push(packet((start + offset) & 0xFFFF))
    frames = [buffer.pop() for _ in range(20)]
    assert sum(1 for f in frames if f is not None and f.concealed) == 0


def test_jitter_buffer_restarts_on_a_new_ssrc() -> None:
    buffer = JitterBuffer(depth=1)
    buffer.push(packet(5))
    assert buffer.pop() is not None
    assert buffer.push(RtpPacket(0, 3, 0, 0x9999, b"x"))  # lower, but a new stream
    frame = buffer.pop()
    assert frame is not None and frame.packet is not None
    assert frame.packet.ssrc == 0x9999


def play(buffer: JitterBuffer, arrivals: list[int]) -> list[int | None]:
    """Push and pop one packet at a time; the sequence numbers played."""
    out = []
    for sequence in arrivals:
        buffer.push(packet(sequence))
        frame = buffer.pop()
        if frame is not None and frame.packet is not None:
            out.append(frame.packet.sequence_number)
    return out


def test_jitter_buffer_drops_a_late_packet_after_an_underrun() -> None:
    buffer = JitterBuffer(depth=1)

    assert play(buffer, [1, 2, 4, 3, 5]) == [1, 2, 4, 5]
    assert buffer.dropped == 1


@pytest.mark.parametrize("restart", [40, 5000])
def test_jitter_buffer_recovers_from_a_restart_behind_an_underrun(restart) -> None:
    buffer = JitterBuffer(depth=1)
    play(buffer, [60, 61])

    later = list(range(restart, restart + 30))

    assert play(buffer, later)[-5:] == later[-5:]


def test_jitter_buffer_keeps_the_packets_after_a_gap_and_an_underrun() -> None:
    buffer = JitterBuffer(depth=3)
    for sequence in range(3):
        buffer.push(packet(sequence))
    for _ in range(3):
        buffer.pop()
    for sequence in (50, 51, 54):  # DTMF events took the numbers in between
        assert buffer.push(packet(sequence))

    assert len(buffer) == 3


def test_receive_stats_start_over_on_a_new_ssrc() -> None:
    stats = ReceiveStats()
    for i in range(100):
        stats.update(packet(1000 + i, i * 160), i * 0.02)
    stats.interval_fraction_lost()
    for i in range(100):
        stats.update(RtpPacket(0, 20000 + i, i * 160, 2, b"x"), 2 + i * 0.02)

    assert (stats.ssrc, stats.received, stats.expected, stats.lost) == (2, 100, 100, 0)
    assert stats.interval_fraction_lost() == 0
    assert stats.jitter == pytest.approx(0, abs=1e-9)


def test_jitter_survives_a_timestamp_wrap() -> None:
    stats = ReceiveStats()
    start = 0xFFFF_FFFF - 160 * 10
    for i in range(30):
        stats.update(packet(i, (start + i * 160) & 0xFFFF_FFFF), i * 0.02)
    assert stats.jitter == pytest.approx(0, abs=1e-6)
    hostile = ReceiveStats()
    for i in range(200):
        hostile.update(packet(i, 0 if i % 2 else 0xFFFF_FFFF), i * 0.02)
    assert hostile.jitter < 2**31


@pytest.mark.parametrize("behind", [6, 20, 50])
def test_jitter_buffer_follows_a_restart_slightly_behind(behind: int) -> None:
    buffer = JitterBuffer(depth=1)
    play(buffer, list(range(100, 160)))

    later = list(range(160 - behind, 260 - behind))

    assert play(buffer, later) == later[4:]  # 80 ms lost, not ``behind`` packets


def test_jitter_buffer_does_not_restart_on_late_packets_among_others() -> None:
    buffer = JitterBuffer(depth=1)
    play(buffer, list(range(10)))

    arrivals = [n for new in range(20, 30) for n in (new, new - 10)]

    assert play(buffer, arrivals) == list(range(20, 30))
    assert play(buffer, [15, 15, 15, 15, 15, 15]) == []  # a duplicate is no stream
