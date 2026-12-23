"""Ping a SIP address with OPTIONS.

    uv run python examples/options.py sip:600@127.0.0.1

``SIPX_AOR`` and ``SIPX_PASSWORD`` are used when set.
"""

import asyncio
import sys

from _common import account

from sipx import AsyncUserAgent, SipError


async def main(target: str) -> None:
    async with AsyncUserAgent(**account()) as ua:
        try:
            response = await ua.options(target, timeout=5)
        except SipError as error:  # no answer, or it could not be sent
            raise SystemExit(f"failed: {error}") from None
    print(response.status_code, response.reason)
    print("Allow:", response.headers.get("Allow", ""))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
