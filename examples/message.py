"""Send an instant message, or receive them.

    uv run python examples/message.py listen 5062
    uv run python examples/message.py send sip:bob@127.0.0.1:5062 "hello"

``SIPX_AOR`` and ``SIPX_PASSWORD`` are used when set.
"""

import asyncio
import sys

from _common import account

from sipx import AsyncUserAgent, Request


async def send(target: str, text: str) -> None:
    async with AsyncUserAgent(**account()) as ua:
        response = await ua.message(target, text)
    print(response.status_code, response.reason)


async def listen(port: int) -> None:
    async with AsyncUserAgent(**account(), local_address=("0.0.0.0", port)) as ua:

        @ua.on("MESSAGE")
        async def received(request: Request) -> int:
            print(f"{request.from_address.uri}: {request.text()}")
            return 200

        print(f"listening on port {port}, Ctrl-C to stop")
        await asyncio.Event().wait()


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["send", target, text]:
            asyncio.run(send(target, text))
        case ["listen", port]:
            asyncio.run(listen(int(port)))
        case _:
            raise SystemExit(__doc__)
