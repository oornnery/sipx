"""Place a call: play a tone or a WAV file, send DTMF, hang up, report.

    uv run python examples/call.py sip:600@127.0.0.1
    uv run python examples/call.py sip:700@127.0.0.1 --dtmf 42# --wav hello.wav

``--hold`` holds and resumes the call, ``--ring`` sends CANCEL when nobody
answers in that many seconds. ``SIPX_AOR`` and ``SIPX_PASSWORD`` are used
when set.
"""

import argparse
import asyncio

from _common import account, read_wav, tone

from sipx import AsyncUserAgent, Call, SipError
from sipx.rtp import RtpSession


async def place(ua: AsyncUserAgent, args: argparse.Namespace, rtp: RtpSession) -> Call:
    try:
        async with asyncio.timeout(args.ring):
            return await ua.call(args.target, rtp)  # cancelling it sends CANCEL
    except SipError as error:  # refused (StatusError) or no answer at all
        raise SystemExit(f"call failed: {error}") from None
    except TimeoutError:
        await asyncio.sleep(1)  # let the CANCEL and its 487 through
        raise SystemExit("no answer, cancelled") from None


async def main(args: argparse.Namespace) -> None:
    pcm = read_wav(args.wav) if args.wav else tone(2.0)
    async with AsyncUserAgent(**account()) as ua, RtpSession() as rtp:
        call = await place(ua, args, rtp)
        async with call:  # BYE on exit
            await rtp.play(pcm)
            for digit in args.dtmf:
                await rtp.send_dtmf(digit)  # RFC 4733, in the media
            if args.hold and not call.ended:
                await call.hold()
                await asyncio.sleep(1)
                await call.resume()
    print(call.report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Place a call.")
    parser.add_argument("target")
    parser.add_argument("--dtmf", default="123#")
    parser.add_argument("--wav", help="8 kHz 16-bit mono file instead of the tone")
    parser.add_argument("--hold", action="store_true")
    parser.add_argument("--ring", type=float, default=30)
    asyncio.run(main(parser.parse_args()))
