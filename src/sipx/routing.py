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
import inspect
import socket
from dataclasses import replace
from typing import TYPE_CHECKING

from sipx.core.dialog import Dialog
from sipx.core.errors import TransportError
from sipx.core.message import Request, Response, new_branch
from sipx.core.message.framing import PING
from sipx.core.message.headers import Headers, Via
from sipx.core.message.uri import TEL_DOMAIN, URI, NameAddress, TelURI, tel_to_sip
from sipx.core.transaction import server_key
from sipx.trace import ENDS
from sipx.transport import (
    DEFAULT_PORT,
    DEFAULT_TLS_PORT,
    Address,
    TCPTransport,
    TLSTransport,
    is_ip,
    resolve,
    route_source,
)
from sipx.transport.base import resolve_all

if TYPE_CHECKING:
    from sipx.agent import AsyncUserAgent
    from sipx.settings import HookEvent

_MAPPED_KEPT = 64  # connections whose address behind a NAT is remembered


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
        if isinstance(self.transport, TCPTransport):
            self._name_connection(headers, (host, port))
        return Request(request.method, request.uri, headers, request.body)

    def _name_connection(
        self: AsyncUserAgent, headers: Headers, connection: Address
    ) -> None:
        """Put ``connection`` in a Contact of ours, which had to be made before it.

        An agent that does not listen can only be reached over it.
        """
        contact = headers.get("Contact")
        settings = self.settings
        if contact is None or settings.contact_uri or settings.public_address:
            return
        try:
            named = NameAddress.parse(contact)
            uri = named.uri
        except ValueError:  # "*", or a URI that is not SIP: the caller's own
            return
        if self._listens() or (uri.host, uri.port) != (self._home(), None):
            return
        host, port = self._mapped.get(connection, connection)
        named = NameAddress(
            uri=replace(uri, host=host, port=port),
            display_name=named.display_name,
            parameters=named.parameters,
        )
        headers.replace("Contact", named.to_wire())

    def _listens(self: AsyncUserAgent) -> bool:
        """Whether peers can send to an address of ours that is always the same."""
        if not isinstance(self._transport, TCPTransport):
            return self._transport is not None
        with contextlib.suppress(TransportError):
            return bool(self._transport.local_address)
        return False

    def _home(self: AsyncUserAgent) -> str:
        """The host of a Contact that waits for its connection, always the same."""
        self._home_host = self._home_host or route_source("192.0.2.1")
        return self._home_host

    def _learn(self: AsyncUserAgent, via: Via) -> None:
        """Keep the address the peer saw our request come from (RFC 3581)."""
        if self.settings.public_address or not via.received or not via.rport:
            return
        seen = (via.received, via.rport)
        self._learned = self._learned or seen
        if isinstance(self._transport, TCPTransport):
            self._mapped[via.host, via.port or 0] = seen
            if len(self._mapped) > _MAPPED_KEPT:
                del self._mapped[next(iter(self._mapped))]

    async def _ping(self: AsyncUserAgent, answered: Response) -> bool:
        """Send a keep-alive where the ``answered`` request went (RFC 5626 §4.4.1).

        Returns whether it had to go over another connection, on which the
        peer does not know us yet. An agent that listens does not care.
        """
        request = answered.request
        if request is None:
            return False
        remote = await self._destination(request)
        await self.transport.send(PING, remote)
        if self._listens() or not isinstance(self.transport, TCPTransport):
            return False
        via = request.via
        return self.transport.connected_from(remote) != (via.host, via.port)

    def _carries(self: AsyncUserAgent, uri: URI) -> bool:
        """Whether our transport is the one ``uri`` asks for."""
        ours = self.settings.transport
        wanted = (uri.get_parameter("transport") or ours).lower()
        if uri.scheme == "sips":  # transport=tcp there means TLS over TCP
            return ours == "tls" and wanted in ("tls", "tcp")
        return wanted == ours

    async def _destination(self: AsyncUserAgent, request: Request) -> Address:
        """Resolve where ``request`` goes.

        The outbound proxy, else the first Route, else the Request-URI. In a
        dialog whose next hop is a strict router, that hop already is the
        Request-URI and Route holds what comes after it (§12.2.1.1).

        Raises:
            TransportError: a ``sips:`` URI and our transport is not TLS, a
                URI whose ``transport`` is not ours, or a host that does not
                resolve.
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
        ours = self.settings.transport
        if "sips" in (target.scheme, request.uri.scheme) and ours != "tls":
            raise TransportError("sips: destinations need the tls transport")
        if not self._carries(target):
            raise TransportError(f"the destination needs a transport other than {ours}")
        if ours == "tls":  # the name, which the certificate is checked for
            if target.has_parameter("maddr"):
                raise TransportError("maddr is not supported over TLS")
            address = target.host.lower(), target.port or DEFAULT_TLS_PORT
            if is_ip(target.host):
                address = await resolve(*address)
            transport = self._transport
            if (
                request.to_tag is None
                and isinstance(transport, TLSTransport)
                and transport.is_inbound(address)
            ):
                raise TransportError("the peer at that address was not verified")
            return address
        host = target.get_parameter("maddr") or target.host
        port = target.port or DEFAULT_PORT
        if isinstance(self._transport, TCPTransport):
            transport = self._transport
            # Where we are connected first: a dead address can take seconds.
            *others, last = sorted(
                await resolve_all(host, port),
                key=lambda address: transport.connected_from(address) is None,
            )
            for address in others:
                with contextlib.suppress(TransportError):
                    await transport.connect(address)
                    return address
            return last  # sending to it connects, and reports a failure
        if self._transport is None:
            return await resolve(host, port)
        bound = self._transport.local_address[0]
        family = socket.AF_INET6 if ":" in bound else socket.AF_INET
        return await resolve(host, port, family)

    async def _emit(
        self: AsyncUserAgent,
        event: HookEvent,
        message: Request | Response,
        remote: Address,
    ) -> None:
        """Run the hooks of ``event``, with :data:`~sipx.trace.ENDS` set."""
        if not (hooks := self.event_hooks[event]):
            return
        token = ENDS.set((self._near(remote), remote))
        try:
            for hook in hooks:
                result = hook(message)
                if inspect.isawaitable(result):
                    await result
        finally:
            ENDS.reset(token)

    def _near(self: AsyncUserAgent, remote: Address) -> Address | None:
        """This side's own address towards ``remote``, whatever a NAT makes of it."""
        if isinstance(self._transport, TCPTransport):
            return self._transport.connected_from(remote)
        try:
            host, port = self.transport.local_address
        except TransportError:  # closed while the message was on its way
            return None
        return route_source(remote[0]) if host in ("0.0.0.0", "::") else host, port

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

    def _contact(
        self: AsyncUserAgent,
        owner: str | Dialog,
        secure: bool = False,
        connection: Address | None = None,
    ) -> str:
        """Our Contact, for the REGISTER binding and for dialogs.

        ``owner`` is our address or the dialog. It is a ``sips:`` URI when the
        request or dialog is ``secure`` (RFC 3261 §8.1.1.8, §12.1.1). An agent
        that does not listen is at the ``connection`` the message goes over;
        without it, :meth:`_name_connection` puts that in later.
        """
        if self.settings.contact_uri:
            return NameAddress.parse(self.settings.contact_uri).to_wire()
        if isinstance(owner, Dialog):
            owner, secure = owner.local.to_wire(), owner.secure
        user = NameAddress.parse(owner, tel_domain=TEL_DOMAIN).uri  # only its user
        if self.settings.public_address or self._listens() or self._transport is None:
            host, port = self._public_address()
        elif connection is not None:
            host, port = self._mapped.get(connection, connection)
        else:
            host, port = self._home(), 0
        parameters: list[tuple[str, str | None]] = (
            []
            if secure or self.settings.transport == "udp"
            else [("transport", self.settings.transport)]
        )
        uri = URI(
            scheme="sips" if secure else "sip",
            host=host,
            port=port or None,  # 0: not listening, so no port to give
            user=user.user if user else None,
            parameters=parameters,
        )
        return NameAddress(uri=uri).to_wire()

    def _add_contact(
        self: AsyncUserAgent, request: Request, response: Response
    ) -> None:
        """Give our response that creates a dialog a Contact, unless it has one."""
        if "Contact" in response.headers:
            return
        connection = None
        exchange = self._server_exchanges.get(server_key(request))
        if exchange is not None and isinstance(self.transport, TCPTransport):
            connection = self.transport.connected_from(exchange.source)
        aor, secure = response.to_address.to_wire(), request.uri.scheme == "sips"
        response.headers.add("Contact", self._contact(aor, secure, connection))
