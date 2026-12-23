"""Issue 24: nothing one peer sends may stop the agent from receiving."""

import asyncio
import logging

import pytest

from sipx import (
    AsyncUserAgent,
    Request,
    Response,
    SipTimeoutError,
    StatusError,
    TransportError,
    new_tag,
)
from sipx.core.limits import Limits

HUGE = "9" * 5000  # int() refuses more than 4300 digits


def settings(**extra) -> dict:
    return dict(
        local_address=("127.0.0.1", 0),
        aor="sip:alice@example.com",
        **extra,
    )


def target(ua: AsyncUserAgent) -> str:
    host, port = ua.transport.local_address
    return f"sip:bob@{host}:{port}"


@pytest.mark.parametrize(
    ("status", "header"),
    [
        (200, ("Expires", HUGE)),
        (200, ("Contact", f"{{contact}};expires={HUGE[:1000]}")),  # fits a URI
        (423, ("Min-Expires", HUGE)),
    ],
)
async def test_an_oversized_number_in_a_register_answer(
    status: int, header: tuple[str, str]
) -> None:
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("REGISTER")
        async def on_register(request: Request) -> Response:
            name, value = header
            value = value.replace("{contact}", request.headers["Contact"])
            return Response.for_request(
                request, status, to_tag=new_tag(), headers=[(name, value)]
            )

        if status == 200:
            registration = await ua.register(target(server), expires=60)
            assert registration.expires == 60  # what was asked for
        else:
            with pytest.raises(StatusError):
                await ua.register(target(server), expires=60)
        assert (await ua.options(target(server))).status_code == 200


async def test_an_oversized_min_se_is_not_retried() -> None:
    invites: list[Request] = []
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            invites.append(request)
            return Response.for_request(
                request, 422, to_tag=new_tag(), headers=[("Min-SE", HUGE)]
            )

        assert (await ua._invite(target(server))).status_code == 422
        assert len(invites) == 1
        assert (await ua.options(target(server))).status_code == 200


@pytest.mark.parametrize("name", ["_on_response", "_on_request"])
async def test_an_exception_on_one_packet_does_not_stop_the_loop(
    monkeypatch, caplog, name: str
) -> None:
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings(t1=0.05)) as ua,
    ):
        agent = ua if name == "_on_response" else server
        original = getattr(agent, name)
        failures = [RuntimeError("boom")]

        def fails_once(*args):
            if failures:
                raise failures.pop()
            return original(*args)

        monkeypatch.setattr(agent, name, fails_once)
        with caplog.at_level(logging.ERROR, logger="sipx"):
            response = await ua.options(target(server), timeout=2)
        assert response.status_code == 200  # the retransmission got through
        assert not failures
        assert "boom" in caplog.text


async def test_server_transactions_are_capped() -> None:
    release = asyncio.Event()
    limits = Limits(max_server_transactions=2)
    async with (
        AsyncUserAgent(**settings(limits=limits)) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("MESSAGE")
        async def on_message(request: Request) -> int:
            await release.wait()
            return 200

        # All at once: the cap counts requests whose task has not run yet.
        sent = [asyncio.create_task(ua.message(target(server), "hi")) for _ in range(5)]
        refused = []
        async with asyncio.timeout(2):
            for done in asyncio.as_completed(sent):
                refused.append(await done)
                if len(refused) == 3:
                    release.set()
        statuses = [response.status_code for response in refused]
        assert statuses == [503, 503, 503, 200, 200]
        assert all(r.headers["Retry-After"].isdecimal() for r in refused[:3])


@pytest.mark.parametrize("broken", ["send", "hook"])
async def test_a_failed_answer_gives_its_place_back(monkeypatch, broken: str) -> None:
    async def fails(*_: object) -> None:
        raise TransportError("connection failed")

    async with (
        AsyncUserAgent(**settings(t1=0.002, t2=0.002, t4=0.002)) as server,
        AsyncUserAgent(**settings()) as ua,
    ):
        # The timer task is already waiting when the answer goes out.
        server.event_hooks["incoming_request"].append(lambda _: asyncio.sleep(0.01))
        if broken == "send":
            monkeypatch.setattr(server.transport, "send", fails)
        else:
            server.event_hooks["outgoing_response"].append(fails)
        with pytest.raises(SipTimeoutError):
            await ua.options(target(server), timeout=0.05)
        async with asyncio.timeout(2):
            while server._server_exchanges:  # noqa: ASYNC110 - 64*T1 of timer J
                await asyncio.sleep(0.01)


async def test_a_full_agent_still_takes_the_cancel_of_a_known_invite() -> None:
    limits = Limits(max_server_transactions=1)
    async with (
        AsyncUserAgent(**settings(limits=limits)) as server,
        AsyncUserAgent(**settings()) as ua,
    ):
        ringing = asyncio.Event()

        @server.on("INVITE")
        async def on_invite(request: Request) -> int:
            ringing.set()
            await asyncio.Event().wait()
            return 200

        response = await ua._invite(target(server), timeout=0.2)
        assert ringing.is_set()
        assert response.status_code == 487
