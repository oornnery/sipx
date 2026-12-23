"""DTMF digits, sans-I/O: one key press, however it was carried.

A digit reaches a call in one of two ways, and both end up as the same
one-character string (``0-9``, ``*``, ``#``, ``A-D``):

* RTP telephone-events (RFC 4733), the usual way. :class:`TelephoneEvent`
  is the four-byte payload; :class:`DtmfReceiver` turns the stream of
  them (each press is many packets, the end packet sent three times) into
  one digit per press. :class:`sipx.rtp.RtpSession` sends and receives
  them with ``send_dtmf`` and ``receive_dtmf``.
* SIP INFO requests (RFC 6086), for gear that cannot send telephone-events.
  No RFC defines the body; two formats are in use. ``application/dtmf-relay``
  (Cisco's, the common one) and ``application/dtmf`` (the bare digit).
  :func:`dtmf_relay` writes the first, :func:`parse_dtmf_info` reads
  either; the SIP side uses them::

      Signal=5
      Duration=160

  Some phones send ``*`` and ``#`` as event codes ``10`` and ``11``; both
  spellings are read.

RFCs observed:

 * RFC 4733: RTP Payload for DTMF Digits, Telephony Tones and Signals
 * RFC 6086: SIP INFO Method and Package Framework (the INFO carrier)
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from sipx.core.errors import ParseError
from sipx.core.rtp.packet import RtpPacket, sequence_newer

DTMF_DIGITS = "0123456789*#ABCD"
"""Digit for each RFC 4733 event code 0-15."""

DTMF_RELAY = "application/dtmf-relay"
"""Content-Type of the ``Signal=``/``Duration=`` INFO body."""

DTMF = "application/dtmf"
"""Content-Type of the INFO body that is only the digit."""

# Timestamp units: a minute at 8 kHz. Further behind than the network can
# delay a packet, so it is a sender that restarted its clock.
_LATE = 1 << 19


@dataclass(frozen=True, slots=True)
class TelephoneEvent:
    """The four-byte RFC 4733 telephone-event payload (§2.3).

    ``duration`` is in RTP timestamp units (8 per ms at 8 kHz).
    """

    event: int
    end: bool = False
    volume: int = 10
    duration: int = 0

    def __post_init__(self) -> None:
        if not 0 <= self.event <= 255 or not 0 <= self.volume <= 63:
            raise ValueError("event must be 0-255 and volume 0-63")
        if not 0 <= self.duration <= 0xFFFF:
            raise ValueError("duration must be 0-65535")

    @classmethod
    def for_digit(
        cls, digit: str, *, end: bool = False, volume: int = 10, duration: int = 0
    ) -> TelephoneEvent:
        """Event for a DTMF ``digit`` (``0-9``, ``*``, ``#``, ``A-D``)."""
        index = DTMF_DIGITS.find(digit.upper()) if len(digit) == 1 else -1
        if index < 0:
            raise ValueError("not a DTMF digit")
        return cls(index, end, volume, duration)

    @property
    def digit(self) -> str | None:
        """The DTMF digit, or ``None`` for other events."""
        return DTMF_DIGITS[self.event] if self.event < 16 else None

    @classmethod
    def parse(cls, payload: bytes) -> TelephoneEvent:
        """Parse a telephone-event payload.

        Raises:
            ParseError: the payload is not 4 bytes (``category == "rtp"``).
        """
        if len(payload) != 4:
            raise ParseError("telephone-event payload must be 4 bytes", category="rtp")
        return cls(
            payload[0],
            bool(payload[1] & 0x80),
            payload[1] & 0x3F,
            int.from_bytes(payload[2:4]),
        )

    def to_bytes(self) -> bytes:
        """The 4-byte RFC 4733 payload."""
        flags = (0x80 if self.end else 0) | self.volume
        return bytes((self.event, flags)) + self.duration.to_bytes(2)


class DtmfReceiver:
    """Report each key press once from telephone-event RTP packets.

    All packets of one event share an RTP timestamp (RFC 4733 §2.5.1.2), so
    a digit is reported the first time a new timestamp is seen; updates,
    the repeated end packets and late packets of an earlier event are
    ignored. A timestamp behind the last one is a sender that restarted its
    clock when it is far behind, or when the packet is no late one: its
    sequence number is newer, or its marker says that the event starts.
    """

    __slots__ = ("_reported", "_sequence", "_ssrc")

    def __init__(self) -> None:
        self._ssrc: int | None = None
        self._sequence = 0  # the newest of the last event
        self._reported: deque[int] = deque(maxlen=8)  # timestamps, newest last

    def feed(self, packet: RtpPacket) -> str | None:
        """Return the digit this packet starts, or ``None``."""
        try:
            event = TelephoneEvent.parse(packet.payload)
        except ParseError:
            return None
        if event.digit is None:
            return None
        if packet.ssrc != self._ssrc:
            self._ssrc = packet.ssrc
            self._reported.clear()
        if self._reported:
            newer = sequence_newer(packet.sequence_number, self._sequence)
            if packet.timestamp in self._reported:
                if newer and packet.timestamp == self._reported[-1]:
                    self._sequence = packet.sequence_number
                return None
            behind = (self._reported[-1] - packet.timestamp) & 0xFFFFFFFF
            if behind < _LATE and not (newer or packet.marker):
                return None
        self._reported.append(packet.timestamp)
        self._sequence = packet.sequence_number
        return event.digit


# -- SIP INFO bodies ------------------------------------------------------------


def dtmf_relay(digit: str, duration: int = 160) -> bytes:
    """The ``application/dtmf-relay`` body for one key press.

    ``duration`` is in milliseconds.

    Raises:
        ValueError: not a DTMF digit, or a duration outside 1-65535.
    """
    if len(digit) != 1 or digit.upper() not in DTMF_DIGITS:
        raise ValueError("not a DTMF digit")
    if not 0 < duration <= 0xFFFF:
        raise ValueError("duration must be 1-65535 ms")
    return f"Signal={digit.upper()}\r\nDuration={duration}\r\n".encode()


def parse_dtmf_info(content_type: str, body: bytes) -> str | None:
    """The digit an INFO body carries, or ``None`` if it is not a DTMF body.

    ``content_type`` is the request's Content-Type, parameters allowed.

    Raises:
        ParseError: a DTMF content type whose body names no digit
            (``category == "invalid-dtmf"``).
    """
    media_type = content_type.partition(";")[0].strip().lower()
    if media_type not in (DTMF_RELAY, DTMF):
        return None
    try:
        text = body.decode("ascii")
    except UnicodeDecodeError:
        raise ParseError("DTMF body is not ASCII", category="invalid-dtmf") from None
    if media_type == DTMF:
        return _digit(text)
    for line in text.splitlines():
        name, _, value = line.partition("=")
        if name.strip().lower() == "signal":
            return _digit(value)
    raise ParseError("dtmf-relay body has no Signal", category="invalid-dtmf")


def _digit(text: str) -> str:
    value = text.strip().upper()
    if len(value) == 1 and value in DTMF_DIGITS:
        return value
    if value.isdecimal() and len(value) == 2 and int(value) < len(DTMF_DIGITS):
        return DTMF_DIGITS[int(value)]  # event code, as some phones send * and #
    raise ParseError("DTMF body names no digit", category="invalid-dtmf")
