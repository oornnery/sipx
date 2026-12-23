"""Scenarios for `sipx run`: a small server on 127.0.0.1 and calls to it.

    sipx run examples/scenarios

For your own server, leave `server` out and call an address of the --env file:
`ua.call(env.ivr, rtp)`.
"""

import asyncio
import contextlib

from sipx import AsyncUserAgent, IncomingCall, StatusError
from sipx.bench import scenario
from sipx.rtp import RtpSession

LOOPBACK = ("127.0.0.1", 0)


@contextlib.asynccontextmanager
async def server(digits: list[str]):
    """Answers any user but `busy`, and keeps the first digit it hears."""
    async with AsyncUserAgent(local_address=LOOPBACK) as peer:

        @peer.on_call
        async def incoming(call: IncomingCall) -> None:
            if call.request.uri.user == "busy":
                await call.reject(486)
                return
            async with RtpSession(LOOPBACK) as rtp, call.answer(rtp) as active:
                digits.append(await rtp.receive_dtmf(timeout=5))
                await active.wait()

        host, port = peer.transport.local_address
        yield f"{host}:{port}"


@scenario
async def call_with_a_digit(ua, env):
    """The server answers and hears the digit."""
    digits: list[str] = []
    async with server(digits) as address, RtpSession(LOOPBACK) as rtp:
        async with ua.call(f"sip:ivr@{address}", rtp) as call:
            await rtp.send_dtmf("4")
            await asyncio.sleep(0.2)
        assert call.report.status_code == 200
        assert call.report.setup_seconds < 2
    assert digits == ["4"]


@scenario
async def busy(ua, env):
    """A refused call raises, with the answer in the error."""
    async with server([]) as address, RtpSession(LOOPBACK) as rtp:
        try:
            await ua.call(f"sip:busy@{address}", rtp)
        except StatusError as error:
            assert error.response.status_code == 486
        else:
            raise AssertionError("the call was answered")
