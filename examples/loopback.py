"""Two agents in one process calling each other over 127.0.0.1. No server.

    uv run python examples/loopback.py

Bob answers and echoes. Alice plays a tone, sends a DTMF digit, waits for
both to come back, hangs up and prints the call report.
"""

import asyncio

from _common import tone

from sipx import AsyncUserAgent, IncomingCall
from sipx.rtp import RtpSession

LOCAL = ("127.0.0.1", 0)


async def main() -> None:
    finished = asyncio.Event()
    async with (
        AsyncUserAgent("sip:alice@127.0.0.1", local_address=LOCAL) as alice,
        AsyncUserAgent("sip:bob@127.0.0.1", local_address=LOCAL) as bob,
    ):

        @bob.on_call
        async def incoming(call: IncomingCall) -> None:
            await call.ring()
            async with RtpSession(LOCAL) as rtp, call.answer(rtp) as active:
                echo = bob.spawn(rtp.echo(raw=True))
                await active.wait()
                echo.cancel()
            finished.set()

        host, port = bob.transport.local_address
        uri = f"sip:bob@{host}:{port}"
        async with RtpSession(LOCAL) as rtp, alice.call(uri, rtp) as call:
            sending = asyncio.create_task(rtp.play(tone(1.0)))
            heard = [frame async for frame in rtp.audio(1.2) if not frame.concealed]
            await sending
            await rtp.send_dtmf("5")
            digit = await rtp.receive_dtmf(timeout=2)
        async with asyncio.timeout(2):
            await finished.wait()

    if not heard:
        raise SystemExit("no audio came back")
    report = await call.wait()
    print(f"audio frames echoed: {len(heard)}")
    print(f"DTMF echoed: {digit}")
    print(
        f"call: {report.status_code} {report.reason}, "
        f"{report.duration:.1f} s, ended by {report.ended_by}"
    )


if __name__ == "__main__":
    asyncio.run(main())
