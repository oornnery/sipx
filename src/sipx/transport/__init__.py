"""The I/O layer: SIP transports over asyncio (RFC 3261 §18): UDP, TCP and TLS.
Everything here opens sockets or waits on the network; the protocol logic it
carries lives in the sans-I/O modules (messages in :mod:`sipx.core.message`,
framing in :mod:`sipx.core.message.framing`).

Each transport moves raw SIP messages between this host and its peers. It
does not parse them: :meth:`Transport.receive` returns a :class:`Packet`
holding one complete message's bytes and where it came from, and the layer
above runs :func:`sipx.core.message.parse_message` on it, so it can answer a
malformed request with ``400`` instead of dropping it silently.

* :class:`UDPTransport` sends and receives datagrams on one socket.
  Oversized datagrams and bare CRLF keepalives are dropped. On Linux it
  sets ``IP_RECVERR``, so an ICMP port or host unreachable that arrives
  after a send is reported through :attr:`Transport.on_unreachable`
  instead of being lost.
* :class:`TCPTransport` keeps one connection per peer, opening it on first
  send. Connections the peer opens (when listening) are reused for the
  responses, as §18.2.2 asks. Streams are split into messages by
  :class:`sipx.core.message.framing.StreamFramer`, and RFC 5626 pings get a pong.
* :class:`TLSTransport` is TCP with TLS. It checks the certificate of every
  server it connects to against the host name it was given.

:func:`create_transport` builds one from its name (``udp``, ``tcp`` or ``tls``).

Every connection attempt is bounded by ``connect_timeout`` and raises
:class:`~sipx.core.errors.ConnectTimeout` when it expires; an unreachable or
silent peer cannot hang the caller.

A TCP or TLS transport keeps at most ``limits.max_stream_connections``
connections and closes each one accepted past that. A connection must send
its first message, and finish every message it starts, within
``limits.max_stream_message_seconds``, or it is closed; idle between
messages is fine. A send waits at most as long for a peer that does not read.

Received packets wait in a bounded queue. When the reader falls behind,
stream connections stop being read (TCP backpressure) and UDP datagrams are
dropped, which UDP senders already tolerate by retransmitting.

Import everything from ``sipx.transport``; the submodules only split the
code: ``base`` (Packet, Transport, :func:`resolve`), ``udp`` and ``stream``
(TCP and TLS).

All transports are async context managers. The constructor only takes the
configuration; entering the block (or ``await transport.open()``) binds the
UDP socket, or starts listening when a TCP transport got a local
address::

    async with UDPTransport(("0.0.0.0", 5060)) as transport:
        await transport.send(data, ("192.0.2.10", 5060))
        packet = await transport.receive()

    async with TCPTransport(connect_timeout=2.0) as transport:  # client only
        await transport.send(data, ("192.0.2.10", 5060))

    async with TCPTransport(("0.0.0.0", 5060)) as transport:  # also a server
        packet = await transport.receive()

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§18)
 * RFC 5626: Managing Client-Initiated Connections in SIP (§4.4.1 keepalive)
"""

from sipx.core.limits import DEFAULT_LIMITS, Limits
from sipx.transport.base import (
    DEFAULT_CONNECT_TIMEOUT,
    Address,
    Packet,
    Transport,
    TransportName,
    is_ip,
    resolve,
    route_source,
)
from sipx.transport.stream import TCPTransport, TLSTransport
from sipx.transport.udp import UDPTransport

DEFAULT_PORT = 5060
"""Port when a URI has none (RFC 3261 §19.1.2)."""

DEFAULT_TLS_PORT = 5061
"""Port over TLS when a URI has none."""


def create_transport(
    name: str,
    local: Address | None = None,
    *,
    limits: Limits = DEFAULT_LIMITS,
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
    tls_ca: str | None = None,
    tls_cert: str | None = None,
    tls_key: str | None = None,
) -> Transport:
    """The transport called ``name`` (``udp``, ``tcp`` or ``tls``), not open yet.

    UDP binds ``local``, or a free port on all interfaces. TCP and TLS listen
    on ``local`` when given and otherwise only connect out. ``connect_timeout``
    applies to those two, ``tls_*`` to :class:`TLSTransport`.

    Raises:
        ValueError: ``name`` is none of them, or ``tls_*`` without ``tls``.
        TransportError: a TLS file could not be loaded.
    """
    if name.lower() != "tls" and (tls_ca or tls_cert or tls_key):
        raise ValueError("TLS files need the tls transport")
    match name.lower():
        case "udp":
            return UDPTransport(local or ("0.0.0.0", 0), limits=limits)
        case "tcp":
            return TCPTransport(local, limits=limits, connect_timeout=connect_timeout)
        case "tls":
            return TLSTransport(
                local,
                ca=tls_ca,
                cert=tls_cert,
                key=tls_key,
                limits=limits,
                connect_timeout=connect_timeout,
            )
    raise ValueError(f"unknown transport: {name!r}")


__all__ = [
    "DEFAULT_CONNECT_TIMEOUT",
    "DEFAULT_PORT",
    "DEFAULT_TLS_PORT",
    "Address",
    "Packet",
    "TCPTransport",
    "TLSTransport",
    "Transport",
    "TransportName",
    "UDPTransport",
    "create_transport",
    "is_ip",
    "resolve",
    "route_source",
]
