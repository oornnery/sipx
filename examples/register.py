"""Register, stay registered for a while, unregister.

    SIPX_AOR=sip:1001@127.0.0.1 SIPX_PASSWORD=... \\
        uv run python examples/register.py [seconds]
"""

import asyncio
import sys

from _common import account

from sipx import AsyncUserAgent, Registration


async def main(seconds: float) -> None:
    # Refreshed before it expires; a CRLF ping keeps a NAT binding open.
    async with (
        AsyncUserAgent(**account()) as ua,
        ua.register(keepalive=25) as registration,
    ):
        print(f"registered, expires in {registration.expires} s")

        @registration.on_change
        def refreshed(current: Registration) -> None:
            print(f"refresh failed: {current.error}" if current.error else "ok")

        await asyncio.sleep(seconds)
    print("unregistered")


if __name__ == "__main__":
    asyncio.run(main(float(sys.argv[1]) if len(sys.argv) > 1 else 5))
