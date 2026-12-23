"""Call.report, IncomingCall.report and error.report."""

import asyncio
import contextlib

import pytest

from sipx import (
    AsyncUserAgent,
    Call,
    CallReport,
    IncomingCall,
    ParseError,
    SipTimeoutError,
    StatusError,
)


@contextlib.asynccontextmanager
async def agents(**caller_options):
    local = {"local_address": ("127.0.0.1", 0)}
    async with (
        AsyncUserAgent(**local) as callee,
        AsyncUserAgent(**local, **caller_options) as caller,
    ):
        host, port = callee.transport.local_address
        yield callee, caller, f"sip:bob@{host}:{port}"


@pytest.mark.parametrize("who", ["caller", "callee"])
async def test_an_answered_call_reports_on_both_sides(who: str) -> None:
    answered: asyncio.Future[Call] = asyncio.get_running_loop().create_future()
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            answered.set_result(await call.answer())

        call = await caller.call(uri)
        active = await answered
        assert call.report is None
        await asyncio.sleep(0.05)
        first, second = (call, active) if who == "caller" else (active, call)
        await first.bye(headers={"Reason": 'Q.850;cause=16;text="done"'})
        mine = await first.wait()
        theirs = await asyncio.wait_for(second.wait(), 2)
    assert (mine.ended_by, theirs.ended_by) == ("local", "remote")
    for report in (mine, theirs):
        assert (report.status_code, report.reason) == (200, "OK")
        assert report.end_reason == 'Q.850;cause=16;text="done"'
        assert report.duration >= 0.05 and report.setup_seconds >= 0
    assert call.report is not None and active.report is not None


async def test_a_rejected_call_reports_on_both_sides() -> None:
    seen: list[IncomingCall] = []
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            seen.append(call)
            await call.reject()

        with pytest.raises(StatusError) as error:
            await caller.call(uri)
    report = error.value.report
    assert isinstance(report, CallReport)
    assert (report.status_code, report.ended_by) == (486, "remote")
    assert report.answered_at is None and report.duration == 0.0
    assert seen[0].report is not None
    assert (seen[0].report.status_code, seen[0].report.ended_by) == (486, "local")


async def test_a_cancelled_call_reports_to_the_callee() -> None:
    ringing = asyncio.Event()
    seen: list[IncomingCall] = []
    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            seen.append(call)
            await call.ring()
            ringing.set()
            await call.wait_cancelled()

        placing = asyncio.create_task(caller.call(uri))
        await ringing.wait()
        await asyncio.sleep(0.05)
        placing.cancel()
        async with asyncio.timeout(2):
            while seen[0].report is None:  # noqa: ASYNC110 - waiting on the CANCEL
                await asyncio.sleep(0.01)
    report = seen[0].report
    assert (report.status_code, report.ended_by) == (487, "remote")
    assert report.end_reason == "CANCEL" and report.duration == 0.0


async def test_a_call_that_rang_too_long_reports_a_timeout() -> None:
    async with agents(invite_timeout=0.1) as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            await call.ring()
            await call.wait_cancelled()

        with pytest.raises(StatusError) as error:
            await caller.call(uri)
    assert error.value.report is not None
    assert error.value.report.ended_by == "timeout"
    assert error.value.report.setup_seconds >= 0.1


async def test_a_refused_sdp_answer_reports_an_error() -> None:
    class Picky:
        def offer(self, address: str | None = None) -> bytes:
            return b""

        def accept(self, answer: bytes) -> None:
            raise ParseError("no codec in common")

    async with agents() as (callee, caller, uri):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            await (await call.answer()).wait()

        with pytest.raises(ParseError) as error:
            await caller.call(uri, Picky())
    report = error.value.report
    assert report is not None
    assert (report.status_code, report.ended_by) == (200, "error")
    assert report.end_reason == "SDP answer refused"


async def test_a_call_nobody_answers_reports_a_timeout() -> None:
    silent, _ = await asyncio.get_running_loop().create_datagram_endpoint(
        asyncio.DatagramProtocol, local_addr=("127.0.0.1", 0)
    )
    port = silent.get_extra_info("sockname")[1]
    try:
        async with AsyncUserAgent(local_address=("127.0.0.1", 0)) as caller:
            with pytest.raises(SipTimeoutError) as error:
                await caller.call(f"sip:bob@127.0.0.1:{port}", timeout=0.1)
    finally:
        silent.close()
    assert error.value.report is not None
    assert error.value.report.status_code is None
    assert error.value.report.ended_by == "timeout"
