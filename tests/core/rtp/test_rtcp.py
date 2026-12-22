import pytest

from sipx.core.errors import ParseError
from sipx.core.rtp.packet import ReceiveStats, RtpPacket
from sipx.core.rtp.rtcp import (
    Bye,
    ReceiverReport,
    ReportBlock,
    SenderReport,
    SourceDescription,
    build_rtcp,
    compact_ntp,
    ntp_timestamp,
    parse_rtcp,
)

BLOCK = ReportBlock(7, 25, -3, 0x1_0005, 80, 0x1234_5678, 65536)


def test_compound_round_trip() -> None:
    packets = [
        SenderReport(1, ntp_timestamp(1_700_000_000.5), 160, 10, 1600, (BLOCK,)),
        SourceDescription(1, "alice@example.com"),
        ReceiverReport(2, (BLOCK, BLOCK)),
        SourceDescription(2, "abc"),  # 4+2+3 bytes: exercises padding
        Bye((1, 2), "done"),
        Bye((3,)),
    ]
    assert parse_rtcp(build_rtcp(packets)) == packets


def test_unknown_types_and_other_sdes_items_are_skipped() -> None:
    app = bytes((0x80, 204, 0, 2)) + b"\x00\x00\x00\x01NAME"
    sdes = (
        bytes((0x81, 202, 0, 4))
        + (9).to_bytes(4)
        + bytes((6, 2))  # TOOL item
        + b"ok"
        + bytes((1, 3))
        + b"bob"
        + bytes(3)  # end item + padding
    )
    assert parse_rtcp(app + sdes) == [SourceDescription(9, "bob")]


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x80\xc8",  # truncated header
        bytes((0x40, 201, 0, 1)) + bytes(4),  # version 1
        bytes((0x80, 201, 0, 5)) + bytes(4),  # length past the end
        bytes((0x81, 201, 0, 1)) + bytes(4),  # report block missing
        bytes((0x82, 203, 0, 1)) + bytes(4),  # BYE source missing
        bytes((0xA0, 201, 0, 1)) + bytes(3) + b"\x09",  # padding too long
    ],
)
def test_malformed(data: bytes) -> None:
    with pytest.raises(ParseError):
        parse_rtcp(data)


def test_ntp_helpers() -> None:
    ntp = ntp_timestamp(0.5)
    assert ntp >> 32 == 2_208_988_800
    assert ntp & 0xFFFF_FFFF == 1 << 31
    assert compact_ntp(ntp) == ((2_208_988_800 & 0xFFFF) << 16) | 0x8000


def test_report_block_from_stats() -> None:
    stats = ReceiveStats()
    for sequence in (0, 1, 3):
        stats.update(RtpPacket(0, sequence, sequence * 160, 42), sequence * 0.02)
    block = ReportBlock.from_stats(stats, lsr=5, dlsr=0.5)
    assert block.ssrc == 42
    assert block.cumulative_lost == 1
    assert block.fraction_lost == 64  # 1 of 4
    assert block.highest_sequence == 3
    assert block.dlsr == 32768
    assert ReportBlock.from_stats(stats).fraction_lost == 0  # new interval


def test_too_many_items() -> None:
    with pytest.raises(ValueError):
        build_rtcp([Bye(tuple(range(32)))])
    with pytest.raises(ValueError):
        build_rtcp([SourceDescription(1, "x" * 256)])


def test_report_block_clamps_a_huge_jitter() -> None:
    block = ReportBlock(7, 0, 0, 1, 2**40, 0, 0)
    assert ReportBlock.parse(block.to_bytes()).jitter == 0xFFFF_FFFF
