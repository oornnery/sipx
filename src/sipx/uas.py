"""The UAS half of :class:`~sipx.AsyncUserAgent`: answering requests.

Incoming datagrams are parsed and matched to transactions; new requests
go to the handler registered for their method, or get the built-in
answer (OPTIONS 200, BYE/CANCEL/ACK/PRACK for known dialogs, 420, 482,
491, 501). A request that does not parse gets 400, or 513 when too large,
whenever it has a Via to answer through
(:func:`~sipx.core.message.bad_request`). In-dialog INVITE and UPDATE offers
are answered by :meth:`~sipx.Call.on_offer`, by the ``"INVITE"``/``"UPDATE"``
handler for a dialog without a :class:`~sipx.Call`, or from this side's last
SDP. :meth:`~sipx.AsyncUserAgent.provisional` sends 1xx responses, reliably
with 100rel.

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§8.2, §12.1.1, §14.2, §17.2)
 * RFC 3262: Reliability of Provisional Responses (100rel, PRACK)
 * RFC 3891: The SIP "Replaces" Header (481, 486, BYE of the old dialog)
 * RFC 4028: Session Timers in SIP (422, granting the timer)
 * RFC 6086: SIP INFO Method and Package Framework (469)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import secrets
from typing import TYPE_CHECKING

from sipx.core.dialog import Dialog, DialogId, dialog_id_of
from sipx.core.dtmf import parse_dtmf_info
from sipx.core.errors import (
    DialogError,
    ParseError,
    SipError,
    SipTimeoutError,
    TransactionError,
)
from sipx.core.ext import timer as session_timer
from sipx.core.ext.prack import OPTION_TAG, RAck
from sipx.core.ext.replaces import OPTION_TAG as REPLACES
from sipx.core.ext.replaces import Replaces
from sipx.core.message import (
    Request,
    Response,
    bad_request,
    new_tag,
    option_tags,
    parse_message,
)
from sipx.core.message.headers import Via
from sipx.core.message.uri import NameAddress
from sipx.core.sdp import answer_update, parse_sdp
from sipx.core.transaction import ServerTransactionMachine, client_key, server_key
from sipx.helpers import (
    _SDP,
    _encode,
    _Exchange,
    _is_sdp,
    _reply_address,
    _with_received,
)
from sipx.managed import IncomingRefer
from sipx.transport import Address, Packet

if TYPE_CHECKING:
    from sipx.agent import AsyncUserAgent
    from sipx.call import Call, ReferHandler
    from sipx.settings import OfferHandler, Reply


# Methods answered without a handler; INVITE and UPDATE only inside a dialog.
_BUILTIN_METHODS = frozenset(
    {"ACK", "BYE", "CANCEL", "INVITE", "OPTIONS", "PRACK", "REFER", "UPDATE"}
)
_BUSY_RETRY_AFTER = "5"  # seconds, on the 503 of an agent at its limit
_LOGGER = logging.getLogger("sipx")


def _reply(request: Request, value: Reply, to_tag: str | None) -> Response:
    """Turn what a handler returned into a :class:`Response`.

    ``to_tag`` goes on the To header unless the handler set one already
    (RFC 3261 §8.2.6.2).
    """
    match value:
        case Response():
            response = value
            if to_tag is not None and response.to_address.tag is None:
                to = response.headers.first("To")
                response.headers.replace("To", f"{to};tag={to_tag}")
            return response
        case None:
            return Response.for_request(request, 200, to_tag=to_tag)
        case int():
            return Response.for_request(request, value, to_tag=to_tag)
        case (int() as status, str() as reason):
            return Response.for_request(request, status, reason, to_tag=to_tag)
    raise TypeError(f"a handler returned {type(value).__name__}")


class Uas:
    """The UAS methods of :class:`~sipx.AsyncUserAgent`."""

    async def provisional(
        self: AsyncUserAgent,
        request: Request,
        response: Response,
        *,
        reliable: bool = False,
    ) -> Request | None:
        """Send a 1xx for an INVITE a handler is still answering.

        Build ``response`` with :meth:`Response.for_request` and the same
        ``to_tag`` the final response will use. Call it from the INVITE
        handler before returning the final response (RFC 3261 §13.3.1.1).

        With ``reliable=True`` and an INVITE that offered ``100rel``
        (``Supported``), or whatever ``reliable`` says when the INVITE has
        ``Require: 100rel``, the response gets ``Require: 100rel`` and an
        ``RSeq``, is retransmitted from T1 doubling until its PRACK
        arrives, and the PRACK request is returned (RFC 3262 §3).
        Otherwise it is sent once and ``None`` is returned.

        Raises:
            ValueError: ``response`` is not 101-199.
            TransactionError: ``request`` is not an INVITE still pending, or a
                CANCEL or a refusal ended it before the PRACK.
            SipTimeoutError: no PRACK within 64*T1.
        """
        if not 101 <= response.status_code < 200:
            raise ValueError("a provisional response is 101 to 199")
        exchange = self._server_exchanges.get(server_key(request))
        if (
            request.method != "INVITE"
            or exchange is None
            or exchange.tx.state != "proceeding"
        ):
            raise TransactionError("no pending INVITE for that request")
        loop = asyncio.get_running_loop()
        required = OPTION_TAG in option_tags(request, "Require")
        offered = reliable and OPTION_TAG in option_tags(request, "Supported")
        if not (required or offered):
            response = _with_received(response, request, exchange.source)
            await self._emit("outgoing_response", response)
            await self._perform(exchange, exchange.tx.respond(response, loop.time()))
            return None
        rseq = self._uas_rseq.get(request.call_id) or secrets.randbelow(1 << 31)
        rseq = self._uas_rseq[request.call_id] = rseq + 1
        response.headers.add("Require", OPTION_TAG)
        response.headers.add("RSeq", str(rseq))
        if "Contact" not in response.headers:
            response.headers.add(
                "Contact", self._contact(response.to_address.to_wire())
            )
        # The PRACK is sent inside the early dialog the 1xx creates.
        early = Dialog.from_uas(request, response)
        self.dialogs.setdefault(early.id, early)
        response = _with_received(response, request, exchange.source)
        key = (request.call_id, rseq, request.cseq.number)
        await self._emit("outgoing_response", response)
        actions = exchange.tx.respond(response, loop.time())
        acked = self._unacked[key] = loop.create_future()
        await self._perform(exchange, actions)
        interval = self.settings.t1
        try:
            async with asyncio.timeout(64 * self.settings.t1):
                while True:
                    try:
                        return await asyncio.wait_for(asyncio.shield(acked), interval)
                    except TimeoutError:
                        interval *= 2
                    if exchange.tx.state == "proceeding":
                        await self.transport.send(response.to_bytes(), exchange.remote)
                    elif exchange.tx.state != "accepted":  # a 2xx still gets a PRACK
                        raise TransactionError("the INVITE ended before the PRACK")
        except TimeoutError:
            raise SipTimeoutError("no PRACK for the provisional") from None
        finally:
            self._unacked.pop(key, None)

    # -- receiving -------------------------------------------------------

    async def _receive_loop(self: AsyncUserAgent) -> None:
        transport = self.transport
        while True:
            packet = await transport.receive()
            try:
                self._on_packet(packet)
            except Exception:  # one packet must never end the loop
                _LOGGER.exception("could not handle a received packet")

    def _on_packet(self: AsyncUserAgent, packet: Packet) -> None:
        limits = self.settings.limits
        try:
            message = parse_message(
                packet.data, transport=packet.transport, limits=limits
            )
        except ParseError as error:
            answer = bad_request(packet.data, error, limits=limits)
            if answer is not None:  # 400 (or 513) straight back, no transaction
                remote = packet.remote
                with contextlib.suppress(ParseError):  # the Via may be what is bad
                    remote = self._reply_to(answer.via, packet.remote)
                self.spawn(self.transport.send(answer.to_bytes(), remote))
            return
        if isinstance(message, Response):
            self._on_response(message)
        else:
            self._on_request(message, packet.remote)

    def _reply_to(self: AsyncUserAgent, via: Via, source: Address) -> Address:
        """Where the response to a request with top ``via`` goes (§18.2.2)."""
        return source if self.transport.reliable else _reply_address(via, source)

    def _on_response(self: AsyncUserAgent, response: Response) -> None:
        exchange = self._client_exchanges.get(client_key(response))
        if exchange is None:
            return  # stray or late response
        if self._learned is None and self.settings.public_address is None:
            via = response.via
            if via.received and via.rport:
                self._learned = (via.received, via.rport)
        loop = asyncio.get_running_loop()
        actions = exchange.tx.receive(response, loop.time())
        self.spawn(self._perform(exchange, actions))

    def _on_request(self: AsyncUserAgent, request: Request, source: Address) -> None:
        """Match ``request`` to its transaction, or start one if there is room."""
        if request.method == "ACK":
            self.spawn(self._on_ack(request))
            return
        try:
            key = server_key(request)
        except TransactionError:
            return
        exchange = self._server_exchanges.get(key)
        if exchange is not None:  # a retransmission
            now = asyncio.get_running_loop().time()
            self.spawn(self._perform(exchange, exchange.tx.receive(request, now)))
            return
        remote = self._reply_to(request.via, source)
        # The CANCEL of an INVITE we hold makes room: it is never refused.
        cancels = request.method == "CANCEL" and self._cancelled(key) is not None
        full = (
            len(self._server_exchanges) >= self.settings.limits.max_server_transactions
        )
        if full and not cancels:
            # No state is kept, so a retransmission must hash to the same tag
            # (§8.2.7); str hashes are seeded per process.
            busy = Response.for_request(
                request,
                503,
                to_tag=None if request.to_address.tag else f"{hash(key) % 2**64:x}",
                headers=[("Retry-After", _BUSY_RETRY_AFTER)],
            )
            busy = _with_received(busy, request, source)
            self.spawn(self.transport.send(busy.to_bytes(), remote))
            return
        tx = ServerTransactionMachine(
            request, reliable=self.transport.reliable, **self._rfc_timers()
        )
        exchange = _Exchange(tx, remote, source)
        self._server_exchanges[key] = exchange
        self.spawn(self._serve(request, key, exchange))

    def _cancelled(
        self: AsyncUserAgent, key: tuple[str, str, str]
    ) -> _Exchange[ServerTransactionMachine] | None:
        """The INVITE a CANCEL with server key ``key`` names (§9.2)."""
        return self._server_exchanges.get((key[0], key[1], "INVITE"))

    async def _serve(
        self: AsyncUserAgent,
        request: Request,
        key: tuple[str, str, str],
        exchange: _Exchange[ServerTransactionMachine],
    ) -> None:
        """Answer the request of a new server transaction."""
        loop = asyncio.get_running_loop()
        tx = exchange.tx
        merge: tuple[str | None, str, str] | None = None

        def forget() -> None:
            self._server_exchanges.pop(key, None)
            if merge is not None and self._merges.get(merge) == key:
                del self._merges[merge]

        # Started first: whatever happens below, the transaction ends.
        timers = self.spawn(self._run_timers(exchange, forget))
        error: Exception | None = None
        try:
            await self._emit("incoming_request", request)
            # §8.2.2.2: the same request reaching us twice by different paths
            # (a fork that merged, or a loop) shares From tag, Call-ID and
            # CSeq but not the branch. Only the first copy is answered.
            merge = (request.from_address.tag, request.call_id, str(request.cseq))
            merged = request.to_address.tag is None and merge in self._merges
            if request.to_address.tag is None and not merged:
                self._merges[merge] = key
            if request.method == "INVITE":
                trying = Response.for_request(request, 100)
                trying = _with_received(trying, request, exchange.source)
                await self._emit("outgoing_response", trying)
                await self._perform(exchange, tx.respond(trying, loop.time()))
            if merged:
                response = Response.for_request(request, 482, to_tag=new_tag())
            else:
                response = await self._answer(request)
        except ParseError, DialogError:  # a header the views cannot read
            response = Response.for_request(request, 400)
        except Exception as exc:  # noqa: BLE001 - answered with 500, re-raised below
            response, error = Response.for_request(request, 500), exc
        sent = None
        try:
            if tx.state in ("trying", "proceeding"):
                sent = await self._send_final(request, response, exchange)
            # else a CANCEL answered the INVITE with 487 meanwhile (§9.2)
        finally:
            if tx.state in ("trying", "proceeding"):
                timers.cancel()  # a hook raised: no final, so no timer ends it
                forget()
            incoming = self._incoming.pop(key, None)  # an on_call IncomingCall
            if incoming is not None:
                incoming._done(sent)
            replaced = self._replacing.pop(key, None)
            if replaced is not None and sent is not None and sent.is_success:
                self.spawn(self._end_replaced(replaced))
        if error is not None:
            raise error

    async def _send_final(
        self: AsyncUserAgent, request: Request, response: Response, exchange: _Exchange
    ) -> Response | None:
        """Send the handler's final ``response`` and return it as sent.

        ``None`` when a CANCEL got its 487 out while the hook ran. When the
        hook raises on the answer to an INVITE, the caller gets 500; a BYE
        while it runs turns the 2xx to a re-INVITE into 487.
        """
        tx = exchange.tx
        with contextlib.suppress(ParseError):  # a To that cannot be read stays as is
            response = _reply(request, response, new_tag())
        response = _with_received(response, request, exchange.source)
        invite = request.method == "INVITE"
        dialog = None
        if invite and response.is_success:
            dialog = self._complete_2xx(request, response)
        error: Exception | None = None
        try:
            await self._emit("outgoing_response", response)
        except Exception as exc:
            if not invite:  # the client times out; an INVITE would ring on
                raise
            to, error, dialog = response.headers["To"], exc, None
            response = Response.for_request(request, 500)
            response.headers.replace("To", to)
            response = _with_received(response, request, exchange.source)
        sent = None
        if tx.state in ("trying", "proceeding"):
            if dialog is not None and dialog.state == "terminated":
                # A BYE ended the dialog of this re-INVITE meanwhile (§15.1.2).
                ended = Response.for_request(request, 487)
                return await self._send_final(request, ended, exchange)
            # No await until the dialog is stored: a CANCEL would come between.
            actions = tx.respond(response, asyncio.get_running_loop().time())
            if dialog is not None:
                self._accept_invite(request, response, exchange, dialog)
            elif invite:
                self._drop_early(request.call_id)
            await self._perform(exchange, actions)
            sent = response
        if error is not None:
            raise error
        return sent

    def _drop_early(self: AsyncUserAgent, call_id: str) -> None:
        """Forget the early dialogs a declined INVITE's reliable 1xx made."""
        self._uas_rseq.pop(call_id, None)
        for dialog_id in [d for d in self.dialogs if d.call_id == call_id]:
            if self.dialogs[dialog_id].state == "early":
                del self.dialogs[dialog_id]

    async def _on_ack(self: AsyncUserAgent, request: Request) -> None:
        try:
            key = server_key(request)
        except TransactionError:
            await self._emit("incoming_request", request)
            return
        exchange = self._server_exchanges.get(key)
        loop = asyncio.get_running_loop()
        dialog_id = dialog_id_of(request, incoming=True)
        dialog = self.dialogs.get(dialog_id) if dialog_id else None
        if exchange is not None and exchange.tx.state == "accepted":
            exchange = None  # a 2xx's ACK that reused the INVITE's branch
        # An ACK nobody waits for any more is a retransmission: no hook.
        event = None
        if exchange is not None:
            waited = exchange.tx.state == "completed"
        else:
            if dialog is not None:
                event = self._acks.pop((dialog.id, request.cseq.number), None)
            if event is not None:
                event.set()  # before the hook, which may hang up
            waited = dialog is None or event is not None
        if waited:
            await self._emit("incoming_request", request)
        if exchange is not None:  # ACK for a non-2xx final
            self.spawn(
                self._perform(exchange, exchange.tx.receive(request, loop.time()))
            )
            return
        if dialog is not None and dialog.receive_request(request):
            invite = (dialog.id, request.cseq.number)
            late = self._late_answers.pop(invite, None)
            if late is not None and not late.done():
                late.set_result(request.body if _is_sdp(request) else b"")
            call = self._calls.get(dialog.id)
            ours = self._sdp.get(dialog.id)
            if late is None and event and call and ours and _is_sdp(request):
                # Our 2xx to a re-INVITE without SDP made the offer.
                call._renegotiate(ours, request.body, local_is_offerer=True)

    async def _answer(self: AsyncUserAgent, request: Request) -> Response:
        """Run the handler for ``request`` or the built-in default."""
        method = request.method
        dialog_id = dialog_id_of(request, incoming=True)
        dialog = self.dialogs.get(dialog_id) if dialog_id else None
        if dialog is None and method == "NOTIFY":
            dialog = self._notify_dialog(request)
        if dialog_id is not None and dialog is None and method != "CANCEL":
            return Response.for_request(request, 481)
        if dialog is not None and not dialog.receive_request(request):
            return Response.for_request(request, 500)
        if dialog is not None and method == "NOTIFY":
            subscription = self._subscriptions.get(dialog.id)
            if subscription is not None:
                return subscription._on_notify(request)
            transfer = self._transfers.get(dialog.id)
            if transfer is not None and request.headers.get("Event", "").startswith(
                "refer"
            ):
                return transfer._on_notify(request)
        if method == "CANCEL":
            return self._cancel_received(request)
        if method == "PRACK" and "PRACK" not in self._handlers:
            return self._prack_received(request)
        unsupported = [
            tag
            for value in request.headers.get_all("Require")
            for tag in (t.strip() for t in value.split(","))
            if tag
            and tag.lower() not in self.settings.supported
            and tag.lower() not in self._supported(timer=True)
        ]
        if unsupported:
            to_tag = None if dialog else new_tag()
            return Response.for_request(
                request,
                420,
                to_tag=to_tag,
                headers=[("Unsupported", ", ".join(unsupported))],
            )
        if method == "INVITE" and dialog is None and "Replaces" in request.headers:
            refused = self._match_replaces(request)
            if refused is not None:
                return refused
        if method == "BYE" and dialog is not None and "BYE" not in self._handlers:
            self._end_dialog(dialog, "remote", request.headers.get("Reason", "BYE"))
            return Response.for_request(request, 200)
        too_small = self._interval_too_small(request)
        if too_small is not None:
            return too_small
        if method in ("INVITE", "UPDATE") and dialog is not None:
            return await self._answer_offer(request, dialog)
        package = request.headers.get("Info-Package")
        if method == "INFO" and package is not None:
            name = package.split(";")[0].strip().lower()
            accepted = {p.lower() for p in self.settings.info_packages}
            if name not in accepted:
                return Response.for_request(
                    request,
                    469,
                    headers=[("Recv-Info", ", ".join(sorted(accepted)))],
                )
        if method == "INFO" and dialog is not None and "INFO" not in self._handlers:
            digit = self._dtmf_info(request, dialog)
            if digit is not None:
                return digit
        if method == "REFER" and dialog is not None:
            call = self._calls.get(dialog.id)
            if call is not None and call._on_refer is not None:
                return self._refer_received(request, call, call._on_refer)
        to_tag = None if dialog else new_tag()
        handler = self._handlers.get(method)
        if handler is not None:
            try:
                response = _reply(request, await handler(request), to_tag)
            except SipError, ValueError, TypeError:
                return Response.for_request(request, 500, to_tag=to_tag)
            if method == "BYE" and dialog is not None and response.is_success:
                why = request.headers.get("Reason", "BYE")
                self._end_dialog(dialog, "remote", why)  # wakes wait() (§15.1.2)
            if method == "SUBSCRIBE" and response.is_success:
                self._accept_subscription(request, response, dialog)
            return response
        if method == "OPTIONS":
            return Response.for_request(
                request, 200, to_tag=to_tag, headers=[("Allow", self._allow())]
            )
        if method == "REFER":  # understood, but no Call.on_refer to follow it
            return Response.for_request(request, 603, to_tag=to_tag)
        return Response.for_request(request, 501, to_tag=to_tag)

    def _refer_received(
        self: AsyncUserAgent, request: Request, call: Call, handler: ReferHandler
    ) -> Response:
        """Accept a REFER in ``call`` and run ``handler`` on it (RFC 3515 §2.4.2)."""
        try:
            target = NameAddress.parse(request.headers["Refer-To"]).uri
        except KeyError, ParseError:
            target = None
        if target is None:
            return Response.for_request(request, 400, "Bad Refer-To")
        self.spawn(IncomingRefer(call, request, target)._run(handler))
        return Response.for_request(request, 202)

    def _dtmf_info(
        self: AsyncUserAgent, request: Request, dialog: Dialog
    ) -> Response | None:
        """Queue a DTMF INFO on its call; ``None`` when it is something else."""
        call = self._calls.get(dialog.id)
        if call is None:
            return None
        content_type = request.headers.get("Content-Type", "")
        try:
            digit = parse_dtmf_info(content_type, request.body)
        except ParseError:
            return Response.for_request(request, 400)
        if digit is None:
            return None
        call._digits.put_nowait(digit)
        return Response.for_request(request, 200)

    async def _answer_offer(
        self: AsyncUserAgent, request: Request, dialog: Dialog
    ) -> Response:
        """Answer a re-INVITE or UPDATE inside ``dialog``."""
        if dialog.id in self._offering:
            return Response.for_request(request, 491)  # glare (RFC 3261 §14.2)
        if dialog.id in self._answering:  # §14.2, and RFC 3311 §5.2 for UPDATE
            return Response.for_request(
                request, 500, headers=[("Retry-After", str(random.randint(0, 10)))]
            )
        self._answering.add(dialog.id)
        try:
            call = self._calls.get(dialog.id)
            handler = self._handlers.get(request.method)
            if request.method == "INVITE" and self._app_invite:
                handler = None  # on_call's slot; its calls use on_offer
            if call is not None and call._on_offer is not None:
                response = await self._call_answer(request, call, call._on_offer)
            elif handler is not None:
                try:
                    response = _reply(request, await handler(request), None)
                except SipError, ValueError, TypeError:
                    return Response.for_request(request, 500)
            else:
                response = self._default_answer(request, dialog)
        finally:
            self._answering.discard(dialog.id)
        if dialog.state == "terminated":  # a BYE came meanwhile (§15.1.2)
            return Response.for_request(request, 487)
        if response.is_success:
            if "Contact" not in response.headers:
                response.headers.add("Contact", self._contact(dialog.local.to_wire()))
            if request.method == "UPDATE":
                self._grant_timer(request, response, dialog)
                self._run_granted_timer(request, response, dialog)
                if _is_sdp(response):
                    self._sdp[dialog.id] = response.body
        return response

    async def _call_answer(
        self: AsyncUserAgent, request: Request, call: Call, on_offer: OfferHandler
    ) -> Response:
        """Answer an offer with :meth:`Call.on_offer`; ``488`` if it refuses."""
        try:
            answer = on_offer(request.body)
            if not isinstance(answer, bytes | str):
                answer = await answer
        except SipError, ValueError:
            return Response.for_request(request, 488)
        body = _encode(answer)
        exchange = self._server_exchanges.get(server_key(request))
        pending = exchange and exchange.tx.state in ("trying", "proceeding")
        if request.body and pending:  # not cancelled meanwhile
            call.remote_sdp = request.body
        headers = [("Content-Type", _SDP)] if body else []
        return Response.for_request(request, 200, headers=headers, body=body)

    def _interval_too_small(self: AsyncUserAgent, request: Request) -> Response | None:
        """``422`` for an INVITE or UPDATE whose session interval is too short."""
        if request.method not in ("INVITE", "UPDATE"):
            return None
        if not self._times(request, dialog_id_of(request, incoming=True)):
            return None
        decided = session_timer.negotiate(
            request,
            wanted=self.settings.session_expires or self.settings.min_se,
            minimum=self.settings.min_se,
        )
        if not isinstance(decided, int):
            return None
        return Response.for_request(
            request,
            422,
            to_tag=None if request.to_address.tag else new_tag(),
            headers=[("Min-SE", str(decided))],
        )

    def _default_answer(
        self: AsyncUserAgent, request: Request, dialog: Dialog
    ) -> Response:
        """Answer a re-offer from our last SDP, or 488 when that is not possible."""
        ours = self._sdp.get(dialog.id)
        if not request.body:
            if request.method == "UPDATE":
                return Response.for_request(request, 200)
            if ours is None:  # a re-INVITE without SDP wants our offer
                return Response.for_request(request, 488)
            body = ours
        elif not _is_sdp(request) or ours is None:
            return Response.for_request(request, 488)
        else:
            limits = self.settings.limits
            call = self._calls.get(dialog.id)
            try:
                answer = answer_update(
                    parse_sdp(ours, limits=limits),
                    parse_sdp(request.body, limits=limits),
                    codecs=call._codecs if call else None,
                    holding=dialog.holding,
                )
            except ParseError:
                return Response.for_request(request, 488)
            body = answer.to_bytes()
            if call is not None:
                call._renegotiate(request.body, body, local_is_offerer=False)
        return Response.for_request(
            request, 200, headers=[("Content-Type", _SDP)], body=body
        )

    def _notify_dialog(self: AsyncUserAgent, notify: Request) -> Dialog | None:
        """Dialog for a NOTIFY that beat the 2xx to our SUBSCRIBE."""
        subscription = self._pending_subscriptions.get(notify.call_id)
        if subscription is None or subscription.dialog is not None:
            return None
        if notify.to_address.tag != subscription._request.from_address.tag:
            return None
        try:
            return subscription._from_notify(notify)
        except DialogError:
            return None

    def _match_replaces(self: AsyncUserAgent, request: Request) -> Response | None:
        """Find the dialog an INVITE's Replaces names, or refuse it (RFC 3891 §3).

        A match is remembered until the INVITE is answered; a 2xx then ends
        the old dialog with BYE.
        """
        values = request.headers.get_all("Replaces")
        try:
            if len(values) != 1:
                raise ParseError("one Replaces header expected", category="header")
            wanted = Replaces.parse(values[0])
        except ParseError:
            return Response.for_request(request, 400, to_tag=new_tag())
        old = next((d for d in self.dialogs.values() if wanted.matches(d)), None)
        # shortcut: early dialogs are never replaced (no call pickup of an
        # INVITE this side is still placing); add the CANCEL path when needed.
        if old is None or old.state != "confirmed":
            return Response.for_request(request, 481, to_tag=new_tag())
        if wanted.early_only:
            return Response.for_request(request, 486, to_tag=new_tag())
        self._replacing[server_key(request)] = old
        return None

    async def _end_replaced(self: AsyncUserAgent, dialog: Dialog) -> None:
        """BYE the dialog an answered INVITE with Replaces took over."""
        if dialog.state != "terminated":
            with contextlib.suppress(SipError):
                await self._bye(dialog, why="replaced")

    def _prack_received(self: AsyncUserAgent, prack: Request) -> Response:
        """Match a PRACK to the reliable provisional it acknowledges."""
        try:
            rack = RAck.parse(prack.headers.get("RAck", ""))
        except ParseError:
            return Response.for_request(prack, 400)
        acked = self._unacked.get((prack.call_id, rack.rseq, rack.cseq))
        if acked is None or rack.method != "INVITE":
            return Response.for_request(prack, 481)
        if not acked.done():
            acked.set_result(prack)
        return Response.for_request(prack, 200)

    def _cancel_received(self: AsyncUserAgent, cancel: Request) -> Response:
        branch, sent_by, _ = server_key(cancel)
        exchange = self._cancelled((branch, sent_by, "CANCEL"))
        if exchange is None:
            return Response.for_request(cancel, 481)
        tx = exchange.tx
        # One tag on the provisionals, the 487 and the 200 to the CANCEL
        # (§8.2.6.2, §9.2); a re-INVITE brings it along.
        last = tx.last_response
        tag = (last.to_tag if last is not None else None) or new_tag()
        if tx.state == "proceeding":
            terminated = _reply(tx.request, Response.for_request(tx.request, 487), tag)
            terminated = _with_received(terminated, tx.request, exchange.source)
            actions = tx.respond(terminated, asyncio.get_running_loop().time())

            async def send() -> None:
                # Sent first: a hook that raises must not leave the INVITE open.
                await self._perform(exchange, actions)
                await self._emit("outgoing_response", terminated)

            self.spawn(send())
            self._drop_early(cancel.call_id)
            incoming = self._incoming.get((branch, sent_by, "INVITE"))
            if incoming is not None:
                incoming._cancel(terminated, cancel.headers.get("Reason", "CANCEL"))
        return _reply(cancel, Response.for_request(cancel, 200), tag)

    def _complete_2xx(
        self: AsyncUserAgent, request: Request, response: Response
    ) -> Dialog | None:
        """Add what our 2xx to an INVITE needs; return its dialog, not stored yet."""
        if "Contact" not in response.headers:
            response.headers.add(
                "Contact", self._contact(response.to_address.to_wire())
            )
        dialog_id = dialog_id_of(response, incoming=False)
        dialog = self.dialogs.get(dialog_id) if dialog_id else None
        if dialog is None:  # else a new one would reset the CSeqs
            try:
                dialog = Dialog.from_uas(request, response)
            except DialogError:
                return None
        if "Allow" not in response.headers:
            response.headers.add("Allow", self._allow())
        packages = self.settings.info_packages
        if packages and "Recv-Info" not in response.headers:
            response.headers.add("Recv-Info", ", ".join(sorted(packages)))
        self._grant_timer(request, response, dialog)
        return dialog

    def _accept_invite(
        self: AsyncUserAgent,
        request: Request,
        response: Response,
        exchange: _Exchange,
        dialog: Dialog,
    ) -> None:
        """Store the dialog of a 2xx the transaction took, and see it through."""
        self._uas_rseq.pop(request.call_id, None)
        dialog.confirm()
        self.dialogs[dialog.id] = dialog
        if _is_sdp(response):
            self._sdp[dialog.id] = response.body
        self._run_granted_timer(request, response, dialog)
        # The UAS core retransmits a 2xx until the ACK arrives (§13.3.1.4).
        # The event is there before the task runs: a BYE may come first.
        acked = self._acks[dialog.id, response.cseq.number] = asyncio.Event()
        self.spawn(self._retransmit_2xx(response, exchange.remote, dialog, acked))

    async def _retransmit_2xx(
        self: AsyncUserAgent,
        response: Response,
        remote: Address,
        dialog: Dialog,
        acked: asyncio.Event,
    ) -> None:
        interval, waited = self.settings.t1, 0.0
        try:
            while waited < 64 * self.settings.t1:
                try:
                    async with asyncio.timeout(interval):
                        await acked.wait()
                    return
                except TimeoutError:
                    waited += interval
                # Over TCP too: a proxy on the way may go on over UDP. A failed
                # send must not end the wait, which ends in a BYE.
                with contextlib.suppress(SipError):
                    await self.transport.send(response.to_bytes(), remote)
                interval = min(interval * 2, self.settings.t2)
        finally:
            self._acks.pop((dialog.id, response.cseq.number), None)
            acked.set()  # a _bye may be waiting
        await asyncio.sleep(0)  # and goes first: this side was hanging up
        # No ACK within 64*T1: the session is not up, so end it (§13.3.1.4).
        with contextlib.suppress(SipError):
            await self._bye(dialog, by="timeout", why="no ACK")

    def _allow(self: AsyncUserAgent) -> str:
        return ", ".join(sorted(_BUILTIN_METHODS | self._handlers.keys()))

    # -- session timers (RFC 4028) -----------------------------------------

    def _supported(self: AsyncUserAgent, *, timer: bool = False) -> list[str]:
        """Our option tags; ``timer`` when asked for or already in use."""
        tags = [OPTION_TAG, REPLACES]
        if timer or self.settings.session_expires is not None:
            tags.append(session_timer.OPTION_TAG)
        return tags

    def _times(
        self: AsyncUserAgent, request: Request, dialog_id: DialogId | None
    ) -> bool:
        """Whether a session timer applies to the peer's ``request``."""
        return (
            self.settings.session_expires is not None
            or session_timer.OPTION_TAG in option_tags(request)  # Require
            or dialog_id in self._timers
        )
