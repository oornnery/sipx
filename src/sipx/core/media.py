"""Audio as 16-bit mono PCM, sans-I/O: make it, measure it, mix it.

:func:`tone` and :func:`peak` make and measure PCM, for tests, prompts and
examples. :func:`mix` adds streams together (a conference, music under a
prompt). Samples are 16-bit signed in the machine's byte order, the same
bytes :meth:`sipx.rtp.RtpSession.play` and ``receive_audio`` carry.

The live session that sends and receives the PCM is
:class:`sipx.rtp.RtpSession`; codecs are :mod:`sipx.core.codec`.
"""

from __future__ import annotations

import math
from array import array


def tone(
    hz: float, seconds: float, rate: int = 8000, *, amplitude: int = 8000
) -> bytes:
    """``seconds`` of a ``hz`` sine wave as 16-bit mono PCM at ``rate``.

    ``amplitude`` is the peak sample value (at most 32767).
    """
    step = 2 * math.pi * hz / rate
    samples = range(int(rate * seconds))
    return array("h", (int(amplitude * math.sin(n * step)) for n in samples)).tobytes()


def peak(pcm: bytes) -> int:
    """The loudest sample of 16-bit PCM, as an absolute value. 0 for silence."""
    samples = array("h", pcm[: len(pcm) // 2 * 2])
    return max(map(abs, samples), default=0)


def mix(*streams: bytes) -> bytes:
    """Sum 16-bit PCM streams sample by sample, clipped to 16 bits.

    The result is as long as the longest stream; shorter ones end in
    silence. With one stream it is returned unchanged.
    """
    if len(streams) == 1:
        return streams[0]
    arrays = [array("h", s[: len(s) // 2 * 2]) for s in streams]
    total = [0] * max((len(a) for a in arrays), default=0)
    for samples in arrays:
        for index, sample in enumerate(samples):
            total[index] += sample
    return array("h", (max(-32768, min(32767, v)) for v in total)).tobytes()
