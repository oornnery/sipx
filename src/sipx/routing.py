"""Where requests go and how this side is addressed (RFC 3261 §8.1.2).

Picks the destination of a request (outbound proxy, Route, Request-URI),
fills in Via with ``rport`` (RFC 3581), and builds the Contact from the
configured or learned public address. Names resolve to A/AAAA addresses.
Mixed into :class:`~sipx.AsyncUserAgent`.

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§8.1.1.8, §8.1.2, §18.2.2)
 * RFC 3581: Symmetric Response Routing (rport)
"""

from __future__ import annotations

import contextlib
from typing import TYPE_CHECKING

from sipx.core.errors import TransportError
from sipx.core.message import Request, new_branch
from sipx.core.message.headers import Headers, Via
from sipx.core.message.uri import URI, NameAddress
from sipx.transport import DEFAULT_PORT, Address, TCPTransport, resolve, route_source

if TYPE_CHECKING:
    from sipx.agent import AsyncUserAgent


class Routing:
    """Addressing and destination methods of :class:`~sipx.AsyncUserAgent`."""

    async def _with_via(
        self: AsyncUserAgent, request: Request, remote: Address
    ) -> Request:
        """Return ``request`` with our Via on top (new branch, rport)."""
        if isinstance(self.transport, TCPTransport):
            host, port = await self.transport.connect(remote)
        else:
            host, port = self._public_address(remote)
        parameters: list[tuple[str, str | None]] = [("branch", new_branch())]
        if self.settings.rport:
            parameters.append(("rport", None))
        via = Via(self.settings.transport.upper(), host, port, tuple(parameters))
        headers = Headers([("Via", str(via))])
        for name, value in request.headers:
            if name.lower() not in ("via", "v"):
                headers.add(name, value)
        return Request(request.method, request.uri, headers, request.body)

    async def _destination(self: AsyncUserAgent, request: Request) -> Address:
        """Resolve where ``request`` goes.

        The outbound proxy, else the first Route, else the Request-URI.

        Raises:
            TransportError: a ``sips:`` URI, which no transport here can
                carry, or a host that does not resolve.
        """
        routes = NameAddress.parse_all(request.headers.get_all("Route"))
        if self.settings.outbound_proxy:
            target = URI.parse(self.settings.outbound_proxy)
        elif routes and not routes[0].wildcard:
            target = routes[0].uri
        else:
            target = request.uri
        if "sips" in (target.scheme, request.uri.scheme):
            raise TransportError("sips: destinations are not supported")
        host = target.get_parameter("maddr") or target.host
        return await resolve(host, target.port or DEFAULT_PORT)

    def _public_address(self: AsyncUserAgent, remote: Address | None = None) -> Address:
        settings = self.settings
        if settings.public_address is not None:
            return settings.public_address
        if self._learned is not None:
            return self._learned
        local: Address = ("0.0.0.0", 0)
        if self._transport is not None:
            with contextlib.suppress(TransportError):  # TCP without a listener
                local = self._transport.local_address
        host = local[0]
        if host in ("0.0.0.0", "::"):
            host = route_source(remote[0] if remote else "192.0.2.1")
        return host, local[1]

    def _contact(self: AsyncUserAgent, aor: str) -> str:
        """Our Contact, for the REGISTER binding and for dialogs."""
        if self.settings.contact_uri:
            return NameAddress.parse(self.settings.contact_uri).to_wire()
        user = NameAddress.parse(aor).uri
        host, port = self._public_address()
        parameters: list[tuple[str, str | None]] = (
            []
            if self.settings.transport == "udp"
            else [("transport", self.settings.transport)]
        )
        uri = URI(
            scheme="sip",
            host=host,
            port=port or None,  # 0: not listening, so no port to give
            user=user.user if user else None,
            parameters=parameters,
        )
        return NameAddress(uri=uri).to_wire()
