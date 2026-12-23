"""What the examples share: the account from the environment and test audio.

``SIPX_AOR`` is this side's address (``sip:1001@127.0.0.1``) and
``SIPX_PASSWORD`` its password, both optional where no server asks for them.
"""

import math
import os
import wave
from array import array
from typing import Any

from sipx import URI

SAMPLE_RATE = 8000


def account() -> dict[str, Any]:
    """The ``aor`` and ``auth`` arguments of ``AsyncUserAgent``."""
    aor = os.environ.get("SIPX_AOR")
    password = os.environ.get("SIPX_PASSWORD")
    auth = (URI.parse(aor).user or "", password) if aor and password else None
    return {"aor": aor, "auth": auth}


def tone(seconds: float, frequency: int = 440) -> bytes:
    """A sine wave as the 16-bit mono PCM ``RtpSession`` takes."""
    step = 2 * math.pi * frequency / SAMPLE_RATE
    count = int(seconds * SAMPLE_RATE)
    return array("h", (int(8000 * math.sin(step * n)) for n in range(count))).tobytes()


def read_wav(path: str) -> bytes:
    """The samples of an 8 kHz, 16-bit, mono WAV file."""
    with wave.open(path, "rb") as file:
        shape = (file.getframerate(), file.getsampwidth(), file.getnchannels())
        if shape != (SAMPLE_RATE, 2, 1):
            raise SystemExit(f"{path}: needs 8000 Hz, 16-bit, mono")
        return file.readframes(file.getnframes())
