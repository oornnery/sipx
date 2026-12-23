import asyncio

import pytest

from sipx import AsyncUserAgent, Call, IncomingCall, Request, Response, TransportError
from sipx.core.message import new_tag
from sipx.core.message.headers import Via
from sipx.core.message.uri import NameAddress
from sipx.transport import create_transport


@pytest.fixture
def server(certificates) -> AsyncUserAgent:
    return AsyncUserAgent(
        "sip:pbx@localhost",
        transport="tls",
        local_address=("127.0.0.1", 0),
        tls_cert=certificates.cert,
        tls_key=certificates.key,
    )


def client(certificates, aor: str = "sip:alice@localhost", **options) -> AsyncUserAgent:
    return AsyncUserAgent(aor, transport="tls", tls_ca=certificates.ca, **options)


@pytest.mark.parametrize("scheme", ["sip", "sips"])
async def test_a_call_both_ways_over_one_connection(
    certificates, server, scheme: str
) -> None:
    """The callee's Contact is an address the certificate does not hold."""
    invites: list[Request] = []
    answered: list[Call] = []
    async with server, client(certificates, f"{scheme}:alice@localhost") as ua:

        @server.on_call
        async def incoming(call: IncomingCall) -> None:
            invites.append(call.request)
            async with call.answer() as active:
                answered.append(active)
                await active.wait()

        port = server.transport.local_address[1]
        async with (
            asyncio.timeout(10),
            ua.call(f"{scheme}:bob@localhost:{port}") as call,
        ):
            assert call.dialog.secure is (scheme == "sips")
            theirs = NameAddress.parse(call.response.headers["Contact"]).uri
            ours = NameAddress.parse(invites[0].headers["Contact"]).uri
            # The server reaches the caller, which does not listen, by it.
            await answered[0].bye()
            assert (await call.wait()).ended_by == "remote"
        for uri in (theirs, ours):
            assert (uri.scheme, uri.host) == (scheme, "127.0.0.1")
            assert uri.get_parameter("transport") == (
                None if scheme == "sips" else "tls"
            )
        assert theirs.port == port
        assert ours.port == invites[0].via.port
        assert invites[0].via.transport == "TLS"


async def test_register_retry_keeps_the_connection_in_the_contact(
    certificates, server
) -> None:
    seen: list[Request] = []
    async with server, client(certificates, auth=("alice", "secret")) as ua:

        @server.on("REGISTER")
        async def register(request: Request) -> Response:
            seen.append(request)
            challenge = [("WWW-Authenticate", 'Digest realm="r", nonce="n"')]
            status, headers = (200, []) if len(seen) > 1 else (401, challenge)
            return Response.for_request(
                request, status, to_tag=new_tag(), headers=headers
            )

        port = server.transport.local_address[1]
        response = await ua.request("REGISTER", f"sip:localhost:{port}")
    assert response.status_code == 200
    for request in seen:
        contact = NameAddress.parse(request.headers["Contact"]).uri
        assert contact.port == request.via.port


@pytest.mark.parametrize(
    ("uri", "options", "expected"),
    [
        ("sip:bob@PBX.example", {}, ("pbx.example", 5061)),
        ("sips:bob@pbx.example:5071", {}, ("pbx.example", 5071)),
        ("sips:bob@pbx.example;transport=tcp", {}, ("pbx.example", 5061)),
        (
            "sips:bob@pbx.example",
            {"outbound_proxy": "sip:p.example"},
            ("p.example", 5061),
        ),
        ("sip:bob@pbx.example;transport=tcp", {}, None),
        ("sip:bob@pbx.example;maddr=192.0.2.1", {}, None),
    ],
)
async def test_the_destination_keeps_the_name(
    uri: str, options: dict, expected: tuple[str, int] | None
) -> None:
    ua = AsyncUserAgent("sip:alice@example.com", transport="tls", **options)
    request = ua.build_request("OPTIONS", uri)
    if expected is None:
        with pytest.raises(TransportError):
            await ua._destination(request)
    else:
        assert await ua._destination(request) == expected


@pytest.mark.parametrize(
    ("asked", "contact", "followed"),
    [
        ("sips:bob@a.example", "sip:bob@b.example;transport=tls", False),
        ("sips:bob@a.example", "sips:bob@b.example", True),
        ("sip:bob@a.example", "sips:bob@b.example", True),
    ],
)
def test_a_redirect_does_not_leave_sips(
    asked: str, contact: str, followed: bool
) -> None:
    ua = AsyncUserAgent("sip:alice@example.com", transport="tls", max_redirects=1)
    request = ua.build_request("OPTIONS", asked)
    response = Response.for_request(
        request, 302, to_tag="x", headers=[("Contact", f"<{contact}>")]
    )
    assert (ua._redirect_target(response, [request.uri]) is not None) is followed


@pytest.mark.parametrize(
    "options",
    [
        {"tls_ca": "ca.pem"},  # would go out in the clear
        {"transport": "tls", "tls_key": "key.pem"},
        {"transport": "tls", "local_address": ("0.0.0.0", 5061)},
    ],
)
def test_tls_settings_are_checked(options: dict) -> None:
    with pytest.raises(ValueError, match="tls"):
        AsyncUserAgent("sip:alice@example.com", **options)


async def test_nothing_new_is_sent_to_a_peer_that_only_connected(
    certificates, server
) -> None:
    seen: list[Request] = []
    async with server, client(certificates) as ua:

        @server.on("MESSAGE")
        async def received(request: Request) -> int:
            seen.append(request)
            return 200

        port = server.transport.local_address[1]
        await ua.message(f"sip:bob@localhost:{port}", "hello")
        with pytest.raises(TransportError, match="not verified"):
            await server.message(f"sips:boss@127.0.0.1:{seen[0].via.port}", "secret")


@pytest.mark.parametrize("transport", ["tcp", "tls"])
async def test_the_binding_follows_the_connection(certificates, transport: str) -> None:
    """The registrar grants by the Contact, drops the connection, and is told."""
    seen: list[Request] = []
    files = {"tls_cert": certificates.cert, "tls_key": certificates.key}
    trust = {"tls_ca": certificates.ca}
    registrar = AsyncUserAgent(
        transport=transport,
        local_address=("127.0.0.1", 0),
        **(files if transport == "tls" else {}),
    )
    agent = AsyncUserAgent(
        "sip:alice@localhost",
        transport=transport,
        local_address=None,
        **(trust if transport == "tls" else {}),
    )
    async with registrar, agent:

        @registrar.on("REGISTER")
        async def register(request: Request) -> Response:
            seen.append(request)
            contact = f"{request.headers['Contact']};expires=120"
            return Response.for_request(
                request, 200, to_tag=new_tag(), headers=[("Contact", contact)]
            )

        port = registrar.transport.local_address[1]
        uri = f"sip:localhost:{port}"
        async with (
            asyncio.timeout(10),
            agent.register(uri, keepalive=0.05) as registration,
        ):
            assert registration.expires == 120
            for writer in list(registrar.transport._writers.values()):
                writer.close()
            while len(seen) < 2:  # noqa: ASYNC110
                await asyncio.sleep(0.02)
        ports = [
            NameAddress.parse(request.headers["Contact"]).uri.port for request in seen
        ]
        assert ports[1] != ports[0]
        assert ports == [request.via.port for request in seen]


@pytest.mark.parametrize(
    "contact", ["<sip:desk@192.0.2.9>", "<mailto:a@b.example>", "<tel:+1555>"]
)
async def test_a_contact_of_the_caller_is_left_alone(
    certificates, server, contact: str
) -> None:
    seen: list[Request] = []
    async with server, client(certificates) as ua:

        @server.on("REGISTER")
        async def register(request: Request) -> int:
            seen.append(request)
            return 200

        uri = f"sip:localhost:{server.transport.local_address[1]}"
        await ua.request("REGISTER", uri, headers={"Contact": contact})
    assert seen[0].headers["Contact"] == contact


async def test_a_response_names_the_connection_it_goes_over(
    certificates, server, monkeypatch
) -> None:
    """Without rport the client never learned an address of its own."""
    seen: list[Request] = []
    async with server, client(certificates, rport=False) as ua:

        @server.on("OPTIONS")
        async def options(request: Request) -> int:
            seen.append(request)
            return 200

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            async with call.answer() as active:
                await active.wait()

        await ua.options(f"sip:pbx@localhost:{server.transport.local_address[1]}")
        connection = (seen[0].via.host, seen[0].via.port)

        async def destination(request: Request) -> tuple[str, int | None]:
            return connection

        monkeypatch.setattr(server, "_destination", destination)
        async with asyncio.timeout(10), server.call("sip:alice@localhost") as call:
            contact = NameAddress.parse(call.response.headers["Contact"]).uri
        assert (contact.host, contact.port) == connection


def test_tls_files_need_tls() -> None:
    with pytest.raises(ValueError, match="tls"):
        create_transport("udp", tls_ca="ca.crt")


async def test_a_redirected_request_names_its_new_connection() -> None:
    options = {"transport": "tcp", "local_address": ("127.0.0.1", 0)}
    seen: list[Request] = []
    async with (
        AsyncUserAgent(**options) as first,
        AsyncUserAgent(**options) as second,
        AsyncUserAgent(
            "sip:alice@localhost", transport="tcp", local_address=None, max_redirects=1
        ) as ua,
    ):
        host, port = second.transport.local_address

        @first.on("REGISTER")
        async def moved(request: Request) -> Response:
            seen.append(request)
            contact = f"<sip:{host}:{port};transport=tcp>"
            return Response.for_request(
                request, 302, to_tag=new_tag(), headers=[("Contact", contact)]
            )

        @second.on("REGISTER")
        async def register(request: Request) -> int:
            seen.append(request)
            return 200

        host, port_of_first = first.transport.local_address
        await ua.request("REGISTER", f"sip:{host}:{port_of_first};transport=tcp")
    ports = [NameAddress.parse(r.headers["Contact"]).uri.port for r in seen]
    assert len(set(ports)) == 2
    assert ports == [request.via.port for request in seen]


async def test_the_contact_has_the_address_the_server_saw() -> None:
    """Behind a NAT, once an answer told it (RFC 3581)."""
    seen: list[Request] = []
    async with (
        AsyncUserAgent(transport="tcp", local_address=("127.0.0.1", 0)) as server,
        AsyncUserAgent(
            "sip:alice@localhost", transport="tcp", local_address=None
        ) as ua,
    ):

        @server.on("REGISTER")
        async def register(request: Request) -> int:
            seen.append(request)
            return 200

        host, port = server.transport.local_address
        uri = f"sip:{host}:{port};transport=tcp"
        await ua.request("REGISTER", uri)
        via = seen[0].via
        answered = "received=203.0.113.7;rport=40000"
        ua._learn(Via.parse(f"SIP/2.0/TCP {via.host}:{via.port};{answered}"))
        await ua.request("REGISTER", uri)
    contact = NameAddress.parse(seen[1].headers["Contact"]).uri
    assert (contact.host, contact.port) == ("203.0.113.7", 40000)
