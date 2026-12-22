import math
from array import array

import pytest

from sipx.core.codec import (
    create_codec,
    decode_pcma,
    decode_pcmu,
    encode_pcma,
    encode_pcmu,
)


def tone(rate: int, samples: int) -> bytes:
    step = 2 * math.pi * 440 / rate
    return array(
        "h", (int(8000 * math.sin(n * step)) for n in range(samples))
    ).tobytes()


def error(a: bytes, b: bytes) -> int:
    return max(abs(x - y) for x, y in zip(array("h", a), array("h", b), strict=True))


@pytest.mark.parametrize("name", ["PCMU", "PCMA"])
def test_g711_round_trip(name: str) -> None:
    pcm = tone(8000, 160)
    codec = create_codec(name)
    payload = codec.encode(pcm)
    assert len(payload) == 160
    assert error(codec.decode(payload), pcm) < 300  # G.711 step near 8000


@pytest.mark.parametrize("name", ["G722", "opus", "G729"])
def test_unknown_codec(name: str) -> None:
    with pytest.raises(ValueError, match="unsupported codec"):
        create_codec(name)


@pytest.mark.parametrize(
    ("encode", "decode"), [(encode_pcmu, decode_pcmu), (encode_pcma, decode_pcma)]
)
def test_g711_round_trip_is_close(encode, decode) -> None:
    sine = array("h", (int(12000 * math.sin(i / 8)) for i in range(160)))
    decoded = array("h", decode(encode(sine.tobytes())))
    assert len(decoded) == 160
    assert max(abs(a - b) for a, b in zip(sine, decoded, strict=True)) < 400


def test_g711_known_values() -> None:
    silence = bytes(4)
    assert encode_pcmu(silence) == b"\xff\xff"
    assert encode_pcma(silence) == b"\xd5\xd5"
    with pytest.raises(ValueError):
        encode_pcmu(b"\x00")
