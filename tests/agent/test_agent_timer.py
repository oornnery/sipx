import asyncio
import contextlib

from sipx import AsyncUserAgent, Request, Response, new_tag


def settings(**extra) -> dict:
    return {"local_address": ("127.0.0.1", 0), "aor": "sip:alice@example.com", **extra}


@contextlib.asynccontextmanager
async def pair(server_settings: dict, client_settings: dict, **headers):
    seen: list[Request] = []
    async with (
        AsyncUserAgent(**server_settings) as server,
        AsyncUserAgent(**client_settings) as ua,
    ):

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            seen.append(request)
            return Response.for_request(
                request, 200, to_tag=new_tag(), headers=list(headers.items())
            )

        host, port = server.transport.local_address
        yield server, ua, f"sip:bob@{host}:{port}", seen


async def test_refresher_sends_update_at_half_time() -> None:
    fast = settings(session_expires=2, min_se=1)
    async with pair(fast, fast) as (server, ua, uri, _seen):
        received: list[str] = []

        @server.on("UPDATE")
        async def on_update(request: Request) -> Response:
            received.append(request.headers["Session-Expires"])
            return Response.for_request(request, 200)

        call = await ua._invite(uri)
        assert call.headers["Session-Expires"] == "2;refresher=uac"
        assert call.headers["Require"] == "timer"
        await asyncio.sleep(1.3)
        assert received == ["2;refresher=uac"]
        assert len(ua.dialogs) == 1


async def test_no_refresh_ends_the_call() -> None:
    # The peer grants a timer it never refreshes (its own timers are off).
    async with pair(
        settings(session_expires=None),
        settings(session_expires=2, min_se=1),
        **{"Session-Expires": "2;refresher=uas", "Require": "timer"},
    ) as (server, ua, uri, _seen):
        await ua._invite(uri)
        await asyncio.sleep(0.1)
        assert len(server.dialogs) == 1
        await asyncio.sleep(1.5)  # expiry_delay(2) is 1.33 s
        assert ua.dialogs == {}
        assert server.dialogs == {}  # the BYE arrived


async def test_no_session_timer_by_default() -> None:
    async with pair(settings(), settings()) as (server, ua, uri, seen):
        response = await ua._invite(uri)
        assert "Session-Expires" not in seen[0].headers
        assert "timer" not in seen[0].headers["Supported"]
        assert "Session-Expires" not in response.headers
        assert ua._timers == {} and server._timers == {}


async def test_a_peer_that_requires_the_timer_gets_it_by_default() -> None:
    async with pair(settings(), settings()) as (server, ua, uri, _seen):
        asked = {"Require": "timer", "Session-Expires": "1800", "Supported": "timer"}
        response = await ua._invite(uri, headers=asked)
        assert response.headers["Session-Expires"] == "1800;refresher=uac"
        assert response.headers["Require"] == "timer"
        assert len(ua._timers) == 1 and len(server._timers) == 1
        # A refresh without Require keeps the running timer.
        refresh = await ua._update(response)
        assert refresh.headers["Session-Expires"] == "1800;refresher=uac"
        assert len(server._timers) == 1


async def test_a_422_is_answered_by_default() -> None:
    async with pair(settings(), settings()) as (server, ua, uri, _seen):
        seen: list[Request] = []

        server._handlers.pop("INVITE")

        @server.on("INVITE")
        async def demand(request: Request) -> Response:
            seen.append(request)
            if "Session-Expires" not in request.headers:
                minimum = [("Min-SE", "600")]
                return Response.for_request(
                    request, 422, to_tag=new_tag(), headers=minimum
                )
            granted = [
                ("Session-Expires", "600;refresher=uac"),
                ("Require", "timer"),
            ]
            return Response.for_request(request, 200, to_tag=new_tag(), headers=granted)

        response = await ua._invite(uri)
        assert response.status_code == 200
        assert seen[1].headers["Session-Expires"] == "600"
        assert "timer" in ", ".join(seen[1].headers.get_all("Supported"))
        assert len(ua._timers) == 1


async def test_422_is_retried_with_min_se() -> None:
    async with pair(
        settings(session_expires=1800, min_se=600),
        settings(session_expires=120, min_se=90),
    ) as (_server, ua, uri, seen):
        call = await ua._invite(uri)
        assert call.status_code == 200
        assert [r.headers["Session-Expires"] for r in seen] == ["600"]
        assert call.request is not None
        assert call.request.headers["Min-SE"] == "600"
        assert call.request.cseq.number == 2
