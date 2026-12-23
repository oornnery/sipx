"""Calls as objects: :class:`Call` and :class:`IncomingCall`.

Every dialog operation lives here: a :class:`Call` sends BYE, hold and
resume, re-INVITE, UPDATE, INFO and REFER, and an :class:`IncomingCall`
rings, answers or rejects. :meth:`~sipx.AsyncUserAgent.call` places one;
cancelling its task sends CANCEL (RFC 3261 §9.1). The message level is an
``"INVITE"`` handler, which returns the response to send::

    async with RtpSession() as rtp, ua.call("sip:bob@example.com", rtp) as call:
        await call.wait()  # until either side hangs up; BYE on exit

    @ua.on_call
    async def incoming(call: IncomingCall) -> None:
        await call.ring()
        async with RtpSession() as rtp, call.answer(rtp) as active:
            await active.wait()

Both take a :class:`MediaSession`, such as :class:`sipx.rtp.RtpSession`,
and run the offer/answer exchange with it (RFC 3264), or SDP bytes for
media handled elsewhere.

``call.dialog`` and ``call.response`` stay readable for the message level,
and :meth:`IncomingCall.respond` sends a hand-built ``Response``.

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§13, §15)
 * RFC 3262: Reliability of Provisional Responses (reliable 183 with SDP)
 * RFC 3891: The SIP "Replaces" Header (attended transfer)
 * RFC 3311, 3515, 6086 and 6337 through update, refer, info, hold and
   resume; DTMF over INFO with send_dtmf and receive_dtmf
   (``application/dtmf-relay``, see :mod:`sipx.core.dtmf`)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, Any, Protocol, Self, cast

from sipx.core.dialog import Dialog, dialog_id_of
from sipx.core.dtmf import DTMF_RELAY, dtmf_relay
from sipx.core.errors import (
    DialogError,
    ParseError,
    SipError,
    SipTimeoutError,
    TransactionError,
)
from sipx.core.message import Request, Response, new_tag
from sipx.core.message.headers import HeaderInput, Headers
from sipx.core.message.uri import URI, NameAddress
from sipx.core.report import CallReport, EndedBy
from sipx.core.sdp import Codec, negotiate_audio, parse_sdp
from sipx.core.transaction import server_key
from sipx.helpers import _SDP, _encode, _is_sdp, opening

if TYPE_CHECKING:
    from sipx.agent import AsyncUserAgent
    from sipx.managed import IncomingRefer, Transfer
    from sipx.settings import OfferHandler

type ReferHandler = Callable[[IncomingRefer], Awaitable[object]]

_LOGGER = logging.getLogger("sipx")


class MediaSession(Protocol):
    """Media the user agent negotiates for a call (RFC 3264).

    :class:`sipx.rtp.RtpSession` fits it. ``address`` is the host the
    user agent advertises, so a session bound to ``0.0.0.0`` still offers
    an address the peer can reach.
    """

    def offer(self, address: str | None = None, **options: Any) -> bytes:
        """The SDP offer; :meth:`accept` reads the answer.

        ``options`` are the ``codecs`` asked of :meth:`IncomingCall.answer`
        when the INVITE had no offer."""
        ...

    def answer(self, offer: bytes, address: str | None = None, **options: Any) -> bytes:
        """The SDP answer to ``offer``. Raises ``ParseError`` to refuse it.

        ``options`` come from the caller of :meth:`IncomingCall.answer`
        (``codecs``)."""
        ...

    def accept(self, answer: bytes) -> object:
        """Apply the answer to :meth:`offer`."""
        ...


class Call:
    """An established INVITE dialog, from either side (RFC 3261 §12, §13).

    Made by :meth:`AsyncUserAgent.call` for the caller and by
    :meth:`IncomingCall.answer` for the callee. ``async with`` sends BYE on
    exit unless the call already ended.

    Attributes:
        dialog: the dialog; any agent method that takes one accepts it.
        request: the INVITE that set the call up.
        response: its 2xx, received by the caller or sent by the callee.
        remote_sdp: the peer's SDP from the setup, replaced by the SDP of
            each 2xx to a re-offer sent through this object and by each
            offer :meth:`on_offer` answers; ``b""`` when there is none.
        media: the :class:`MediaSession` the call was set up with, or
            ``None`` when it was set up with SDP bytes.
        report: the :class:`CallReport`, ``None`` until the call ends.
    """

    def __init__(
        self,
        ua: AsyncUserAgent,
        dialog: Dialog,
        request: Request,
        response: Response,
        remote_sdp: bytes,
        *,
        started: float,
    ) -> None:
        self.dialog = dialog
        self.request = request
        self.response = response
        self.remote_sdp = remote_sdp
        self.media: MediaSession | None = None
        self._ua = ua
        self._ended = asyncio.Event()
        self._digits: asyncio.Queue[str] = asyncio.Queue()  # from INFO
        self._received: list[str] = []  # digits that arrived together, in order
        self._on_offer: OfferHandler | None = None
        self._on_refer: ReferHandler | None = None
        self.report: CallReport | None = None
        self._answered_at = asyncio.get_running_loop().time()
        self._setup = self._answered_at - started
        if dialog.state == "terminated":
            self._finish("remote", "BYE")  # the peer's BYE beat this object
        else:
            ua._calls[dialog.id] = self

    def _finish(self, by: EndedBy, why: str) -> None:
        """Write the report and wake :meth:`wait`; the first end counts."""
        if self.report is None:
            self.report = CallReport(
                status_code=self.response.status_code,
                reason=self.response.reason,
                setup_seconds=self._setup,
                answered_at=self._answered_at,
                ended_at=asyncio.get_running_loop().time(),
                ended_by=by,
                end_reason=why,
            )
            self._ended.set()

    def on_offer(self, handler: OfferHandler) -> OfferHandler:
        """Decorator: answer the peer's re-INVITE and UPDATE offers.

        ``handler`` gets the offered SDP and returns the answer; raising
        :class:`SipError` or :class:`ValueError` refuses it with ``488``.
        Without a handler an offer is answered from this side's last SDP,
        which mirrors hold and resume (RFC 6337 §5.3), and :attr:`media`
        follows it; with one, moving the media is the handler's job.
        """
        self._on_offer = handler
        return handler

    def on_refer(self, handler: ReferHandler) -> ReferHandler:
        """Decorator: accept the peer's REFER and handle the transfer (RFC 3515).

        The REFER gets ``202`` and ``handler`` an :class:`IncomingRefer`,
        usually to follow it::

            @call.on_refer
            async def transferred(refer: IncomingRefer) -> None:
                async with RtpSession() as rtp, refer.follow(rtp) as new:
                    await new.wait()

        Without a handler a REFER goes to ``ua.on("REFER")``, or gets ``603
        Declined``.
        """
        self._on_refer = handler
        return handler

    def __repr__(self) -> str:
        state = "ended" if self.ended else "active"
        return f"<Call {self.dialog.id.call_id!r} {state}>"

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        if not self.ended:
            with contextlib.suppress(SipError):
                await self.bye()

    @property
    def local_sdp(self) -> bytes:
        """This side's current SDP while the call is up; ``b""`` without one."""
        return self._ua._sdp.get(self.dialog.id, b"")

    @property
    def ended(self) -> bool:
        """``True`` once either side sent BYE or the dialog failed."""
        return self._ended.is_set()

    async def wait(self) -> CallReport:
        """Return :attr:`report` when the call ends: a BYE either way, a 481,
        the session timer, or the user agent closing."""
        await self._ended.wait()
        return cast("CallReport", self.report)

    async def bye(
        self, *, headers: HeaderInput = (), body: bytes | str = b""
    ) -> Response:
        """Hang up (RFC 3261 §15). ``headers`` may carry a Reason (RFC 3326).

        Right after :meth:`IncomingCall.answer` it waits for the ACK of the
        200, at most 64*T1: no BYE may go out before.

        Raises:
            DialogError: the call has ended, also while this waited.
        """
        return await self._ua._bye(self.dialog, headers=headers, body=body)

    async def hold(self) -> Response:
        """Re-offer this side's SDP as ``sendonly`` (RFC 6337 §5.3).

        The hold lasts until :meth:`resume`: an offer of the peer answered
        without :meth:`on_offer` does not end it.
        """
        return self._track(await self._ua._hold(self.dialog))

    async def resume(self) -> Response:
        """Re-offer this side's SDP as ``sendrecv``."""
        return self._track(await self._ua._resume(self.dialog))

    async def reinvite(
        self,
        sdp: bytes | str = b"",
        *,
        headers: HeaderInput = (),
        timeout: float | None = None,
    ) -> Response:
        """Send a re-INVITE with a new offer, or none to ask for the peer's."""
        response = await self._ua._reinvite(
            self.dialog, body=sdp, headers=headers, timeout=timeout
        )
        return self._track(response)

    async def update(
        self,
        sdp: bytes | str = b"",
        *,
        headers: HeaderInput = (),
        timeout: float | None = None,
    ) -> Response:
        """Send UPDATE (RFC 3311), with a new offer or none to refresh."""
        response = await self._ua._update(
            self.dialog, body=sdp, headers=headers, timeout=timeout
        )
        return self._track(response)

    async def info(
        self,
        body: bytes | str = b"",
        *,
        package: str | None = None,
        content_type: str | None = None,
        headers: HeaderInput = (),
    ) -> Response:
        """Send INFO (RFC 6086), for example DTMF as ``application/dtmf-relay``."""
        return await self._ua._info(
            self.dialog,
            body,
            package=package,
            content_type=content_type,
            headers=headers,
        )

    async def send_dtmf(self, digit: str, duration: int = 160) -> Response:
        """Send one key press as INFO with an ``application/dtmf-relay`` body.

        For gear that wants DTMF in signaling; RTP telephone-events (RFC
        4733) go through :meth:`sipx.rtp.RtpSession.send_dtmf` instead.
        ``duration`` is in milliseconds.

        Raises:
            ValueError: not a DTMF digit.
        """
        return await self.info(dtmf_relay(digit, duration), content_type=DTMF_RELAY)

    async def receive_dtmf(self, timeout: float | None = None) -> str:
        """Next digit the peer sent, in signaling or in the media.

        Digits come from INFO (``application/dtmf-relay`` or
        ``application/dtmf``, answered by the agent unless an ``"INFO"``
        handler is registered) and, when the call was set up with a
        session that has ``receive_dtmf`` (:class:`sipx.rtp.RtpSession`
        does), from its RFC 4733 telephone-events, whichever comes first.
        Reading the session's digits elsewhere at the same time takes some
        of them away from this method.

        Raises:
            SipTimeoutError: no digit within ``timeout`` seconds.
            DialogError: the call ended first.
        """
        if self._received:
            return self._received.pop(0)
        sources: list[Awaitable[str]] = [self._digits.get()]
        media = getattr(self.media, "receive_dtmf", None)
        if media is not None:
            sources.append(media())
        digits = [asyncio.ensure_future(source) for source in sources]
        ended = asyncio.ensure_future(self._ended.wait())
        waiting: set[asyncio.Future[Any]] = {*digits, ended}
        try:
            async with asyncio.timeout(timeout):
                while True:
                    done, waiting = await asyncio.wait(
                        waiting, return_when=asyncio.FIRST_COMPLETED
                    )
                    # A media session that closed fails; INFO may still come.
                    if any(not t.cancelled() and t.exception() is None for t in done):
                        break
        except TimeoutError:
            pass  # reported below, unless a digit came at the last moment
        finally:
            for task in (*digits, ended):
                task.cancel()
        self._received += [
            task.result()
            for task in digits
            if task.done() and not task.cancelled() and task.exception() is None
        ]
        if self._received:
            return self._received.pop(0)
        if self.ended:
            raise DialogError("the call ended")
        raise SipTimeoutError("no DTMF received")

    async def refer(
        self,
        target: str | URI,
        *,
        replaces: Call | None = None,
        headers: HeaderInput = (),
    ) -> Transfer:
        """Ask the peer to call ``target`` (RFC 3515).

        A blind transfer; with ``replaces``, this side's call with
        ``target``, an attended one: the peer's call to ``target`` takes
        that call's place (RFC 3891).
        """
        dialog = None if replaces is None else replaces.dialog
        return await self._ua._refer(
            self.dialog, target, replaces=dialog, headers=headers
        )

    @property
    def _codecs(self) -> tuple[Codec | str, ...] | None:
        """The codecs the media session takes in a re-offer, if it says."""
        return getattr(self.media, "codecs", None)

    def _renegotiate(
        self, offer: bytes, answer: bytes, *, local_is_offerer: bool
    ) -> None:
        """Point the media session at what a re-offer agreed (RFC 3264 §8)."""
        media: Any = self.media
        if not hasattr(media, "configure"):
            return
        limits = self._ua.settings.limits
        try:
            agreed = negotiate_audio(
                parse_sdp(offer, limits=limits),
                parse_sdp(answer, limits=limits),
                local_is_offerer=local_is_offerer,
            )
            if agreed is None:  # audio was refused or turned off
                media.direction = "inactive"
            else:
                media.configure(agreed)
        except (ParseError, ValueError) as error:
            # The 2xx is out already; the media stays where it was.
            _LOGGER.warning("the media did not follow the re-offer: %s", error)

    def _track(self, response: Response) -> Response:
        if response.is_success and _is_sdp(response):
            self.remote_sdp = response.body
        return response


class IncomingCall:
    """An INVITE waiting for this side's answer (RFC 3261 §13.3).

    Handed to the :meth:`AsyncUserAgent.on_call` handler. Send provisional
    responses with :meth:`ring` and :meth:`progress`, then exactly one
    final one with :meth:`answer`, :meth:`reject` or :meth:`respond`. When
    the handler returns without a final response the caller gets ``480``;
    when it raises, ``500``. After a CANCEL (:attr:`cancelled`) the caller
    already got ``487`` and answering raises :class:`TransactionError`.

    Attributes:
        request: the INVITE.
        to_tag: the To tag of every response to it, so provisional and
            final responses belong to the same dialog.
        replaces: the dialog this call takes over when the INVITE carries
            Replaces (an attended transfer, RFC 3891); answering it ends
            that dialog with BYE. ``None`` for an ordinary call. Only
            confirmed dialogs can be named: early dialogs are not replaced,
            and such an INVITE is answered ``481``.
        report: the :class:`CallReport` of a call that was refused or
            cancelled; ``None`` otherwise (an answered one reports on
            :attr:`Call.report`).
    """

    def __init__(self, ua: AsyncUserAgent, request: Request) -> None:
        self.request = request
        self.to_tag = new_tag()
        self.replaces = ua._replacing.get(server_key(request))
        self._ua = ua
        self._cancelled = asyncio.Event()
        self.report: CallReport | None = None
        loop = asyncio.get_running_loop()
        self._started = loop.time()
        self._final: asyncio.Future[Response] = loop.create_future()
        # The final response as sent (after _accept_invite), None if it was not.
        self._sent: asyncio.Future[Response | None] = loop.create_future()

    def __repr__(self) -> str:
        return f"<IncomingCall {self.request.call_id!r}>"

    @property
    def caller(self) -> NameAddress:
        """The From of the INVITE."""
        return self.request.from_address

    @property
    def callee(self) -> NameAddress:
        """The To of the INVITE: who was called."""
        return self.request.to_address

    @property
    def offer(self) -> bytes:
        """The caller's SDP offer; ``b""`` when the INVITE has none."""
        return self.request.body if _is_sdp(self.request) else b""

    @property
    def cancelled(self) -> bool:
        """``True`` once the caller sent CANCEL."""
        return self._cancelled.is_set()

    async def wait_cancelled(self) -> None:
        """Return when the caller sends CANCEL, e.g. to stop ringing early::

        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(5):
                await call.wait_cancelled()
        """
        await self._cancelled.wait()

    def response(
        self,
        status_code: int,
        reason: str | None = None,
        *,
        headers: HeaderInput = (),
        body: bytes | str = b"",
        content_type: str = _SDP,
    ) -> Response:
        """Build a response to the INVITE with :attr:`to_tag`, ready to change.

        A ``body`` gets ``Content-Type: content_type`` unless ``headers``
        set one.
        """
        fields = Headers(headers)
        encoded = _encode(body)
        if encoded and "Content-Type" not in fields:
            fields.add("Content-Type", content_type)
        return Response.for_request(
            self.request,
            status_code,
            reason,
            to_tag=self.to_tag,
            headers=fields,
            body=encoded,
        )

    async def provisional(
        self, response: Response, *, reliable: bool = False
    ) -> Request | None:
        """Send a 1xx built by hand; see :meth:`AsyncUserAgent.provisional`."""
        return await self._ua.provisional(self.request, response, reliable=reliable)

    async def ring(self, *, headers: HeaderInput = ()) -> None:
        """Send ``180 Ringing``."""
        await self.provisional(self.response(180, headers=headers))

    async def progress(
        self,
        sdp: bytes | str,
        *,
        reliable: bool = False,
        headers: HeaderInput = (),
    ) -> Request | None:
        """Send ``183 Session Progress`` with an SDP answer, for early media.

        With ``reliable=True`` and a caller that supports ``100rel``, or when
        the INVITE requires it, it is sent reliably (RFC 3262), so the answer
        cannot be lost; the PRACK is returned then.
        """
        response = self.response(183, headers=headers, body=sdp)
        return await self.provisional(response, reliable=reliable)

    @opening
    async def answer(
        self,
        sdp: bytes | str | MediaSession = b"",
        *,
        headers: HeaderInput = (),
        on_offer: OfferHandler | None = None,
        codecs: Iterable[str] | None = None,
    ) -> Call:
        """Send ``200 OK`` (with the SDP answer) and return the :class:`Call`.

        ``sdp`` is the answer, or a :class:`MediaSession` that answers the
        caller's offer, choosing among ``codecs`` in that order when given
        (``["PCMA", "PCMU"]``). ``on_offer`` is set as :meth:`Call.on_offer`.

        When the INVITE has no offer (RFC 3264 §4, late offer), a session
        offers in the 200 and the call returns once the ACK brings the
        answer, which the session accepts; SDP bytes are sent as the offer
        and the answer is left to the application.

        Raises:
            ParseError: the session refused the offer, the call got ``488``;
                or refused the ACK's answer, the call got BYE.
            SipTimeoutError: no ACK came for a late-offer 200.
            TransactionError: already answered, the caller cancelled, or the
                200 was not sent (a hook raised).
        """
        session = None if isinstance(sdp, bytes | str) else sdp
        body = sdp if isinstance(sdp, bytes | str) else b""
        options = {} if codecs is None else {"codecs": tuple(codecs)}
        if session is not None:
            address = self._ua._public_address()[0]
            if not self.offer:
                body = session.offer(address, **options)
            else:
                try:
                    body = session.answer(self.offer, address, **options)
                except ParseError:
                    await self.reject(488)  # Not Acceptable Here (§13.3.1.1)
                    raise
        response = self.response(200, headers=headers, body=body)
        dialog_id = dialog_id_of(response, incoming=False)
        late = session is not None and not self.offer and dialog_id is not None
        if late:
            future = asyncio.get_running_loop().create_future()
            invite = (dialog_id, self.request.cseq.number)
            self._ua._late_answers[invite] = future
        try:
            call = await self.respond(response)
            if call is None:
                raise TransactionError(
                    "the caller cancelled the call"
                    if self.cancelled
                    else "the 200 was not sent"
                )
            call._on_offer, call.media = on_offer, session
            if late:
                try:
                    async with asyncio.timeout(64 * self._ua.settings.t1):
                        call.remote_sdp = await future
                except TimeoutError:
                    raise SipTimeoutError("no ACK for the 200 OK") from None
                try:
                    session.accept(call.remote_sdp)
                except ParseError:
                    await call.bye()
                    raise
        finally:
            if late:
                self._ua._late_answers.pop(invite, None)
        return call

    async def reject(
        self,
        status_code: int = 486,
        reason: str | None = None,
        *,
        headers: HeaderInput = (),
    ) -> None:
        """Refuse the call: ``486 Busy Here`` unless told otherwise.

        A 3xx with Contact ``headers`` redirects the caller instead (§8.3).

        Raises:
            ValueError: ``status_code`` is not 300-699.
            TransactionError: already answered, or the caller cancelled.
        """
        if not 300 <= status_code < 700:
            raise ValueError("a rejection is 300 to 699")
        await self.respond(self.response(status_code, reason, headers=headers))

    async def respond(self, response: Response) -> Call | None:
        """Send ``response`` as the final response to the INVITE.

        Returns the :class:`Call` for a 2xx, ``None`` otherwise or when a
        CANCEL got there first.

        Raises:
            TransactionError: a final response was already given.
        """
        if self._cancelled.is_set():
            raise TransactionError("the caller cancelled the call")
        if self._final.done():
            raise TransactionError("the INVITE was already answered")
        self._final.set_result(response)
        sent = await self._sent
        if sent is None or not sent.is_success:
            return None
        dialog_id = dialog_id_of(sent, incoming=False)
        dialog = self._ua.dialogs.get(dialog_id) if dialog_id else None
        if dialog is None:
            raise DialogError("the 2xx created no dialog")
        remote = self.request.body if _is_sdp(self.request) else b""
        return Call(self._ua, dialog, self.request, sent, remote, started=self._started)

    async def _run(self, handler: Callable[[IncomingCall], Awaitable[object]]) -> None:
        """Run the application's handler; answer for it if it does not."""
        try:
            await handler(self)
        except BaseException:
            self._settle(500)
            raise
        self._settle(480)

    def _settle(self, status_code: int) -> None:
        if not self._final.done():
            self._final.set_result(self.response(status_code))

    def _done(self, sent: Response | None) -> None:
        """The transaction has its final response; ``None`` if ours was not sent."""
        if sent is not None and not sent.is_success:
            why = sent.headers.get("Reason", f"{sent.status_code} {sent.reason}")
            self._refused(sent, "local", why)
        self._sent.set_result(sent)

    def _refused(self, final: Response, by: EndedBy, why: str) -> None:
        now = asyncio.get_running_loop().time()
        self.report = CallReport(
            status_code=final.status_code,
            reason=final.reason,
            setup_seconds=now - self._started,
            answered_at=None,
            ended_at=now,
            ended_by=by,
            end_reason=why,
        )

    def _cancel(self, terminated: Response, why: str) -> None:
        """A CANCEL arrived and the INVITE got ``terminated`` (487)."""
        self._refused(terminated, "remote", why)
        self._cancelled.set()
        if not self._final.done():
            self._final.set_result(terminated)
