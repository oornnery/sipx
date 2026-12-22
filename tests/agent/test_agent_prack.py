import asyncio

from sipx import AsyncUserAgent, Request, Response, new_tag
from sipx.core.message import option_tags, parse_message


class FakeUas(asyncio.DatagramProtocol):
    """Answers INVITE with a reliable 183 (sent twice), then 200 after PRACK."""

    def __init__(self) -> None:
        self.requests: list[Request] = []

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        request = parse_message(data)
        assert isinstance(request, Request)
        self.requests.append(request)
        contact = [("Contact", f"<sip:bob@127.0.0.1:{self.port}>")]
        if request.method == "INVITE":
            self.invite = request
            self.tag = new_tag()
            ringing = Response.for_request(
                request,
                183,
                to_tag=self.tag,
                headers=[*contact, ("Require", "100rel"), ("RSeq", "1")],
            )
            self.transport.sendto(ringing.to_bytes(), addr)
            self.transport.sendto(ringing.to_bytes(), addr)
        elif request.method in ("PRACK", "BYE"):
            ok = Response.for_request(request, 200)
            self.transport.sendto(ok.to_bytes(), addr)
            if request.method == "PRACK":
                final = Response.for_request(
                    self.invite, 200, to_tag=self.tag, headers=contact
                )
                self.transport.sendto(final.to_bytes(), addr)

    @property
    def port(self) -> int:
        return self.transport.get_extra_info("sockname")[1]


async def test_client_pracks_reliable_provisional() -> None:
    loop = asyncio.get_running_loop()
    transport, uas = await loop.create_datagram_endpoint(
        FakeUas, local_addr=("127.0.0.1", 0)
    )
    try:
        async with AsyncUserAgent(local_address=("127.0.0.1", 0)) as ua:
            response = await ua._invite(f"sip:bob@127.0.0.1:{uas.port}", timeout=5)
            assert response.status_code == 200
            assert [r.status_code for r in response.history] == [183, 183]
            await ua._bye(response)
            await asyncio.sleep(0.05)
    finally:
        transport.close()
    methods = [(r.method, r.cseq.number) for r in uas.requests]
    assert methods == [("INVITE", 1), ("PRACK", 2), ("ACK", 1), ("BYE", 3)]
    assert "100rel" in option_tags(uas.requests[0], "Supported")
    assert uas.requests[1].headers["RAck"] == "1 1 INVITE"
    assert ua._early == {}


async def test_uas_sends_reliable_provisional_and_waits_for_prack() -> None:
    pracks: list[Request] = []
    async with (
        AsyncUserAgent(local_address=("127.0.0.1", 0)) as server,
        AsyncUserAgent(local_address=("127.0.0.1", 0)) as ua,
    ):

        @server.on("INVITE")
        async def answer(request: Request) -> Response:
            tag = new_tag()
            ringing = Response.for_request(request, 183, to_tag=tag)
            prack = await server.provisional(request, ringing, reliable=True)
            assert prack is not None
            pracks.append(prack)
            return Response.for_request(request, 200, to_tag=tag)

        host, port = server.transport.local_address
        response = await ua._invite(f"sip:bob@{host}:{port}")
        assert response.status_code == 200
        (early,) = [r for r in response.history if r.status_code == 183]
        assert early.headers["Require"] == "100rel"
        assert pracks[0].headers["RAck"] == f"{early.headers['RSeq']} 1 INVITE"
        await ua._bye(response)


async def test_a_cancel_after_a_reliable_provisional_drops_the_early_dialog() -> None:
    ringing = asyncio.Event()
    async with (
        AsyncUserAgent(local_address=("127.0.0.1", 0)) as server,
        AsyncUserAgent(local_address=("127.0.0.1", 0)) as ua,
    ):

        @server.on("INVITE")
        async def answer(request: Request) -> Response:
            tag = new_tag()
            await server.provisional(
                request, Response.for_request(request, 183, to_tag=tag), reliable=True
            )
            ringing.set()
            await asyncio.sleep(10)  # never answers: the caller cancels
            return Response.for_request(request, 200, to_tag=tag)

        host, port = server.transport.local_address
        call = asyncio.create_task(ua._invite(f"sip:bob@{host}:{port}"))
        await ringing.wait()
        assert server.dialogs and server._uas_rseq
        call.cancel()
        for _ in range(100):
            if not server.dialogs:
                break
            await asyncio.sleep(0.01)
        assert not server.dialogs
        assert not server._uas_rseq


async def test_a_reliable_1xx_to_a_reinvite_is_pracked_in_the_dialog() -> None:
    pracks: list[Request] = []
    async with (
        AsyncUserAgent(local_address=("127.0.0.1", 0)) as server,
        AsyncUserAgent(local_address=("127.0.0.1", 0)) as ua,
    ):

        @server.on("INVITE")
        async def answer(request: Request) -> Response:
            if request.to_tag is None:
                return Response.for_request(request, 200, to_tag=new_tag())
            ringing = Response.for_request(request, 183)
            prack = await server.provisional(request, ringing, reliable=True)
            assert prack is not None
            pracks.append(prack)
            return Response.for_request(request, 200)

        host, port = server.transport.local_address
        response = await ua._invite(f"sip:bob@{host}:{port}")
        reinvite = await ua._reinvite(response)
        assert reinvite.status_code == 200
        assert pracks[0].cseq.number == reinvite.request.cseq.number + 1
        assert ua._early == {}
        # The next request in the dialog comes after the PRACK.
        bye = await ua._bye(response)
        assert bye.request.cseq.number == pracks[0].cseq.number + 1
