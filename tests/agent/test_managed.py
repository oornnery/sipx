import asyncio

import pytest

from sipx import AsyncUserAgent, DialogError, Request, Response, StatusError, new_tag
from sipx.core.dialog import Dialog
from sipx.core.ext.events import sipfrag
from sipx.core.message import parse_message
from sipx.managed import refresh_delay


def settings(**extra) -> dict:
    return dict(
        local_address=("127.0.0.1", 0),
        aor="sip:alice@example.com",
        **extra,
    )


def address(ua: AsyncUserAgent) -> str:
    host, port = ua.transport.local_address
    return f"sip:bob@{host}:{port}"


def contact(ua: AsyncUserAgent) -> tuple[str, str]:
    host, port = ua.transport.local_address
    return ("Contact", f"<sip:bob@{host}:{port}>")


def test_refresh_delay() -> None:
    assert refresh_delay(60) == 30
    assert refresh_delay(3600) == 3000


async def test_registration_refresh_423_and_unregister(monkeypatch) -> None:
    monkeypatch.setattr("sipx.managed.refresh_delay", lambda expires: 0.05)
    seen: list[Request] = []
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("REGISTER")
        async def on_register(request: Request) -> Response:
            seen.append(request)
            expires = int(request.headers["Expires"])
            if 0 < expires < 120:
                return Response.for_request(
                    request, 423, to_tag=new_tag(), headers=[("Min-Expires", "120")]
                )
            granted = f"{request.headers['Contact']};expires={expires // 2}"
            return Response.for_request(
                request, 200, to_tag=new_tag(), headers=[("Contact", granted)]
            )

        registration = await ua.register(address(server), expires=60)
        assert registration.expires == 60  # 120 granted as half
        await asyncio.sleep(0.12)
        assert registration.active and registration.error is None
        await registration.close()
        assert not registration.active

    expires = [r.headers["Expires"] for r in seen]
    assert expires[:2] == ["60", "120"] and expires[-1] == "0"
    assert len(expires) >= 4  # at least one refresh
    assert len({r.call_id for r in seen}) == 1
    numbers = [r.cseq.number for r in seen]
    assert numbers == sorted(set(numbers))


async def test_close_during_a_refresh_still_unregisters(monkeypatch) -> None:
    monkeypatch.setattr("sipx.managed.refresh_delay", lambda expires: 0.01)
    seen: list[str] = []
    refreshing = asyncio.Event()
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("REGISTER")
        async def on_register(request: Request) -> int:
            seen.append(request.headers["Expires"])
            if len(seen) == 2:  # the refresh: answer it slowly
                refreshing.set()
                await asyncio.sleep(0.1)
            return 200

        registration = await ua.register(address(server), expires=60)
        await refreshing.wait()
        await registration.close()

    assert seen[-1] == "0"


async def test_registration_reports_a_failed_refresh(monkeypatch) -> None:
    monkeypatch.setattr("sipx.managed.refresh_delay", lambda expires: 0.05)
    monkeypatch.setattr("sipx.managed.RETRY_DELAY", 0.05)
    statuses = iter([200, 503, 200])
    changes: list[int | None] = []
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("REGISTER")
        async def on_register(request: Request) -> Response:
            return Response.for_request(request, next(statuses, 200), to_tag=new_tag())

        registration = await ua.register(address(server), expires=60)

        @registration.on_change
        async def changed(reg) -> None:
            error = reg.error
            changes.append(error.response.status_code if error else None)

        async with asyncio.timeout(2):
            while len(changes) < 2:  # noqa: ASYNC110 - waiting on the refresh task
                await asyncio.sleep(0.01)
        await registration.close()
    assert changes[:2] == [503, None]


async def test_a_malformed_refresh_answer_is_an_error_not_the_end(
    monkeypatch,
) -> None:
    monkeypatch.setattr("sipx.managed.refresh_delay", lambda expires: 0.05)
    monkeypatch.setattr("sipx.managed.RETRY_DELAY", 0.05)
    contacts = iter([[], [("Contact", "<sip:broken")]])
    errors: list[bool] = []
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("REGISTER")
        async def on_register(request: Request) -> Response:
            headers = next(contacts, [])
            return Response.for_request(request, 200, to_tag=new_tag(), headers=headers)

        registration = await ua.register(address(server), expires=60)

        @registration.on_change
        async def changed(reg) -> None:
            errors.append(reg.error is not None)

        async with asyncio.timeout(2):
            while len(errors) < 2:  # noqa: ASYNC110 - waiting on the refresh task
                await asyncio.sleep(0.01)
        await registration.close()
    assert errors[:2] == [True, False]  # the loop survived and refreshed again


@pytest.mark.parametrize("in_a_task", [False, True])
async def test_on_change_can_close_the_registration(monkeypatch, in_a_task) -> None:
    monkeypatch.setattr("sipx.managed.refresh_delay", lambda expires: 0.02)
    seen: list[str] = []
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("REGISTER")
        async def on_register(request: Request) -> int:
            seen.append(request.headers["Expires"])
            return 200

        registration = await ua.register(address(server), expires=60)
        closed = asyncio.Event()

        @registration.on_change
        async def changed(reg) -> None:
            await (asyncio.gather(reg.close()) if in_a_task else reg.close())
            closed.set()

        await asyncio.wait_for(closed.wait(), 2)
        await asyncio.sleep(0.1)
        assert not registration.active
    assert seen == ["60", "60", "0"]  # nothing after the Expires: 0


@pytest.mark.parametrize("error", [KeyError, asyncio.CancelledError])
async def test_an_on_change_that_raises_does_not_stop_the_refreshes(
    monkeypatch, caplog, error
) -> None:
    monkeypatch.setattr("sipx.managed.refresh_delay", lambda expires: 0.02)
    seen: list[str] = []
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("REGISTER")
        async def on_register(request: Request) -> int:
            seen.append(request.headers["Expires"])
            return 200

        registration = await ua.register(address(server), expires=60)

        @registration.on_change
        def changed(reg) -> None:
            raise error("a bug in the application")

        async with asyncio.timeout(2):
            while len(seen) < 4:  # noqa: ASYNC110 - waiting on the refresh task
                await asyncio.sleep(0.01)
        assert registration.active
        await registration.close()
    assert seen[-1] == "0"
    assert "on_change" in caplog.text


@pytest.mark.parametrize("challenged", [False, True])
@pytest.mark.parametrize("method", ["REGISTER", "PUBLISH"])
async def test_a_request_without_an_answer_takes_its_cseq(
    monkeypatch, method: str, challenged: bool
) -> None:
    monkeypatch.setattr("sipx.managed.refresh_delay", lambda expires: 0.01)
    monkeypatch.setattr("sipx.managed.RETRY_DELAY", 0.01)
    seen: list[int] = []
    silent = 3 if challenged else 2

    def received(request: Request) -> None:
        seen.append(request.cseq.number)

    hooks = {"incoming_request": [received]}
    async with (
        AsyncUserAgent(**settings(), event_hooks=hooks) as server,
        AsyncUserAgent(**settings(timeout=0.1), auth=("alice", "secret")) as ua,
    ):

        @server.on(method)
        async def answer(request: Request) -> Response:
            number = request.cseq.number
            if number == silent:
                await asyncio.sleep(0.3)
            if challenged and number == 2:
                headers = [("WWW-Authenticate", 'Digest realm="x", nonce="n"')]
                return Response.for_request(
                    request, 401, to_tag=new_tag(), headers=headers
                )
            headers = [("SIP-ETag", "e")]
            return Response.for_request(request, 200, to_tag=new_tag(), headers=headers)

        if method == "REGISTER":
            await ua.register(address(server))
        else:
            await ua.publish(address(server), b"open")
        async with asyncio.timeout(2):
            while len(seen) < 4:  # noqa: ASYNC110 - waiting on the refresh task
                await asyncio.sleep(0.01)
    assert seen == sorted(set(seen))


async def test_registration_refused() -> None:
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("REGISTER")
        async def on_register(request: Request) -> Response:
            return Response.for_request(request, 403, to_tag=new_tag())

        with pytest.raises(StatusError) as caught:
            await ua.register(address(server))
        assert caught.value.response.status_code == 403


async def notify(
    server: AsyncUserAgent, dialog: Dialog, state: str, **extra
) -> Response:
    headers = [("Event", extra.pop("event", "presence")), ("Subscription-State", state)]
    headers.append(contact(server))
    request = dialog.create_request("NOTIFY", headers=headers, **extra)
    return await server.send(request)


async def test_subscription_notify_and_unsubscribe() -> None:
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):
        dialogs: list[Dialog] = []

        @server.on("SUBSCRIBE")
        async def on_subscribe(request: Request) -> Response:
            expires = request.headers["Expires"]
            if dialogs:  # refresh or unsubscribe
                response = Response.for_request(request, 200, headers=[contact(server)])
                if expires == "0":
                    server.spawn(
                        notify(server, dialogs[0], "terminated;reason=timeout")
                    )
                return response
            response = Response.for_request(
                request,
                200,
                to_tag=new_tag(),
                headers=[contact(server), ("Expires", expires)],
            )
            dialogs.append(Dialog.from_uas(request, response))
            server.dialogs[dialogs[0].id] = dialogs[0]
            server.spawn(notify(server, dialogs[0], "active;expires=60", body=b"open"))
            return response

        subscription = await ua.subscribe(address(server), "presence", expires=60)
        first = await subscription.receive(timeout=1)
        assert first is not None and first.body == b"open"
        assert subscription.state is not None and subscription.state.state == "active"
        assert subscription.expires == 60

        wrong = await notify(server, dialogs[0], "active", event="dialog")
        assert wrong.status_code == 489

        await subscription.unsubscribe()
        last = await subscription.receive(timeout=1)
        assert last is not None and subscription.terminated
        assert await subscription.receive(timeout=1) is None
        assert ua.dialogs == {} and ua._subscriptions == {}


async def test_notify_before_2xx_creates_dialog() -> None:
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("SUBSCRIBE")
        async def on_subscribe(request: Request) -> Response:
            response = Response.for_request(
                request, 200, to_tag=new_tag(), headers=[contact(server)]
            )
            dialog = Dialog.from_uas(request, response)
            assert (await notify(server, dialog, "pending")).status_code == 200
            return response

        subscription = await ua.subscribe(address(server), "presence")
        assert (await subscription.receive(timeout=1)) is not None
        assert subscription.dialog is not None
        assert list(ua.dialogs) == [subscription.dialog.id]


async def subscribed_statuses(
    monkeypatch, statuses: list[int], expires: int = 1, wait: float = 0.3
) -> tuple[int, str | None]:
    """SUBSCRIBEs sent in ``wait`` s, and the reason the subscription ended."""
    monkeypatch.setattr("sipx.managed.refresh_delay", lambda expires: expires / 20)
    monkeypatch.setattr("sipx.managed.RETRY_DELAY", 0.05)
    seen: list[Request] = []
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings(t1=0.01)) as ua,
    ):

        @server.on("SUBSCRIBE")
        async def on_subscribe(request: Request) -> Response:
            seen.append(request)
            status = statuses[min(len(seen), len(statuses)) - 1]
            headers = [contact(server), ("Expires", request.headers["Expires"])]
            tag = None if request.to_tag else new_tag()
            return Response.for_request(request, status, to_tag=tag, headers=headers)

        subscription = await ua.subscribe(address(server), "presence", expires=expires)
        await asyncio.sleep(wait)
        return len(seen), subscription.state and subscription.state.reason


async def test_a_fetch_subscribes_once(monkeypatch) -> None:
    assert await subscribed_statuses(monkeypatch, [200], expires=0) == (1, None)


async def test_a_refused_refresh_is_tried_again(monkeypatch) -> None:
    sent, reason = await subscribed_statuses(monkeypatch, [200, 503, 503, 200])
    assert sent >= 4 and reason is None


async def test_a_refresh_that_keeps_failing_ends_at_the_expiry(monkeypatch) -> None:
    sent, reason = await subscribed_statuses(monkeypatch, [200, 503], wait=1.2)
    assert sent > 3 and reason == "timeout"


async def test_a_481_to_a_refresh_ends_the_subscription(monkeypatch) -> None:
    assert await subscribed_statuses(monkeypatch, [200, 481]) == (2, "rejected")


async def test_a_silent_notifier_ends_the_subscription_at_the_expiry(
    monkeypatch,
) -> None:
    monkeypatch.setattr("sipx.managed.refresh_delay", lambda expires: 0.8)
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("SUBSCRIBE")
        async def on_subscribe(request: Request) -> Response:
            if request.to_tag:  # a refresh: no answer
                await asyncio.sleep(10)
            headers = [contact(server), ("Expires", "1")]
            return Response.for_request(request, 200, to_tag=new_tag(), headers=headers)

        subscription = await ua.subscribe(address(server), "presence", expires=1)
        assert await subscription.receive(timeout=1.5) is None
        assert subscription.state.reason == "timeout"


async def test_refer_reports_progress() -> None:
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            return Response.for_request(request, 200, to_tag=new_tag())

        @server.on("REFER")
        async def on_refer(request: Request) -> Response:
            assert request.headers["Refer-To"] == "<sip:carol@example.com>"
            dialog = next(iter(server.dialogs.values()))

            async def report() -> None:
                for code, reason, state in (
                    (100, "Trying", "active"),
                    (200, "OK", "terminated;reason=noresource"),
                ):
                    await notify(
                        server,
                        dialog,
                        state,
                        event="refer",
                        body=sipfrag(code, reason),
                    )

            server.spawn(report())
            return Response.for_request(request, 202)

        call = await ua._invite(address(server))
        await asyncio.sleep(0.05)
        transfer = await ua._refer(call, "sip:carol@example.com")
        assert transfer.response is not None and transfer.response.status_code == 202
        assert await transfer.wait(timeout=1) == 200
        assert ua._transfers == {}


async def test_transfer_wait_ends_with_the_dialog() -> None:
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            return Response.for_request(request, 200, to_tag=new_tag())

        @server.on("REFER")
        async def on_refer(request: Request) -> Response:
            return Response.for_request(request, 202)  # and never a NOTIFY

        call = await ua._invite(address(server))
        transfer = await ua._refer(call, "sip:carol@example.com")
        await ua._bye(call)
        with pytest.raises(DialogError):
            await transfer.wait(timeout=5)
        assert ua._transfers == {}


async def test_registration_keepalive_pings_registrar() -> None:
    received: list[bytes] = []

    class Registrar(asyncio.DatagramProtocol):
        def connection_made(self, transport) -> None:
            self.transport = transport

        def datagram_received(self, data: bytes, addr) -> None:
            if data == b"\r\n\r\n":
                received.append(data)
                return
            request = parse_message(data)
            ok = Response.for_request(request, 200, to_tag=new_tag())
            self.transport.sendto(ok.to_bytes(), addr)

    loop = asyncio.get_running_loop()
    transport, _ = await loop.create_datagram_endpoint(
        Registrar, local_addr=("127.0.0.1", 0)
    )
    port = transport.get_extra_info("sockname")[1]
    try:
        async with AsyncUserAgent(**settings()) as ua:
            registration = await ua.register(f"sip:127.0.0.1:{port}", keepalive=0.02)
            await asyncio.sleep(0.1)
            await registration.close()
    finally:
        transport.close()
    assert len(received) >= 2


async def test_service_route_becomes_the_route_of_new_requests() -> None:
    registers: list[Request] = []
    invites: list[Request] = []
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):
        host, port = server.transport.local_address
        route = f"<sip:{host}:{port};lr>"

        @server.on("REGISTER")
        async def on_register(request: Request) -> Response:
            registers.append(request)
            return Response.for_request(
                request, 200, to_tag=new_tag(), headers=[("Service-Route", route)]
            )

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            invites.append(request)
            return Response.for_request(request, 480, to_tag=new_tag())

        registration = await ua.register(f"sip:{host}:{port}")
        assert registers[0].headers["Supported"] == "path"
        assert registration.service_route == (route,)
        await ua._invite("sip:carol@example.com")
        assert invites[0].headers["Route"] == route
        await registration.close()
        assert "Route" not in registers[-1].headers  # never on REGISTER
        assert ua._service_route == ()


async def test_register_without_uri_uses_the_aor_domain() -> None:
    seen: list[Request] = []
    async with AsyncUserAgent(**settings()) as server:
        host, port = server.transport.local_address

        @server.on("REGISTER")
        async def on_register(request: Request) -> Response:
            seen.append(request)
            return Response.for_request(request, 200, to_tag=new_tag())

        aor = f"sip:alice@{host}:{port}"
        async with (
            AsyncUserAgent(aor, local_address=("127.0.0.1", 0)) as ua,
            ua.register(expires=60),
        ):
            pass
        with pytest.raises(ValueError, match="aor"):
            await AsyncUserAgent().register()
    assert str(seen[0].uri) == f"sip:{host}:{port}"  # RFC 3261 §10.2
