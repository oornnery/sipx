import asyncio
import socket
import ssl

import pytest

from sipx.core.errors import ConnectTimeout, TransportError
from sipx.core.limits import Limits
from sipx.transport import TCPTransport, TLSTransport, create_transport

MESSAGE = b"OPTIONS sip:bob@localhost SIP/2.0\r\nContent-Length: 0\r\n\r\n"
LOCAL = ("127.0.0.1", 0)


def server(certificates, **options) -> TLSTransport:
    return TLSTransport(LOCAL, cert=certificates.cert, key=certificates.key, **options)


@pytest.fixture
def names(monkeypatch) -> None:
    """Every name is this host."""
    real = socket.getaddrinfo

    def fake(host, *args, **kwargs):
        return real("127.0.0.1", *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake)


async def receive(transport):
    async with asyncio.timeout(5):
        return await transport.receive()


async def test_round_trip_on_one_connection(certificates, names) -> None:
    async with (
        server(certificates) as peer,
        TLSTransport(ca=certificates.ca) as client,
    ):
        port = peer.local_address[1]
        await client.send(MESSAGE, ("localhost", port))
        packet = await receive(peer)
        assert (packet.data, packet.transport) == (MESSAGE, "tls")
        await peer.send(MESSAGE, packet.remote)
        answer = await receive(client)
        assert answer.remote == ("127.0.0.1", port)  # an address, not the name
        # A Contact names the server by address: the same connection serves.
        await client.send(MESSAGE, answer.remote)
        assert (await receive(peer)).remote == packet.remote


async def test_another_authority_is_refused(certificates, names) -> None:
    async with (
        server(certificates) as peer,
        TLSTransport(ca=certificates.other_ca) as client,
        TLSTransport() as system,
    ):
        for transport in (client, system):
            with pytest.raises(TransportError, match="certificate of localhost"):
                await transport.send(MESSAGE, ("localhost", peer.local_address[1]))


async def test_a_name_is_checked_even_with_a_connection_there(
    certificates, names
) -> None:
    async with (
        server(certificates) as peer,
        TLSTransport(ca=certificates.ca) as client,
    ):
        port = peer.local_address[1]
        with pytest.raises(TransportError, match="certificate of 127"):
            await client.send(MESSAGE, ("127.0.0.1", port))
        await client.send(MESSAGE, ("localhost", port))
        with pytest.raises(TransportError, match="certificate of other"):
            await client.send(MESSAGE, ("other.test", port))
        await client.send(MESSAGE, ("127.0.0.1", port))


async def test_an_address_is_dialled_again_by_its_checked_name(
    certificates, names
) -> None:
    async with (
        server(certificates) as peer,
        TLSTransport(ca=certificates.ca) as client,
    ):
        port = peer.local_address[1]
        await client.send(MESSAGE, ("localhost", port))
        first = (await receive(peer)).remote
        client._drop(("localhost", port), client._writers["localhost", port])
        await client.send(MESSAGE, ("127.0.0.1", port))
        assert (await receive(peer)).remote != first


async def test_a_server_without_tls_fails_and_a_silent_one_times_out(
    certificates, names
) -> None:
    async with TLSTransport(ca=certificates.ca, connect_timeout=0.3) as client:
        async with TCPTransport(LOCAL) as silent:
            with pytest.raises(ConnectTimeout):
                await client.send(MESSAGE, ("localhost", silent.local_address[1]))

        async def plain(reader, writer) -> None:
            await reader.read(65536)  # closing with it unread resets on Windows
            writer.write(b"SIP/2.0 400 Bad Request\r\n\r\n")
            writer.close()

        listener = await asyncio.start_server(plain, *LOCAL)
        async with listener:
            with pytest.raises(TransportError, match="handshake"):
                await client.send(
                    MESSAGE, ("localhost", listener.sockets[0].getsockname()[1])
                )


async def test_a_plain_client_cannot_hold_a_handshake(certificates) -> None:
    limits = Limits(max_stream_message_seconds=1)
    async with server(certificates, limits=limits) as peer:
        reader, writer = await asyncio.open_connection(*peer.local_address)
        async with asyncio.timeout(5):
            assert await reader.read() == b""
        writer.close()
        await writer.wait_closed()


async def test_files_and_listening_are_checked(certificates, tmp_path) -> None:
    with pytest.raises(ValueError, match="certificate"):
        create_transport("tls", LOCAL)
    with pytest.raises(ValueError, match="certificate"):
        await TLSTransport().listen(LOCAL)
    with pytest.raises(TransportError, match="TLS files"):
        create_transport("tls", tls_ca=str(tmp_path / "missing"))
    with pytest.raises(TransportError, match="TLS files"):
        create_transport("tls", tls_cert=certificates.cert, tls_key=certificates.ca)


async def inbound(peer: TLSTransport, ca: str, source: tuple[str, int]):
    """A client of ``peer`` without a certificate, connected from ``source``."""
    context = ssl.create_default_context(cafile=ca)
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(source)
    sock.setblocking(False)
    await asyncio.get_running_loop().sock_connect(sock, peer.local_address)
    return await asyncio.open_connection(
        sock=sock, ssl=context, server_hostname="localhost"
    )


async def test_a_peer_that_connects_does_not_pass_for_a_checked_one(
    certificates, names
) -> None:
    async with server(certificates, ca=certificates.ca) as agent:
        real = await server(certificates).open()
        address = real.local_address
        await agent.send(MESSAGE, ("localhost", address[1]))
        await receive(real)
        await real.close()  # its port is free for somebody else now
        reader, writer = await inbound(agent, certificates.ca, address)
        async with asyncio.timeout(5):
            assert await reader.read() == b""
        assert not agent.is_inbound(address)
        writer.close()


async def test_an_inbound_connection_is_known_as_such(certificates) -> None:
    async with server(certificates) as agent:
        _, writer = await inbound(agent, certificates.ca, LOCAL)
        writer.write(MESSAGE)
        packet = await receive(agent)
        assert agent.is_inbound(packet.remote)
        assert agent.connected_from(packet.remote) == agent.local_address
        writer.close()


async def test_a_silent_client_does_not_hold_the_close(certificates) -> None:
    peer = await server(certificates).open()
    _, writer = await asyncio.open_connection(*peer.local_address)
    await asyncio.sleep(0.05)
    async with asyncio.timeout(3):
        await peer.close()
    writer.close()


async def test_an_address_means_the_first_name_while_it_is_connected(
    certificates, names, monkeypatch
) -> None:
    async with (
        server(certificates) as peer,
        TLSTransport(ca=certificates.ca) as client,
    ):
        port = peer.local_address[1]
        await client.send(MESSAGE, ("localhost", port))
        first = await receive(peer)
        monkeypatch.setattr(client._connecting_with, "check_hostname", False)
        await client.send(MESSAGE, ("other.test", port))
        await receive(peer)
        await client.send(MESSAGE, ("127.0.0.1", port))
        assert (await receive(peer)).remote == first.remote
