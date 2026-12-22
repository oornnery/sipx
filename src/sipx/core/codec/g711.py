"""G.711 µ-law and A-law (PCMU and PCMA, payload types 0 and 8).

:func:`encode_pcmu`, :func:`decode_pcmu`, :func:`encode_pcma` and
:func:`decode_pcma` convert between 16-bit little-endian PCM and G.711
payloads. :mod:`audioop` left the standard library in Python 3.13, so
they use lookup tables built once at import. :class:`G711` wraps a pair
of them as a codec for :class:`sipx.rtp.RtpSession`.

RFCs observed:

 * RFC 3551: RTP Profile for Audio and Video Conferences (§4.5.14)
 * ITU-T G.711: Pulse Code Modulation of Voice Frequencies
"""

from __future__ import annotations

from array import array
from collections.abc import Callable
from sys import byteorder


def _ulaw_encode_sample(sample: int) -> int:
    sign = 0x80 if sample < 0 else 0
    magnitude = min(-sample if sample < 0 else sample, 32635) + 0x84
    exponent = max(magnitude.bit_length() - 8, 0)
    mantissa = (magnitude >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


def _ulaw_decode_byte(value: int) -> int:
    value = ~value & 0xFF
    magnitude = (((value & 0x0F) << 3) + 0x84) << ((value >> 4) & 0x07)
    return 0x84 - magnitude if value & 0x80 else magnitude - 0x84


def _alaw_encode_sample(sample: int) -> int:
    mask, magnitude = (0xD5, sample) if sample >= 0 else (0x55, -sample - 1)
    magnitude = min(magnitude, 32767) >> 3
    if magnitude < 32:
        value = magnitude >> 1
    else:
        segment = min((magnitude >> 5).bit_length(), 7)
        value = (segment << 4) | ((magnitude >> segment) & 0x0F)
    return value ^ mask


def _alaw_decode_byte(value: int) -> int:
    value ^= 0x55
    segment = (value & 0x70) >> 4
    magnitude = ((value & 0x0F) << 4) + 8
    if segment:
        magnitude = (magnitude + 0x100) << (segment - 1)
    return magnitude if value & 0x80 else -magnitude


def _encode_table(encode: Callable[[int], int]) -> bytes:
    # Index by the sample's unsigned 16-bit pattern: 0..32767 then -32768..-1.
    return bytes(encode(s if s < 0x8000 else s - 0x10000) for s in range(0x10000))


_ULAW_ENCODE = _encode_table(_ulaw_encode_sample)
_ALAW_ENCODE = _encode_table(_alaw_encode_sample)
_ULAW_DECODE = [_ulaw_decode_byte(b) for b in range(256)]
_ALAW_DECODE = [_alaw_decode_byte(b) for b in range(256)]


def _encode(table: bytes, pcm: bytes) -> bytes:
    if len(pcm) % 2:
        raise ValueError("PCM16 data must have an even length")
    samples = array("H", pcm)
    if byteorder == "big":
        samples.byteswap()
    return bytes(map(table.__getitem__, samples))


def _decode(table: list[int], payload: bytes) -> bytes:
    samples = array("h", map(table.__getitem__, payload))
    if byteorder == "big":
        samples.byteswap()
    return samples.tobytes()


def encode_pcmu(pcm: bytes) -> bytes:
    """16-bit little-endian PCM to G.711 µ-law (payload type 0)."""
    return _encode(_ULAW_ENCODE, pcm)


def decode_pcmu(payload: bytes) -> bytes:
    """G.711 µ-law to 16-bit little-endian PCM."""
    return _decode(_ULAW_DECODE, payload)


def encode_pcma(pcm: bytes) -> bytes:
    """16-bit little-endian PCM to G.711 A-law (payload type 8)."""
    return _encode(_ALAW_ENCODE, pcm)


def decode_pcma(payload: bytes) -> bytes:
    """G.711 A-law to 16-bit little-endian PCM."""
    return _decode(_ALAW_DECODE, payload)


_G711 = {"PCMU": (encode_pcmu, decode_pcmu), "PCMA": (encode_pcma, decode_pcma)}
"""Codec name to ``(encode, decode)``."""


class G711:
    """PCMU or PCMA."""

    sample_rate = 8000
    clock_rate = 8000

    def __init__(self, name: str) -> None:
        self.name = name
        self._encode, self._decode = _G711[name]

    def encode(self, pcm: bytes) -> bytes:
        """Encode 16-bit mono PCM; one byte per sample."""
        return self._encode(pcm)

    def decode(self, payload: bytes) -> bytes:
        """Decode a payload back to 16-bit mono PCM."""
        return self._decode(payload)
