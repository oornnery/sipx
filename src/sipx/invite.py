"""Calls: INVITE dialogs and what happens inside them.

:meth:`~Calls.invite` creates the dialog (PRACK for reliable provisionals,
422 retry for session timers), then ``ack``, ``bye``, ``cancel``,
``reinvite``, ``update``, ``info``, ``hold`` and ``resume`` act on it.
Re-offers handle glare (491, RFC 3261 §14.1), and the RFC 4028 session
timer refreshes the call or ends it. Mixed into :class:`~sipx.AsyncUserAgent`.

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§13, §14, §15)
 * RFC 3262: Reliability of Provisional Responses (PRACK)
 * RFC 3311: The SIP UPDATE Method
 * RFC 4028: Session Timers in SIP
 * RFC 6086: SIP INFO Method and Package Framework
 * RFC 6337: SIP Usage of the Offer/Answer Model (hold, glare)
"""

from __future__ import annotations

import asyncio
import contextlib
import random
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from sipx.call import Call, IncomingCall, MediaSession
from sipx.core.dialog import Dialog, DialogId, dialog_id_of
from sipx.core.errors import (
    DialogError,
    ParseError,
    SipError,
    SipTimeoutError,
    StatusError,
    TransactionError,
    TransportError,
)
from sipx.core.ext import timer as session_timer
from sipx.core.ext.prack import make_prack
from sipx.core.message import Request, Response, option_tags
from sipx.core.message.headers import CSeq, HeaderInput, Headers
from sipx.core.message.uri import URI, NameAddress
from sipx.core.report import CallReport, EndedBy
from sipx.core.sdp import (
    Direction,
    answer_update,
    next_version,
    parse_sdp,
    reject_offer,
)
from sipx.core.transaction import ClientTransactionMachine, client_key, server_key
from sipx.helpers import (
    _SDP,
    _allows,
    _encode,
    _Exchange,
    _is_sdp,
    _seconds,
    _SessionTimer,
    opening,
)

if TYPE_CHECKING:
    from sipx.agent import AsyncUserAgent
    from sipx.settings import OfferHandler


_CANCEL_GRACE = 1.0  # seconds a closing agent waits for its CANCELs


class Calls:
    """The INVITE dialog methods of :class:`~sipx.AsyncUserAgent`."""

    async def _invite(
        self: AsyncUserAgent,
        uri: str | URI,
        *,
        headers: HeaderInput = (),
        body: bytes | str = b"",
        content_type: str = "application/sdp",
        ack: bool = True,
        timeout: float | None = None,
    ) -> Response:
        """Send INVITE and return the final response (RFC 3261 §13).

        The INVITE advertises ``Supported: 100rel``; reliable provisional
        responses are acknowledged with PRACK as they arrive (RFC 3262).
        With ``settings.session_expires`` it also proposes a session timer
        (RFC 4028). A 422 is retried once with the peer's ``Min-SE``, with
        or without that setting.
        A 2xx creates a dialog in :attr:`dialogs` and, unless ``ack=False``,
        is acknowledged at once. With ``ack=False`` call :meth:`_ack` yourself,
        for example to send an SDP answer in the ACK. If nobody answers
        within ``timeout`` (``settings.invite_timeout``) the INVITE is
        cancelled and the 487 is returned; an answer that comes too late is
        ended with BYE and raises :class:`SipTimeoutError`.
        """
        started = asyncio.get_running_loop().time()
        fields = Headers(headers)
        encoded = _encode(body)
        if encoded and "Content-Type" not in fields:
            fields.add("Content-Type", content_type)
        interval = self.settings.session_expires
        if interval is not None and "Session-Expires" not in fields:
            fields.add("Session-Expires", str(max(interval, self.settings.min_se)))
        if "Supported" not in fields:
            timed = "Session-Expires" in fields  # RFC 4028 §7.1 wants the tag
            fields.add("Supported", ", ".join(self._supported(timer=timed)))
        if "Allow" not in fields:
            fields.add("Allow", self._allow())
        if self.settings.info_packages and "Recv-Info" not in fields:
            fields.add("Recv-Info", ", ".join(sorted(self.settings.info_packages)))
        request = self.build_request("INVITE", uri, headers=fields, body=encoded)
        try:
            response = await self.send(
                request, timeout=timeout or self.settings.invite_timeout
            )
            minimum = _seconds(response.headers.get("Min-SE", "").split(";")[0])
            if response.status_code == 422 and minimum is not None:
                sent = response.request or request
                fields = Headers(request.headers)
                fields.replace("CSeq", str(CSeq(sent.cseq.number + 1, "INVITE")))
                fields.replace("Session-Expires", str(minimum))
                fields.replace("Min-SE", str(minimum))
                if not session_timer.supports_timer(request):
                    fields.add("Supported", session_timer.OPTION_TAG)
                request = Request("INVITE", request.uri, fields, request.body)
                response = await self.send(
                    request, timeout=timeout or self.settings.invite_timeout
                )
        except BaseException:
            self._forget_early(request.call_id)
            raise
        dialog_id = dialog_id_of(response, incoming=True)
        early = self._early.pop(dialog_id, None) if dialog_id else None
        self._forget_early(request.call_id)
        if response.is_success and response.request is not None:
            dialog = early
            try:
                if dialog is None:
                    dialog = Dialog.from_uac(response.request, response)
                else:
                    dialog.receive_response(response)
            except DialogError as error:  # no usable Contact: the call cannot go on
                await self._end_fork(response.request, response, early)
                error.report = _failed(error, started, response)
                raise
            self.dialogs[dialog.id] = dialog
            if _is_sdp(request):
                self._sdp[dialog.id] = request.body
            if ack:
                try:
                    await self._ack(response)
                except TransportError as error:  # the callee cannot be reached
                    self._end_dialog(dialog, "error", "the ACK could not be sent")
                    error.report = _failed(error, started, response)
                    raise
                except BaseException:  # a hook raised: nobody gets this call
                    self.spawn(self._end_fork(response.request, response, dialog))
                    raise
            self._timer_from_response(dialog, response)
        return response

    @opening
    async def call(
        self: AsyncUserAgent,
        uri: str | URI,
        sdp: bytes | str | MediaSession = b"",
        *,
        headers: HeaderInput = (),
        timeout: float | None = None,
        on_offer: OfferHandler | None = None,
    ) -> Call:
        """Place a call and return it once answered (RFC 3261 §13.2).

        ``sdp`` is the offer, or a :class:`MediaSession` that makes the offer
        and accepts the answer (RFC 3264). The :class:`Call` holds the
        dialog and the peer's SDP answer. Provisional responses, early
        media in a 183 among them, reach the ``"provisional"`` event hook
        as they arrive. ``on_offer`` is set as :meth:`Call.on_offer`.

        Raises:
            StatusError: the final response was not 2xx; it is
                ``error.response``, with the 1xx in its ``history``.
            SipTimeoutError: nobody answered at all.
            ParseError: the session refused the answer; the call got a BYE.

        Each of these errors has the call's :class:`CallReport` in
        ``error.report``.
        """
        if isinstance(sdp, bytes | str):
            media, offer = None, sdp
        else:
            media, offer = sdp, sdp.offer(self._public_address()[0])
        started = asyncio.get_running_loop().time()
        response = None
        try:
            response = await self._invite(
                uri, headers=headers, body=offer, timeout=timeout
            )
            response.raise_for_status()
            dialog = self._dialog_for(response)  # gone if a BYE came at once
        except SipError as error:
            error.report = error.report or _failed(error, started, response)
            raise
        request = response.request
        if request is None:
            raise TransactionError("the 2xx has no request")
        remote = response.body if _is_sdp(response) else b""
        call = Call(self, dialog, request, response, remote, started=started)
        call._on_offer, call.media = on_offer, media
        if media is not None:
            try:
                media.accept(remote)
            except ParseError as error:
                with contextlib.suppress(SipError):  # the refusal is the error
                    await self._bye(dialog, by="error", why="SDP answer refused")
                error.report = call.report
                raise
        return call

    def on_call(
        self: AsyncUserAgent, handler: Callable[[IncomingCall], Awaitable[object]]
    ) -> Callable[[IncomingCall], Awaitable[object]]:
        """Decorator: answer new incoming calls with ``handler``.

        ``handler`` gets an :class:`IncomingCall` and runs as its own task,
        so it may keep going after answering (to play media, then hang up).
        It takes the slot of an ``"INVITE"`` handler, so registering both
        raises :class:`ValueError`. Offers inside the call go to
        :meth:`Call.on_offer`.
        """

        async def on_invite(request: Request) -> Response:
            incoming = IncomingCall(self, request)
            self._incoming[server_key(request)] = incoming
            self.spawn(incoming._run(handler))
            return await incoming._final

        self.on("INVITE")(on_invite)
        self._app_invite = True
        return handler

    async def _ack(
        self: AsyncUserAgent, response: Response, *, body: bytes | str = b""
    ) -> None:
        """Send the ACK for a 2xx INVITE response (RFC 3261 §13.2.2.4)."""
        dialog = self._dialog_for(response)
        headers = Headers()
        if response.request is not None:  # with its credentials
            for name in ("Authorization", "Proxy-Authorization"):
                for value in response.request.headers.get_all(name):
                    headers.add(name, value)
        encoded = _encode(body)
        if encoded:
            headers.add("Content-Type", _SDP)
            self._set_sdp(dialog.id, encoded)
        request = dialog.create_request("ACK", headers=headers, body=encoded)
        # A late 2xx may answer an older INVITE than the dialog's last one.
        request.headers.replace("CSeq", str(CSeq(response.cseq.number, "ACK")))
        remote = await self._destination(request)
        request = await self._with_via(request, remote)
        exchange = self._client_exchanges.get(client_key(response))
        if exchange is not None:
            exchange.acks[response.to_tag] = request
        try:
            await self._emit("request", request)
        finally:  # a hook that raises must not leave the callee without it
            await self.transport.send(request.to_bytes(), remote)

    async def _bye(
        self: AsyncUserAgent,
        response_or_dialog: Response | Dialog,
        *,
        headers: HeaderInput = (),
        body: bytes | str = b"",
        by: EndedBy = "local",
        why: str = "",
    ) -> Response:
        """End the dialog the 2xx ``response`` created (RFC 3261 §15).

        ``headers`` and ``body`` go into the BYE, for example a Reason
        header (RFC 3326) or an encapsulated ISUP REL (SIP-I, RFC 3204).
        ``by`` and ``why`` are for the call's :class:`CallReport`. A 2xx of
        ours is given its ACK, or 64*T1, first.
        """
        dialog = (
            response_or_dialog
            if isinstance(response_or_dialog, Dialog)
            else self._dialog_for(response_or_dialog)
        )
        for acked in [e for (d, _), e in self._acks.items() if d == dialog.id]:
            await acked.wait()
        request = dialog.create_request("BYE", headers=headers, body=_encode(body))
        self._end_dialog(dialog, by, why or request.headers.get("Reason", "BYE"))
        return await self.send(request)

    async def _reinvite(
        self: AsyncUserAgent,
        response_or_dialog: Response | Dialog,
        *,
        body: bytes | str = b"",
        content_type: str = _SDP,
        headers: HeaderInput = (),
        timeout: float | None = None,
    ) -> Response:
        """Send a re-INVITE in an established dialog and ACK its 2xx.

        Use it to change the session (a new SDP offer) or, with no body, to
        ask the peer for a fresh offer. A ``491 Request Pending`` (both
        sides offered at once) is retried once after the random wait of
        RFC 3261 §14.1. A ``481`` or ``408`` ends the dialog (§14.1).
        """
        dialog = self._as_dialog(response_or_dialog)
        return await self._offer(dialog, "INVITE", body, content_type, headers, timeout)

    async def _update(
        self: AsyncUserAgent,
        response_or_dialog: Response | Dialog,
        *,
        body: bytes | str = b"",
        content_type: str = _SDP,
        headers: HeaderInput = (),
        timeout: float | None = None,
    ) -> Response:
        """Send UPDATE in a dialog (RFC 3311).

        Unlike a re-INVITE it needs no ACK and is answered at once; with no
        body it only refreshes the dialog. Glare and failures are handled as
        for :meth:`_reinvite`.
        """
        dialog = self._as_dialog(response_or_dialog)
        return await self._offer(dialog, "UPDATE", body, content_type, headers, timeout)

    async def _info(
        self: AsyncUserAgent,
        response_or_dialog: Response | Dialog,
        body: bytes | str = b"",
        *,
        package: str | None = None,
        content_type: str | None = None,
        headers: HeaderInput = (),
        timeout: float | None = None,
    ) -> Response:
        """Send INFO inside a dialog (RFC 6086).

        ``package`` names the INFO package (``Info-Package``), which the
        peer must have listed in its ``Recv-Info``; without it this is a
        legacy INFO such as ``application/dtmf-relay``.
        """
        dialog = self._as_dialog(response_or_dialog)
        fields = Headers(headers)
        if package is not None:
            fields.replace("Info-Package", package)
        encoded = _encode(body)
        if encoded and content_type is not None:
            fields.replace("Content-Type", content_type)
        request = dialog.create_request("INFO", headers=fields, body=encoded)
        return await self.send(request, timeout=timeout)

    async def _hold(
        self: AsyncUserAgent, response_or_dialog: Response | Dialog
    ) -> Response:
        """Put the peer on hold: re-INVITE with our SDP made ``sendonly``.

        Raises:
            DialogError: this side has no SDP in the dialog to re-offer.
        """
        return await self._set_direction(response_or_dialog, "sendonly")

    async def _resume(
        self: AsyncUserAgent, response_or_dialog: Response | Dialog
    ) -> Response:
        """Take the peer off hold: re-INVITE with our SDP ``sendrecv``.

        Raises:
            DialogError: this side has no SDP in the dialog to re-offer.
        """
        return await self._set_direction(response_or_dialog, "sendrecv")

    async def _set_direction(
        self: AsyncUserAgent,
        response_or_dialog: Response | Dialog,
        direction: Direction,
    ) -> Response:
        """Re-offer our last SDP with a new ``a=`` direction (RFC 6337 §5.3)."""
        dialog = self._as_dialog(response_or_dialog)
        ours = self._sdp.get(dialog.id)
        if ours is None:
            raise DialogError("no SDP of ours in this dialog")
        offer = next_version(parse_sdp(ours, limits=self.settings.limits), direction)
        response = await self._reinvite(dialog, body=offer.to_bytes())
        if response.is_success:
            dialog.holding = direction == "sendonly"
        return response

    async def _offer(
        self: AsyncUserAgent,
        dialog: Dialog,
        method: str,
        body: bytes | str,
        content_type: str,
        headers: HeaderInput,
        timeout: float | None,
    ) -> Response:
        encoded = _encode(body)
        for attempt in range(2):
            fields = Headers(headers)
            fields.replace("Contact", self._contact(dialog.local.to_wire()))
            if "Allow" not in fields:
                fields.add("Allow", self._allow())
            if encoded and "Content-Type" not in fields:
                fields.add("Content-Type", content_type)
            running = self._timers.get(dialog.id)
            if running is not None and "Session-Expires" not in fields:
                refresher = "uac" if running.refresh else "uas"
                fields.add("Session-Expires", f"{running.delta};refresher={refresher}")
                fields.replace("Supported", ", ".join(self._supported(timer=True)))
            elif "Supported" not in fields:
                fields.add("Supported", ", ".join(self._supported()))
            request = dialog.create_request(method, headers=fields, body=encoded)
            self._offering.add(dialog.id)
            try:
                response = await self.send(request, timeout=timeout)
            finally:
                self._offering.discard(dialog.id)
                self._rseq.forget(dialog.id.call_id)  # RSeqs start over per INVITE
            if method == "INVITE":
                if response.is_success and not encoded and _is_sdp(response):
                    # No offer sent: the 2xx carries one, the ACK the answer.
                    answer, accepted = await self._ack_answer(dialog, response.body)
                    await self._ack(response, body=answer)
                    if not accepted:  # §13.2.2.4: answered, refused, so end it
                        with contextlib.suppress(SipError):
                            await self._bye(dialog)
                elif response.is_success:
                    await self._ack(response)
            if response.status_code != 491 or attempt:
                break
            # §14.1: the Call-ID owner waits 2.1-4 s, the other side 0-2 s.
            low, high = (2.1, 4.0) if dialog.initiator else (0.0, 2.0)
            await asyncio.sleep(random.uniform(low, high))
        if response.is_success:
            self._timer_from_response(dialog, response)
        if response.is_success and encoded and _is_sdp(response.request or request):
            self._set_sdp(dialog.id, encoded)
            call = self._calls.get(dialog.id)
            if call is not None and _is_sdp(response):
                call._renegotiate(encoded, response.body, local_is_offerer=True)
        elif response.status_code == 481:
            self._end_dialog(dialog, "error", f"481 {response.reason}")
        elif response.status_code == 408:
            with contextlib.suppress(SipError):
                await self._bye(dialog, by="timeout", why=f"408 {response.reason}")
        return response

    async def _ack_answer(
        self: AsyncUserAgent, dialog: Dialog, offer: bytes
    ) -> tuple[bytes, bool]:
        """Our answer to the offer in a 2xx, and whether it accepts it.

        The answer comes from on_offer or our last SDP. An offer neither can
        take is answered with every stream refused, since the ACK must still
        carry a valid answer; one that does not parse gets none.
        """
        call = self._calls.get(dialog.id)
        limits = self.settings.limits
        ours = self._sdp.get(dialog.id)
        with contextlib.suppress(SipError, ValueError):
            if call is not None and call._on_offer is not None:
                answer = call._on_offer(offer)
                if not isinstance(answer, bytes | str):
                    answer = await answer
                if body := _encode(answer):
                    call.remote_sdp = offer
                    return body, True
            elif ours is not None:
                updated = answer_update(
                    parse_sdp(ours, limits=limits),
                    parse_sdp(offer, limits=limits),
                    codecs=call._codecs if call else None,
                    holding=dialog.holding,
                ).to_bytes()
                if call is not None:
                    call._renegotiate(offer, updated, local_is_offerer=False)
                return updated, True
        try:
            offered = parse_sdp(offer, limits=limits)
        except ParseError:
            return b"", False
        address = self._public_address()[0]
        with contextlib.suppress(ParseError):
            address = parse_sdp(ours, limits=limits).origin.address if ours else address
        return reject_offer(offered, address).to_bytes(), False

    async def _cancel(
        self: AsyncUserAgent, exchange: _Exchange[ClientTransactionMachine]
    ) -> Response:
        """Send CANCEL for the INVITE of ``exchange``, with its Via and route."""
        invite = exchange.tx.request
        headers = Headers([("Via", str(invite.via))])
        for name in ("Max-Forwards", "From", "To", "Call-ID"):
            headers.add(name, invite.headers[name])
        headers.add("CSeq", str(CSeq(invite.cseq.number, "CANCEL")))
        for route in invite.headers.get_all("Route"):
            headers.add("Route", route)
        cancel = Request("CANCEL", invite.uri, headers)
        return await self._transact(cancel, None, remote=exchange.remote)

    def _abandon_later(
        self: AsyncUserAgent,
        exchange: _Exchange[ClientTransactionMachine],
        *,
        ringing: bool,
    ) -> None:
        task = self.spawn(self._abandon(exchange, ringing=ringing))
        self._abandoned.add(task)
        task.add_done_callback(self._abandoned.discard)

    async def _cancels_sent(self: AsyncUserAgent) -> None:
        """Give the calls just abandoned a moment to be cancelled at the callee."""
        if self._abandoned:
            await asyncio.wait(self._abandoned, timeout=_CANCEL_GRACE)

    async def _abandon(
        self: AsyncUserAgent,
        exchange: _Exchange[ClientTransactionMachine],
        *,
        ringing: bool,
    ) -> None:
        """Wind down an INVITE whose caller stopped waiting for it.

        It is not sent again. CANCEL goes out at once when a provisional
        already came, otherwise when the first one comes: §9.1 forbids it
        before. A 2xx that crosses the CANCEL still created a dialog at the
        callee, so it is ACKed and ended with BYE (§15); a non-2xx final ends
        the matter, and so do 64*T1 without one.
        """
        if not (ringing and exchange.tx.abandoned):  # else the CANCEL is out
            self._give_up(exchange, cancel=ringing)
        while (response := await exchange.inbox.get()) is not None:
            if response.is_provisional:
                if not ringing:
                    ringing = True
                    self._give_up(exchange, cancel=True)
                continue
            exchange.finished = True
            if response.is_success:
                early = exchange.early.get(response.to_tag)
                await self._end_fork(exchange.tx.request, response, early)
            return

    def _give_up(
        self: AsyncUserAgent,
        exchange: _Exchange[ClientTransactionMachine],
        *,
        cancel: bool,
    ) -> None:
        exchange.tx.abandon(asyncio.get_running_loop().time())
        exchange.wake.set()
        if cancel:
            self.spawn(self._cancel_quietly(exchange))

    async def _cancel_ringing(
        self: AsyncUserAgent,
        exchange: _Exchange[ClientTransactionMachine],
        provisionals: list[Response],
    ) -> Response:
        """CANCEL an INVITE that rang for too long and return its final response.

        Raises:
            SipTimeoutError: no final within 64*T1, or a 2xx crossed the
                CANCEL; that call is ended.
        """
        self._give_up(exchange, cancel=True)
        response = await self._final(exchange, provisionals)
        if response.is_success:
            early = exchange.early.get(response.to_tag)
            self.spawn(self._end_fork(exchange.tx.request, response, early))
            raise SipTimeoutError("answered after the timeout")
        return response

    async def _end_fork(
        self: AsyncUserAgent,
        request: Request,
        response: Response,
        early: Dialog | None = None,
    ) -> None:
        """ACK a 2xx no call is kept for, then BYE it (RFC 3261 §13.2.2.4).

        A re-INVITE's 2xx only gets the ACK: its call goes on. Without one
        usable Contact both go to the Request-URI of the INVITE. ``early`` is
        the dialog its 1xx made, whose PRACKs took CSeq numbers.
        """
        response.request = request
        with contextlib.suppress(SipError):
            if request.to_tag is not None:
                await self._ack(response)
                return
            try:
                dialog = Dialog.from_uac(request, response)
            except DialogError:
                headers = Headers(response.headers)
                headers.replace("Contact", NameAddress(uri=request.uri).to_wire())
                status, reason = response.status_code, response.reason
                dialog = Dialog.from_uac(request, Response(status, reason, headers))
            if early is not None:
                dialog.local_cseq = early.local_cseq
            self.dialogs[dialog.id] = dialog
            try:
                with contextlib.suppress(TransportError):  # the BYE ends the dialog
                    await self._ack(response)
            finally:
                await self._bye(dialog)

    async def _cancel_quietly(
        self: AsyncUserAgent, exchange: _Exchange[ClientTransactionMachine]
    ) -> None:
        with contextlib.suppress(SipError):
            await self._cancel(exchange)

    def _timer_from_response(
        self: AsyncUserAgent, dialog: Dialog, response: Response
    ) -> None:
        """Run the timer a 2xx to our INVITE, re-INVITE or UPDATE fixed."""
        granted = session_timer.SessionExpires.of(response)
        asked = (
            self.settings.session_expires is not None
            or session_timer.OPTION_TAG in option_tags(response)  # Require
            or (response.request and "Session-Expires" in response.request.headers)
        )
        if granted is None or not asked:
            self._stop_timer(dialog.id)  # a 2xx without one turns it off (§7.2)
            return
        update = _allows(response, "UPDATE")
        self._start_timer(dialog, granted.delta, granted.refresher == "uac", update)

    def _grant_timer(
        self: AsyncUserAgent, request: Request, response: Response, dialog: Dialog
    ) -> None:
        """Put the session timer in our 2xx to an INVITE or UPDATE."""
        if not self._times(request, dialog.id):
            return
        wanted = self.settings.session_expires
        if session_timer.SessionExpires.of(response) is not None:
            return
        if wanted is None and session_timer.SessionExpires.of(request) is None:
            return  # nothing proposed, nothing to run
        decided = session_timer.negotiate(
            request,
            wanted=wanted or self.settings.min_se,
            minimum=self.settings.min_se,
        )
        if isinstance(decided, int):
            return
        response.headers.add("Session-Expires", str(decided))
        if session_timer.supports_timer(request):
            response.headers.add("Require", session_timer.OPTION_TAG)

    def _run_granted_timer(
        self: AsyncUserAgent, request: Request, response: Response, dialog: Dialog
    ) -> None:
        """Run the session timer our 2xx granted, or stop the one before it."""
        if not self._times(request, dialog.id):
            return
        granted = session_timer.SessionExpires.of(response)
        if granted is None:
            self._stop_timer(dialog.id)
            return
        update = _allows(request, "UPDATE")
        self._start_timer(dialog, granted.delta, granted.refresher != "uac", update)

    def _start_timer(
        self: AsyncUserAgent, dialog: Dialog, delta: int, refresh: bool, update: bool
    ) -> None:
        self._stop_timer(dialog.id)
        task = self.spawn(self._session_timer(dialog, delta, refresh, update))
        self._timers[dialog.id] = _SessionTimer(task, delta, refresh)

    def _stop_timer(self: AsyncUserAgent, dialog_id: DialogId) -> None:
        running = self._timers.pop(dialog_id, None)
        # The timer task itself refreshes and ends dialogs: never self-cancel.
        if running is not None and running.task is not asyncio.current_task():
            running.task.cancel()

    async def _session_timer(
        self: AsyncUserAgent, dialog: Dialog, delta: int, refresh: bool, update: bool
    ) -> None:
        """Refresh at half time (§7.4), or end the call when no refresh came."""
        if refresh:
            await asyncio.sleep(delta / 2)
            ours = self._sdp.get(dialog.id)
            with contextlib.suppress(SipError):
                if update or ours is None:
                    response = await self._update(dialog)
                else:  # the same SDP, unchanged version: a pure refresh
                    response = await self._reinvite(dialog, body=ours)
                if response.is_success:
                    return  # the 2xx started the next timer
            await asyncio.sleep(max(0.0, session_timer.expiry_delay(delta) - delta / 2))
        else:
            await asyncio.sleep(session_timer.expiry_delay(delta))
        if dialog.state != "terminated":
            with contextlib.suppress(SipError):
                await self._bye(dialog, by="timeout", why="session timer expired")

    def _on_early(
        self: AsyncUserAgent,
        exchange: _Exchange[ClientTransactionMachine],
        response: Response,
    ) -> None:
        """Track the early dialog a 1xx creates and PRACK it if reliable."""
        dialog_id = dialog_id_of(response, incoming=True)
        if dialog_id is None:
            return
        # A re-INVITE's 1xx belongs to the confirmed dialog: its PRACK takes
        # that dialog's next CSeq, and no early dialog is made.
        dialog = self.dialogs.get(dialog_id)
        if dialog is None or dialog.state != "confirmed":
            dialog = self._early.get(dialog_id)
            if dialog is None:
                try:
                    dialog = Dialog.from_uac(exchange.tx.request, response)
                except DialogError:
                    return
                self._early[dialog_id] = dialog
            else:
                with contextlib.suppress(DialogError):  # it keeps its last target
                    dialog.receive_response(response)
            exchange.early[response.to_tag] = dialog
        if self._rseq.accept(response):
            self.spawn(self._prack(make_prack(dialog, response)))

    async def _prack(self: AsyncUserAgent, request: Request) -> None:
        with contextlib.suppress(SipError):
            await self.send(request)

    def _forget_early(self: AsyncUserAgent, call_id: str) -> None:
        self._rseq.forget(call_id)
        for dialog_id in [d for d in self._early if d.call_id == call_id]:
            del self._early[dialog_id]

    def _dialog_for(self: AsyncUserAgent, response: Response) -> Dialog:
        dialog_id = dialog_id_of(response, incoming=True)
        dialog = self.dialogs.get(dialog_id) if dialog_id else None
        if dialog is None:
            raise DialogError("no dialog for this response")
        return dialog

    def _as_dialog(
        self: AsyncUserAgent, response_or_dialog: Response | Dialog
    ) -> Dialog:
        if isinstance(response_or_dialog, Dialog):
            return response_or_dialog
        return self._dialog_for(response_or_dialog)

    def _end_dialog(
        self: AsyncUserAgent, dialog: Dialog, by: EndedBy, why: str
    ) -> None:
        dialog.terminate()
        self.dialogs.pop(dialog.id, None)
        self._sdp.pop(dialog.id, None)
        self._offered.pop(dialog.id, None)
        self._stop_timer(dialog.id)
        for (dialog_id, _), acked in self._acks.items():
            if dialog_id == dialog.id:  # no ACK is waited for any more
                acked.set()
        transfer = self._transfers.pop(dialog.id, None)
        if transfer is not None:
            transfer._dialog_ended()
        call = self._calls.pop(dialog.id, None)
        if call is not None:
            call._finish(by, why)


def _failed(
    error: SipError, started: float, final: Response | None = None
) -> CallReport:
    """The report of a call that could not be set up; ``final`` is its answer."""
    now = asyncio.get_running_loop().time()
    status = None if final is None else final.status_code
    why = str(error)
    by: EndedBy = "timeout" if isinstance(error, SipTimeoutError) else "error"
    if isinstance(error, StatusError):
        why = error.response.headers.get("Reason", f"{status} {error.response.reason}")
        # 487 answers the CANCEL this side sent when the ringing took too long.
        by = "timeout" if status in (408, 487) else "remote"
    return CallReport(
        status_code=status,
        reason="" if final is None else final.reason,
        setup_seconds=now - started,
        answered_at=None,
        ended_at=now,
        ended_by=by,
        end_reason=why,
    )
