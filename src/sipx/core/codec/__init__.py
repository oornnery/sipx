"""G.711 audio codecs, sans-I/O.

A codec turns 16-bit little-endian mono PCM at 8 kHz into RTP payloads and
back. ``PCMU`` and ``PCMA`` (payload types 0 and 8) are the two there are,
from :mod:`sipx.core.codec.g711`.

RFCs observed:

 * RFC 3551: RTP Profile for Audio and Video Conferences (§4.5.14)
 * ITU-T G.711
"""

from sipx.core.codec.g711 import (
    G711,
    decode_pcma,
    decode_pcmu,
    encode_pcma,
    encode_pcmu,
)

__all__ = [
    "G711",
    "create_codec",
    "decode_pcma",
    "decode_pcmu",
    "encode_pcma",
    "encode_pcmu",
]


def create_codec(name: str) -> G711:
    """The codec for ``name`` (case-insensitive).

    Raises:
        ValueError: unknown codec.
    """
    match name.upper():
        case "PCMU" | "PCMA" as g711:
            return G711(g711)
    raise ValueError("unsupported codec")
