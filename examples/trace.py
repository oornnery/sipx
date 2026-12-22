"""Print the SIP messages of an exchange, with credentials masked.

    uv run python examples/trace.py sip:600@127.0.0.1

``SIPX_AOR`` and ``SIPX_PASSWORD`` are used when set.
"""

import asyncio
import sys

from _common import account

from sipx import AsyncUserAgent, EventHooks, Request, Response, redact


def trace(message: Request | Response) -> None:
    print(redact(message))


async def main(target: str) -> None:
    hooks: EventHooks = {
        "request": [trace],
        "provisional": [trace],
        "response": [trace],
        "incoming_request": [trace],
        "outgoing_response": [trace],
    }
    async with AsyncUserAgent(**account(), event_hooks=hooks) as ua:
        await ua.options(target)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1]))
