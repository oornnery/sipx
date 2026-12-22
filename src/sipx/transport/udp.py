"""UDP transport (RFC 3261 §18), with ICMP unreachable reporting on Linux."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import socket
import struct
import sys
from typing import Self

from sipx.core.errors import TransportError
from sipx.core.limits import DEFAULT_LIMITS, Limits
from sipx.transport.base import Address, Packet, Transport

# A burst of requests overflows the usual 208 KiB UDP receive buffer; the
# kernel drops the excess and each loss costs a T1 retransmission. The OS
# caps the request at net.core.rmem_max.
_UDP_RECEIVE_BUFFER = 4 << 20
# Linux only: queue ICMP errors on unconnected UDP sockets (ip(7)).
_RECVERR = {
    socket.AF_INET: (socket.IPPROTO_IP, getattr(socket, "IP_RECVERR", None)),
    socket.AF_INET6: (socket.IPPROTO_IPV6, getattr(socket, "IPV6_RECVERR", None)),
}
_UNREACHABLE = frozenset({errno.ECONNREFUSED, errno.EHOSTUNREACH, errno.ENETUNREACH})


class UDPTransport(Transport):
    """SIP over UDP on one socket (§18.1.1, §18.2.1)."""

    name = "udp"
    reliable = False

    def __init__(
        self, local: Address = ("0.0.0.0", 0), *, limits: Limits = DEFAULT_LIMITS
    ) -> None:
        super().__init__(limits=limits)
        self.local = local
        self._endpoint: asyncio.DatagramTransport | None = None
        self._socket: socket.socket | None = None
        self._sending = False
        self._send_error: OSError | None = None

    async def open(self) -> Self:
        """Bind the socket on :attr:`local` (port 0 picks a free port).

        ``async with UDPTransport(local) as transport`` calls it; calling it
        again on an open transport does nothing.

        Raises:
            TransportError: the address could not be bound, or the
                transport was closed.
        """
        if self._closed:
            raise TransportError("transport is closed")
        if self._endpoint is not None:
            return self
        transport, local = self, self.local
        loop = asyncio.get_running_loop()
        # The socket is made here rather than by asyncio, which only hands
        # out a wrapper without recvmsg() for reading the error queue.
        try:
            infos = await loop.getaddrinfo(
                *local, type=socket.SOCK_DGRAM, flags=socket.AI_PASSIVE
            )
            family, _, _, _, address = infos[0]
            sock = socket.socket(family, socket.SOCK_DGRAM)
        except OSError as exc:
            raise TransportError("could not bind UDP socket") from exc
        try:
            sock.bind(address)
            with contextlib.suppress(OSError):
                sock.setsockopt(
                    socket.SOL_SOCKET, socket.SO_RCVBUF, _UDP_RECEIVE_BUFFER
                )
            level, option = _RECVERR.get(family, (0, None))
            if option is not None:
                with contextlib.suppress(OSError):
                    sock.setsockopt(level, option, 1)
            endpoint, _ = await loop.create_datagram_endpoint(
                lambda: _DatagramProtocol(transport), sock=sock
            )
        except OSError as exc:
            sock.close()
            raise TransportError("could not bind UDP socket") from exc
        transport._endpoint = endpoint
        transport._socket = sock
        return self

    @property
    def local_address(self) -> Address:
        """The bound address.

        Raises:
            TransportError: the transport is closed.
        """
        if self._endpoint is None:
            raise TransportError("transport is closed")
        return self._endpoint.get_extra_info("sockname")[:2]

    async def send(self, data: bytes, remote: Address) -> None:
        """Send one datagram to ``remote``.

        Raises:
            TransportError: closed, larger than ``limits.max_datagram_bytes``,
                or the socket refused it.
        """
        if self._closed or self._endpoint is None:
            raise TransportError("transport is closed")
        if len(data) > self.limits.max_datagram_bytes:
            raise TransportError("message is too large for a UDP datagram")
        # asyncio reports a failed sendto() through error_received() instead
        # of raising, synchronously when the socket write itself fails (on
        # Windows' proactor loop only later, so nothing is raised there).
        self._send_error = None
        self._sending = True
        try:
            self._endpoint.sendto(data, remote)
        except OSError as exc:
            raise TransportError("UDP send failed") from exc
        finally:
            self._sending = False
        if self._send_error is not None:
            raise TransportError("UDP send failed") from self._send_error

    def _datagram(self, data: bytes, remote: Address) -> None:
        if len(data) > self.limits.max_datagram_bytes or not data.strip(b"\r\n"):
            return  # oversized, or a CRLF keepalive
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(Packet(data, remote[:2], "udp"))

    def _error(self, exc: OSError) -> None:
        if self._sending:
            self._send_error = exc
            return
        # An error reported by a receive: with IP_RECVERR the kernel keeps
        # one queue entry per ICMP error, naming the original destination.
        if sys.platform != "linux":
            return  # only Linux has the error queue
        while self._socket is not None:
            try:
                _, ancillary, _, remote = self._socket.recvmsg(
                    1, 512, socket.MSG_ERRQUEUE
                )
            except OSError:
                return  # queue empty
            for _, _, data in ancillary:
                # struct sock_extended_err starts with the errno (ee_errno);
                # other entries (path MTU, for one) are not delivery failures.
                if (
                    len(data) >= 4
                    and struct.unpack_from("=I", data)[0] in _UNREACHABLE
                    and remote
                    and self.on_unreachable is not None
                ):
                    self.on_unreachable((str(remote[0]), int(remote[1])))

    async def _close(self) -> None:
        if self._endpoint is not None:
            self._endpoint.close()


class _DatagramProtocol(asyncio.DatagramProtocol):
    def __init__(self, owner: UDPTransport) -> None:
        self._owner = owner

    def datagram_received(self, data: bytes, addr: tuple) -> None:  # type: ignore[override]
        self._owner._datagram(data, addr)

    def error_received(self, exc: Exception) -> None:
        # asyncio routes both failed sendto() calls and ICMP errors seen by
        # recvfrom() here; the owner tells them apart.
        if isinstance(exc, OSError):
            self._owner._error(exc)
