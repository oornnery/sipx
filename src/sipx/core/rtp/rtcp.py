"""RTCP sender and receiver reports, SDES and BYE, sans-I/O.

:func:`parse_rtcp` reads a compound packet into :class:`SenderReport`,
:class:`ReceiverReport`, :class:`SourceDescription` and :class:`Bye` values;
:func:`build_rtcp` writes them back. Packet types sipx.core does not model (APP,
feedback, XR) are skipped, so a peer that sends them still gets its reports
read. SDES keeps the CNAME item and ignores the others.

:meth:`ReportBlock.from_stats` turns :class:`sipx.core.rtp.packet.ReceiveStats` into a
reception report, and :func:`ntp_timestamp` / :func:`compact_ntp` produce
the clock fields and the LSR / DLSR values of RFC 3550 §6.4.1.

RFCs observed:

 * RFC 3550: RTP: A Transport Protocol for Real-Time Applications, §6
"""

from __future__ import annotations

import struct
from collections.abc import Iterable
from dataclasses import dataclass

from sipx.core.errors import ParseError
from sipx.core.rtp.packet import ReceiveStats

SR, RR, SDES, BYE = 200, 201, 202, 203
_CNAME = 1
_NTP_EPOCH_OFFSET = 2_208_988_800  # seconds from 1900-01-01 to 1970-01-01


def ntp_timestamp(unix_time: float) -> int:
    """64-bit NTP timestamp for a Unix time in seconds."""
    return int((unix_time + _NTP_EPOCH_OFFSET) * (1 << 32)) & 0xFFFF_FFFF_FFFF_FFFF


def compact_ntp(ntp: int) -> int:
    """Middle 32 bits of an NTP timestamp (16.16 seconds), as LSR uses."""
    return (ntp >> 16) & 0xFFFF_FFFF


@dataclass(frozen=True, slots=True)
class ReportBlock:
    """Reception statistics about one source (RFC 3550 §6.4.1).

    ``jitter`` is in timestamp units; ``lsr`` is the compact NTP time of the
    last sender report from that source and ``dlsr`` the delay since it, in
    1/65536 seconds.
    """

    ssrc: int
    fraction_lost: int = 0
    cumulative_lost: int = 0
    highest_sequence: int = 0
    jitter: int = 0
    lsr: int = 0
    dlsr: int = 0

    @classmethod
    def from_stats(
        cls, stats: ReceiveStats, *, lsr: int = 0, dlsr: float = 0.0
    ) -> ReportBlock:
        """Report for ``stats``; advances its loss interval.

        ``dlsr`` is in seconds.
        """
        fraction = stats.interval_fraction_lost()
        return cls(
            ssrc=stats.ssrc or 0,
            fraction_lost=fraction,
            cumulative_lost=max(-(1 << 23), min(stats.lost, (1 << 23) - 1)),
            highest_sequence=((stats.cycles << 16) + (stats.highest_sequence or 0))
            & 0xFFFF_FFFF,
            jitter=int(stats.jitter),
            lsr=lsr,
            dlsr=int(dlsr * 65536) & 0xFFFF_FFFF,
        )

    def to_bytes(self) -> bytes:
        """The 24-byte wire form (RFC 3550 §6.4.1)."""
        return struct.pack(
            "!IB3sIIII",
            self.ssrc,
            self.fraction_lost,
            (self.cumulative_lost & 0xFFFFFF).to_bytes(3),
            self.highest_sequence,
            min(self.jitter, 0xFFFF_FFFF),
            self.lsr,
            self.dlsr,
        )

    @classmethod
    def parse(cls, data: bytes) -> ReportBlock:
        """Read a 24-byte report block."""
        ssrc, fraction, lost, highest, jitter, lsr, dlsr = struct.unpack(
            "!IB3sIIII", data
        )
        lost = int.from_bytes(lost, signed=True)
        return cls(ssrc, fraction, lost, highest, jitter, lsr, dlsr)


@dataclass(frozen=True, slots=True)
class SenderReport:
    """SR: what a source sent, plus reports about what it received."""

    ssrc: int
    ntp_timestamp: int
    rtp_timestamp: int
    packet_count: int
    octet_count: int
    reports: tuple[ReportBlock, ...] = ()


@dataclass(frozen=True, slots=True)
class ReceiverReport:
    """RR: reports from a participant that is not sending."""

    ssrc: int
    reports: tuple[ReportBlock, ...] = ()


@dataclass(frozen=True, slots=True)
class SourceDescription:
    """One SDES chunk; only the CNAME item is kept."""

    ssrc: int
    cname: str


@dataclass(frozen=True, slots=True)
class Bye:
    """BYE: the listed sources are leaving."""

    ssrcs: tuple[int, ...]
    reason: str | None = None


type RtcpPacket = SenderReport | ReceiverReport | SourceDescription | Bye


def parse_rtcp(data: bytes) -> list[RtcpPacket]:
    """Parse a compound RTCP packet.

    Raises:
        ParseError: bad version, length, padding or report layout
            (``category == "rtcp"``).
    """
    packets: list[RtcpPacket] = []
    offset = 0
    if not data:
        raise ParseError("RTCP packet is empty", category="rtcp")
    while offset < len(data):
        if len(data) - offset < 4:
            raise ParseError("RTCP header is truncated", category="rtcp")
        first, kind, words = struct.unpack_from("!BBH", data, offset)
        size = (words + 1) * 4
        if first >> 6 != 2 or offset + size > len(data):
            raise ParseError("RTCP header is invalid", category="rtcp")
        body = data[offset + 4 : offset + size]
        offset += size
        if first & 0x20:
            if offset != len(data) or not body or not 0 < body[-1] <= len(body):
                raise ParseError("RTCP padding is invalid", category="rtcp")
            body = body[: -body[-1]]
        count = first & 0x1F
        if kind == SR:
            if len(body) < 24 + count * 24:
                raise ParseError("RTCP SR is truncated", category="rtcp")
            ssrc, ntp, rtp, sent, octets = struct.unpack_from("!IQIII", body)
            reports = _reports(body[24:], count)
            packets.append(SenderReport(ssrc, ntp, rtp, sent, octets, reports))
        elif kind == RR:
            if len(body) < 4 + count * 24:
                raise ParseError("RTCP RR is truncated", category="rtcp")
            ssrc = int.from_bytes(body[:4])
            packets.append(ReceiverReport(ssrc, _reports(body[4:], count)))
        elif kind == SDES:
            packets.extend(_sdes(body, count))
        elif kind == BYE:
            packets.append(_bye(body, count))
        # other types (APP, RTPFB, PSFB, XR) are skipped
    return packets


def build_rtcp(packets: Iterable[RtcpPacket]) -> bytes:
    """Serialize packets as one compound RTCP packet.

    Raises:
        ValueError: more than 31 report blocks, sources or chunks in one
            packet, or a CNAME / reason longer than 255 bytes.
    """
    out = bytearray()
    for packet in packets:
        match packet:
            case SenderReport():
                body = struct.pack(
                    "!IQIII",
                    packet.ssrc,
                    packet.ntp_timestamp,
                    packet.rtp_timestamp,
                    packet.packet_count,
                    packet.octet_count,
                )
                out += _packet(SR, packet.reports, body, _blocks(packet.reports))
            case ReceiverReport():
                body = packet.ssrc.to_bytes(4) + _blocks(packet.reports)
                out += _packet(RR, packet.reports, body)
            case SourceDescription():
                cname = _short(packet.cname)
                body = packet.ssrc.to_bytes(4) + bytes((_CNAME, len(cname))) + cname
                body += bytes(4 - len(body) % 4)  # end item, then pad to 32 bits
                out += _packet(SDES, (packet,), body)
            case Bye():
                body = b"".join(ssrc.to_bytes(4) for ssrc in packet.ssrcs)
                if packet.reason is not None:
                    reason = _short(packet.reason)
                    body += bytes((len(reason),)) + reason
                    body += bytes(-len(body) % 4)
                out += _packet(BYE, packet.ssrcs, body)
    return bytes(out)


def _packet(kind: int, items: tuple, body: bytes, tail: bytes = b"") -> bytes:
    if len(items) > 31:
        raise ValueError("at most 31 items per RTCP packet")
    body += tail
    return struct.pack("!BBH", 0x80 | len(items), kind, len(body) // 4) + body


def _blocks(reports: tuple[ReportBlock, ...]) -> bytes:
    return b"".join(report.to_bytes() for report in reports)


def _short(text: str) -> bytes:
    data = text.encode()
    if len(data) > 255:
        raise ValueError("RTCP text items are at most 255 bytes")
    return data


def _reports(data: bytes, count: int) -> tuple[ReportBlock, ...]:
    return tuple(ReportBlock.parse(data[i * 24 : i * 24 + 24]) for i in range(count))


def _sdes(body: bytes, count: int) -> list[SourceDescription]:
    chunks: list[SourceDescription] = []
    position = 0
    for _ in range(count):
        if len(body) - position < 4:
            raise ParseError("RTCP SDES chunk is truncated", category="rtcp")
        ssrc = int.from_bytes(body[position : position + 4])
        position += 4
        cname = None
        while True:
            if position >= len(body):
                raise ParseError("RTCP SDES chunk is truncated", category="rtcp")
            item = body[position]
            if item == 0:  # end of list, then padding to the next 32-bit word
                position = (position + 4) & ~3
                break
            if position + 2 > len(body) or position + 2 + body[position + 1] > len(
                body
            ):
                raise ParseError("RTCP SDES item is truncated", category="rtcp")
            length = body[position + 1]
            if item == _CNAME:
                cname = body[position + 2 : position + 2 + length].decode(
                    "utf-8", "replace"
                )
            position += 2 + length
        if cname is not None:
            chunks.append(SourceDescription(ssrc, cname))
    return chunks


def _bye(body: bytes, count: int) -> Bye:
    end = count * 4
    if len(body) < end:
        raise ParseError("RTCP BYE is truncated", category="rtcp")
    ssrcs = tuple(int.from_bytes(body[i : i + 4]) for i in range(0, end, 4))
    reason = None
    if len(body) > end and body[end]:
        length = body[end]
        if end + 1 + length > len(body):
            raise ParseError("RTCP BYE reason is truncated", category="rtcp")
        reason = body[end + 1 : end + 1 + length].decode("utf-8", "replace")
    return Bye(ssrcs, reason)
