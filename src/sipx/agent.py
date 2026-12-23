"""The asyncio SIP user agent: :class:`AsyncUserAgent`.

:class:`AsyncUserAgent` puts the sans-I/O pieces together over one transport.
As a UAC it sends requests and returns the final response, the way
``httpx.AsyncClient`` does for HTTP::

    async with AsyncUserAgent("sip:alice@example.com") as ua:
        response = await ua.options("sip:bob@example.com")
        print(response.status_code, response.reason)

Provisional responses are kept in ``response.history``, followed by any
401/407 challenges that ``auth`` answered. ``event_hooks`` run on every
request and response, sent or received.

As a UAS it answers requests with handlers registered per method::

    @ua.on("MESSAGE")
    async def handle(request: Request) -> int:
        return 200

Without a handler, OPTIONS gets ``200 OK`` with ``Allow`` and other methods
``501 Not Implemented``. BYE and CANCEL for dialogs and INVITEs this client
knows are answered automatically.

Inside a dialog, :meth:`Call.reinvite`, :meth:`~Call.update`,
:meth:`~Call.hold` and :meth:`~Call.resume` send new offers.
Re-offers from the peer go to :meth:`Call.on_offer`, or for a dialog
without a :class:`Call` to the ``"INVITE"`` or ``"UPDATE"`` handler.
Without either they are answered from this side's last SDP, mirroring hold
and resume (:func:`sipx.core.sdp.answer_update`). Crossing offers get ``491``
and are retried after the random wait of RFC 3261 §14.1.

The class is split by job; each part is a mixin in its own module:

 * :mod:`sipx.settings`: :class:`Settings` and the hook types.
 * :mod:`sipx.routing`: destination, Via, Contact (RFC 3581).
 * :mod:`sipx.uas`: receiving and answering requests.
 * :mod:`sipx.offers`: answering re-offers.
 * :mod:`sipx.invite`: INVITE dialogs, re-offers, session timers.
 * this module: lifecycle, sending requests and the transaction plumbing.

Each live transaction has a task for its timers (:mod:`sipx.core.transaction`).

RFCs observed here:

 * RFC 3261: SIP: Session Initiation Protocol (§8, §9, §10, §12-§18)
 * RFC 3327: Path (Supported: path on REGISTER)
 * RFC 3581: An Extension to SIP for Symmetric Response Routing (rport)
 * RFC 3608: Service Route Discovery During Registration
 * RFC 5626: Managing Client-Initiated Connections (§4.4.1 CRLF keepalive)
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Self, Unpack, get_args
from urllib.parse import unquote as unquote_percent

from sipx.call import Call, IncomingCall
from sipx.core.auth import AuthDigest
from sipx.core.dialog import Dialog, DialogId, dialog_id_of
from sipx.core.errors import SipError, SipTimeoutError, TransactionError, TransportError
from sipx.core.ext.events import Event
from sipx.core.ext.prack import RSeqTracker
from sipx.core.ext.replaces import Replaces, with_replaces
from sipx.core.message import Request, Response, new_call_id, new_tag
from sipx.core.message.headers import CSeq, HeaderInput, Headers, canonical_name
from sipx.core.message.uri import TEL_DOMAIN, URI, NameAddress
from sipx.core.transaction import (
    Action,
    ClientTransactionMachine,
    Deliver,
    Send,
    ServerTransactionMachine,
    TimedOut,
    client_key,
)
from sipx.helpers import _encode, _Exchange, _host, _q, _SessionTimer, opening
from sipx.invite import Calls
from sipx.managed import EventPublishing, Registration, Subscription, Transfer
from sipx.offers import Offers
from sipx.routing import Routing
from sipx.settings import EventHooks, Handler, Hook, HookEvent, Options, Settings
from sipx.transport import Address, Transport, create_transport
from sipx.uas import Uas

_HOOK_EVENTS: tuple[HookEvent, ...] = get_args(HookEvent.__value__)
_CONTACT_METHODS = frozenset({"INVITE", "REGISTER", "SUBSCRIBE", "REFER"})
# Dropped when a redirect resends a request: they are for the old target.
_PER_TARGET = frozenset({"via", "authorization", "proxy-authorization"})
# URI header fields never copied into a request (RFC 3261 §19.1.5).
_URI_HEADERS_IGNORED = frozenset(
    {
        "via", "from", "to", "call-id", "cseq", "max-forwards", "contact",
        "route", "record-route", "content-length", "authorization",
        "proxy-authorization", "body",
    }
)  # fmt: skip
_TO_PARAMS_IGNORED = frozenset({"lr", "maddr", "method", "transport", "ttl"})  # §19.1.1


class AsyncUserAgent(Calls, Uas, Offers, Routing, EventPublishing):
    """Asynchronous SIP user agent (UAC and UAS) over one transport.

    Args:
        aor: the address of record, ``"sip:1001@pbx.example.com"``: From of
            every request and the default registrar's domain.
        auth: credentials for 401/407 challenges (RFC 8760), a
            ``(username, password)`` tuple or an :class:`AuthDigest`.
        event_hooks: ``{"request": [...], "response": [...], ...}``, keyed
            by :data:`HookEvent`. Hooks receive the message and may be sync
            or async.
        options: any other :class:`Settings` field, ``transport="tcp"``,
            ``local_address=("0.0.0.0", 5060)``, ``timeout=10`` and so on.
            The result is :attr:`settings`.
    """

    def __init__(
        self,
        aor: str | None = None,
        *,
        auth: AuthDigest | tuple[str, str] | None = None,
        event_hooks: EventHooks | None = None,
        **options: Unpack[Options],
    ) -> None:
        settings = Settings(aor=aor, **options)
        if isinstance(auth, tuple):
            auth = AuthDigest(*auth)
        if settings.transport.lower() not in ("udp", "tcp", "tls"):
            raise ValueError("unknown transport: use udp, tcp or tls")
        unknown = set(event_hooks or ()) - set(_HOOK_EVENTS)
        if unknown:
            raise ValueError("unknown event hook")
        self.settings = settings
        self.auth = auth
        self.event_hooks: dict[HookEvent, list[Hook]] = {
            name: list((event_hooks or {}).get(name, ())) for name in _HOOK_EVENTS
        }
        self.dialogs: dict[DialogId, Dialog] = {}
        self._transport: Transport | None = None
        self._receiver: asyncio.Task[None] | None = None
        self._tasks: set[asyncio.Task[object]] = set()
        self._abandoned: set[asyncio.Task[object]] = set()  # INVITEs being cancelled
        self._client_exchanges: dict[
            tuple[str, str], _Exchange[ClientTransactionMachine]
        ] = {}
        self._server_exchanges: dict[
            tuple[str, str, str], _Exchange[ServerTransactionMachine]
        ] = {}
        # INVITEs without a final response, by Call-ID, for cancel().
        self._pending_invites: dict[str, _Exchange[ClientTransactionMachine]] = {}
        self._handlers: dict[str, Handler] = {}
        self._learned: Address | None = None
        self._mapped: dict[Address, Address] = {}  # the same, per TCP connection
        self._home_host = ""
        # UAS 2xx awaiting ACK, by dialog and INVITE CSeq.
        self._acks: dict[tuple[DialogId, int], asyncio.Event] = {}
        # CSeq of the INVITE whose 2xx made the offer in _sdp, until answered.
        self._offered: dict[DialogId, int] = {}
        # Late-offer calls whose 2xx carried our offer: the ACK's SDP answer.
        self._late_answers: dict[tuple[DialogId, int], asyncio.Future[bytes]] = {}
        # Early dialogs of INVITEs we sent, and their RSeq state (RFC 3262).
        self._early: dict[DialogId, Dialog] = {}
        self._rseq = RSeqTracker()
        # Reliable provisionals we sent, by (Call-ID, RSeq, CSeq).
        self._unacked: dict[tuple[str, int, int], asyncio.Future[Request]] = {}
        # INVITEs by the early dialogs of our 1xx, for a BYE to one (§15).
        self._ringing: dict[DialogId, _Exchange[ServerTransactionMachine]] = {}
        # Handles that NOTIFYs are routed to.
        self._subscriptions: dict[DialogId, Subscription] = {}
        self._pending_subscriptions: dict[str, Subscription] = {}  # by Call-ID
        # Subscriptions we serve, by the SUBSCRIBE's Call-ID and From tag.
        # The value is (dialog, expiry deadline, whether the dialog is ours).
        self._notifying: dict[tuple[str, str | None], tuple[Dialog, float, bool]] = {}
        self._transfers: dict[DialogId, Transfer] = {}
        # Call objects to tell when their dialog ends, and INVITEs an
        # on_call handler is answering, by server transaction key.
        self._calls: dict[DialogId, Call] = {}
        self._app_invite = False  # the "INVITE" slot holds on_call
        self._incoming: dict[tuple[str, str, str], IncomingCall] = {}
        # Out-of-dialog INVITE (server key) -> the dialog its Replaces names.
        self._replacing: dict[tuple[str, str, str], Dialog] = {}
        # Our last SDP per dialog, and re-offers in flight.
        self._sdp: dict[DialogId, bytes] = {}
        self._offering: set[DialogId] = set()
        self._answering: set[DialogId] = set()
        self._timers: dict[DialogId, _SessionTimer] = {}
        # Learned from the registrar's 2xx (RFC 3608).
        self._service_route: tuple[str, ...] = ()
        # (From tag, Call-ID, CSeq) of live out-of-dialog server transactions.
        self._merges: dict[tuple[str | None, str, str], tuple[str, str, str]] = {}

    # -- lifecycle -------------------------------------------------------

    async def __aenter__(self) -> Self:
        await self.open()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    @property
    def is_closed(self) -> bool:
        """``True`` before :meth:`open` and after :meth:`aclose`."""
        return self._transport is None

    @property
    def transport(self) -> Transport:
        """The open transport.

        Raises:
            TransactionError: the client is not open.
        """
        if self._transport is None:
            raise TransactionError("client is not open")
        return self._transport

    async def open(self) -> None:
        """Open the transport and start receiving. Idempotent."""
        if self._transport is not None:
            return
        settings = self.settings
        transport = create_transport(
            settings.transport,
            settings.listen_address,
            limits=settings.limits,
            connect_timeout=settings.connect_timeout,
            **settings.tls_files,
        )
        await transport.open()
        transport.on_unreachable = self._unreachable
        self._transport = transport
        self._receiver = asyncio.create_task(self._receive_loop())

    async def aclose(self) -> None:
        """Stop all transactions, after any CANCEL due, and close. Idempotent."""
        try:
            await self._cancels_sent()
        finally:
            await self._close()

    async def _close(self) -> None:
        transport, self._transport = self._transport, None
        if transport is None:
            return
        tasks = [*self._tasks, *([self._receiver] if self._receiver else [])]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for call in list(self._calls.values()):  # wakes wait(); no BYE is sent
            self._end_dialog(call.dialog, "local", "the user agent closed")
        for exchange in self._client_exchanges.values():
            exchange.inbox.put_nowait(None)
        self._client_exchanges.clear()
        self._server_exchanges.clear()
        self._ringing.clear()
        await transport.close()

    # -- UAS registration ------------------------------------------------

    def on(self, method: str) -> Callable[[Handler], Handler]:
        """Decorator registering an async handler for incoming ``method``.

        The handler returns a :class:`Response`, a status code, a
        ``(status, reason)`` pair, or ``None`` for ``200 OK``. Outside a
        dialog the To tag is added when the response has none. An exception
        derived from :class:`SipError` or :class:`ValueError` becomes ``500``.

        ``"INVITE"`` is the message level: it gets the raw request and
        builds the answer, as a proxy or redirect server does. It also gets
        the re-INVITEs of dialogs without a :class:`Call`;
        ``request.to_tag`` is set for those. :meth:`on_call` is the app
        level and takes the same slot, so registering both raises
        :class:`ValueError`.
        """

        def register(handler: Handler) -> Handler:
            method_ = method.upper()
            if method_ == "INVITE" and method_ in self._handlers:
                raise ValueError(
                    'an INVITE handler is already set; use on("INVITE") or on_call'
                )
            self._handlers[method_] = handler
            return handler

        return register

    # -- UAC API ---------------------------------------------------------

    def build_request(
        self,
        method: str,
        uri: str | URI,
        *,
        headers: HeaderInput = (),
        body: bytes = b"",
    ) -> Request:
        """Build an out-of-dialog request with this client's defaults.

        Via is added when the request is sent. ``headers`` replace defaults of
        the same name, and a name given more than once keeps every value; a
        From given there without a tag gets one (RFC 3261 §8.1.1.3). Once a
        registration returned a Service-Route, requests other than REGISTER
        carry it as Route (RFC 3608 §6).

        Header fields in the URI (``sip:carol@x?Replaces=...``, as a
        Refer-To gives them) move into the request, unescaped, except the
        ones that define the transaction or dialog (RFC 3261 §19.1.5).

        A ``tel:`` number, such as the From of a call out of a gateway, goes to
        the domain of ``aor``, else of the proxy (§19.1.6), or ``ValueError``.
        """
        method = method.upper()
        target = self._target(uri)
        uri_headers = [
            (name, unquote_percent(value))
            for name, value in target.headers
            if canonical_name(name) not in _URI_HEADERS_IGNORED
        ]
        target = replace(target, headers=())
        public = self._public_address()
        aor = self.settings.aor or f"sip:anonymous@{_host(public[0])}"
        kept = [p for p in target.parameters if p[0].lower() not in _TO_PARAMS_IGNORED]
        to = NameAddress(uri=replace(target, parameters=tuple(kept)))
        if method == "REGISTER":
            to = NameAddress.parse(aor)
            if target.user is not None:
                target = URI(scheme=target.scheme, host=target.host, port=target.port)
        fields = Headers(
            [
                ("Max-Forwards", "70"),
                ("From", f"{NameAddress.parse(aor).to_wire()};tag={new_tag()}"),
                ("To", to.to_wire()),
                ("Call-ID", new_call_id()),
                ("CSeq", str(CSeq(1, method))),
            ]
        )
        if self._service_route and method != "REGISTER":
            for route in self._service_route:
                fields.add("Route", route)
        if method in _CONTACT_METHODS:
            fields.add("Contact", self._contact(aor, target.scheme == "sips"))
        if method == "REGISTER":
            fields.add("Supported", "path")
        if self.settings.user_agent:
            fields.add("User-Agent", self.settings.user_agent)
        for name, value in self.settings.headers:
            fields.add(name, value)
        fields.update(uri_headers)
        fields.update(headers)
        sender = NameAddress.parse(fields.first("From"), tel_domain=TEL_DOMAIN)
        if sender.tag is None:  # a From passed in ``headers`` still needs one
            fields.replace("From", f"{sender.to_wire()};tag={new_tag()}")
        return Request(method, target, fields, body)

    async def request(
        self,
        method: str,
        uri: str | URI,
        *,
        headers: HeaderInput = (),
        body: bytes | str = b"",
        timeout: float | None = None,
    ) -> Response:
        """Send a request and return its final response.

        ``str`` bodies are UTF-8 encoded. For INVITE use :meth:`call`,
        which also creates the dialog and sends the ACK.

        Raises:
            SipTimeoutError: no final response in time.
            TransportError: the request could not be sent.
        """
        request = self.build_request(method, uri, headers=headers, body=_encode(body))
        return await self.send(request, timeout=timeout)

    async def send(self, request: Request, *, timeout: float | None = None) -> Response:
        """Send a fully built request, answering auth challenges.

        The request goes to its first Route (loose routing) or else its
        Request-URI. Returns the final response with provisionals and
        answered challenges in ``history``.

        With ``settings.max_redirects`` a 300, 301 or 302 is followed
        (RFC 3261 §8.1.3.4): the request is sent again to the redirect's
        best Contact (highest ``q``) with the same Call-ID, From and To and
        the next CSeq. Each 3xx followed goes into ``history``; a Contact
        already tried is skipped, and when none is left the 3xx is
        returned.
        """
        if request.method == "ACK":
            raise TransactionError("use ack() to send ACK")
        return await self._send(request, timeout, [])

    async def _send(
        self, request: Request, timeout: float | None, history: list[Response]
    ) -> Response:
        """Do :meth:`send`; ``history`` is filled in even when it raises."""
        tried = [request.uri]
        while True:
            response = await self._authenticated(request, timeout, history)
            if len(tried) > self.settings.max_redirects:
                break
            target = self._redirect_target(response, tried)
            if target is None:
                break
            tried.append(target)
            history.append(response)
            sent = response.request or request
            fields = Headers(
                (name, value)
                for name, value in sent.headers
                if canonical_name(name) not in _PER_TARGET
            )
            fields.replace("CSeq", str(CSeq(sent.cseq.number + 1, sent.method)))
            if "Contact" in request.headers:  # the sent one names its connection
                fields.replace("Contact", request.headers["Contact"])
            request = Request(sent.method, target, fields, sent.body)
            self._number_in_dialog(request)
        response.history = history
        return response

    def _number_in_dialog(self, request: Request) -> None:
        """Give a request sent again the next CSeq of its dialog (§12.2.1.1)."""
        dialog_id = dialog_id_of(request, incoming=False)
        if dialog_id is None:
            return
        dialog = self.dialogs.get(dialog_id) or self._early.get(dialog_id)
        if dialog is None:
            return
        dialog.local_cseq += 1
        if request.method == "INVITE":
            dialog.invite_cseq = dialog.local_cseq
        request.headers.replace("CSeq", str(CSeq(dialog.local_cseq, request.method)))

    def _redirect_target(self, response: Response, tried: list[URI]) -> URI | None:
        """The untried SIP Contact of a 300-302 with the highest ``q``."""
        if response.status_code not in (300, 301, 302):
            return None
        try:
            contacts = NameAddress.parse_all(
                response.headers.get_all("Contact"), limits=self.settings.limits
            )
        except SipError:
            return None
        schemes = ("sips",) if tried[0].scheme == "sips" else ("sip", "sips")
        sent = response.request
        # A proxy takes the request from here, whatever the Contact's transport.
        proxied = bool(self.settings.outbound_proxy) or (
            sent is not None and "Route" in sent.headers
        )
        candidates = [
            contact
            for contact in contacts
            if not contact.wildcard
            and contact.uri.scheme in schemes
            and (
                (proxied and contact.uri.scheme == "sip") or self._carries(contact.uri)
            )
            and contact.uri not in tried
        ]
        if not candidates:
            return None
        return max(candidates, key=_q).uri  # max() keeps the first of equal q

    async def _authenticated(
        self, request: Request, timeout: float | None, history: list[Response]
    ) -> Response:
        """Run ``request``, answering 401/407 with ``auth``; extends ``history``."""
        flow = self.auth.auth_flow(request) if self.auth else None
        current = next(flow) if flow else request
        while True:
            response = await self._transact(current, timeout)
            history += response.history
            if flow is None or response.status_code not in (401, 407):
                break
            try:
                current = flow.send(response)
            except StopIteration:
                break
            self._number_in_dialog(current)
            history.append(response)
        return response

    async def options(
        self,
        uri: str | URI,
        *,
        headers: HeaderInput = (),
        timeout: float | None = None,
    ) -> Response:
        """Send OPTIONS (RFC 3261 §11)."""
        return await self.request("OPTIONS", uri, headers=headers, timeout=timeout)

    async def message(
        self,
        uri: str | URI,
        body: str | bytes,
        *,
        content_type: str = "text/plain;charset=utf-8",
        headers: HeaderInput = (),
        timeout: float | None = None,
    ) -> Response:
        """Send an instant message (RFC 3428)."""
        fields = Headers(headers)
        fields.replace("Content-Type", content_type)
        return await self.request(
            "MESSAGE", uri, headers=fields, body=body, timeout=timeout
        )

    @opening
    async def register(
        self,
        uri: str | URI | None = None,
        *,
        expires: int = 3600,
        keepalive: float | None = None,
        headers: HeaderInput = (),
    ) -> Registration:
        """Register with ``uri`` and keep the binding refreshed (RFC 3261 §10).

        Without ``uri`` the registrar is the domain of ``settings.aor``
        (§10.2: ``sip:1001@pbx.example.com`` registers at
        ``sip:pbx.example.com``). A single REGISTER without refreshes is
        ``ua.request("REGISTER", uri)``.

        ``keepalive`` sends a CRLF ping to the registrar every that many
        seconds (RFC 5626). Close the returned :class:`Registration` (or
        use ``async with``) to unregister.

        A ``Service-Route`` in the 2xx becomes the Route of new requests
        (RFC 3608).

        Raises:
            ValueError: no ``uri`` and no ``settings.aor``.
            StatusError: the registrar refused the first REGISTER.
        """
        if uri is None:
            if self.settings.aor is None:
                raise ValueError("register() needs a uri or settings.aor")
            aor = URI.parse(self.settings.aor)
            uri = URI(scheme=aor.scheme, host=aor.host, port=aor.port)
        fields = Headers(headers)
        fields.replace("Expires", str(expires))
        request = self.build_request("REGISTER", uri, headers=fields)
        registration = Registration(self, request, expires, keepalive)
        await registration._start()
        return registration

    @opening
    async def subscribe(
        self,
        uri: str | URI,
        event: str,
        *,
        expires: int = 3600,
        accept: str | None = None,
        headers: HeaderInput = (),
    ) -> Subscription:
        """Subscribe to ``event`` at ``uri`` and keep it refreshed (RFC 6665).

        NOTIFYs are answered and queued on the returned
        :class:`Subscription`.

        Raises:
            ParseError: ``event`` is not a valid Event value.
            StatusError: the notifier refused the SUBSCRIBE.
        """
        parsed = Event.parse(event)
        fields = Headers(headers)
        fields.replace("Event", str(parsed))
        fields.replace("Expires", str(expires))
        if accept is not None:
            fields.replace("Accept", accept)
        request = self.build_request("SUBSCRIBE", uri, headers=fields)
        subscription = Subscription(self, request, parsed)
        await subscription._start()
        return subscription

    async def _refer(
        self,
        response_or_dialog: Response | Dialog,
        refer_to: str | URI,
        *,
        replaces: Dialog | None = None,
        headers: HeaderInput = (),
    ) -> Transfer:
        """Ask the peer of a dialog to contact ``refer_to`` (RFC 3515).

        ``await transfer.wait()`` returns the final status the peer reports
        for its request to ``refer_to``.

        With ``replaces``, another dialog of this agent with the party at
        ``refer_to``, the transfer is attended: Refer-To carries
        ``?Replaces=`` naming that dialog, so the peer's INVITE takes its
        place and the target ends it (RFC 3891 §6.1).

        Raises:
            StatusError: the peer refused the REFER.
        """
        dialog = (
            response_or_dialog
            if isinstance(response_or_dialog, Dialog)
            else self._dialog_for(response_or_dialog)
        )
        target = refer_to if isinstance(refer_to, URI) else URI.parse(refer_to)
        if replaces is not None:
            target = with_replaces(target, Replaces.for_dialog(replaces))
        fields = Headers(headers)
        fields.replace("Refer-To", NameAddress(uri=target).to_wire())
        fields.replace("Contact", self._contact(dialog))
        request = dialog.create_request("REFER", headers=fields)
        transfer = Transfer(self, dialog)
        await transfer._start(request)
        return transfer

    # -- client transactions ---------------------------------------------

    async def _transact(
        self,
        request: Request,
        timeout: float | None,
        *,
        remote: Address | None = None,
    ) -> Response:
        """Run one client transaction to its final response.

        ``remote`` is given only for CANCEL, which must keep the INVITE's Via
        and destination (§9.1). Every other request gets a fresh Via.
        """
        if remote is None:
            remote = await self._destination(request)
            request = await self._with_via(request, remote)
        tx = ClientTransactionMachine(
            request, reliable=self.transport.reliable, **self._rfc_timers()
        )
        exchange = _Exchange(tx, remote)
        key = client_key(request)
        self._client_exchanges[key] = exchange
        invite = request.method == "INVITE"
        if invite:
            self._pending_invites[request.call_id] = exchange
        try:
            await self._emit("request", request)
            await self._perform(exchange, tx.start(asyncio.get_running_loop().time()))
        except BaseException:  # never sent: no timer will forget it
            self._client_exchanges.pop(key, None)
            if invite:
                self._pending_invites.pop(request.call_id, None)
            raise
        self.spawn(
            self._run_timers(exchange, lambda: self._client_exchanges.pop(key, None))
        )
        limit = timeout if timeout is not None else self.settings.timeout
        provisionals: list[Response] = []
        try:
            try:
                async with asyncio.timeout(limit):
                    return await self._final(exchange, provisionals)
            except SipTimeoutError:
                raise  # Timer B or F fired, or the client closed
            except TimeoutError:
                if invite and provisionals:  # Timer C
                    return await self._cancel_ringing(exchange, provisionals)
                raise SipTimeoutError(
                    "no final response" if provisionals else "no response"
                ) from None
        except BaseException:
            # Nobody waits for the INVITE any more: stop the phone ringing (§9.1).
            over = exchange.finished or tx.terminated or self.is_closed
            if invite and not over:
                self._abandon_later(exchange, ringing=bool(provisionals))
            raise
        finally:
            if invite:
                self._pending_invites.pop(request.call_id, None)

    def _rfc_timers(self) -> dict[str, float]:
        """T1, T2 and T4 from the settings, as transaction keywords."""
        s = self.settings
        return {"t1": s.t1, "t2": s.t2, "t4": s.t4}

    def _unreachable(self, remote: Address) -> None:
        """Fail the transactions waiting on a destination ICMP rejected."""
        for exchange in list(self._client_exchanges.values()):
            if exchange.remote == remote and not exchange.finished:
                exchange.error = TransportError("destination unreachable")
                exchange.inbox.put_nowait(None)

    async def _final(
        self, exchange: _Exchange, provisionals: list[Response]
    ) -> Response:
        """Read the exchange inbox until the final response."""
        request = exchange.tx.request
        while True:
            response = await exchange.inbox.get()
            if response is None:
                if exchange.error is not None:
                    raise exchange.error
                raise SipTimeoutError(
                    "no final response" if provisionals else "no response"
                )
            response.request = request
            if response.is_provisional:
                if request.method == "INVITE":
                    self._on_early(exchange, response)
                provisionals.append(response)
                await self._emit("provisional", response)
                continue
            response.history = provisionals
            exchange.finished = True
            try:
                await self._emit("response", response)
            except BaseException:  # the caller never sees the 2xx: end its call
                if request.method == "INVITE" and response.is_success:
                    early = exchange.early.get(response.to_tag)
                    self.spawn(self._end_fork(request, response, early))
                raise
            return response

    async def _run_timers(
        self, exchange: _Exchange, forget: Callable[[], object]
    ) -> None:
        """Fire the transaction's timers until it terminates, then forget it."""
        loop = asyncio.get_running_loop()
        tx = exchange.tx
        try:
            while not tx.terminated:
                deadline = tx.next_deadline
                exchange.wake.clear()
                delay = None if deadline is None else max(0.0, deadline - loop.time())
                try:
                    async with asyncio.timeout(delay):
                        await exchange.wake.wait()
                except TimeoutError:
                    await self._perform(exchange, tx.poll(loop.time()))
        finally:
            forget()
            exchange.inbox.put_nowait(None)

    async def _perform(self, exchange: _Exchange, actions: list[Action]) -> None:
        try:
            for action in actions:
                match action:
                    case Send(message=message):
                        await self.transport.send(message.to_bytes(), exchange.remote)
                    case Deliver(response=response):
                        await self._deliver(exchange, response)
                    case TimedOut():
                        exchange.inbox.put_nowait(None)
        finally:  # a failed send still moved the timers
            exchange.wake.set()

    async def _deliver(self, exchange: _Exchange, response: Response) -> None:
        if not exchange.finished:
            exchange.inbox.put_nowait(response)
        elif response.is_success and exchange.acks:
            tag = response.to_tag
            if tag not in exchange.acks:
                # A second fork answered too: ACK it and end it.
                exchange.acks[tag] = None
                early = exchange.early.get(tag)
                self.spawn(self._end_fork(exchange.tx.request, response, early))
            elif (ack := exchange.acks[tag]) is not None:
                # Our ACK was lost: the 2xx is being retransmitted.
                # It follows the dialog's route, not the INVITE's (§13.2.2.4).
                remote = await self._destination(ack)
                await self.transport.send(ack.to_bytes(), remote)

    # -- helpers ---------------------------------------------------------

    async def _emit(self, event: HookEvent, message: Request | Response) -> None:
        for hook in self.event_hooks[event]:
            result = hook(message)
            if inspect.isawaitable(result):
                await result

    def spawn(self, coroutine: Awaitable[object]) -> asyncio.Task[object]:
        """Run ``coroutine`` in the background, for as long as this agent is open.

        For work that continues after a handler returns its response: a
        NOTIFY after the 200 of a SUBSCRIBE, audio after the 200 of an
        INVITE, the new call a REFER asks for. The agent keeps a reference
        (a bare ``asyncio.create_task`` can be garbage collected while it
        runs) and :meth:`aclose` cancels whatever is still running::

            @ua.on("MESSAGE")
            async def on_message(request):
                ua.spawn(reply(request.from_address.uri, request.text()))
                return 202
        """
        task = asyncio.ensure_future(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task
