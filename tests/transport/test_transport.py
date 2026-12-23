import asyncio
import socket
import sys
import time

import pytest

from sipx.core.errors import ConnectTimeout, SipTimeoutError, TransportError
from sipx.core.limits import Limits
from sipx.transport import (
    DEFAULT_PORT,
    Packet,
    TCPTransport,
    UDPTransport,
    create_transport,
)

MESSAGE = (
    b"OPTIONS sip:bob@example.com SIP/2.0\r\n"
    b"Via: SIP/2.0/TCP 127.0.0.1;branch=z9hG4bK-1\r\n"
    b"Content-Length: 2\r\n"
    b"\r\n"
    b"hi"
)
LOCAL = ("127.0.0.1", 0)


async def receive(transport, timeout: float = 2.0) -> Packet:
    async with asyncio.timeout(timeout):
        return await transport.receive()


async def test_udp_round_trip_and_keepalive_dropped() -> None:
    async with (
        UDPTransport(LOCAL) as a,
        UDPTransport(LOCAL) as b,
    ):
        await a.send(b"\r\n\r\n", b.local_address)
        await a.send(MESSAGE, b.local_address)
        packet = await receive(b)
        assert packet == Packet(MESSAGE, a.local_address, "udp")


async def test_udp_size_limit() -> None:
    small = Limits(max_datagram_bytes=10)
    async with UDPTransport(LOCAL, limits=small) as a:
        with pytest.raises(TransportError):
            await a.send(MESSAGE, ("127.0.0.1", 9))


async def test_receive_after_close_raises() -> None:
    transport = await UDPTransport(LOCAL).open()
    waiter = asyncio.create_task(transport.receive())
    await asyncio.sleep(0)
    await transport.close()
    with pytest.raises(TransportError):
        await waiter
    with pytest.raises(TransportError):
        await transport.send(MESSAGE, ("127.0.0.1", 9))


async def test_tcp_round_trip_reuses_connection_for_reply() -> None:
    async with TCPTransport() as server, TCPTransport() as client:
        await server.listen(LOCAL)
        local = await client.connect(server.local_address)
        await client.send(MESSAGE[:20], server.local_address)
        await client.send(MESSAGE[20:] + MESSAGE, server.local_address)
        first = await receive(server)
        second = await receive(server)
        assert first.data == second.data == MESSAGE
        assert first.remote == local
        assert first.transport == "tcp"
        # The reply goes back on the connection the client opened.
        await server.send(MESSAGE, first.remote)
        assert (await receive(client)).data == MESSAGE


async def test_tcp_ping_gets_pong() -> None:
    async with TCPTransport() as server:
        await server.listen(LOCAL)
        reader, writer = await asyncio.open_connection(*server.local_address)
        writer.write(b"\r\n\r\n")
        async with asyncio.timeout(2):
            assert await reader.readexactly(2) == b"\r\n"
        writer.close()


@pytest.mark.parametrize("pongs", [1, 2])
async def test_tcp_pongs_keep_the_connection_and_get_no_answer(pongs: int) -> None:
    received = bytearray()
    done = asyncio.Event()

    async def registrar(reader, writer) -> None:
        await reader.readexactly(4)  # our ping
        for _ in range(pongs):
            writer.write(b"\r\n")
            await asyncio.sleep(0.05)
        await asyncio.sleep(1.2)  # past the message deadline
        writer.write(MESSAGE)
        received.extend(await reader.read())
        writer.close()
        done.set()

    server = await asyncio.start_server(registrar, *LOCAL)
    remote = server.sockets[0].getsockname()[:2]
    async with server, TCPTransport(limits=Limits(max_stream_message_seconds=1)) as ua:
        await ua.send(b"\r\n\r\n", remote)
        assert (await receive(ua)).data == MESSAGE
        await ua.close()
        async with asyncio.timeout(2):
            await done.wait()
    assert received == b""  # two pongs are not a ping


async def test_tcp_bad_framing_closes_connection() -> None:
    async with TCPTransport() as server:
        await server.listen(LOCAL)
        reader, writer = await asyncio.open_connection(*server.local_address)
        writer.write(b"OPTIONS sip:x SIP/2.0\r\nVia: x\r\n\r\n")  # no Content-Length
        async with asyncio.timeout(2):
            assert await reader.read() == b""
        writer.close()


async def test_tcp_connect_refused() -> None:
    probe = TCPTransport()
    await probe.listen(LOCAL)
    closed_port = probe.local_address
    await probe.close()
    async with TCPTransport() as client:
        with pytest.raises(TransportError):
            await client.send(MESSAGE, closed_port)


async def test_tcp_send_on_a_connection_already_gone(monkeypatch) -> None:
    async with TCPTransport() as client:

        async def dropped(remote):  # the reader dropped it before send resumed
            return remote

        monkeypatch.setattr(client, "connect", dropped)
        with pytest.raises(TransportError):
            await client.send(MESSAGE, ("127.0.0.1", 9))


async def test_connect_timeout_regression_issue_6(monkeypatch) -> None:
    """A stalled connect must fail within connect_timeout."""
    attempts = 0

    async def stalled(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        await asyncio.sleep(3600)

    monkeypatch.setattr(asyncio, "open_connection", stalled)
    async with TCPTransport(connect_timeout=0.05) as client:
        started = time.monotonic()
        results = await asyncio.gather(
            client.connect(("192.0.2.1", 5060)),
            client.connect(("192.0.2.1", 5060)),
            return_exceptions=True,
        )
        elapsed = time.monotonic() - started
    assert all(isinstance(result, ConnectTimeout) for result in results)
    assert isinstance(results[0], TransportError)
    assert isinstance(results[0], SipTimeoutError)
    assert isinstance(results[0], TimeoutError)
    assert elapsed < 1.0
    assert attempts == 1  # concurrent callers share one attempt


def test_connect_timeout_must_be_positive() -> None:
    with pytest.raises(ValueError):
        TCPTransport(connect_timeout=0)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="the proactor loop reports a failed sendto() after send() returned",
)
async def test_udp_send_failure_raises() -> None:
    # A socket bound to loopback cannot send off-host: the kernel refuses the
    # write (EINVAL), which asyncio reports to error_received, not sendto().
    async with UDPTransport(("127.0.0.1", 0)) as transport:
        with pytest.raises(TransportError, match="UDP send failed"):
            await transport.send(b"OPTIONS", ("192.0.2.1", 5060))


@pytest.mark.skipif(sys.platform != "linux", reason="Linux error queue")
async def test_udp_icmp_unreachable_is_reported() -> None:
    closed = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    closed.bind(("127.0.0.1", 0))
    remote = closed.getsockname()
    closed.close()  # nothing listens there: the kernel answers with ICMP
    reported = asyncio.Event()
    async with UDPTransport(("127.0.0.1", 0)) as transport:
        transport.on_unreachable = lambda address: address == remote and reported.set()
        await transport.send(b"OPTIONS", remote)
        await asyncio.wait_for(reported.wait(), 1)


async def test_constructor_configures_and_open_binds() -> None:
    udp = UDPTransport(LOCAL)
    with pytest.raises(TransportError):
        _ = udp.local_address  # not bound yet
    assert await udp.open() is udp
    address = udp.local_address
    assert await udp.open() is udp and udp.local_address == address  # no rebind
    await udp.close()
    with pytest.raises(TransportError):
        await udp.open()

    async with (
        TCPTransport(LOCAL) as server,  # local given: listens on open
        TCPTransport() as client,  # client only
    ):
        await client.send(
            b"OPTIONS sip:x SIP/2.0\r\nContent-Length: 0\r\n\r\n", server.local_address
        )
        packet = await asyncio.wait_for(server.receive(), 2)
        assert packet.data.startswith(b"OPTIONS")


async def test_server_closes_connections_past_the_limit() -> None:
    limits = Limits(max_stream_connections=2)
    async with TCPTransport(LOCAL, limits=limits) as server:
        kept = [await asyncio.open_connection(*server.local_address) for _ in range(2)]
        for _, writer in kept:  # both accepted and read
            writer.write(MESSAGE)
            assert (await receive(server)).data == MESSAGE
        reader, writer = await asyncio.open_connection(*server.local_address)
        async with asyncio.timeout(2):
            assert await reader.read() == b""  # closed as soon as accepted
        writer.close()
        for _, writer in kept:  # the others are still served
            writer.write(MESSAGE)
            assert (await receive(server)).data == MESSAGE
            writer.close()


async def test_server_closes_connections_that_do_not_finish_a_message() -> None:
    limits = Limits(max_stream_message_seconds=1)
    async with TCPTransport(LOCAL, limits=limits) as server:
        silent_reader, silent = await asyncio.open_connection(*server.local_address)
        reader, writer = await asyncio.open_connection(*server.local_address)
        writer.write(MESSAGE)
        assert (await receive(server)).data == MESSAGE
        async with asyncio.timeout(2):
            assert await silent_reader.read() == b""  # never sent a message
        # Idle after a complete message is fine, a message left unfinished is not.
        await asyncio.sleep(0.2)
        writer.write(MESSAGE)
        assert (await receive(server)).data == MESSAGE
        started = time.monotonic()
        for byte in MESSAGE[:5]:  # a byte at a time, never a whole message
            writer.write(bytes([byte]))
            await asyncio.sleep(0.1)
        async with asyncio.timeout(2):
            assert await reader.read() == b""
        assert 0.9 < time.monotonic() - started < 2
        silent.close()
        writer.close()


async def stalled_client(server: TCPTransport):
    """A full connection to ``server`` that never reads, and its address there."""
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    sock.setblocking(False)
    await asyncio.get_running_loop().sock_connect(sock, server.local_address)
    _, writer = await asyncio.open_connection(sock=sock, limit=1024)
    writer.transport.pause_reading()
    await asyncio.sleep(0.05)  # let the server accept it
    remote = writer.get_extra_info("sockname")[:2]
    # With a send buffer, Windows takes a send of any size at once.
    sending = server._writers[remote].get_extra_info("socket")
    sending.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 0)
    return writer, remote


async def test_pings_of_a_chunk_get_one_write(monkeypatch) -> None:
    writes: list[bytes] = []
    write = asyncio.StreamWriter.write

    def counting(writer, data) -> None:
        writes.append(data)
        write(writer, data)

    async with TCPTransport(LOCAL) as server:
        reader, writer = await asyncio.open_connection(*server.local_address)
        monkeypatch.setattr(asyncio.StreamWriter, "write", counting)
        writer.transport.write(b"\r\n\r\n" * 100 + MESSAGE)
        assert (await receive(server)).data == MESSAGE
        async with asyncio.timeout(2):
            assert await reader.readexactly(200) == b"\r\n" * 100
        assert writes == [b"\r\n" * 100]
        writer.close()


async def test_send_to_a_peer_that_does_not_read_fails() -> None:
    limits = Limits(max_stream_message_seconds=1)
    async with TCPTransport(LOCAL, limits=limits) as server:
        writer, remote = await stalled_client(server)
        async with asyncio.timeout(3):
            results = await asyncio.gather(
                server.send(bytes(32_000_000), remote),
                server.send(MESSAGE, remote),
                return_exceptions=True,
            )
        assert [type(result) for result in results] == [TransportError] * 2
        assert remote not in server._writers
        writer.transport.abort()


async def test_close_does_not_wait_for_a_peer_that_does_not_read() -> None:
    server = await TCPTransport(LOCAL).open()
    writer, remote = await stalled_client(server)
    sending = asyncio.create_task(server.send(bytes(32_000_000), remote))
    await asyncio.sleep(0.1)
    async with asyncio.timeout(3):
        await server.close()
        with pytest.raises(TransportError):
            await sending
    writer.transport.abort()


async def test_close_flushes_what_was_written() -> None:
    server = await TCPTransport(LOCAL).open()
    reader, writer = await asyncio.open_connection(*server.local_address)
    await asyncio.sleep(0.05)
    remote = writer.get_extra_info("sockname")[:2]
    size = 4_000_000  # more than the socket buffers hold
    sending = asyncio.create_task(server.send(bytes(size), remote))
    await asyncio.sleep(0)  # written, not yet flushed
    closing = asyncio.create_task(server.close())
    async with asyncio.timeout(3):
        assert len(await reader.read()) == size
        await asyncio.gather(sending, closing, return_exceptions=True)
    writer.close()


def test_create_transport() -> None:
    limits = Limits(max_datagram_bytes=1000)
    udp = create_transport("UDP", limits=limits)
    assert isinstance(udp, UDPTransport)
    assert udp.local == ("0.0.0.0", 0) and udp.limits is limits
    assert create_transport("udp", LOCAL).local == LOCAL
    client = create_transport("tcp", connect_timeout=1.5)
    assert isinstance(client, TCPTransport)
    assert client.local is None and client.connect_timeout == 1.5
    assert create_transport("tcp", LOCAL).local == LOCAL
    assert DEFAULT_PORT == 5060


@pytest.mark.parametrize("name", ["tls", "sctp", ""])
def test_create_transport_rejects_other_names(name: str) -> None:
    with pytest.raises(ValueError, match="unknown transport"):
        create_transport(name)
