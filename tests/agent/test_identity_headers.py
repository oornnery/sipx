"""Identity and privacy headers from the caller to the callee (RFC 3323, 3325)."""

import asyncio

from sipx import AsyncUserAgent, IncomingCall
from sipx.core.ext.identity import (
    ANONYMOUS,
    asserted_identities,
    preferred_identities,
    privacy,
)

LOCAL = ("127.0.0.1", 0)
SDP = (
    b"v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nc=IN IP4 127.0.0.1\r\n"
    b"t=0 0\r\nm=audio 4000 RTP/AVP 0\r\n"
)


async def test_the_callee_reads_the_caller_identity_and_privacy() -> None:
    received: asyncio.Future[IncomingCall] = asyncio.get_running_loop().create_future()
    async with (
        AsyncUserAgent(local_address=LOCAL) as callee,
        AsyncUserAgent("sip:alice@example.com", local_address=LOCAL) as caller,
    ):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            received.set_result(call)
            await call.answer(SDP)

        host, port = callee.transport.local_address
        call = await caller.call(
            f"sip:bob@{host}:{port}",
            SDP,
            headers={
                "From": ANONYMOUS,
                "Privacy": "id",
                "P-Preferred-Identity": "<sip:alice@example.com>",
                "P-Asserted-Identity": "<tel:+15550100>",  # as a proxy would
            },
        )
        request = (await received).request
        assert request.from_address.uri.host == "anonymous.invalid"
        assert privacy(request) == {"id"}
        assert str(preferred_identities(request)[0].uri) == "sip:alice@example.com"
        assert str(asserted_identities(request)[0].uri) == "tel:+15550100"
        await call.bye()
