"""Several accounts in one process, and a trunk that never registers."""

import asyncio

from sipx import AsyncUserAgent, IncomingCall, NameAddress, Request, Response, new_tag
from sipx.core.auth import DigestServer

LOCAL = ("127.0.0.1", 0)
PASSWORDS = {"alice": "a-secret", "bob": "b-secret"}


def account(user: str) -> AsyncUserAgent:
    return AsyncUserAgent(
        f"sip:{user}@example.com",
        auth=(user, PASSWORDS[user]),
        local_address=LOCAL,
    )


def address(ua: AsyncUserAgent, user: str = "peer") -> str:
    host, port = ua.transport.local_address
    return f"sip:{user}@{host}:{port}"


async def test_two_accounts_in_one_process_are_independent() -> None:
    digest = DigestServer("example.com", lambda user, realm: PASSWORDS.get(user))
    bindings: dict[str, str] = {}
    called: list[tuple[str, str]] = []

    def answering(name: str):
        async def incoming(call: IncomingCall) -> None:
            called.append((name, call.callee.uri.user or ""))
            await call.reject(486)

        return incoming

    async with AsyncUserAgent(local_address=LOCAL) as registrar:

        @registrar.on("REGISTER")
        async def on_register(request: Request) -> Response:
            now = asyncio.get_running_loop().time()
            user = digest.verify(request, now)
            if user is None:
                return digest.challenge_response(request, now)
            assert user == request.to_address.uri.user
            contact = NameAddress.parse(request.headers["Contact"])
            if request.headers["Expires"] == "0":
                del bindings[user]
            else:
                bindings[user] = str(contact.uri)
            return Response.for_request(request, 200, to_tag=new_tag())

        async with account("alice") as alice, account("bob") as bob:
            alice.on_call(answering("alice"))
            bob.on_call(answering("bob"))
            server = address(registrar)
            first = await alice.register(server)
            second = await bob.register(server)
            assert set(bindings) == {"alice", "bob"}
            assert bindings["alice"] != bindings["bob"]
            for user in ("alice", "bob"):
                response = await registrar._invite(bindings[user])
                assert response.status_code == 486
            await first.close()
            await alice.aclose()
            assert set(bindings) == {"bob"}
            assert second.active and not bob.is_closed
            assert (await registrar._invite(bindings["bob"])).status_code == 486

    assert called == [("alice", "alice"), ("bob", "bob"), ("bob", "bob")]


async def test_trunk_calls_and_requests_without_register() -> None:
    registers: list[Request] = []
    async with (
        AsyncUserAgent(local_address=LOCAL) as trunk,
        AsyncUserAgent("sip:pbx@example.com", local_address=LOCAL) as ua,
    ):
        trunk.on("REGISTER")(registers.append)

        @trunk.on("MESSAGE")
        async def on_message(request: Request) -> int:
            return 202

        @ua.on("MESSAGE")
        async def incoming_message(request: Request) -> int:
            return 200

        for side in (trunk, ua):

            @side.on_call
            async def incoming(call: IncomingCall) -> None:
                await (await call.answer()).wait()

        async with ua.call(address(trunk, "1001")) as outbound:
            assert outbound.response.status_code == 200
        async with trunk.call(address(ua, "pbx")) as inbound:
            assert inbound.response.status_code == 200
        assert (await ua.message(address(trunk), "out")).status_code == 202
        assert (await trunk.message(address(ua), "in")).status_code == 200
    assert registers == []
