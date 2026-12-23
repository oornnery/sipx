"""Answer incoming calls and echo the audio back.

    uv run python examples/answer.py [port]

With ``SIPX_AOR`` and ``SIPX_PASSWORD`` set it registers first, so calls to
that account arrive; without them, call the port directly. The default port
is 5062.
"""

import asyncio
import sys

from _common import account

from sipx import AsyncUserAgent, IncomingCall
from sipx.rtp import RtpSession


async def main(port: int) -> None:
    who = account()
    async with AsyncUserAgent(**who, local_address=("0.0.0.0", port)) as ua:

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            print(f"call from {call.caller.uri}")
            await call.ring()
            async with RtpSession() as rtp, call.answer(rtp) as active:
                echo = ua.spawn(rtp.echo())
                report = await active.wait()  # until the caller hangs up
                echo.cancel()
            print(report)

        if who["auth"]:
            await ua.register()  # refreshed until the agent closes
        print(f"answering on port {port}, Ctrl-C to stop")
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main(int(sys.argv[1]) if len(sys.argv) > 1 else 5062))
