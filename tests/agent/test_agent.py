import asyncio
import contextlib
import socket

import pytest

from sipx import (
    AsyncUserAgent,
    AuthDigest,
    IncomingCall,
    NameAddress,
    Request,
    Response,
    Settings,
    SipTimeoutError,
    TransportError,
    new_tag,
)
from sipx.core.auth import DigestServer
from sipx.core.message import parse_message
from sipx.core.sdp import (
    MediaDescription,
    create_audio_answer,
    create_audio_offer,
    next_version,
    parse_sdp,
)


def settings(transport: str = "udp", **extra) -> dict:
    extra.setdefault("local_address", ("127.0.0.1", 0))
    return dict(
        transport=transport,
        aor="sip:alice@example.com",
        **extra,
    )


def target(ua: AsyncUserAgent, user: str = "bob") -> str:
    host, port = ua.transport.local_address
    transport = ua.settings.transport
    suffix = "" if transport == "udp" else f";transport={transport}"
    return f"sip:{user}@{host}:{port}{suffix}"


@contextlib.asynccontextmanager
async def pair(transport: str = "udp", **ua_options):
    async with (
        AsyncUserAgent(**settings(transport)) as server,
        AsyncUserAgent(**settings(transport), **ua_options) as ua,
    ):
        yield server, ua


@pytest.mark.parametrize("transport", ["udp", "tcp"])
async def test_options_default_answer(transport: str) -> None:
    async with pair(transport) as (server, ua):
        response = await ua.options(target(server))
    assert response.status_code == 200
    assert "OPTIONS" in response.headers["Allow"]
    assert response.request is not None and response.request.method == "OPTIONS"


async def test_tcp_client_that_does_not_listen() -> None:
    seen: list[Request] = []
    async with (
        AsyncUserAgent(**settings("tcp")) as server,
        AsyncUserAgent(**settings("tcp", local_address=None)) as ua,
    ):

        @server.on("REGISTER")
        async def on_register(request: Request) -> Response:
            seen.append(request)
            return Response.for_request(request, 200, to_tag=new_tag())

        response = await ua.request("REGISTER", target(server))
    assert response.status_code == 200
    # Not listening, it is reached over the connection the request came on.
    contact = NameAddress.parse(seen[0].headers["Contact"]).uri
    assert contact is not None and contact.port == seen[0].via.port


async def test_unknown_method_is_501_and_handler_runs() -> None:
    received: list[Request] = []
    async with pair() as (server, ua):

        @server.on("MESSAGE")
        async def on_message(request: Request) -> Response:
            received.append(request)
            return Response.for_request(request, 202, to_tag=new_tag())

        assert (await ua.request("INFO", target(server))).status_code == 501
        response = await ua.message(target(server), "hello")
    assert response.status_code == 202
    assert received[0].body == b"hello"
    assert received[0].headers["Content-Type"] == "text/plain;charset=utf-8"


@pytest.mark.parametrize(
    ("reply", "status", "reason"),
    [
        (None, 200, "OK"),
        (202, 202, "Accepted"),
        ((480, "Back Soon"), 480, "Back Soon"),
        ("response", 202, "Accepted"),
        ("garbage", 500, "Server Internal Error"),
    ],
)
async def test_handler_returns_a_simple_value(
    reply: object, status: int, reason: str
) -> None:
    async with pair() as (server, ua):

        @server.on("MESSAGE")
        async def on_message(request: Request):
            if reply == "response":  # built by hand, without a To tag
                return Response.for_request(request, 202)
            return [] if reply == "garbage" else reply

        response = await ua.message(target(server), "hi")
    assert (response.status_code, response.reason) == (status, reason)
    assert response.to_address.tag is not None


async def test_on_invite_and_on_call_are_exclusive() -> None:
    async def low(request: Request) -> int:
        return 486

    async def app(call) -> None:
        pass

    async with pair() as (server, _):
        server.on("INVITE")(low)
        with pytest.raises(ValueError, match="INVITE handler"):
            server.on_call(app)
    async with pair() as (server, _):
        server.on_call(app)
        with pytest.raises(ValueError, match="INVITE handler"):
            server.on("invite")(low)


async def test_digest_auth_retry_and_history() -> None:
    digest = DigestServer(
        "example.com", lambda user, realm: "pw" if user == "alice" else None
    )
    async with pair(auth=AuthDigest("alice", "pw")) as (server, ua):

        @server.on("REGISTER")
        async def on_register(request: Request) -> Response:
            now = asyncio.get_running_loop().time()
            if digest.verify(request, now) is None:
                return digest.challenge_response(request, now)
            return Response.for_request(request, 200, to_tag=new_tag())

        response = await ua.request(
            "REGISTER", target(server), headers={"Expires": "60"}
        )
    assert response.status_code == 200
    assert [r.status_code for r in response.history] == [401]
    assert response.request is not None
    assert response.request.cseq.number == 2
    assert "Authorization" in response.request.headers


async def test_event_hooks() -> None:
    seen: list[str] = []

    async def on_response(response: Response) -> None:
        seen.append(f"response {response.status_code}")

    hooks = {
        "request": [lambda request: seen.append(f"request {request.method}")],
        "response": [on_response],
    }
    async with pair(event_hooks=hooks) as (server, ua):
        await ua.options(target(server))
    assert seen == ["request OPTIONS", "response 200"]


async def test_server_event_hooks_see_requests_in_and_responses_out() -> None:
    seen: list[str] = []
    async with pair() as (server, ua):
        server.event_hooks["incoming_request"].append(
            lambda request: seen.append(request.method)
        )
        server.event_hooks["outgoing_response"].append(
            lambda response: seen.append(str(response.status_code))
        )

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            return Response.for_request(request, 200, to_tag=new_tag())

        response = await ua._invite(target(server))
        await ua._bye(response)
        await asyncio.sleep(0.05)  # the ACK is not answered: let it arrive
    assert seen == ["INVITE", "100", "200", "ACK", "BYE", "200"]


async def test_invite_ack_bye() -> None:
    async with pair() as (server, ua):

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            return Response.for_request(
                request,
                200,
                to_tag=new_tag(),
                headers=[("Content-Type", "application/sdp")],
                body=b"v=0\r\n",
            )

        response = await ua._invite(target(server), body="v=0\r\n")
        assert response.status_code == 200
        assert [r.status_code for r in response.history] == [100]
        assert len(ua.dialogs) == 1
        await asyncio.sleep(0.05)  # let the ACK arrive
        assert len(server.dialogs) == 1
        server_dialog = next(iter(server.dialogs.values()))
        assert server_dialog.state == "confirmed"

        bye = await ua._bye(response)
        assert bye.status_code == 200
        assert ua.dialogs == {}
        assert server.dialogs == {}


@contextlib.asynccontextmanager
async def call():
    """A confirmed audio call: client offered, server answered."""
    async with pair() as (server, ua):

        @server.on_call
        async def incoming(call: IncomingCall) -> None:
            answer = create_audio_answer(parse_sdp(call.offer), "127.0.0.1", 4002)
            await call.answer(answer.to_bytes())

        offer = create_audio_offer("127.0.0.1", 4000)
        response = await ua._invite(target(server), body=offer.to_bytes())
        assert response.status_code == 200
        await asyncio.sleep(0.05)  # let the ACK arrive
        yield server, ua, response


async def test_reinvite_keeps_the_uas_dialog_state() -> None:
    async with call() as (server, ua, response):
        server_dialog = next(iter(server.dialogs.values()))
        ping = await server.send(server_dialog.create_request("OPTIONS"))
        assert ping.status_code == 200
        offer = next_version(create_audio_offer("127.0.0.1", 4000))
        refresh = await ua._reinvite(response, body=offer.to_bytes())
        assert refresh.status_code == 200
        await asyncio.sleep(0.05)
        # The re-INVITE must not reset the server's CSeq: its BYE is CSeq 2.
        bye = await server._bye(next(iter(server.dialogs.values())))
        assert bye.status_code == 200
        assert bye.request is not None and bye.request.cseq.number == 2


async def test_an_offerless_reinvite_answers_in_the_ack() -> None:
    acks: list[Request] = []
    async with call() as (server, ua, response):
        server.event_hooks["incoming_request"].append(
            lambda request: acks.append(request) if request.method == "ACK" else None
        )
        refresh = await ua._reinvite(response)  # no body: the 200 offers
        assert refresh.status_code == 200 and refresh.body
        await asyncio.sleep(0.05)
        (ack,) = acks
        assert ack.headers["Content-Type"] == "application/sdp"
        offer, answer = parse_sdp(refresh.body), parse_sdp(ack.body)
        assert answer.audio is not None and answer.audio.port == 4000  # ours
        assert offer.audio is not None and offer.audio.port == 4002


async def test_an_offer_in_a_2xx_that_cannot_be_taken_is_refused_then_ended() -> None:
    seen: list[Request] = []
    async with pair() as (server, ua):
        server.event_hooks["incoming_request"].append(seen.append)

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            if request.to_tag is None:
                answer = create_audio_answer(parse_sdp(request.body), "127.0.0.1", 4002)
                body = answer.to_bytes()
                return Response.for_request(
                    request,
                    200,
                    to_tag=new_tag(),
                    headers=[("Content-Type", "application/sdp")],
                    body=body,
                )
            offer = create_audio_offer("127.0.0.1", 4002)
            offer.media.append(MediaDescription("video", 5000, "RTP/AVP", ["31"]))
            return Response.for_request(
                request,
                200,
                headers=[("Content-Type", "application/sdp")],
                body=offer.to_bytes(),
            )

        offer = create_audio_offer("127.0.0.1", 4000)
        response = await ua._invite(target(server), body=offer.to_bytes())
        await ua._reinvite(response)  # no body: the 200 offers two streams
        await asyncio.sleep(0.1)
    ack = [r for r in seen if r.method == "ACK"][-1]
    answer = parse_sdp(ack.body)
    assert [m.port for m in answer.media] == [0, 0]
    assert seen[-1].method == "BYE"


async def test_hold_and_resume_are_answered_from_the_last_sdp() -> None:
    async with call() as (_server, ua, response):
        held = await ua._hold(response)
        assert held.status_code == 200
        audio = parse_sdp(held.body).audio
        assert audio is not None and audio.direction == "recvonly"
        resumed = await ua._resume(response)
        audio = parse_sdp(resumed.body).audio
        assert audio is not None and audio.direction == "sendrecv"
        assert parse_sdp(resumed.body).origin.session_version == 2
        assert "UPDATE" in held.headers["Allow"]


async def test_message_level_handlers_get_offers_of_dialogs_without_a_call() -> None:
    seen: list[tuple[str, str | None]] = []
    async with pair() as (server, ua):

        @server.on("INVITE")
        async def on_invite(request: Request) -> int:
            seen.append((request.method, request.to_tag))
            return 488 if request.to_tag else 200

        @server.on("UPDATE")
        async def on_update(request: Request) -> None:
            seen.append((request.method, request.to_tag))

        response = await ua._invite(target(server))
        assert (await ua._update(response)).status_code == 200
        assert (await ua._reinvite(response)).status_code == 488
        await ua._bye(response)
    tag = response.to_tag
    assert seen == [("INVITE", None), ("UPDATE", tag), ("INVITE", tag)]


async def test_crossing_offers_get_491_and_one_retry(monkeypatch) -> None:
    monkeypatch.setattr("sipx.invite.random.uniform", lambda a, b: 0.0)
    async with call() as (server, ua, _response):
        sent: list[str] = []
        server.event_hooks["request"].append(lambda r: sent.append(r.method))
        dialog = next(iter(ua.dialogs.values()))
        ua._offering.add(dialog.id)  # the client's own re-offer is in flight
        glare = await server._reinvite(next(iter(server.dialogs.values())))
        assert glare.status_code == 491
        assert sent == ["INVITE", "INVITE"]


async def test_481_to_a_reinvite_ends_the_dialog() -> None:
    async with call() as (server, ua, response):
        server.dialogs.clear()
        gone = await ua._reinvite(response)
        assert gone.status_code == 481
        assert ua.dialogs == {}


async def test_bye_carries_headers_and_body() -> None:
    async with pair() as (server, ua):
        received: list[Request] = []

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            return Response.for_request(request, 200, to_tag=new_tag())

        @server.on("BYE")
        async def on_bye(request: Request) -> Response:
            received.append(request)
            return Response.for_request(request, 200)

        call = await ua._invite(target(server))
        bye = await ua._bye(
            call,
            headers=[("Reason", "Q.850;cause=16"), ("Content-Type", "text/plain")],
            body="bye",
        )
    assert bye.status_code == 200
    assert received[0].headers["Reason"] == "Q.850;cause=16"
    assert received[0].body == b"bye"


async def test_invite_with_custom_from_gets_a_tag() -> None:
    async with pair() as (server, ua):

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            return Response.for_request(request, 200, to_tag=new_tag())

        call = await ua._invite(
            target(server), headers=[("From", "<sip:+15552223333@example.com>")]
        )
        assert call.status_code == 200
        assert NameAddress.parse(call.headers["From"]).tag is not None
        tagged = ua.build_request(
            "OPTIONS", target(server), headers=[("From", "<sip:a@b>;tag=kept")]
        )
        assert NameAddress.parse(tagged.headers["From"]).tag == "kept"
        await ua._bye(call)


def test_build_request_keeps_repeated_headers() -> None:
    ua = AsyncUserAgent(**settings())
    routes = [("Route", "<sip:p1.example.com;lr>"), ("Route", "<sip:p2;lr>")]
    request = ua.build_request("OPTIONS", "sip:bob@example.com", headers=routes)
    assert request.headers.get_all("Route") == tuple(value for _, value in routes)


def test_build_request_moves_uri_headers_into_the_request() -> None:
    ua = AsyncUserAgent(**settings())
    uri = "sip:bob@example.com?Subject=hi%20there&Call-ID=evil&Via=x&Priority=urgent"
    request = ua.build_request("INVITE", uri, headers=[("Priority", "normal")])
    assert request.uri.to_wire() == "sip:bob@example.com"
    assert request.headers["Subject"] == "hi there"
    assert request.headers["Priority"] == "normal"  # explicit headers win
    assert request.call_id != "evil" and "Via" not in request.headers
    assert "?" not in request.headers["To"]


async def test_cancel_ringing_invite() -> None:
    async with pair() as (server, ua):
        ringing = asyncio.Event()

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            ringing.set()
            await asyncio.sleep(10)
            return Response.for_request(request, 200, to_tag=new_tag())

        call = asyncio.create_task(ua._invite(target(server)))
        await ringing.wait()
        call_id = next(iter(ua._pending_invites))
        cancel = await ua._cancel(ua._pending_invites[call_id])
        response = await call
    assert cancel.status_code == 200
    assert response.status_code == 487
    assert ua.dialogs == {}


async def test_handler_answering_after_cancel_is_ignored() -> None:
    async with pair() as (server, ua):
        ringing, cancelled, answered = asyncio.Event(), asyncio.Event(), asyncio.Event()

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            ringing.set()
            await cancelled.wait()
            answered.set()
            return Response.for_request(request, 200, to_tag=new_tag())

        call = asyncio.create_task(ua._invite(target(server)))
        await ringing.wait()
        await ua._cancel(next(iter(ua._pending_invites.values())))
        response = await call
        cancelled.set()
        await answered.wait()
        await asyncio.sleep(0.05)  # let the server process the late 200
    assert response.status_code == 487
    assert server.dialogs == {}  # the late 200 created no dialog


async def test_cancelling_the_invite_task_sends_cancel() -> None:
    async with pair() as (server, ua):
        ringing = asyncio.Event()

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            await server.provisional(request, Response.for_request(request, 180))
            ringing.set()
            await asyncio.sleep(10)
            return Response.for_request(request, 200, to_tag=new_tag())

        call = asyncio.create_task(ua._invite(target(server)))
        await ringing.wait()
        await asyncio.sleep(0.05)  # the 180 reaches the caller
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        (exchange,) = [
            e
            for e in server._server_exchanges.values()
            if e.tx.request.method == "INVITE"
        ]
        for _ in range(100):
            if exchange.tx.state != "proceeding":
                break
            await asyncio.sleep(0.01)
        assert exchange.tx.last_response.status_code == 487


class RawPeer:
    """A UDP socket that plays the callee by hand: it sends only what a test says."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.remote = None

    @property
    def uri(self) -> str:
        host, port = self.sock.getsockname()
        return f"sip:bob@{host}:{port}"

    async def receive(self) -> Request:
        data, self.remote = await asyncio.to_thread(self.sock.recvfrom, 65535)
        message = parse_message(data)
        assert isinstance(message, Request)
        return message

    async def receive_any(self) -> Request | Response:
        data, self.remote = await asyncio.to_thread(self.sock.recvfrom, 65535)
        message = parse_message(data)
        return message

    async def answer(self, request: Request, status: int, **options) -> None:
        response = Response.for_request(request, status, **options)
        await asyncio.to_thread(self.sock.sendto, response.to_bytes(), self.remote)


@contextlib.contextmanager
def raw_peer():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(3)
        yield RawPeer(sock)


async def test_cancel_waits_for_the_first_provisional() -> None:
    with raw_peer() as peer:
        async with AsyncUserAgent(**settings()) as ua:
            call = asyncio.create_task(ua._invite(peer.uri))
            invite = await peer.receive()
            call.cancel()  # nothing came back yet: no CANCEL may go out (§9.1)
            with pytest.raises(asyncio.CancelledError):
                await call
            await peer.answer(invite, 180, to_tag="callee")
            cancel = await peer.receive()
            assert cancel.method == "CANCEL"
            assert cancel.call_id == invite.call_id
            await peer.answer(cancel, 200)
            await peer.answer(invite, 487, to_tag="callee")
            assert (await peer.receive()).method == "ACK"


async def test_a_2xx_crossing_the_cancel_is_acked_and_ended() -> None:
    with raw_peer() as peer:
        async with AsyncUserAgent(**settings()) as ua:
            call = asyncio.create_task(ua._invite(peer.uri))
            invite = await peer.receive()
            await peer.answer(invite, 180, to_tag="callee")
            await asyncio.sleep(0.05)
            call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await call
            cancel = await peer.receive()
            assert cancel.method == "CANCEL"
            # The callee answered before it saw the CANCEL.
            await peer.answer(
                invite, 200, to_tag="callee", headers=[("Contact", f"<{peer.uri}>")]
            )
            await peer.answer(cancel, 200)
            ack = await peer.receive()
            bye = await peer.receive()
            await peer.answer(bye, 200)
            await asyncio.sleep(0.05)
            assert ua.dialogs == {}
    assert ack.method == "ACK" and bye.method == "BYE"
    assert bye.call_id == invite.call_id


async def test_invite_timer_c_cancels() -> None:
    async with pair() as (server, ua):

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            await asyncio.sleep(10)
            return Response.for_request(request, 200, to_tag=new_tag())

        response = await ua._invite(target(server), timeout=0.3)
    assert response.status_code == 487


async def test_timeout_when_nobody_answers() -> None:
    async with AsyncUserAgent(**settings(timeout=0.3)) as ua:
        silent = await asyncio.get_running_loop().create_datagram_endpoint(
            asyncio.DatagramProtocol, local_addr=("127.0.0.1", 0)
        )
        host, port = silent[0].get_extra_info("sockname")
        try:
            with pytest.raises(SipTimeoutError):
                await ua.options(f"sip:bob@{host}:{port}")
        finally:
            silent[0].close()


async def test_request_has_via_rport_and_contact() -> None:
    requests: list[Request] = []
    async with pair(event_hooks={"request": [requests.append]}) as (server, ua):
        await ua.request("SUBSCRIBE", target(server), headers={"Event": "x"})
    sent = requests[0]
    assert sent.via.has_parameter("rport")
    assert sent.via.branch and sent.via.branch.startswith("z9hG4bK")
    assert "Contact" in sent.headers
    assert sent.headers["User-Agent"].startswith("sipx/")


async def test_register_request_uri_drops_user() -> None:
    async with AsyncUserAgent(**settings()) as ua:
        request = ua.build_request("REGISTER", "sip:alice@pbx.example.com")
    assert request.uri.user is None
    assert request.to_address.uri.user == "alice"


async def test_required_extension_gets_420() -> None:
    async with pair() as (server, ua):
        response = await ua.request(
            "OPTIONS", target(server), headers={"Require": "foo, bar"}
        )
    assert response.status_code == 420
    assert response.headers["Unsupported"] == "foo, bar"


async def test_supported_option_tags_pass_require() -> None:
    async with (
        AsyncUserAgent(**settings(supported=frozenset({"foo"}))) as server,
        AsyncUserAgent(**settings()) as ua,
    ):
        response = await ua.request(
            "OPTIONS", target(server), headers={"Require": "foo"}
        )
    assert response.status_code == 200


def test_timers_are_validated() -> None:
    with pytest.raises(ValueError, match="t1 <= t2"):
        Settings(t1=5.0, t2=4.0)


async def test_t1_drives_the_transaction_timers() -> None:
    import socket
    import time

    # A bound socket that never answers: only Timer F (64*T1) ends the request.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as silent:
        silent.bind(("127.0.0.1", 0))
        host, port = silent.getsockname()
        fast = settings(t1=0.005, t2=0.02, timeout=30)
        async with AsyncUserAgent(**fast) as ua:
            start = time.monotonic()
            with pytest.raises(SipTimeoutError):
                await ua.options(f"sip:bob@{host}:{port}")
    assert time.monotonic() - start < 2  # 64 * 5 ms, not the 30 s timeout


@contextlib.asynccontextmanager
async def redirector(**options):
    """A server that sends bob to carol (q=0.5) or dave (q=0.9), and loops eve."""
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings(**options)) as ua,
    ):

        @server.on("MESSAGE")
        async def on_message(request: Request) -> Response:
            user = request.uri.user
            if user in ("carol", "dave"):
                return Response.for_request(request, 200, to_tag=new_tag())
            response = Response.for_request(request, 302, to_tag=new_tag())
            if user == "bob":
                contacts = f"<{target(server, 'carol')}>;q=0.5, <{target(server, 'dave')}>;q=0.9"
            else:
                contacts = f"<{target(server, user or '')}>"
            response.headers.add("Contact", contacts)
            return response

        yield server, ua


async def test_redirect_follows_the_best_contact() -> None:
    async with redirector(max_redirects=3) as (server, ua):
        response = await ua.message(target(server), "hi")
    assert response.status_code == 200
    assert [r.status_code for r in response.history] == [302]
    first, sent = response.history[0].request, response.request
    assert first is not None and sent is not None
    assert sent.uri.user == "dave"
    assert sent.call_id == first.call_id
    assert sent.headers["From"] == first.headers["From"]
    assert sent.cseq.number == first.cseq.number + 1
    assert sent.via.branch != first.via.branch


async def test_redirect_is_off_by_default_and_never_loops() -> None:
    async with redirector() as (server, ua):
        response = await ua.message(target(server), "hi")
    assert response.status_code == 302
    async with redirector(max_redirects=5) as (server, ua):
        response = await ua.message(target(server, "eve"), "hi")
    assert response.status_code == 302  # its only Contact was already tried
    assert response.history == []


def test_max_redirects_is_validated() -> None:
    with pytest.raises(ValueError, match="max_redirects"):
        Settings(max_redirects=-1)


async def test_outbound_proxy_receives_every_request() -> None:
    async with AsyncUserAgent(**settings()) as server:
        host, port = server.transport.local_address
        proxied = settings(outbound_proxy=f"sip:{host}:{port}")
        async with AsyncUserAgent(**proxied) as ua:
            # The Request-URI names a host that does not resolve.
            response = await ua.options("sip:bob@unreachable.invalid")
    assert response.status_code == 200


async def test_merged_request_gets_482() -> None:
    async with pair() as (server, ua):
        release = asyncio.Event()

        @server.on("MESSAGE")
        async def on_message(request: Request) -> Response:
            await release.wait()
            return Response.for_request(request, 200, to_tag=new_tag())

        request = ua.build_request("MESSAGE", target(server), body=b"hi")
        first = asyncio.create_task(ua.send(request))
        await asyncio.sleep(0.05)
        # The same request again with a new branch, as a forking proxy would.
        second = await ua.send(request)
        release.set()
        assert second.status_code == 482
        assert (await first).status_code == 200


async def test_info_packages() -> None:
    received: list[Request] = []
    async with (
        AsyncUserAgent(**settings(info_packages=frozenset({"foo"}))) as server,
        AsyncUserAgent(**settings()) as ua,
    ):

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            return Response.for_request(request, 200, to_tag=new_tag())

        @server.on("INFO")
        async def on_info(request: Request) -> Response:
            received.append(request)
            return Response.for_request(request, 200)

        call = await ua._invite(target(server))
        assert call.headers["Recv-Info"] == "foo"
        ok = await ua._info(call, "x", package="foo", content_type="text/plain")
        assert ok.status_code == 200
        bad = await ua._info(call, "x", package="bar", content_type="text/plain")
        assert bad.status_code == 469 and bad.headers["Recv-Info"] == "foo"
        legacy = await ua._info(
            call, "Signal=5\r\n", content_type="application/dtmf-relay"
        )
        assert legacy.status_code == 200
    assert [r.headers.get("Info-Package") for r in received] == ["foo", None]


async def test_malformed_request_gets_400() -> None:
    async with AsyncUserAgent(**settings()) as ua:
        with raw_peer() as peer:
            host, port = ua.transport.local_address
            branch = "z9hG4bK" + new_tag()
            data = (
                f"OPTIONS sip:alice@{host}:{port} SIP/2.0\r\n"
                f"Via: SIP/2.0/UDP 127.0.0.1:{peer.sock.getsockname()[1]};branch={branch}\r\n"
                "From: <sip:x@example.com>;tag=1\r\nTo: <sip:alice@example.com>\r\n"
                "Call-ID: bad1\r\nCSeq: 1 INVITE\r\nMax-Forwards: 70\r\n\r\n"
            ).encode()
            await asyncio.to_thread(peer.sock.sendto, data, (host, port))
            raw, _ = await asyncio.to_thread(peer.sock.recvfrom, 65535)
    response = parse_message(raw)
    assert isinstance(response, Response)
    assert response.status_code == 400
    assert response.reason == "CSeq method does not match the request method"


def test_unknown_transport_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown transport"):
        AsyncUserAgent(**settings("carrier-pigeon"))


def test_constructor_takes_aor_auth_tuple_and_settings_fields() -> None:
    from dataclasses import fields

    from sipx.settings import Options

    ua = AsyncUserAgent("sip:1001@pbx.example.com", auth=("1001", "pw"), timeout=7)
    assert ua.settings.aor == "sip:1001@pbx.example.com"
    assert ua.settings.timeout == 7
    assert isinstance(ua.auth, AuthDigest) and ua.auth.username == "1001"
    # Every Settings field but aor is a keyword argument, and nothing else.
    assert set(Options.__annotations__) == {f.name for f in fields(Settings)} - {"aor"}
    with pytest.raises(TypeError):
        AsyncUserAgent(settings=Settings())  # type: ignore[call-arg]


async def test_spawn_keeps_tasks_until_the_agent_closes() -> None:
    done = asyncio.Event()

    async def work() -> None:
        done.set()
        await asyncio.sleep(60)

    async with AsyncUserAgent(local_address=("127.0.0.1", 0)) as ua:
        task = ua.spawn(work())
        await done.wait()
    assert task.cancelled()


def raw_options(ua: AsyncUserAgent, peer: RawPeer, branch: str, sender: str) -> bytes:
    host, port = peer.sock.getsockname()
    return (
        f"OPTIONS {target(ua)} SIP/2.0\r\n"
        f"Via: SIP/2.0/UDP {host}:{port};branch=z9hG4bK-{branch}\r\n"
        "Max-Forwards: 70\r\n"
        f"From: {sender}\r\nTo: <{target(ua)}>\r\n"
        f"Call-ID: {branch}\r\nCSeq: 1 OPTIONS\r\nContent-Length: 0\r\n\r\n"
    ).encode()


async def test_every_request_gets_a_final_response_and_is_forgotten() -> None:
    with raw_peer() as peer:
        async with AsyncUserAgent(**settings(), t1=0.01) as ua:

            @ua.on("OPTIONS")
            async def on_options(request: Request) -> Response:
                raise RuntimeError("handler bug")

            # A From the views cannot parse is 400; a handler bug is 500.
            for branch, sender, status in [
                ("bad", "<sip:a@b", 400),
                ("bug", "<sip:a@b>;tag=1", 500),
            ]:
                packet = raw_options(ua, peer, branch, sender)
                await asyncio.to_thread(
                    peer.sock.sendto, packet, ua.transport.local_address
                )
                data, _ = await asyncio.to_thread(peer.sock.recvfrom, 65535)
                response = parse_message(data)
                assert isinstance(response, Response)
                assert response.status_code == status
            for _ in range(100):  # Timer J is 64*T1 on UDP
                if not ua._server_exchanges:
                    break
                await asyncio.sleep(0.02)
            assert not ua._server_exchanges


async def test_a_request_that_cannot_be_sent_is_not_kept() -> None:
    def refuse(request: Request) -> None:
        raise TransportError("refused by a hook")

    async with pair(event_hooks={"request": [refuse]}) as (server, ua):
        with pytest.raises(TransportError):
            await ua._invite(target(server))
        assert not ua._client_exchanges
        assert not ua._pending_invites


async def test_a_second_fork_2xx_gets_its_own_ack_and_a_bye() -> None:
    with raw_peer() as peer:
        async with AsyncUserAgent(**settings()) as ua:
            call = asyncio.create_task(ua._invite(peer.uri))
            invite = await peer.receive()
            contact = [("Contact", f"<{peer.uri}>")]
            await peer.answer(invite, 200, to_tag="first", headers=contact)
            assert (await call).to_tag == "first"
            ack = await peer.receive()
            assert (ack.method, ack.to_tag) == ("ACK", "first")
            await peer.answer(invite, 200, to_tag="second", headers=contact)
            ack, bye = await peer.receive(), await peer.receive()
            assert (ack.method, ack.to_tag) == ("ACK", "second")
            assert (bye.method, bye.to_tag) == ("BYE", "second")
            await peer.answer(bye, 200)
            await peer.answer(invite, 200, to_tag="first", headers=contact)
            ack = await peer.receive()  # the first ACK, re-sent
            assert (ack.method, ack.to_tag) == ("ACK", "first")


async def test_a_2xx_never_acked_ends_with_a_bye() -> None:
    with raw_peer() as peer:
        async with AsyncUserAgent(**settings(), t1=0.01) as ua:

            @ua.on("INVITE")
            async def on_invite(request: Request) -> Response:
                return Response.for_request(request, 200, to_tag=new_tag())

            invite = raw_options(ua, peer, "noack", "<sip:a@b>;tag=1")
            invite = invite.replace(b"OPTIONS", b"INVITE").replace(
                b"Content-Length", f"Contact: <{peer.uri}>\r\nContent-Length".encode()
            )
            await asyncio.to_thread(
                peer.sock.sendto, invite, ua.transport.local_address
            )
            while not isinstance(message := await peer.receive_any(), Request):
                assert message.status_code in (100, 200)  # and retransmissions
            assert message.method == "BYE"
            assert not ua.dialogs
