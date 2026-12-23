"""Issue 25: a request sent again inside a dialog takes the dialog's next CSeq."""

import asyncio

import pytest

from sipx import AsyncUserAgent, AuthDigest, Request, Response, new_tag
from sipx.core.auth import DigestServer
from sipx.core.dialog import Dialog


def settings(**extra) -> dict:
    return dict(
        local_address=("127.0.0.1", 0),
        aor="sip:alice@example.com",
        **extra,
    )


def target(ua: AsyncUserAgent) -> str:
    host, port = ua.transport.local_address
    return f"sip:bob@{host}:{port}"


def challenge_once(server: AsyncUserAgent, method: str) -> list[Request]:
    """Answer the first ``method`` with 401 and the rest with 200."""
    seen: list[Request] = []
    digest = DigestServer("example.com", lambda user, realm: "pw")

    @server.on(method)
    async def handler(request: Request) -> Response:
        seen.append(request)
        if len(seen) == 1:
            now = asyncio.get_running_loop().time()
            return digest.challenge_response(request, now)
        return Response.for_request(request, 200)

    return seen


async def answer_invites(server: AsyncUserAgent) -> None:
    @server.on("INVITE")
    async def on_invite(request: Request) -> Response:
        return Response.for_request(request, 200, to_tag=new_tag())


@pytest.mark.parametrize("method", ["INFO", "UPDATE"])
async def test_the_next_request_after_a_challenged_one(method: str) -> None:
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings(), auth=AuthDigest("alice", "pw")) as ua,
    ):
        await answer_invites(server)
        seen = challenge_once(server, method)
        response = await ua._invite(target(server))
        await asyncio.sleep(0.05)  # let the ACK arrive
        send = ua._info if method == "INFO" else ua._update
        assert (await send(response)).status_code == 200
        assert (await send(response)).status_code == 200
        numbers = [request.cseq.number for request in seen]
        assert numbers == sorted(set(numbers)) and len(numbers) == 3
        assert (await ua._bye(response)).status_code == 200


async def test_a_challenged_reinvite_is_acked_with_its_own_cseq() -> None:
    acks: list[int] = []
    digest = DigestServer("example.com", lambda user, realm: "pw")
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings(), auth=AuthDigest("alice", "pw")) as ua,
    ):
        invites: list[Request] = []

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            invites.append(request)
            if len(invites) == 2:
                now = asyncio.get_running_loop().time()
                return digest.challenge_response(request, now)
            tag = None if request.to_tag else new_tag()
            return Response.for_request(request, 200, to_tag=tag)

        response = await ua._invite(target(server))
        await asyncio.sleep(0.05)
        server.event_hooks["incoming_request"].append(
            lambda r: acks.append(r.cseq.number) if r.method == "ACK" else None
        )
        assert (await ua._reinvite(response)).status_code == 200
        await asyncio.sleep(0.05)
        assert acks[-1] == invites[-1].cseq.number
        assert (await ua._info(response)).status_code == 501  # not 500: in order


async def test_a_crossing_reinvite_does_not_renumber_our_ack() -> None:
    acks: list[int] = []
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings()) as ua,
    ):
        crossed: list[int] = []

        @server.on("INVITE")
        async def on_invite(request: Request) -> Response:
            if request.to_tag is None:
                return Response.for_request(request, 200, to_tag=new_tag())
            (dialog,) = server.dialogs.values()
            theirs = await server.send(dialog.create_request("INVITE"))
            crossed.append(theirs.status_code)
            return Response.for_request(request, 200)

        response = await ua._invite(target(server))
        await asyncio.sleep(0.05)
        server.event_hooks["incoming_request"].append(
            lambda r: acks.append(r.cseq.number) if r.method == "ACK" else None
        )
        assert (await ua._reinvite(response)).status_code == 200
        await asyncio.sleep(0.05)
        assert crossed == [491]
        assert acks == [2]


async def test_requests_sent_while_a_challenge_is_out_keep_apart() -> None:
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings(), auth=AuthDigest("alice", "pw")) as ua,
    ):
        await answer_invites(server)
        response = await ua._invite(target(server))
        await asyncio.sleep(0.05)
        updates: list[int] = []

        @server.on("UPDATE")
        async def on_update(request: Request) -> int:
            updates.append(request.cseq.number)
            return 200

        digest = DigestServer("example.com", lambda user, realm: "pw")
        infos: list[int] = []

        @server.on("INFO")
        async def on_info(request: Request) -> Response:
            infos.append(request.cseq.number)
            if len(infos) > 1:
                return Response.for_request(request, 200)
            # The peer sends another request before it sees the challenge.
            await ua._update(response)
            return digest.challenge_response(request, asyncio.get_running_loop().time())

        assert (await ua._info(response)).status_code == 200
        assert infos[0] < updates[0] < infos[1]


async def test_a_challenged_resubscribe() -> None:
    subscribes: list[Request] = []
    digest = DigestServer("example.com", lambda user, realm: "pw")
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings(), auth=AuthDigest("alice", "pw")) as ua,
    ):
        host, port = server.transport.local_address
        contact = ("Contact", f"<sip:bob@{host}:{port}>")

        @server.on("SUBSCRIBE")
        async def on_subscribe(request: Request) -> Response:
            subscribes.append(request)
            if len(subscribes) == 2:
                now = asyncio.get_running_loop().time()
                return digest.challenge_response(request, now)
            tag = None if request.to_tag else new_tag()
            response = Response.for_request(
                request, 200, to_tag=tag, headers=[contact, ("Expires", "60")]
            )
            if tag is not None:
                dialog = Dialog.from_uas(request, response)
                server.dialogs[dialog.id] = dialog
            return response

        subscription = await ua.subscribe(target(server), "presence", expires=60)
        assert (await subscription._resubscribe(60)).status_code == 200
        assert (await subscription._resubscribe(60)).status_code == 200
        numbers = [request.cseq.number for request in subscribes]
        assert numbers == [1, 2, 3, 4]


async def test_a_redirected_request_in_a_dialog() -> None:
    seen: list[Request] = []
    async with (
        AsyncUserAgent(**settings()) as server,
        AsyncUserAgent(**settings(max_redirects=1)) as ua,
    ):
        await answer_invites(server)

        @server.on("INFO")
        async def on_info(request: Request) -> Response:
            seen.append(request)
            if len(seen) > 1:
                return Response.for_request(request, 200)
            elsewhere = target(server).replace("bob", "carol")
            return Response.for_request(
                request, 302, headers=[("Contact", f"<{elsewhere}>")]
            )

        response = await ua._invite(target(server))
        await asyncio.sleep(0.05)
        assert (await ua._info(response)).status_code == 200
        assert (await ua._info(response)).status_code == 200
