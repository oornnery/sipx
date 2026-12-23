"""PUBLISH (RFC 3903) and the notifier side of SUBSCRIBE/NOTIFY (RFC 6665)."""

import asyncio

import pytest

from sipx import AsyncUserAgent, DialogError, Request, Response, StatusError, new_tag
from sipx.core.ext.dialoginfo import DialogEntry, DialogInfo, parse_dialog_info
from sipx.core.ext.presence import Presence, PresenceTuple, parse_pidf

LOCAL = ("127.0.0.1", 0)
ENTITY = "sip:bob@example.com"
OPEN = Presence(ENTITY, (PresenceTuple("t", "open"),)).to_xml()
CLOSED = Presence(ENTITY, (PresenceTuple("t", "closed"),)).to_xml()
BUSY = DialogInfo(ENTITY, 0, "full", (DialogEntry("d1", "confirmed"),)).to_xml()


def address(ua: AsyncUserAgent) -> str:
    host, port = ua.transport.local_address
    return f"sip:bob@{host}:{port}"


async def test_publish_refresh_update_412_and_remove(monkeypatch) -> None:
    monkeypatch.setattr("sipx.managed.refresh_delay", lambda expires: 0.1)
    seen: list[Request] = []
    lost: list[bool] = []
    async with (
        AsyncUserAgent(local_address=LOCAL) as server,
        AsyncUserAgent("sip:bob@example.com", local_address=LOCAL) as ua,
    ):

        @server.on("PUBLISH")
        async def on_publish(request: Request) -> Response:
            seen.append(request)
            expires = int(request.headers["Expires"])
            if 0 < expires < 120:
                return Response.for_request(
                    request, 423, to_tag=new_tag(), headers=[("Min-Expires", "120")]
                )
            if lost and "SIP-If-Match" in request.headers:
                lost.clear()
                return Response.for_request(request, 412, to_tag=new_tag())
            headers = [("SIP-ETag", f"e{len(seen)}"), ("Expires", str(expires))]
            return Response.for_request(request, 200, to_tag=new_tag(), headers=headers)

        async with ua.publish(address(server), OPEN, expires=60) as handle:
            assert handle.expires == 120 and handle.etag == "e2"
            await asyncio.sleep(0.15)  # one refresh
            refresh = seen[2]
            assert not refresh.body and "Content-Type" not in refresh.headers
            assert refresh.headers["SIP-If-Match"] == "e2"
            await handle.update(CLOSED)
            assert seen[-1].body == CLOSED and "SIP-If-Match" in seen[-1].headers
            lost.append(True)
            await handle.update(OPEN)
            assert seen[-1].body == OPEN and "SIP-If-Match" not in seen[-1].headers
            lost.append(True)
            before = len(seen)
            await asyncio.sleep(0.15)  # a refresh meets 412: published again
            assert any(
                request.body == OPEN and "SIP-If-Match" not in request.headers
                for request in seen[before:]
            )
            assert handle.error is None and handle.active

    assert seen[-1].headers["Expires"] == "0" and not seen[-1].body
    assert seen[-1].headers["SIP-If-Match"] == f"e{len(seen) - 1}"  # the last 2xx
    assert {request.headers["Event"] for request in seen} == {"presence"}


async def test_publish_refused() -> None:
    async with (
        AsyncUserAgent(local_address=LOCAL) as server,
        AsyncUserAgent(local_address=LOCAL) as ua,
    ):

        @server.on("PUBLISH")
        async def on_publish(request: Request) -> int:
            return 489

        with pytest.raises(StatusError):
            await ua.publish(address(server), OPEN)


async def test_close_waits_for_a_refresh_in_flight(monkeypatch) -> None:
    monkeypatch.setattr("sipx.managed.refresh_delay", lambda expires: 0.05)
    seen: list[Request] = []
    async with (
        AsyncUserAgent(local_address=LOCAL) as server,
        AsyncUserAgent(local_address=LOCAL) as ua,
    ):

        @server.on("PUBLISH")
        async def on_publish(request: Request) -> Response:
            seen.append(request)
            if len(seen) == 2:
                await asyncio.sleep(0.2)
            headers = [("SIP-ETag", f"e{len(seen)}")]
            return Response.for_request(request, 200, to_tag=new_tag(), headers=headers)

        handle = await ua.publish(address(server), OPEN)
        await asyncio.sleep(0.1)  # the refresh is waiting for its answer
        await handle.close()

    assert seen[-1].headers["Expires"] == "0"
    assert seen[-1].headers["SIP-If-Match"] == "e2"


async def test_notify_reports_the_time_left_and_drops_on_481() -> None:
    async with (
        AsyncUserAgent(local_address=LOCAL) as server,
        AsyncUserAgent(local_address=LOCAL) as ua,
    ):
        subscribes: list[Request] = []

        @server.on("SUBSCRIBE")
        async def on_subscribe(request: Request) -> Response:
            subscribes.append(request)
            return Response.for_request(request, 200, headers=[("Expires", "60")])

        subscription = await ua.subscribe(address(server), "presence", expires=600)
        await server.notify(subscribes[0], OPEN)
        notify = await subscription.receive(timeout=1)
        assert notify is not None
        assert notify.headers["Subscription-State"] == "active;expires=60"

        ua._subscriptions.clear()
        ua.dialogs.clear()  # the subscriber forgot: 481
        assert (await server.notify(subscribes[0], OPEN)).status_code == 481
        assert server.dialogs == {}
        with pytest.raises(DialogError):
            await server.notify(subscribes[0], OPEN)
        await subscription.unsubscribe()


async def test_a_subscription_inside_a_call_leaves_the_call_dialog() -> None:
    async with (
        AsyncUserAgent(local_address=LOCAL) as server,
        AsyncUserAgent(local_address=LOCAL) as ua,
    ):
        subscribes: list[Request] = []

        @server.on("INVITE")
        async def on_invite(request: Request) -> int:
            return 200

        @server.on("SUBSCRIBE")
        async def on_subscribe(request: Request) -> None:
            subscribes.append(request)

        call = await ua.call(address(server))
        inside = call.dialog.create_request(
            "SUBSCRIBE",
            headers=[("Event", "presence"), ("Contact", f"<{address(ua)}>")],
        )
        assert (await ua.send(inside)).status_code == 200
        await server.notify(subscribes[0], state="terminated;reason=noresource")
        assert len(server.dialogs) == 1
        await call.bye()


@pytest.mark.parametrize(
    ("event", "content_type", "body"),
    [
        ("presence", "application/pidf+xml", OPEN),
        ("dialog", "application/dialog-info+xml", BUSY),
    ],
)
async def test_an_agent_notifies_its_subscriber(
    event: str, content_type: str, body: bytes
) -> None:
    async with (
        AsyncUserAgent(local_address=LOCAL) as server,
        AsyncUserAgent(local_address=LOCAL) as ua,
    ):
        subscribes: list[Request] = []

        @server.on("SUBSCRIBE")
        async def on_subscribe(request: Request) -> None:
            subscribes.append(request)
            server.spawn(server.notify(request, body, content_type=content_type))

        async with ua.subscribe(address(server), event, expires=600) as subscription:
            notify = await subscription.receive(timeout=1)
            assert notify is not None and notify.headers["Event"] == event
            assert notify.headers["Content-Type"] == content_type
            assert "Contact" in notify.headers
            assert subscription.expires == 600
            if event == "presence":
                assert parse_pidf(notify.body).tuples[0].basic == "open"
            else:
                assert parse_dialog_info(notify.body).dialogs[0].state == "confirmed"

        last = await subscription.receive(timeout=1)  # the unsubscribe's NOTIFY
        assert last is not None and subscription.terminated
        assert server.dialogs == {} and ua.dialogs == {}
        with pytest.raises(DialogError):
            await server.notify(subscribes[0])
