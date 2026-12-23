"""Watch presence or a busy lamp field (BLF), and publish presence.

    uv run python examples/presence.py watch sip:1002@127.0.0.1 presence
    uv run python examples/presence.py watch sip:1002@127.0.0.1 dialog
    uv run python examples/presence.py publish sip:1001@server.example open

``watch`` takes the event package: ``presence``, or ``dialog`` for BLF.
``publish`` needs a server that accepts PUBLISH. ``SIPX_AOR`` and
``SIPX_PASSWORD`` are used when set.
"""

import asyncio
import contextlib
import sys

from _common import account

from sipx import AsyncUserAgent, Request, SipTimeoutError
from sipx.core.ext.dialoginfo import parse_dialog_info
from sipx.core.ext.presence import Basic, Presence, PresenceTuple, parse_pidf

SECONDS = 10


def show(notify: Request) -> None:
    content_type = notify.headers.get("Content-Type", "")
    if "dialog-info" in content_type:
        print("calls:", [d.state for d in parse_dialog_info(notify.body).dialogs])
    elif "pidf" in content_type:
        print("presence:", [t.basic for t in parse_pidf(notify.body).tuples])
    else:
        print("state:", notify.headers.get("Subscription-State"))


async def watch(target: str, event: str) -> None:
    async with (
        AsyncUserAgent(**account()) as ua,
        ua.subscribe(target, event, expires=600) as subscription,
    ):
        with contextlib.suppress(SipTimeoutError):  # quiet for SECONDS
            while (notify := await subscription.receive(SECONDS)) is not None:
                show(notify)


async def publish(target: str, basic: Basic) -> None:
    body = Presence(target, (PresenceTuple("t1", basic),)).to_xml()
    async with (
        AsyncUserAgent(**account()) as ua,
        ua.publish(target, body, expires=600) as publication,
    ):
        print(f"published {basic}, expires in {publication.expires} s")
        await asyncio.sleep(SECONDS)  # refreshed while this runs


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["watch", target, event]:
            asyncio.run(watch(target, event))
        case ["publish", target, "open" | "closed" as basic]:
            asyncio.run(publish(target, basic))
        case _:
            raise SystemExit(__doc__)
