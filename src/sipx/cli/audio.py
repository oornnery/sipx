"""The audio side of a call: what is sent, how loud both ways are, the digits."""

from __future__ import annotations

import asyncio
import math
import wave
from collections import deque
from collections.abc import Iterable

from sipx import TransportError
from sipx.cli.text import Line
from sipx.core.media import peak
from sipx.rtp import RtpSession

SAMPLE_RATE = 8000
DIGITS = "0123456789*#ABCD"
PAUSE = ","
PAUSE_SECONDS = 2  # what phones wait for a comma
_CHUNK = SAMPLE_RATE // 10 * 2  # bytes in 100 ms, one step of the meter
_PAUSE_CHUNKS = PAUSE_SECONDS * 10
_METER = 20  # steps shown
_BARS = "▁▂▃▄▅▆▇█"
_FLOOR = -60.0  # dB, the lowest bar


def read_wav(path: str) -> bytes:
    """The samples of an 8 kHz, 16-bit, mono WAV file.

    Raises:
        ValueError: not a WAV file, or another format.
    """
    try:
        with wave.open(path, "rb") as file:
            shape = (file.getframerate(), file.getsampwidth(), file.getnchannels())
            if shape != (SAMPLE_RATE, 2, 1):
                raise ValueError(f"{path}: needs 8000 Hz, 16-bit, mono")
            return file.readframes(file.getnframes())
    except (wave.Error, EOFError) as error:
        raise ValueError(f"{path}: {error or 'not a WAV file'}") from None


class Audio:
    """Sends ``pcm`` and then silence, with the digits pressed in between."""

    def __init__(self, rtp: RtpSession, pcm: bytes = b"") -> None:
        self.rtp = rtp
        self.digits = ""
        """The digits sent."""
        self.sent = deque([0] * _METER, _METER)
        self.heard = deque([0] * _METER, _METER)
        self._pcm = pcm
        self._pressed: asyncio.Queue[str] = asyncio.Queue()

    def press(self, digits: Iterable[str]) -> None:
        """Queue ``digits``, sent as RFC 4733 events; a comma waits."""
        for digit in digits:
            self._pressed.put_nowait(digit)

    async def dialed(self) -> None:
        """Return once every queued digit was sent and every pause is over."""
        await self._pressed.join()

    async def send(self) -> None:
        """Send until cancelled."""
        at = pause = 0
        while True:
            if not pause and not self._pressed.empty():
                digit = self._pressed.get_nowait()
                if digit == PAUSE:
                    pause = _PAUSE_CHUNKS
                else:
                    await self.rtp.send_dtmf(digit)
                    self.digits += digit
                    self._pressed.task_done()
            chunk = self._pcm[at : at + _CHUNK] or bytes(_CHUNK)
            at += _CHUNK
            self.sent.append(peak(chunk))
            await self.rtp.play(chunk)
            if pause:
                pause -= 1
                if not pause:
                    self._pressed.task_done()

    async def listen(self) -> None:
        """Measure what arrives until the session closes."""
        loud, samples = 0, 0
        try:
            async for frame in self.rtp.audio():
                loud = max(loud, peak(frame.pcm))
                samples += len(frame.pcm)
                if samples >= _CHUNK:
                    self.heard.append(loud)
                    loud, samples = 0, 0
        except TransportError:
            return


def meter(levels: Iterable[int]) -> Line:
    """The bars of ``levels`` and the last one in dB below full scale."""
    values = [_decibels(level) for level in levels]
    top = len(_BARS) - 1
    bars = "".join(_BARS[round((1 - value / _FLOOR) * top)] for value in values)
    last = "silence" if values[-1] <= _FLOOR else f"{values[-1]:.0f} dB"
    return [(bars, "green"), f"  {last}"]


def _decibels(level: int) -> float:
    return max(_FLOOR, 20 * math.log10(level / 32768)) if level else _FLOOR
