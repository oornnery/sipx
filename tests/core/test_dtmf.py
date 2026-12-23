import pytest

from sipx.core.dtmf import (
    DTMF,
    DTMF_RELAY,
    DtmfReceiver,
    TelephoneEvent,
    dtmf_relay,
    parse_dtmf_info,
)
from sipx.core.errors import ParseError
from sipx.core.rtp.packet import RtpPacket


def test_telephone_event_round_trip() -> None:
    event = TelephoneEvent.for_digit("#", end=True, volume=12, duration=800)
    assert TelephoneEvent.parse(event.to_bytes()) == event
    assert event.digit == "#"
    with pytest.raises(ValueError):
        TelephoneEvent.for_digit("x")


def test_dtmf_receiver_reports_each_press_once() -> None:
    receiver = DtmfReceiver()
    digits = []
    for timestamp, digit in ((160, "1"), (800, "1"), (1600, "5")):
        for duration, end in ((160, False), (320, False), (480, True), (480, True)):
            payload = TelephoneEvent.for_digit(digit, end=end, duration=duration)
            rtp = RtpPacket(101, 0, timestamp, 9, payload.to_bytes())
            digits.append(receiver.feed(rtp))
    assert [d for d in digits if d] == ["1", "1", "5"]


def heard(*packets: tuple[str, int, int]) -> list[str]:
    """Digits reported for ``(digit, timestamp, ssrc)`` packets, in order."""
    receiver = DtmfReceiver()
    out = []
    for digit, timestamp, ssrc in packets:
        payload = TelephoneEvent.for_digit(digit).to_bytes()
        out.append(receiver.feed(RtpPacket(101, 0, timestamp, ssrc, payload)))
    return [d for d in out if d]


@pytest.mark.parametrize("first", [160, 2**32 - 400])  # the second one wraps
def test_a_late_packet_of_the_previous_event_repeats_nothing(first) -> None:
    one, two = ("1", first, 9), ("2", (first + 800) % 2**32, 9)

    assert heard(one, two, one, two) == ["1", "2"]


@pytest.mark.parametrize(
    "second",
    [("2", 800, 7), ("2", 10_000_000 - 2**20, 9), ("2", 2**31 + 10_000_000, 9)],
    ids=["new-ssrc", "restart-behind", "restart-half-way-round"],
)
def test_a_restarted_sender_is_still_heard(second) -> None:
    assert heard(("1", 10_000_000, 9), second) == ["1", "2"]


def press(digit: str, timestamp: int, sequence: int, marker: bool) -> RtpPacket:
    payload = TelephoneEvent.for_digit(digit).to_bytes()
    return RtpPacket(101, sequence, timestamp, 9, payload, marker)


@pytest.mark.parametrize(
    ("sequence", "marker", "digits"),
    [
        (31, False, ["1", "2"]),  # the clock went back, the numbers did not
        (5, True, ["1", "2"]),  # both went back: the marker starts an event
        (5, False, ["1"]),  # a late packet of an event that was lost
    ],
)
def test_a_clock_slightly_behind_is_a_restart(sequence, marker, digits) -> None:
    receiver = DtmfReceiver()
    heard = [
        receiver.feed(packet)
        for packet in (
            press("1", 80_000, 29, True),
            press("1", 80_000, 30, False),
            press("2", 40_000, sequence, marker),
            press("2", 40_000, sequence + 1, False),
            press("1", 80_000, 29, True),  # late
        )
    ]
    assert [d for d in heard if d] == digits


def test_dtmf_relay_round_trip() -> None:
    body = dtmf_relay("#", duration=250)
    assert body == b"Signal=#\r\nDuration=250\r\n"
    assert parse_dtmf_info(DTMF_RELAY, body) == "#"
    with pytest.raises(ValueError):
        dtmf_relay("x")
    with pytest.raises(ValueError):
        dtmf_relay("1", duration=0)


@pytest.mark.parametrize(
    ("content_type", "body", "digit"),
    [
        ("Application/DTMF-Relay; charset=us-ascii", b"Signal= 5\nDuration=160", "5"),
        (DTMF_RELAY, b"Duration=100\r\nSignal=11\r\n", "#"),  # event code
        (DTMF, b"a\r\n", "A"),
        (DTMF, b"10", "*"),
        ("application/sdp", b"v=0", None),
    ],
)
def test_parse_dtmf_info(content_type: str, body: bytes, digit: str | None) -> None:
    assert parse_dtmf_info(content_type, body) == digit


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        (DTMF_RELAY, b"Duration=160"),
        (DTMF_RELAY, b"Signal=99"),
        (DTMF, b"55"),
        (DTMF, b"\xff"),
        (DTMF, b""),
    ],
)
def test_parse_dtmf_info_rejects_bodies_without_a_digit(
    content_type: str, body: bytes
) -> None:
    with pytest.raises(ParseError) as error:
        parse_dtmf_info(content_type, body)
    assert error.value.category == "invalid-dtmf"
