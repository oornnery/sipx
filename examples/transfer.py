"""Call someone, then transfer them elsewhere (blind transfer, REFER).

    uv run python examples/transfer.py sip:1002@127.0.0.1 sip:700@127.0.0.1

For an attended transfer, pass the other call: ``call.refer(uri,
replaces=other)``. ``SIPX_AOR`` and ``SIPX_PASSWORD`` are used when set.
"""

import asyncio
import sys

from _common import account

from sipx import AsyncUserAgent
from sipx.rtp import RtpSession


async def main(target: str, refer_to: str) -> None:
    async with (
        AsyncUserAgent(**account()) as ua,
        RtpSession() as rtp,
        ua.call(target, rtp) as call,
    ):
        await asyncio.sleep(1)
        transfer = await call.refer(refer_to)
        print("transfer result:", await transfer.wait(timeout=30))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
