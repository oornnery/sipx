"""sipx.redact, and what the event hooks see."""

import asyncio

import pytest

from sipx import AsyncUserAgent, IncomingCall, Request, Response, new_tag, redact
from sipx.core.auth import DigestServer
from sipx.core.message import parse_message

LOCAL = ("127.0.0.1", 0)


async def test_redacts_a_register_and_its_401_seen_by_hooks() -> None:
    digest = DigestServer("example.com", lambda user, realm: "s3cret")
    seen: list[str] = []
    secrets: list[str] = []

    def trace(message: Request | Response) -> None:
        for name in ("Authorization", "WWW-Authenticate"):
            if value := message.headers.get(name):
                secrets.extend(value.split('"')[1::2])
        seen.append(redact(message))

    hooks = {"request": [trace], "response": [trace]}
    async with (
        AsyncUserAgent(local_address=LOCAL) as server,
        AsyncUserAgent(
            "sip:alice@example.com",
            auth=("alice", "s3cret"),
            local_address=LOCAL,
            event_hooks=hooks,
        ) as ua,
    ):

        @server.on("REGISTER")
        async def on_register(request: Request) -> Response:
            now = asyncio.get_running_loop().time()
            if digest.verify(request, now) is None:
                return digest.challenge_response(request, now)
            return Response.for_request(request, 200, to_tag=new_tag())

        host, port = server.transport.local_address
        response = await ua.request("REGISTER", f"sip:{host}:{port}")
        challenge = redact(response.history[0])
        sent = response.request
    assert sent is not None
    register = redact(sent.to_bytes())
    assert register.startswith("REGISTER sip:")
    assert 'username="alice"' in register and 'realm="example.com"' in register
    assert "response=***" in register and "cnonce=***" in register
    assert "nonce=***" in challenge and "SIP/2.0 401" in challenge
    credentials = parse_message(sent.to_bytes()).headers["Authorization"]
    for name in ("response", "nonce", "cnonce"):
        value = credentials.split(f'{name}="')[1].split('"')[0]
        assert value not in "".join(seen)


def test_redact_folded_headers_other_schemes_and_bodies() -> None:
    raw = (
        b"MESSAGE sip:bob@example.com SIP/2.0\r\n"
        b"AUTHORIZATION: Digest username=a,\r\n nonce=abc, response = def\r\n"
        b"Proxy-Authorization: Basic dXNlcjpwYXNz\r\n"
        b"c: application/octet-stream\r\n\r\n\x00\x01\x02"
    )
    text = redact(raw)
    assert "abc" not in text and "def" not in text and "dXNl" not in text
    assert text.endswith("\r\n\r\n<3 bytes>")
    sdp = b"INVITE sip:b@x SIP/2.0\r\nContent-Type: application/sdp\r\n\r\nv=0\r\n"
    assert redact(sdp).endswith("\r\n\r\nv=0\r\n")


@pytest.mark.parametrize(
    "line",
    [
        "From: <sip:alice:SECRET@h>;tag=1",
        "Authorization: Basic\tSECRET=",
        'Authorization: Digest username="opaque=", response="SECRET"',
        'WWW-Authenticate: Digest realm="r nonce=", nonce="SECRET"',
        'Authorization: Digest nonce="a\\"SECRET"',
        'Authorization: Digest auts="SECRET", ck="SECRET", ik=SECRET',
        'WWW-Authenticate: Digest realm="r", nonce="n", Bearer SECRET',
        'Authentication-Info: nextnonce="SECRET", rspauth="SECRET"',
        "Refer-To: <sip:c@h?Authorization=Digest%20SECRET>",
    ],
)
def test_redact_leaves_no_secret(line: str) -> None:
    for newline in ("\r\n", "\n"):
        raw = newline.join(["OPTIONS sip:b:SECRET@h SIP/2.0", line, "", ""])
        assert "SECRET" not in redact(raw.encode())


async def test_hooks_see_the_487_of_a_cancelled_call_once() -> None:
    sent: list[int] = []
    ringing = asyncio.Event()

    def trace(response: Response) -> None:
        sent.append(response.status_code)
        if response.status_code == 487:
            raise RuntimeError("a broken hook")

    hooks = {"outgoing_response": [trace]}
    async with (
        AsyncUserAgent(local_address=LOCAL, event_hooks=hooks) as callee,
        AsyncUserAgent(local_address=LOCAL) as caller,
    ):

        @callee.on_call
        async def incoming(call: IncomingCall) -> None:
            await call.ring()
            ringing.set()
            await call.wait_cancelled()

        host, port = callee.transport.local_address
        placing = asyncio.create_task(caller.call(f"sip:bob@{host}:{port}", b"v=0\r\n"))
        await asyncio.wait_for(ringing.wait(), 2)
        await asyncio.sleep(0.05)
        placing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await placing
        await asyncio.sleep(0.05)  # under T1: no retransmission can hide a miss
        [tx] = [e.tx for e in callee._server_exchanges.values() if e.tx.is_invite]
        assert tx.state == "confirmed"  # the 487 went out and its ACK came back
    assert sent.count(487) == 1
    assert sent.count(200) == 1  # the CANCEL's own answer


@pytest.mark.parametrize("branch", ["z9hG4bKack", "z9hG4bKinv"])
async def test_hooks_see_a_retransmitted_ack_once(branch: str) -> None:
    requests: list[str] = []

    class Caller(asyncio.DatagramProtocol):
        def connection_made(self, transport) -> None:
            self.transport = transport

        def datagram_received(self, data: bytes, addr) -> None:
            response = parse_message(data)
            assert isinstance(response, Response)
            if response.status_code == 200:
                ack = (
                    "ACK sip:bob@127.0.0.1 SIP/2.0\r\n"
                    f"Via: SIP/2.0/UDP 127.0.0.1:{self.port};branch={branch}\r\n"
                    f"From: {response.headers['From']}\r\n"
                    f"To: {response.headers['To']}\r\n"
                    "Call-ID: twice\r\nCSeq: 1 ACK\r\nMax-Forwards: 70\r\n"
                    "Content-Length: 0\r\n\r\n"
                )
                self.transport.sendto(ack.encode(), addr)
                self.transport.sendto(ack.encode(), addr)

        @property
        def port(self) -> int:
            return self.transport.get_extra_info("sockname")[1]

    loop = asyncio.get_running_loop()
    transport, caller = await loop.create_datagram_endpoint(Caller, local_addr=LOCAL)
    try:
        hooks = {"incoming_request": [lambda request: requests.append(request.method)]}
        async with AsyncUserAgent(local_address=LOCAL, event_hooks=hooks) as server:

            @server.on("INVITE")
            async def on_invite(request: Request) -> Response:
                return Response.for_request(request, 200, to_tag=new_tag())

            invite = (
                "INVITE sip:bob@127.0.0.1 SIP/2.0\r\n"
                f"Via: SIP/2.0/UDP 127.0.0.1:{caller.port};branch=z9hG4bKinv\r\n"
                "From: <sip:a@127.0.0.1>;tag=a\r\nTo: <sip:bob@127.0.0.1>\r\n"
                "Call-ID: twice\r\nCSeq: 1 INVITE\r\nMax-Forwards: 70\r\n"
                f"Contact: <sip:a@127.0.0.1:{caller.port}>\r\n"
                "Content-Length: 0\r\n\r\n"
            )
            transport.sendto(invite.encode(), server.transport.local_address)
            await asyncio.sleep(0.2)
    finally:
        transport.close()
    assert requests == ["INVITE", "ACK"]
