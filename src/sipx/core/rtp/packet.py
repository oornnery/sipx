"""RTP packets and receive-side bookkeeping, sans-I/O.

Everything here works on bytes and numbers; :mod:`sipx.rtp` moves them over
a socket.

* :class:`RtpPacket` parses and builds the RTP fixed header, CSRCs, header
  extension and padding (RFC 3550 §5.1, §5.3.1).
* :class:`ReceiveStats` tracks loss, reordering, duplicates and
  interarrival jitter as RFC 3550 Appendix A describes.
* :class:`JitterBuffer` reorders packets and releases one frame per ptime,
  with concealment on gaps.

RFCs observed:

 * RFC 3550: RTP: A Transport Protocol for Real-Time Applications
 * RFC 3551: RTP Profile for Audio and Video Conferences
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sipx.core.errors import ParseError

# -- RTP packet ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RtpPacket:
    """One RTP packet.

    Attributes:
        extension: ``(profile, data)`` of the header extension, or ``None``.
            ``data`` length is a multiple of 4.
    """

    payload_type: int
    sequence_number: int
    timestamp: int
    ssrc: int
    payload: bytes = b""
    marker: bool = False
    csrc: tuple[int, ...] = ()
    extension: tuple[int, bytes] | None = None

    def __post_init__(self) -> None:
        if not 0 <= self.payload_type <= 127:
            raise ValueError("payload_type must be 0-127")
        if not 0 <= self.sequence_number <= 0xFFFF:
            raise ValueError("sequence_number must be 0-65535")
        if not 0 <= self.timestamp <= 0xFFFFFFFF or not 0 <= self.ssrc <= 0xFFFFFFFF:
            raise ValueError("timestamp and ssrc must be 32-bit unsigned")
        if len(self.csrc) > 15:
            raise ValueError("at most 15 CSRCs")
        if self.extension is not None and len(self.extension[1]) % 4:
            raise ValueError("extension data must be a multiple of 4 bytes")

    @classmethod
    def parse(cls, data: bytes) -> RtpPacket:
        """Parse one packet.

        Raises:
            ParseError: not an RTP version 2 packet, or truncated
                (``category == "rtp"``).
        """
        if len(data) < 12 or data[0] >> 6 != 2:
            raise ParseError("not an RTP version 2 packet", category="rtp")
        first, second = data[0], data[1]
        offset = 12 + (first & 0x0F) * 4
        if len(data) < offset:
            raise ParseError("RTP CSRC list is truncated", category="rtp")
        csrc = tuple(int.from_bytes(data[at : at + 4]) for at in range(12, offset, 4))
        extension = None
        if first & 0x10:
            if len(data) < offset + 4:
                raise ParseError("RTP extension is truncated", category="rtp")
            profile = int.from_bytes(data[offset : offset + 2])
            length = int.from_bytes(data[offset + 2 : offset + 4]) * 4
            offset += 4
            if len(data) < offset + length:
                raise ParseError("RTP extension is truncated", category="rtp")
            extension = (profile, bytes(data[offset : offset + length]))
            offset += length
        end = len(data)
        if first & 0x20:
            padding = data[-1]
            if padding == 0 or offset + padding > end:
                raise ParseError("RTP padding is invalid", category="rtp")
            end -= padding
        return cls(
            payload_type=second & 0x7F,
            sequence_number=int.from_bytes(data[2:4]),
            timestamp=int.from_bytes(data[4:8]),
            ssrc=int.from_bytes(data[8:12]),
            payload=bytes(data[offset:end]),
            marker=bool(second & 0x80),
            csrc=csrc,
            extension=extension,
        )

    def to_bytes(self) -> bytes:
        """The packet in wire form: header, CSRCs, extension and payload."""
        first = 0x80 | (0x10 if self.extension else 0) | len(self.csrc)
        parts = [
            bytes((first, (0x80 if self.marker else 0) | self.payload_type)),
            self.sequence_number.to_bytes(2),
            self.timestamp.to_bytes(4),
            self.ssrc.to_bytes(4),
            *(item.to_bytes(4) for item in self.csrc),
        ]
        if self.extension is not None:
            profile, data = self.extension
            parts += [profile.to_bytes(2), (len(data) // 4).to_bytes(2), data]
        parts.append(self.payload)
        return b"".join(parts)


def sequence_newer(sequence: int, reference: int) -> bool:
    """True when 16-bit ``sequence`` comes after ``reference``, with wrap."""
    return 0 < ((sequence - reference) & 0xFFFF) < 0x8000


# -- receive statistics ------------------------------------------------------------


@dataclass(slots=True)
class ReceiveStats:
    """Reception counters for one source (RFC 3550 §6.4.1, Appendix A).

    A packet with a new SSRC is a new source: everything starts over.
    Feed every packet with its arrival time in seconds. ``jitter`` is the
    smoothed interarrival jitter in timestamp units; ``jitter_ms`` converts
    it with ``clock_rate``.
    """

    clock_rate: int = 8000
    ssrc: int | None = None
    received: int = 0
    octets: int = 0
    duplicates: int = 0
    reordered: int = 0
    base_sequence: int | None = None
    highest_sequence: int | None = None
    cycles: int = 0
    jitter: float = 0.0
    _transit: float | None = field(default=None, repr=False)
    _expected_prior: int = field(default=0, repr=False)
    _received_prior: int = field(default=0, repr=False)
    _seen: set[int] = field(default_factory=set, repr=False)

    def update(self, packet: RtpPacket, arrival: float, *, timing: bool = True) -> None:
        """Count ``packet``. ``timing=False`` leaves jitter alone, for packets
        such as RFC 4733 events whose timestamp stays on the event start."""
        sequence = packet.sequence_number
        if self.ssrc is not None and packet.ssrc != self.ssrc:
            self.__init__(self.clock_rate)
        if self.highest_sequence is None:
            self.ssrc = packet.ssrc
            self.base_sequence = self.highest_sequence = sequence
        elif sequence in self._seen:
            self.duplicates += 1
            return
        elif sequence_newer(sequence, self.highest_sequence):
            if sequence < self.highest_sequence:
                self.cycles += 1
            self.highest_sequence = sequence
        else:
            self.reordered += 1
        # ponytail: duplicates are only detected within the last 1024 sequence numbers
        self._seen.add(sequence)
        if len(self._seen) > 2048:
            top = self.highest_sequence
            self._seen = {s for s in self._seen if (top - s) & 0xFFFF < 1024}
        self.received += 1
        self.octets += len(packet.payload)
        if not timing:
            return
        transit = arrival * self.clock_rate - packet.timestamp
        if self._transit is not None:
            # Timestamps are 32-bit: a wrap (or a hostile jump) is a small
            # difference modulo 2**32, not a 2**32 one.
            difference = (transit - self._transit + 2**31) % 2**32 - 2**31
            self.jitter += (abs(difference) - self.jitter) / 16
        self._transit = transit

    @property
    def expected(self) -> int:
        """Packets expected from the sequence range seen so far."""
        if self.highest_sequence is None or self.base_sequence is None:
            return 0
        extended = self.cycles * 0x10000 + self.highest_sequence
        return extended - self.base_sequence + 1

    @property
    def lost(self) -> int:
        """Cumulative packets lost (duplicates are not counted as received)."""
        return self.expected - self.received

    def interval_fraction_lost(self) -> int:
        """Loss since the previous call, as an 8-bit fraction (RFC 3550 A.3)."""
        expected = self.expected - self._expected_prior
        lost = expected - (self.received - self._received_prior)
        self._expected_prior, self._received_prior = self.expected, self.received
        return 0 if expected <= 0 or lost <= 0 else (lost << 8) // expected

    @property
    def jitter_ms(self) -> float:
        """Interarrival jitter in milliseconds."""
        return self.jitter * 1000 / self.clock_rate


# -- jitter buffer -------------------------------------------------------------------

# Late packets in order, with none on time between them, that mean the sender
# started over: 100 ms at 20 ms each. A network rarely reorders that many.
_RESTART_RUN = 5


@dataclass(frozen=True, slots=True)
class Frame:
    """One playout slot: a packet, or ``None`` when concealed."""

    packet: RtpPacket | None

    @property
    def concealed(self) -> bool:
        """``True`` when no packet arrived for this slot."""
        return self.packet is None


class JitterBuffer:
    """Reorder packets and release one per ptime (fixed depth).

    Playout starts once ``depth`` packets are buffered. :meth:`pop` then
    returns the next packet in sequence, or a concealed :class:`Frame` when
    it is missing. Packets older than the playout point and duplicates are
    dropped; past ``max_packets`` the oldest are discarded. A new SSRC, or
    a sequence jump of more than ``max_packets`` either way, is a new
    stream (a transfer, early media then the answer): the buffer restarts
    on it instead of concealing or dropping until it catches up. A sender
    that starts over less than that behind is noticed by a run of late
    packets with none on time between them.
    """

    __slots__ = (
        "_late",
        "_next",
        "_packets",
        "_playing",
        "_ssrc",
        "depth",
        "dropped",
        "max_packets",
    )

    def __init__(self, depth: int = 3, max_packets: int = 50) -> None:
        if not 0 <= depth <= max_packets or max_packets < 1:
            raise ValueError("need 0 <= depth <= max_packets and max_packets >= 1")
        self.depth = depth
        self.max_packets = max_packets
        self.dropped = 0
        self._packets: dict[int, RtpPacket] = {}
        self._next: int | None = None  # the playout point; older is late
        self._playing = False
        self._ssrc: int | None = None
        self._late: list[int] = []  # the run of late packets, in order

    def __len__(self) -> int:
        return len(self._packets)

    def push(self, packet: RtpPacket) -> bool:
        """Buffer ``packet``; ``False`` if it was late or a duplicate."""
        sequence = packet.sequence_number
        if packet.ssrc != self._ssrc or self._jumped(sequence):
            self._restart(packet.ssrc)
        if self._next is not None and sequence_newer(self._next, sequence):
            if self._late and not sequence_newer(sequence, self._late[-1]):
                self._late.clear()
            self._late.append(sequence)
            if len(self._late) < _RESTART_RUN:
                self.dropped += 1
                return False
            self._restart(packet.ssrc)
        elif sequence in self._packets:
            self.dropped += 1
            return False
        self._late.clear()
        self._packets[sequence] = packet
        while len(self._packets) > self.max_packets:
            del self._packets[self._oldest()]
            self.dropped += 1
        return True

    def pop(self, *, flush: bool = False) -> Frame | None:
        """Next playout frame, or ``None`` while still filling.

        ``flush`` starts playout with fewer than ``depth`` packets: a talk
        spurt shorter than the buffer never fills it.
        """
        if not self._playing or self._next is None:
            if len(self._packets) < (1 if flush else max(self.depth, 1)):
                return None
            # After an underrun, go to what arrived rather than conceal up to it.
            self._next, self._playing = self._oldest(), True
        sequence = self._next
        self._next = (sequence + 1) & 0xFFFF
        packet = self._packets.pop(sequence, None)
        if not self._packets:
            self._playing = False  # underrun: refill before playing again
        return Frame(packet)

    def _restart(self, ssrc: int) -> None:
        self._packets.clear()
        self._late.clear()
        self._next, self._playing, self._ssrc = None, False, ssrc

    def _jumped(self, sequence: int) -> bool:
        """``sequence`` is too far from the playout point to be this stream."""
        if self._next is None:
            return False
        near = [self._next]
        if not self._playing and self._packets:
            # The stream may have moved on since the underrun.
            near.append(self._oldest())
        return all(
            self.max_packets < (sequence - at) & 0xFFFF < 0x10000 - self.max_packets
            for at in near
        )

    def _oldest(self) -> int:
        reference = next(iter(self._packets))
        return min(self._packets, key=lambda s: (s - reference + 0x8000) & 0xFFFF)
