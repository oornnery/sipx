"""Long-lived handles: Registration, Publication, Subscription, Transfer and
IncomingRefer.

Each one wraps a request that has to be repeated or followed up: a binding
refreshed before it expires, a subscription refreshed and fed by NOTIFY, a
REFER whose outcome arrives in NOTIFYs, and a REFER received whose outcome
this side reports. They run on the owning :class:`~sipx.AsyncUserAgent`
and are created by its :meth:`~sipx.AsyncUserAgent.register`,
:meth:`~sipx.AsyncUserAgent.subscribe` and :meth:`sipx.Call.refer`
methods, and for :meth:`sipx.Call.on_refer`.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Self

from sipx.core.dialog import Dialog, DialogId
from sipx.core.errors import (
    DialogError,
    ParseError,
    SipError,
    SipTimeoutError,
    StatusError,
)
from sipx.core.ext import publication
from sipx.core.ext.events import Event, SubscriptionState, sipfrag, sipfrag_status
from sipx.core.message import Request, Response
from sipx.core.message.framing import PING
from sipx.core.message.headers import CSeq, HeaderInput, Headers
from sipx.core.message.status import reason_phrase
from sipx.core.message.uri import URI, NameAddress
from sipx.helpers import _seconds, opening

if TYPE_CHECKING:
    from sipx.agent import AsyncUserAgent
    from sipx.call import Call, MediaSession

RETRY_DELAY = 30.0
"""Seconds before retrying a refresh that failed."""
_LOGGER = logging.getLogger("sipx")
# A refresh that gets one of these ends the subscription (RFC 6665 §4.1.2.2).
_ENDS_SUBSCRIPTION = {404, 405, 410, 416, *range(480, 486), 489, 501, 604}


def refresh_delay(expires: int) -> float:
    """When to refresh a binding or subscription granted for ``expires`` s.

    Half way for short intervals, ten minutes early for long ones, so a
    refresh has time for a retry.
    """
    return max(expires / 2, expires - 600)


async def _send_counted(
    handle: Registration | Publication, request: Request
) -> Response:
    """Send ``request`` and count the CSeqs it took, answered or not."""
    history: list[Response] = []
    try:
        return await handle._ua._send(request, None, history)
    finally:
        # Each challenge or redirect in ``history`` was followed with one more.
        retries = sum(not response.is_provisional for response in history)
        handle._cseq = request.cseq.number + retries


class Registration:
    """A REGISTER binding kept alive until :meth:`close` (RFC 3261 §10).

    Refreshes reuse the Call-ID with increasing CSeq (§10.2.4). A ``423
    Interval Too Brief`` is retried once with the registrar's
    ``Min-Expires``. When a refresh fails the handle keeps the binding's
    last state, stores the error in :attr:`error` and tries again after
    :data:`RETRY_DELAY` seconds. :meth:`on_change` hears of each refresh,
    failed or not.

    With ``keepalive`` set, a CRLF ping (RFC 5626 §4.4.1) goes to the
    registrar every ``keepalive`` seconds, which keeps the NAT binding and,
    for TCP, the connection the registrar sends requests back on alive.

    Attributes:
        response: the last final response to a REGISTER.
        expires: seconds the registrar granted, per the 2xx.
        error: the last refresh failure, cleared by a successful refresh.
        service_route: the 2xx's Service-Route values (RFC 3608).
    """

    def __init__(
        self,
        ua: AsyncUserAgent,
        request: Request,
        expires: int,
        keepalive: float | None = None,
    ) -> None:
        self._ua = ua
        self.keepalive = keepalive
        self._pinger: asyncio.Task[object] | None = None
        self._template = request
        self._cseq = request.cseq.number - 1
        self._lock = asyncio.Lock()
        self.requested = expires
        self.response: Response | None = None
        self.expires: int | None = None
        self.error: SipError | None = None
        self.service_route: tuple[str, ...] = ()
        self._task: asyncio.Task[object] | None = None
        self._on_change: Callable[[Registration], object] | None = None
        self._changing = False  # the handler of on_change is running

    def on_change(
        self, handler: Callable[[Registration], object]
    ) -> Callable[[Registration], object]:
        """Decorator: call ``handler(registration)`` after each refresh.

        It runs when a refresh succeeds or fails (check :attr:`error`). It
        may be ``async`` and may :meth:`close` the registration. An exception
        it raises is logged and the refreshes go on::

            @registration.on_change
            def changed(registration: Registration) -> None:
                print("lost" if registration.error else "registered")
        """
        self._on_change = handler
        return handler

    async def _changed(self) -> None:
        if self._on_change is None:
            return
        self._changing = True
        try:
            result = self._on_change(self)
            if inspect.isawaitable(result):
                await result
        except (Exception, asyncio.CancelledError) as error:
            task = asyncio.current_task()
            if isinstance(error, asyncio.CancelledError) and task and task.cancelling():
                raise  # not a bug in the handler, which the binding must outlive
            _LOGGER.exception("the on_change handler failed")
        finally:
            self._changing = False

    @property
    def active(self) -> bool:
        """``True`` while the binding is being refreshed."""
        return self._task is not None and not self._task.done()

    async def _start(self) -> None:
        response = await self._register(self.requested)
        response.raise_for_status()
        self._granted(response)
        self._task = self._ua.spawn(self._refresh_loop())
        if self.keepalive:
            self._pinger = self._ua.spawn(self._ping_loop(self.keepalive))

    async def _ping_loop(self, interval: float) -> None:
        remote = await self._ua._destination(self._template)
        while True:
            await asyncio.sleep(interval)
            with contextlib.suppress(SipError):
                await self._ua.transport.send(PING, remote)

    async def _register(self, expires: int) -> Response:
        async with self._lock:
            response = await self._send(expires)
            minimum = _seconds(response.headers.get("Min-Expires"))
            if response.status_code == 423 and minimum is not None:
                self.requested = minimum
                response = await self._send(self.requested)
            self.response = response
            return response

    async def _send(self, expires: int) -> Response:
        headers = Headers(self._template.headers)
        headers.replace("CSeq", str(CSeq(self._cseq + 1, "REGISTER")))
        headers.replace("Expires", str(expires))
        request = Request("REGISTER", self._template.uri, headers)
        return await _send_counted(self, request)

    def _granted(self, response: Response) -> None:
        ours = NameAddress.parse(self._template.headers["Contact"])
        self.service_route = self._ua._service_route = tuple(
            response.headers.get_all("Service-Route")
        )
        granted = _seconds(response.headers.get("Expires"))
        self.expires = self.requested if granted is None else granted
        for contact in NameAddress.parse_all(response.headers.get_all("Contact")):
            if contact.wildcard or contact.uri != ours.uri:
                continue
            granted = _seconds(contact.get_parameter("expires"))
            if granted is not None:
                self.expires = granted
            break

    async def _refresh_loop(self) -> None:
        delay = refresh_delay(self.expires or self.requested)
        while True:
            await asyncio.sleep(delay)
            try:
                response = await self._register(self.requested)
                response.raise_for_status()
                self._granted(response)  # a malformed Contact is a ParseError
            except SipError as exc:
                self.error = exc
                delay = RETRY_DELAY
            else:
                self.error = None
                delay = refresh_delay(self.expires or self.requested)
            await self._changed()
            if self._task is None:  # closed meanwhile
                return

    async def close(self) -> None:
        """Stop refreshing and remove the binding (``Expires: 0``)."""
        if self._task is None:
            return
        # A REGISTER in flight finishes first: cut short, it could reach the
        # registrar after the one that removes the binding.
        async with self._lock:
            # The on_change handler may be what closes: its task ends by itself.
            refresh = None if self._changing else self._task
            tasks, self._task, self._pinger = (refresh, self._pinger), None, None
            for task in tasks:
                if task is not None:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await task
            self._ua._service_route = ()
            with contextlib.suppress(SipError):
                await self._send(0)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()


class Publication:
    """Event state published until :meth:`close` (RFC 3903).

    The ``SIP-ETag`` of each 2xx goes back in ``SIP-If-Match``: a refresh
    before the expiry carries no body, :meth:`update` carries the new one,
    :meth:`close` sends ``Expires: 0``. A ``412 Conditional Request Failed``
    means the server lost the state, so it is published again. A ``423`` is
    retried once with ``Min-Expires``. A refresh that fails is stored in
    :attr:`error` and tried again after :data:`RETRY_DELAY` seconds.

    Attributes:
        body: the state as last published.
        etag: the entity-tag of the publication.
        response: the last final response to a PUBLISH.
        expires: seconds the server granted.
        error: the last refresh failure, cleared by a successful refresh.
    """

    def __init__(self, ua: AsyncUserAgent, request: Request, expires: int) -> None:
        self._ua = ua
        self._template = request
        self._cseq = request.cseq.number - 1
        self._lock = asyncio.Lock()
        self.body = request.body
        self.requested = expires
        self.etag: str | None = None
        self.response: Response | None = None
        self.expires: int | None = None
        self.error: SipError | None = None
        self._task: asyncio.Task[object] | None = None

    @property
    def active(self) -> bool:
        """``True`` while the publication is being refreshed."""
        return self._task is not None and not self._task.done()

    async def _start(self) -> None:
        await self._publish()
        self._task = self._ua.spawn(self._refresh_loop())

    async def _publish(self, body: bytes = b"") -> None:
        async with self._lock:
            response = await self._send(self.requested, body)
            if response.status_code == 412:
                self.etag = None
                response = await self._send(self.requested, body)
            minimum = publication.min_expires_of(response)
            if response.status_code == 423 and minimum is not None:
                self.requested = minimum
                response = await self._send(self.requested, body)
            self.response = response
            response.raise_for_status()
            self.etag = publication.etag_of(response)
            granted = publication.expires_of(response)
            self.expires = self.requested if granted is None else granted

    async def _send(self, expires: int, body: bytes) -> Response:
        if self.etag is None:  # an initial PUBLISH carries the state
            body = body or self.body
        headers = Headers(self._template.headers)
        headers.replace("CSeq", str(CSeq(self._cseq + 1, "PUBLISH")))
        headers.replace("Expires", str(expires))
        if not body:
            del headers["Content-Type"]
        request = Request("PUBLISH", self._template.uri, headers, body)
        if self.etag is not None:
            publication.set_if_match(request, self.etag)
        return await _send_counted(self, request)

    async def update(self, body: bytes) -> None:
        """Replace the published state with ``body``.

        Raises:
            StatusError: the server refused it.
        """
        await self._publish(body)
        self.body = body

    async def _refresh_loop(self) -> None:
        delay = refresh_delay(self.expires or self.requested)
        while True:
            await asyncio.sleep(delay)
            try:
                await self._publish()
            except SipError as exc:
                self.error = exc
                delay = RETRY_DELAY
            else:
                self.error = None
                delay = refresh_delay(self.expires or self.requested)

    async def close(self) -> None:
        """Stop refreshing and remove the publication (``Expires: 0``)."""
        if self._task is None:
            return
        async with self._lock:  # a PUBLISH in flight finishes first
            task, self._task = self._task, None
            if task is None:
                return
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            if self.etag is not None:
                with contextlib.suppress(SipError):
                    await self._send(0, b"")

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()


class EventPublishing:
    """``publish`` and ``notify`` of :class:`~sipx.AsyncUserAgent`."""

    @opening
    async def publish(
        self: AsyncUserAgent,
        uri: str | URI,
        body: bytes,
        *,
        event: str = "presence",
        content_type: str = "application/pidf+xml",
        expires: int = 3600,
        headers: HeaderInput = (),
    ) -> Publication:
        """Publish ``body`` as the ``event`` state of ``uri`` (RFC 3903).

        Raises:
            ParseError: ``event`` is not a valid Event value.
            StatusError: the server refused the PUBLISH.
        """
        fields = Headers(headers)
        fields.replace("Event", str(Event.parse(event)))
        fields.replace("Content-Type", content_type)
        fields.replace("Expires", str(expires))
        request = self.build_request("PUBLISH", uri, headers=fields, body=body)
        handle = Publication(self, request, expires)
        await handle._start()
        return handle

    async def notify(
        self: AsyncUserAgent,
        subscribe: Request,
        body: bytes = b"",
        *,
        state: str | None = None,
        content_type: str = "application/pidf+xml",
        headers: HeaderInput = (),
    ) -> Response:
        """Send a NOTIFY of the subscription a ``SUBSCRIBE`` handler accepted.

        ``subscribe`` is the request the handler got; spawn the first NOTIFY
        from the handler (``ua.spawn(ua.notify(request, body))``), as the
        subscription exists once it has returned a 2xx. Without ``state``,
        it is ``active;expires=`` what is left of the time the 2xx granted,
        or ``terminated;reason=timeout`` once none is. A terminated state, a
        ``481`` or no answer ends the subscription.

        Raises:
            DialogError: no subscription was accepted for ``subscribe``.
        """
        key = (subscribe.call_id, subscribe.from_address.tag)
        entry = self._notifying.get(key)
        if entry is None:
            raise DialogError("no subscription was accepted for this SUBSCRIBE")
        dialog, deadline, _ = entry
        if state is None:
            left = round(deadline - asyncio.get_running_loop().time())
            state = f"active;expires={left}"
            if left <= 0:
                state = "terminated;reason=timeout"
        fields = Headers(headers)
        fields.replace("Event", subscribe.headers.get("Event", ""))
        fields.replace("Subscription-State", state)
        fields.replace("Contact", self._contact(dialog.local.to_wire()))
        if body:
            fields.replace("Content-Type", content_type)
        request = dialog.create_request("NOTIFY", headers=fields, body=body)
        if SubscriptionState.parse(state).is_terminated:
            self._drop_subscription(key)
        try:
            response = await self.send(request)
        except SipTimeoutError:
            self._drop_subscription(key)
            raise
        if response.status_code in (408, 481):  # RFC 6665 §4.2.2
            self._drop_subscription(key)
        return response

    def _accept_subscription(
        self: AsyncUserAgent,
        request: Request,
        response: Response,
        dialog: Dialog | None,
    ) -> None:
        """Complete the 2xx to a SUBSCRIBE and keep its dialog for NOTIFY."""
        if "Expires" not in response.headers:
            response.headers.add("Expires", request.headers.get("Expires", "3600"))
        if "Contact" not in response.headers:
            aor = response.to_address.uri
            response.headers.add("Contact", self._contact(str(aor)))
        key = (request.call_id, request.from_address.tag)
        owned = False  # a dialog shared with a call is not ours to remove
        if key in self._notifying:  # a refresh
            dialog, _, owned = self._notifying[key]
        elif dialog is None:
            # shortcut: a subscription left to expire keeps its dialog until
            # the agent closes; add an expiry timer for long-running notifiers.
            dialog = Dialog.from_uas(request, response)
            self.dialogs[dialog.id] = dialog
            owned = True
        granted = _seconds(response.headers.get("Expires")) or 0
        deadline = asyncio.get_running_loop().time() + granted
        self._notifying[key] = (dialog, deadline, owned)

    def _drop_subscription(self: AsyncUserAgent, key: tuple[str, str | None]) -> None:
        entry = self._notifying.pop(key, None)
        if entry is not None and entry[2]:
            self.dialogs.pop(entry[0].id, None)


class Subscription:
    """An RFC 6665 subscription: refreshes, NOTIFYs and unsubscribe.

    NOTIFY requests for the subscription are answered ``200`` by the
    client and queued; read them with :meth:`receive` or ``async for``.
    The queue keeps the newest :attr:`max_queued` NOTIFYs. A refresh that
    fails is tried again until the granted time runs out; a ``481`` or
    another status of RFC 6665 §4.1.2.2 ends the subscription.

    Attributes:
        state: ``Subscription-State`` of the last NOTIFY, or ``None``.
        dialog: the subscription's dialog, once the 2xx or a NOTIFY arrived.
        expires: seconds the notifier granted.
    """

    max_queued = 64

    def __init__(self, ua: AsyncUserAgent, request: Request, event: Event) -> None:
        self._ua = ua
        self._request = request
        self.event = event
        self.requested = int(request.headers.get("Expires", "3600"))
        self.expires: int | None = None
        self.state: SubscriptionState | None = None
        self.dialog: Dialog | None = None
        self._queue: asyncio.Queue[Request | None] = asyncio.Queue()
        self._task: asyncio.Task[object] | None = None

    @property
    def terminated(self) -> bool:
        """``True`` once a NOTIFY said ``Subscription-State: terminated``."""
        return self.state is not None and self.state.is_terminated

    async def _start(self) -> None:
        ua = self._ua
        ua._pending_subscriptions[self._request.call_id] = self
        try:
            response = await ua.send(self._request)
        finally:
            ua._pending_subscriptions.pop(self._request.call_id, None)
        response.raise_for_status()
        sent = response.request or self._request
        if self.dialog is None:  # no NOTIFY created it first
            self._attach(Dialog.from_uac(sent, response))
        elif self.dialog.local_cseq < sent.cseq.number:
            self.dialog.local_cseq = sent.cseq.number
        self._accepted(response)

    def _attach(self, dialog: Dialog) -> None:
        self.dialog = dialog
        self._ua.dialogs[dialog.id] = dialog
        self._ua._subscriptions[dialog.id] = self

    def _from_notify(self, notify: Request) -> Dialog:
        dialog = Dialog.from_notify(self._request, notify)
        self._attach(dialog)
        return dialog

    def _accepted(self, response: Response) -> None:
        granted = _seconds(response.headers.get("Expires"))
        self.expires = self.requested if granted is None else granted
        # Nothing to refresh when 0 was granted: a fetch of the state (§4.4.3).
        if self.expires and self._task is None and not self.terminated:
            self._task = self._ua.spawn(self._refresh(self.expires))

    async def _refresh(self, expires: int) -> None:
        """Refresh what was granted for ``expires`` s, again while it lasts."""
        now = asyncio.get_running_loop().time
        deadline, delay = now() + expires, refresh_delay(expires)
        while True:
            await asyncio.sleep(delay)
            response = None
            # No answer by the deadline: the notifier has dropped it by then.
            with contextlib.suppress(SipError, TimeoutError):
                async with asyncio.timeout_at(deadline):
                    response = await self._resubscribe(self.requested)
            if response is not None and response.is_success:
                self._task = None
                self._accepted(response)
                return
            refused = response and response.status_code in _ENDS_SUBSCRIPTION
            left = deadline - now()
            if refused or left <= 0:
                self._task = None
                reason = "rejected" if refused else "timeout"
                self._end(SubscriptionState("terminated", reason=reason))
                return
            delay = min(max(min(RETRY_DELAY, left / 2), self._ua.settings.t1), left)

    async def _resubscribe(self, expires: int) -> Response:
        if self.dialog is None:
            raise SipError("subscription has no dialog")
        request = self.dialog.create_request(
            "SUBSCRIBE",
            headers=[
                ("Event", str(self.event)),
                ("Expires", str(expires)),
                ("Contact", self._request.headers["Contact"]),
            ],
        )
        return await self._ua.send(request)

    def _on_notify(self, notify: Request) -> Response:
        try:
            event = Event.parse(notify.headers.get("Event", ""))
            state = SubscriptionState.parse(notify.headers["Subscription-State"])
        except ParseError, KeyError:
            return Response.for_request(notify, 400)
        if not event.matches(self.event):
            return Response.for_request(notify, 489)
        self.state = state
        if self._queue.qsize() >= self.max_queued:
            self._queue.get_nowait()
        self._queue.put_nowait(notify)
        if state.is_terminated:
            self._end(state)
        return Response.for_request(notify, 200)

    def _end(self, state: SubscriptionState) -> None:
        self.state = state
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if self.dialog is not None:
            self.dialog.terminate()
            self._ua.dialogs.pop(self.dialog.id, None)
            self._ua._subscriptions.pop(self.dialog.id, None)
        self._queue.put_nowait(None)

    async def receive(self, timeout: float | None = None) -> Request | None:
        """Next NOTIFY, or ``None`` once the subscription has terminated.

        Raises:
            SipTimeoutError: nothing arrived within ``timeout`` seconds.
        """
        try:
            async with asyncio.timeout(timeout):
                notify = await self._queue.get()
        except TimeoutError:
            raise SipTimeoutError("no NOTIFY received") from None
        if notify is None:
            self._queue.put_nowait(None)  # keep reporting the end
        return notify

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> Request:
        notify = await self.receive()
        if notify is None:
            raise StopAsyncIteration
        return notify

    async def unsubscribe(self) -> None:
        """Send ``Expires: 0``; the final NOTIFY then ends the subscription.

        The subscription is ended locally at once if the request fails.
        """
        if self._task is not None:
            self._task.cancel()
            self._task = None
        if self.terminated or self.dialog is None:
            return
        try:
            response = await self._resubscribe(0)
        except SipError:
            response = None
        if response is None or not response.is_success:
            self._end(SubscriptionState("terminated", reason="noresource"))

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.unsubscribe()


class Transfer:
    """An RFC 3515 REFER and the progress its NOTIFYs report.

    Attributes:
        response: final response to the REFER (``202`` when accepted).
        status: status code of the last ``message/sipfrag`` NOTIFY.
    """

    def __init__(self, ua: AsyncUserAgent, dialog: Dialog) -> None:
        self._ua = ua
        self.dialog = dialog
        self.response: Response | None = None
        self.status: int | None = None
        self._done: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        # Retrieved here so an error nobody waits for is not logged.
        self._done.add_done_callback(lambda done: done.cancelled() or done.exception())

    @property
    def key(self) -> DialogId:
        """The id of the dialog the REFER was sent in."""
        return self.dialog.id

    async def _start(self, request: Request) -> None:
        # Registered before sending: the first NOTIFY can beat the 202.
        self._ua._transfers[self.key] = self
        try:
            response = self.response = await self._ua.send(request)
            response.raise_for_status()
        except BaseException:
            self._ua._transfers.pop(self.key, None)
            raise

    def _on_notify(self, notify: Request) -> Response:
        try:
            state = SubscriptionState.parse(notify.headers["Subscription-State"])
            status = sipfrag_status(notify.body)
        except ParseError, KeyError:
            return Response.for_request(notify, 400)
        self.status = status
        if (state.is_terminated or status >= 200) and not self._done.done():
            self._done.set_result(status)
        if state.is_terminated:
            self._ua._transfers.pop(self.key, None)
        return Response.for_request(notify, 200)

    def _dialog_ended(self) -> None:
        if not self._done.done():
            self._done.set_exception(
                DialogError("the dialog ended before the transfer reported a result")
            )

    async def wait(self, timeout: float | None = None) -> int:
        """Final status of the referred request, e.g. 200 or 486.

        Raises:
            SipTimeoutError: no final status within ``timeout`` seconds.
            DialogError: the dialog ended first, without a final NOTIFY.
        """
        try:
            async with asyncio.timeout(timeout):
                return await asyncio.shield(self._done)
        except TimeoutError:
            raise SipTimeoutError("transfer did not complete") from None


class IncomingRefer:
    """A REFER from the peer of a call: this side is being transferred (RFC 3515).

    Handed to the :meth:`sipx.Call.on_refer` handler once the ``202
    Accepted`` is on its way. :meth:`follow` calls :attr:`target` and
    reports how it went; :meth:`notify` reports by hand. When the handler
    returns without a final report, ``603 Declined`` is reported; when it
    raises, ``500``.

    Attributes:
        call: the call the REFER came in.
        request: the REFER.
        target: the Refer-To URI. For an attended transfer it carries
            ``?Replaces=``, which the INVITE to it copies (RFC 3891 §6.1).
    """

    def __init__(self, call: Call, request: Request, target: URI) -> None:
        self.call = call
        self.request = request
        self.target = target
        self._ua = call._ua
        self._reported = False

    def __repr__(self) -> str:
        return f"<IncomingRefer {self.target}>"

    async def notify(self, status_code: int, reason: str | None = None) -> Response:
        """Report the referred request's status in a NOTIFY (RFC 3515 §2.4.4).

        A final status, 200 and up, ends the implicit subscription.

        Raises:
            SipError: the NOTIFY failed, e.g. the transferor hung up.
        """
        final = status_code >= 200
        self._reported = self._reported or final
        state = "terminated;reason=noresource" if final else "active;expires=60"
        notify = self.call.dialog.create_request(
            "NOTIFY",
            headers={
                "Event": "refer",
                "Subscription-State": state,
                "Content-Type": "message/sipfrag",
            },
            body=sipfrag(status_code, reason or reason_phrase(status_code)),
        )
        return await self._ua.send(notify)

    @opening
    async def follow(
        self,
        sdp: bytes | str | MediaSession = b"",
        *,
        headers: HeaderInput = (),
        timeout: float | None = None,
    ) -> Call:
        """Call :attr:`target` as :meth:`AsyncUserAgent.call` would, reporting
        ``100`` and then its final status; return the new call.

        A NOTIFY that fails does not stop the call: the transferor may
        already have hung up.

        Raises:
            StatusError, SipTimeoutError: the target did not answer; that
                status (``408`` for no answer) was reported.
        """
        await self._report(100)
        try:
            call = await self._ua.call(
                self.target, sdp, headers=headers, timeout=timeout
            )
        except StatusError as error:
            await self._report(error.response.status_code, error.response.reason)
            raise
        except SipTimeoutError:
            await self._report(408)
            raise
        await self._report(200)
        return call

    async def _report(self, status_code: int, reason: str | None = None) -> None:
        with contextlib.suppress(SipError):
            await self.notify(status_code, reason)

    async def _run(self, handler: Callable[[IncomingRefer], Awaitable[object]]) -> None:
        try:
            await handler(self)
        except BaseException:
            if not self._reported:
                await self._report(500)
            raise
        if not self._reported:
            await self._report(603)
