"""Talk on a call with the microphone and speaker.

    uv run --with sounddevice python examples/soundcard.py sip:600@127.0.0.1

``sounddevice`` (which needs PortAudio) is used by this example only; sipx
itself does not depend on it. Ctrl-C hangs up. ``SIPX_AOR`` and
``SIPX_PASSWORD`` are used when set.
"""

import asyncio
import contextlib
import sys
from typing import Any

from _common import SAMPLE_RATE, account

from sipx import AsyncUserAgent, Call, SipTimeoutError
from sipx.rtp import RtpSession

try:
    import sounddevice
except ImportError, OSError:  # OSError: PortAudio itself is missing
    sounddevice = None


async def microphone(call: Call, rtp: RtpSession, stream: Any) -> None:
    while not call.ended:
        data, _overflowed = await asyncio.to_thread(stream.read, rtp.samples_per_packet)
        rtp.send_audio(bytes(data))


async def speaker(call: Call, rtp: RtpSession, stream: Any) -> None:
    while not call.ended:
        with contextlib.suppress(SipTimeoutError):
            frame = await rtp.receive_audio(timeout=1)
            await asyncio.to_thread(stream.write, frame.pcm)


async def main(target: str) -> None:
    if sounddevice is None:
        raise SystemExit("this example needs: pip install sounddevice (and PortAudio)")
    shape = {"samplerate": SAMPLE_RATE, "channels": 1, "dtype": "int16"}
    with (
        sounddevice.RawInputStream(**shape) as record,
        sounddevice.RawOutputStream(**shape) as play,
    ):
        async with AsyncUserAgent(**account()) as ua:
            async with RtpSession() as rtp, ua.call(target, rtp) as call:
                await asyncio.gather(
                    microphone(call, rtp, record), speaker(call, rtp, play)
                )


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
