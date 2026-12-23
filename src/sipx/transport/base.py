"""Shared transport types: :class:`Packet`, the :class:`Transport` interface
and the connection defaults."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import socket
from collections.abc import Callable
from dataclasses import dataclass
from typing import Self

from sipx.core.errors import TransportError
from sipx.core.limits import Limits
from sipx.core.message import TransportName

type Address = tuple[str, int]

DEFAULT_CONNECT_TIMEOUT = 5.0
"""Seconds allowed to open a TCP or TLS connection."""
_QUEUE_SIZE = 1024
_READ_SIZE = 65536


def is_ip(host: str) -> bool:
    """``True`` for an IPv4 or IPv6 literal, brackets allowed."""
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


async def resolve(host: str, port: int, family: int = socket.AF_UNSPEC) -> Address:
    """The first address of :func:`resolve_all`.

    Raises:
        TransportError: the name does not resolve.
    """
    return (await resolve_all(host, port, family))[0]


async def resolve_all(
    host: str, port: int, family: int = socket.AF_UNSPEC
) -> list[Address]:
    """Resolve ``host`` without blocking the loop. IP literals pass through.

    ``family`` limits a name to the addresses a socket of it can reach.

    Raises:
        TransportError: the name does not resolve.
    """
    if is_ip(host):
        # getaddrinfo runs in the default executor; under load its queue
        # delays every request by seconds even for a literal address.
        return [(str(ipaddress.ip_address(host.strip("[]"))), port)]
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(
            host, port, family=family, type=socket.SOCK_DGRAM
        )
    except OSError as exc:
        raise TransportError("could not resolve host") from exc
    return [(str(info[4][0]), int(info[4][1])) for info in infos]


def route_source(remote_host: str) -> str:
    """Local IP the OS would use to reach ``remote_host`` (no packet is sent)."""
    family = socket.AF_INET6 if ":" in remote_host else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect((remote_host, 9))
            return probe.getsockname()[0]
        except OSError:
            return "127.0.0.1" if family == socket.AF_INET else "::1"


@dataclass(frozen=True, slots=True)
class Packet:
    """One received SIP message, still as bytes."""

    data: bytes
    remote: Address
    transport: TransportName


class Transport:
    """Common interface. Use one of the concrete classes."""

    name: TransportName
    reliable: bool

    def __init__(self, *, limits: Limits) -> None:
        self.limits = limits
        self.on_unreachable: Callable[[Address], object] | None = None
        """Called with a destination the network reported unreachable."""
        self._queue: asyncio.Queue[Packet | None] = asyncio.Queue(_QUEUE_SIZE)
        self._closed = False

    @property
    def closed(self) -> bool:
        """``True`` once :meth:`close` was called."""
        return self._closed

    @property
    def local_address(self) -> Address:
        """The bound or listening address."""
        raise NotImplementedError

    async def send(self, data: bytes, remote: Address) -> None:
        """Send one message to ``remote``.

        Raises:
            TransportError: the transport is closed or the send failed.
            ConnectTimeout: a needed connection was not made in time.
        """
        raise NotImplementedError

    async def receive(self) -> Packet:
        """Wait for the next received message.

        Raises:
            TransportError: the transport was closed.
        """
        if self._closed and self._queue.empty():
            raise TransportError("transport is closed")
        packet = await self._queue.get()
        if packet is None:
            self._queue.put_nowait(None)  # wake any other waiter too
            raise TransportError("transport is closed")
        return packet

    async def close(self) -> None:
        """Close sockets and wake pending :meth:`receive` calls."""
        if self._closed:
            return
        self._closed = True
        await self._close()
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(None)

    async def _close(self) -> None:
        raise NotImplementedError

    async def open(self) -> Self:
        """Bind or listen as configured; ``async with`` calls it."""
        return self

    async def __aenter__(self) -> Self:
        return await self.open()

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()
