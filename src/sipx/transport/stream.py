"""Connection-oriented transports: TCP and TLS (RFC 3261 §18, RFC 5626 §4.4.1).
Streams are split into messages by
:class:`sipx.core.message.framing.StreamFramer`."""

from __future__ import annotations

import asyncio
import ssl
import weakref
from typing import Self

from sipx.core.errors import ConnectTimeout, ParseError, TransportError
from sipx.core.limits import DEFAULT_LIMITS, Limits
from sipx.core.message.framing import PING, PONG, StreamFramer
from sipx.transport.base import (
    _READ_SIZE,
    DEFAULT_CONNECT_TIMEOUT,
    Address,
    Packet,
    Transport,
    TransportName,
)

# Seconds a closing connection has to flush what was already written.
_FLUSH_SECONDS = 1.0
# Seconds before the next address of a name is tried too (RFC 8305).
_NEXT_ADDRESS_SECONDS = 0.25


class TCPTransport(Transport):
    """SIP over TCP, one connection per peer (§18.1.1, §18.2.2, §18.3).

    Args:
        local: ``(host, port)`` to accept connections on when opened, for a
            server; ``None`` only connects out. Port 0 picks a free port.
        connect_timeout: seconds allowed to open a connection.
        source_address: local ``(host, port)`` to bind outgoing connections
            to, like :class:`http.client.HTTPConnection`. ``None`` lets the
            OS choose.
    """

    name: TransportName = "tcp"
    reliable = True

    def __init__(
        self,
        local: Address | None = None,
        *,
        limits: Limits = DEFAULT_LIMITS,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        source_address: Address | None = None,
    ) -> None:
        super().__init__(limits=limits)
        self.local = local
        if connect_timeout <= 0:
            raise ValueError("connect_timeout must be positive")
        self.connect_timeout = connect_timeout
        self.source_address = source_address
        self._writers: dict[Address, asyncio.StreamWriter] = {}
        self._connecting: dict[Address, asyncio.Task[asyncio.StreamWriter]] = {}
        self._readers: set[asyncio.Task[None]] = set()
        self._server: asyncio.Server | None = None
        # Writers whose unsent data was thrown away.
        self._aborted: weakref.WeakSet[asyncio.StreamWriter] = weakref.WeakSet()
        # Writers we ping: what comes back on them are pongs.
        self._pinging: weakref.WeakSet[asyncio.StreamWriter] = weakref.WeakSet()

    async def open(self) -> Self:
        """Listen on :attr:`local` when one was given; ``async with`` calls it.

        Raises:
            TransportError: ``local`` could not be bound.
        """
        if self.local is not None and self._server is None:
            await self.listen(self.local)
        return self

    async def listen(self, local: Address) -> None:
        """Accept connections on ``local``. Port 0 picks a free port.

        Raises:
            TransportError: ``local`` could not be bound.
        """
        if self._closed or self._server is not None:
            raise TransportError("transport is closed or already listening")
        try:
            self._server = await self._serve(local)
        except OSError as exc:
            raise TransportError("could not listen") from exc

    async def _serve(self, local: Address) -> asyncio.Server:
        return await asyncio.start_server(self._accepted, local[0], local[1])

    @property
    def local_address(self) -> Address:
        """The listening address, or the source address when set.

        Raises:
            TransportError: neither is known.
        """
        if self._server is not None and self._server.sockets:
            return self._server.sockets[0].getsockname()[:2]
        if self.source_address is not None:
            return self.source_address
        raise TransportError("transport is not listening")

    async def connect(self, remote: Address) -> Address:
        """Open (or reuse) the connection to ``remote``.

        Concurrent calls for the same peer share one attempt. Returns the
        connection's local address.

        Raises:
            ConnectTimeout: not connected within :attr:`connect_timeout`.
            TransportError: the connection was refused or failed.
        """
        if self._closed:
            raise TransportError("transport is closed")
        remote = self._key(remote)
        writer = self._writers.get(remote)
        if writer is None or writer.is_closing():
            task = self._connecting.get(remote)
            if task is None:
                task = asyncio.create_task(self._open_connection(remote))
                self._connecting[remote] = task
                task.add_done_callback(lambda _: self._connecting.pop(remote, None))
            writer = await asyncio.shield(task)
        return writer.get_extra_info("sockname")[:2]

    def connected_from(self, remote: Address) -> Address | None:
        """Our address on the connection open to ``remote``, if there is one."""
        writer = self._writers.get(self._key(remote))
        return writer.get_extra_info("sockname")[:2] if writer else None

    def _key(self, remote: Address) -> Address:
        """What the connection to ``remote`` is kept under."""
        return remote

    def _source(self, writer: asyncio.StreamWriter, remote: Address) -> Address:
        """Where packets of the connection to ``remote`` say they come from."""
        return remote

    async def _dial(
        self, remote: Address
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        return await asyncio.open_connection(
            remote[0], remote[1], local_addr=self.source_address
        )

    async def _open_connection(self, remote: Address) -> asyncio.StreamWriter:
        try:
            async with asyncio.timeout(self.connect_timeout):
                reader, writer = await self._dial(remote)
        except TimeoutError as exc:
            raise ConnectTimeout("connection timed out") from exc
        except ssl.SSLCertVerificationError as exc:
            raise TransportError(
                f"certificate of {remote[0]} refused: {exc.verify_message}"
            ) from exc
        except ssl.SSLError as exc:
            raise TransportError("TLS handshake failed") from exc
        except OSError as exc:
            raise TransportError("connection failed") from exc
        self._track(reader, writer, remote)
        return writer

    async def send(self, data: bytes, remote: Address) -> None:
        """Send one message to ``remote``, connecting first if needed.

        Raises:
            ConnectTimeout: the connection took longer than ``connect_timeout``.
            TransportError: the connection failed or broke.
        """
        await self.connect(remote)
        remote = self._key(remote)
        writer = self._writers.get(remote)
        if writer is None:  # the reader saw the peer close before we resumed
            raise TransportError("connection closed by the peer")
        if data == PING:
            self._pinging.add(writer)
        try:
            await self._write(writer, data)
        except OSError as exc:
            self._drop(remote, writer)
            raise TransportError("send failed") from exc

    async def _accepted(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if self._closed or len(self._readers) >= self.limits.max_stream_connections:
            writer.close()
            return
        remote = writer.get_extra_info("peername")[:2]
        self._track(reader, writer, remote)

    def _track(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        remote: Address,
    ) -> None:
        old = self._writers.get(remote)
        if old is not None and old is not writer:
            self._shut(old)
        self._writers[remote] = writer
        task = asyncio.create_task(self._read(reader, writer, remote))
        self._readers.add(task)
        task.add_done_callback(self._readers.discard)

    async def _read(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        remote: Address,
    ) -> None:
        framer = StreamFramer(limits=self.limits)
        source = self._source(writer, remote)
        loop = asyncio.get_running_loop()
        seconds = self.limits.max_stream_message_seconds
        # A peer that never finishes a message would hold the connection
        # forever: the first one, and each one started, has a deadline.
        deadline: float | None = loop.time() + seconds
        try:
            while True:
                async with asyncio.timeout_at(deadline):
                    chunk = await reader.read(_READ_SIZE)
                if not chunk:
                    break
                frames = framer.feed(chunk)
                pings = 0
                for frame in frames:
                    if frame == PING:
                        pings += 1
                    else:
                        await self._queue.put(Packet(frame, source, self.name))
                # Two pongs in a row read as one ping: never answer those.
                if pings and writer not in self._pinging:
                    # One write: one per ping makes the unsent buffer quadratic.
                    await self._write(writer, PONG * pings)
                if frames:
                    deadline = loop.time() + seconds if framer.pending else None
                elif framer.pending and deadline is None:
                    deadline = loop.time() + seconds
                elif not framer.pending and writer in self._pinging:
                    deadline = None  # a pong answers as well as a message
        except ParseError, OSError, TimeoutError:
            pass  # bad framing, a broken socket or a stalled peer: drop it
        finally:
            self._drop(remote, writer)

    async def _write(self, writer: asyncio.StreamWriter, data: bytes) -> None:
        writer.write(data)
        try:
            async with asyncio.timeout(self.limits.max_stream_message_seconds):
                await writer.drain()
        except TimeoutError:
            self._abort(writer)  # the peer does not read: nothing will flush
            raise
        if writer in self._aborted:  # drain() returns normally on abort()
            raise ConnectionAbortedError

    def _abort(self, writer: asyncio.StreamWriter) -> None:
        # Nothing unsent: the connection closes, or has closed, by itself.
        if writer.transport.get_write_buffer_size():
            self._aborted.add(writer)
            writer.transport.abort()

    def _drop(self, remote: Address, writer: asyncio.StreamWriter) -> None:
        if self._writers.get(remote) is writer:
            del self._writers[remote]
        self._shut(writer)

    def _shut(self, writer: asyncio.StreamWriter) -> None:
        """Flush and close ``writer``; abort it if the flush does not finish."""
        writer.close()
        asyncio.get_running_loop().call_later(_FLUSH_SECONDS, self._abort, writer)

    async def _close(self) -> None:
        if self._server is not None:
            self._server.close()
        for task in [*self._connecting.values(), *self._readers]:
            task.cancel()
        writers = [*self._writers.values()]
        self._writers.clear()
        for writer in writers:
            self._shut(writer)
        await asyncio.gather(
            *self._readers,
            *(writer.wait_closed() for writer in writers),
            return_exceptions=True,
        )
        if self._server is not None:
            self._server.abort_clients()  # such as one silent in its handshake
            await self._server.wait_closed()


class TLSTransport(TCPTransport):
    """SIP over TLS (RFC 3261 §26.3.1), TLS 1.2 or later.

    ``remote`` is ``(name, port)`` with the host name of the URI, not an
    address it resolves to: the peer's certificate must be valid for it. An
    IP address goes over the connection already made to it, since a peer
    names itself by address in its Contact; without one, the certificate must
    hold that address. There is no way to skip the check.

    Args:
        local: as in :class:`TCPTransport`; listening needs ``cert``.
        ca: PEM file of the authorities to trust instead of the system's.
        cert: PEM file with this side's certificate chain, shown to peers
            that connect and to servers that ask for one.
        key: PEM file with its private key, when ``cert`` does not hold it.

    Raises:
        ValueError: ``local`` without ``cert``.
        TransportError: a file could not be loaded.
    """

    name: TransportName = "tls"

    def __init__(
        self,
        local: Address | None = None,
        *,
        ca: str | None = None,
        cert: str | None = None,
        key: str | None = None,
        limits: Limits = DEFAULT_LIMITS,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        source_address: Address | None = None,
    ) -> None:
        super().__init__(
            local,
            limits=limits,
            connect_timeout=connect_timeout,
            source_address=source_address,
        )
        if local is not None and cert is None:
            raise ValueError("listening over TLS needs a certificate")
        self._accepting: ssl.SSLContext | None = None
        try:
            self._connecting_with = ssl.create_default_context(cafile=ca)
            if cert is not None:
                self._connecting_with.load_cert_chain(cert, key, _no_password)
                self._accepting = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
                self._accepting.load_cert_chain(cert, key, _no_password)
        except (OSError, ValueError) as exc:
            raise TransportError(f"could not load the TLS files: {exc}") from exc
        # The connection made to each address, by the name that was checked.
        self._checked: dict[Address, Address] = {}
        # Connections peers opened: nobody checked who they are.
        self._inbound: weakref.WeakSet[asyncio.StreamWriter] = weakref.WeakSet()

    async def listen(self, local: Address) -> None:
        """Accept connections on ``local``. Port 0 picks a free port.

        Raises:
            ValueError: there is no certificate to show.
            TransportError: ``local`` could not be bound.
        """
        if self._accepting is None:
            raise ValueError("listening over TLS needs a certificate")
        await super().listen(local)

    async def _serve(self, local: Address) -> asyncio.Server:
        # shortcut: connections still in the handshake are not counted in
        # max_stream_connections, only bounded in time; count them when a
        # server has to face hostile clients.
        return await asyncio.start_server(
            self._accepted,
            local[0],
            local[1],
            ssl=self._accepting,
            ssl_handshake_timeout=self.limits.max_stream_message_seconds,
            ssl_shutdown_timeout=_FLUSH_SECONDS,
        )

    def is_inbound(self, remote: Address) -> bool:
        """Whether the connection to ``remote`` is one that peer opened to us."""
        return self._writers.get(self._key(remote)) in self._inbound

    async def _accepted(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        if writer.get_extra_info("peername")[:2] in self._checked:
            writer.close()  # it would pass for the server checked there
            return
        self._inbound.add(writer)
        await super()._accepted(reader, writer)

    def _key(self, remote: Address) -> Address:
        return self._checked.get(remote, remote)

    def _source(self, writer: asyncio.StreamWriter, remote: Address) -> Address:
        return writer.get_extra_info("peername")[:2]

    async def _dial(
        self, remote: Address
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        reader, writer = await asyncio.open_connection(
            remote[0],
            remote[1],
            local_addr=self.source_address,
            happy_eyeballs_delay=_NEXT_ADDRESS_SECONDS,
            ssl=self._connecting_with,
            ssl_shutdown_timeout=_FLUSH_SECONDS,
        )
        # shortcut: of two names at one address, its Contact means the first one
        # still connected; keep the name in the dialog if that is not enough.
        peer = writer.get_extra_info("peername")[:2]
        if self._checked.get(peer) not in self._writers:
            self._checked[peer] = remote
        return reader, writer


def _no_password() -> str:
    """Refuse an encrypted key; OpenSSL would ask for it on the terminal."""
    raise ValueError("the private key is encrypted")
