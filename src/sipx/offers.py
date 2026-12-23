"""Answering a re-INVITE or UPDATE inside a dialog.

The answer comes from :meth:`~sipx.Call.on_offer`, from the ``"INVITE"`` or
``"UPDATE"`` handler for a dialog without a :class:`~sipx.Call`, or from this
side's last SDP. The media follows once the 2xx is out.

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§14.2, §15.1.2)
 * RFC 3264: An Offer/Answer Model with SDP (§8)
 * RFC 3311: The SIP UPDATE Method (§5.2)
 * RFC 4028: Session Timers in SIP (422)
"""

from __future__ import annotations

import logging
import random
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from sipx.core.dialog import Dialog, DialogId, dialog_id_of
from sipx.core.errors import ParseError, SipError
from sipx.core.ext import timer as session_timer
from sipx.core.message import Request, Response, new_tag
from sipx.core.sdp import answer_update, parse_sdp
from sipx.core.transaction import server_key
from sipx.helpers import _SDP, _encode, _is_sdp, _reply

if TYPE_CHECKING:
    from sipx.agent import AsyncUserAgent
    from sipx.call import Call
    from sipx.settings import OfferHandler

_LOGGER = logging.getLogger("sipx")


class Offers:
    """The re-offer methods of :class:`~sipx.AsyncUserAgent`."""

    def _set_sdp(self: AsyncUserAgent, dialog_id: DialogId, sdp: bytes) -> None:
        """Our SDP from now on; an ACK still due no longer answers an older one."""
        self._sdp[dialog_id] = sdp
        self._offered.pop(dialog_id, None)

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
                    response = Response.for_request(request, 500)
            else:
                response = self._default_answer(request, dialog)
        except Exception:
            if dialog.state != "terminated":
                raise
            _LOGGER.exception("the %s handler failed after a BYE", request.method)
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
                    self._set_sdp(dialog.id, response.body)
        return response

    def _once_accepted(
        self: AsyncUserAgent, request: Request, action: Callable[[], None]
    ) -> None:
        """Run ``action`` once the 2xx is out: a CANCEL may still stop it."""
        exchange = self._server_exchanges.get(server_key(request))
        if request.method != "INVITE":  # an UPDATE has no CANCEL
            action()
        elif exchange is not None:
            exchange.accepted = action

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
        if request.body:
            self._once_accepted(
                request, lambda: setattr(call, "remote_sdp", request.body)
            )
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
                follow = partial(
                    call._renegotiate, request.body, body, local_is_offerer=False
                )
                self._once_accepted(request, follow)
        return Response.for_request(
            request, 200, headers=[("Content-Type", _SDP)], body=body
        )
