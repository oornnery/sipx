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
import socket
from dataclasses import replace
from typing import TYPE_CHECKING

from sipx.core.errors import TransportError
from sipx.core.message import Request, new_branch
from sipx.core.message.headers import Headers, Via
from sipx.core.message.uri import TEL_DOMAIN, URI, NameAddress, TelURI, tel_to_sip
from sipx.transport import DEFAULT_PORT, Address, TCPTransport, resolve, route_source
from sipx.transport.base import resolve_all

if TYPE_CHECKING:
    from sipx.agent import AsyncUserAgent


class Routing:
    """Addressing and destination methods of :class:`~sipx.AsyncUserAgent`."""

    def _target(self: AsyncUserAgent, uri: str | URI) -> URI:
        """``uri`` as a SIP URI, a ``tel:`` number at a domain that routes it."""
        if isinstance(uri, URI):
            target = uri
        elif uri[:4].lower() == "tel:":
            target = tel_to_sip(TelURI.parse(uri), TEL_DOMAIN)
        else:
            target = URI.parse(uri)
        if target.scheme == "sips" or target.host != TEL_DOMAIN:
            return target
        home = self.settings.aor or self.settings.outbound_proxy
        if home is None:
            raise ValueError("a tel: number needs settings.aor or outbound_proxy")
        domain = NameAddress.parse(home).uri
        return replace(target, scheme=domain.scheme, host=domain.host, port=domain.port)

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

        The outbound proxy, else the first Route, else the Request-URI. In a
        dialog whose next hop is a strict router, that hop already is the
        Request-URI and Route holds what comes after it (§12.2.1.1).

        Raises:
            TransportError: a ``sips:`` URI, which no transport here can
                carry, one whose ``transport`` is not ours, or a host that
                does not resolve.
        """
        routes = NameAddress.parse_all(request.headers.get_all("Route"))
        first = routes[0].uri if routes and not routes[0].wildcard else None
        # shortcut: a strict router followed by a loose one is not seen here;
        # have the dialog give the next hop when such a route set shows up.
        if first and request.to_tag is not None and not first.has_parameter("lr"):
            first = None
        if self.settings.outbound_proxy:
            target = URI.parse(self.settings.outbound_proxy)
        else:
            target = first or request.uri
        if "sips" in (target.scheme, request.uri.scheme):
            raise TransportError("sips: destinations are not supported")
        ours = self.settings.transport
        if (target.get_parameter("transport") or ours).lower() != ours:
            raise TransportError(f"the destination needs a transport other than {ours}")
        host = target.get_parameter("maddr") or target.host
        port = target.port or DEFAULT_PORT
        if isinstance(self._transport, TCPTransport):
            *others, last = await resolve_all(host, port)
            for address in others:
                with contextlib.suppress(TransportError):
                    await self._transport.connect(address)
                    return address
            return last  # sending to it connects, and reports a failure
        if self._transport is None:
            return await resolve(host, port)
        bound = self._transport.local_address[0]
        family = socket.AF_INET6 if ":" in bound else socket.AF_INET
        return await resolve(host, port, family)

    def _public_address(self: AsyncUserAgent, remote: Address | None = None) -> Address:
        settings = self.settings
        if settings.public_address is not None:
            return settings.public_address
        if self._learned is not None:
            if isinstance(self._transport, TCPTransport):
                # The learned port is that of one outgoing connection; new
                # ones are accepted on the listening port. Not listening, it
                # still names the connection the peer already has.
                with contextlib.suppress(TransportError):
                    return self._learned[0], self._transport.local_address[1]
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
        user = NameAddress.parse(aor, tel_domain=TEL_DOMAIN).uri  # only its user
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
