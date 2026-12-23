from sipx import AsyncUserAgent, Request, Response, new_tag
from sipx.core.ext.identity import ANONYMOUS, privacy


async def test_anonymous_invite() -> None:
    seen: list[Request] = []
    settings = {"local_address": ("127.0.0.1", 0), "aor": "sip:a@example.com"}
    async with (
        AsyncUserAgent(**settings) as server,
        AsyncUserAgent(**settings) as ua,
    ):

        @server.on("INVITE")
        async def on_invite(invite: Request) -> Response:
            seen.append(invite)
            return Response.for_request(invite, 486, to_tag=new_tag())

        host, port = server.transport.local_address
        await ua._invite(
            f"sip:bob@{host}:{port}",
            headers=[("From", ANONYMOUS), ("Privacy", "id")],
        )
    sender = seen[0].from_address
    assert sender.uri.host == "anonymous.invalid"
    assert sender.tag and privacy(seen[0]) == {"id"}
