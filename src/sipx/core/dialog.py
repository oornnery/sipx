"""SIP dialogs, sans-I/O (RFC 3261 §12).

A dialog is the peer-to-peer relationship an INVITE (or SUBSCRIBE, REFER)
sets up. It is identified by Call-ID, local tag and remote tag, and holds the
state needed to send requests inside it: the remote target (the peer's
Contact), the route set (from Record-Route), and the local and remote CSeq
counters.

Create a dialog from the request and response that established it:

* UAC side: :meth:`Dialog.from_uac` with the request sent and a 1xx-with-tag
  (early dialog) or 2xx (confirmed) response received.
* UAS side: :meth:`Dialog.from_uas` with the request received and the 1xx or
  2xx response about to be sent (it must carry the local To tag).

Then build requests with :meth:`Dialog.create_request` and feed incoming ones
to :meth:`Dialog.receive_request`, which enforces the increasing remote CSeq
and applies target refreshes. Via is not added: it belongs to the transport
hop and is the driver's job.

:func:`dialog_id_of` computes the key of the dialog a message belongs to, so
a driver can keep dialogs in a dict.

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§12, §13.2.2.4, §16.12.1.2)
 * RFC 6665: SIP-Specific Event Notification (dialog-creating requests)
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Literal

from sipx.core.errors import DialogError, ParseError
from sipx.core.message import Request, Response
from sipx.core.message.headers import CSeq, HeaderInput, Headers
from sipx.core.message.uri import URI, NameAddress

type DialogState = Literal["early", "confirmed", "terminated"]

# Methods whose Contact replaces the remote target (§12.2, RFC 3311, RFC 6665).
_TARGET_REFRESH = frozenset({"INVITE", "UPDATE", "SUBSCRIBE", "NOTIFY", "REFER"})


@dataclass(frozen=True, slots=True)
class DialogId:
    """The dialog key: Call-ID plus local and remote tag."""

    call_id: str
    local_tag: str
    remote_tag: str


def dialog_id_of(message: Request | Response, *, incoming: bool) -> DialogId | None:
    """Key of the dialog ``message`` belongs to, or ``None`` if it has no To tag.

    ``incoming`` says whether this side received the message. For a request
    received or a response sent, the local tag is in To; for a request sent or
    a response received, it is in From.
    """
    from_tag = message.from_address.tag
    to_tag = message.to_address.tag
    if from_tag is None or to_tag is None:
        return None
    local_in_to = incoming == isinstance(message, Request)
    local, remote = (to_tag, from_tag) if local_in_to else (from_tag, to_tag)
    return DialogId(message.call_id, local, remote)


@contextmanager
def _malformed() -> Iterator[None]:
    """A malformed From, To, Contact or Record-Route is a DialogError."""
    try:
        yield
    except ParseError as error:
        raise DialogError(f"cannot use the message: {error}") from None


def _record_route(message: Request | Response) -> tuple[NameAddress, ...]:
    routes = NameAddress.parse_all(message.headers.get_all("Record-Route"))
    if any(route.wildcard for route in routes):
        raise DialogError("Record-Route cannot be '*'")
    return routes


def _contact_uri(message: Request | Response) -> URI:
    contacts = NameAddress.parse_all(message.headers.get_all("Contact"))
    if len(contacts) != 1 or contacts[0].wildcard:
        raise DialogError("dialog messages need exactly one Contact URI")
    return contacts[0].uri


class Dialog:
    """State of one dialog (§12.1).

    Attributes:
        id: the :class:`DialogId`.
        state: ``"early"``, ``"confirmed"`` or ``"terminated"``.
        local: our From/To value, with our tag.
        remote: the peer's From/To value, with its tag.
        remote_target: where in-dialog requests go (the peer's Contact).
        route_set: Route values for in-dialog requests, in order.
        local_cseq: CSeq of the last request we sent in this dialog.
        remote_cseq: CSeq of the last request we accepted, or ``None``.
        secure: the dialog was created over ``sips:`` and must stay secure.
        invite_cseq: CSeq number of our INVITE that the next ACK confirms.
        initiator: this side sent the dialog-creating request, so it owns
            the Call-ID (the glare back-off of §14.1 depends on it).
        holding: this side has the peer on hold, until it resumes.
    """

    __slots__ = (
        "holding",
        "id",
        "initiator",
        "invite_cseq",
        "local",
        "local_cseq",
        "remote",
        "remote_cseq",
        "remote_target",
        "route_set",
        "secure",
        "state",
    )

    def __init__(
        self,
        *,
        id: DialogId,
        state: DialogState,
        local: NameAddress,
        remote: NameAddress,
        remote_target: URI,
        route_set: tuple[NameAddress, ...] = (),
        local_cseq: int = 0,
        remote_cseq: int | None = None,
        secure: bool = False,
        invite_cseq: int = 0,
        initiator: bool = False,
    ) -> None:
        self.id = id
        self.state: DialogState = state
        self.local = local
        self.remote = remote
        self.remote_target = remote_target
        self.route_set = route_set
        self.local_cseq = local_cseq
        self.remote_cseq = remote_cseq
        self.secure = secure
        self.invite_cseq = invite_cseq
        self.initiator = initiator
        self.holding = False

    def __repr__(self) -> str:
        return f"Dialog(state={self.state!r}, call_id={self.id.call_id!r})"

    @classmethod
    def from_uac(cls, request: Request, response: Response) -> Dialog:
        """Create the dialog a response to our request establishes (§12.1.2).

        Raises:
            DialogError: the response cannot create a dialog (wrong status, no
                To tag, missing or several Contacts, or a malformed From, To,
                Contact or Record-Route).
        """
        with _malformed():
            if not 101 <= response.status_code < 300:
                raise DialogError("only 101-299 responses create dialogs")
            dialog_id = dialog_id_of(response, incoming=True)
            if dialog_id is None:
                raise DialogError("response has no To tag")
            # Record-Route in a response lists the proxies callee first.
            routes = _record_route(response)
            return cls(
                id=dialog_id,
                state="confirmed" if response.status_code >= 200 else "early",
                local=request.from_address,
                remote=response.to_address,
                remote_target=_contact_uri(response),
                route_set=tuple(reversed(routes)),
                local_cseq=request.cseq.number,
                secure=request.uri.scheme == "sips",
                invite_cseq=request.cseq.number,
                initiator=True,
            )

    @classmethod
    def from_uas(cls, request: Request, response: Response) -> Dialog:
        """Create the dialog our response to ``request`` establishes (§12.1.1).

        ``response`` is the 1xx or 2xx being sent; its To tag is our tag.

        Raises:
            DialogError: as for :meth:`from_uac`.
        """
        with _malformed():
            if not 101 <= response.status_code < 300:
                raise DialogError("only 101-299 responses create dialogs")
            dialog_id = dialog_id_of(response, incoming=False)
            if dialog_id is None:
                raise DialogError("response has no To tag")
            return cls(
                id=dialog_id,
                state="confirmed" if response.status_code >= 200 else "early",
                local=response.to_address,
                remote=request.from_address,
                remote_target=_contact_uri(request),
                route_set=_record_route(request),
                remote_cseq=request.cseq.number,
                secure=request.uri.scheme == "sips",
                invite_cseq=request.cseq.number,
            )

    @classmethod
    def from_notify(cls, subscribe: Request, notify: Request) -> Dialog:
        """Create the dialog a NOTIFY establishes for our SUBSCRIBE.

        A NOTIFY may arrive before the 2xx to the SUBSCRIBE; it then creates
        the dialog itself (RFC 6665 §4.1.2.4).

        Raises:
            DialogError: the NOTIFY has no From tag or not exactly one Contact.
        """
        with _malformed():
            dialog_id = dialog_id_of(notify, incoming=True)
            if dialog_id is None:
                raise DialogError("NOTIFY has no tags")
            # Record-Route in a request lists the proxies caller first.
            routes = _record_route(notify)
            return cls(
                id=dialog_id,
                state="confirmed",
                local=notify.to_address,
                remote=notify.from_address,
                remote_target=_contact_uri(notify),
                route_set=tuple(routes),
                local_cseq=subscribe.cseq.number,
                secure=subscribe.uri.scheme == "sips",
                initiator=True,
            )

    def receive_response(self, response: Response) -> None:
        """Update a UAC dialog from a later response to the creating request.

        A 2xx confirms an early dialog and fixes its route set (§13.2.2.4).
        Any 1xx/2xx with a Contact refreshes the remote target. A non-2xx
        final response terminates an early dialog.
        """
        with _malformed():
            if self.state == "terminated":
                return
            status = response.status_code
            if status >= 300:
                if self.state == "early":
                    self.state = "terminated"
                return
            if "Contact" in response.headers:
                self.remote_target = _contact_uri(response)
            if status >= 200 and self.state == "early":
                self.state = "confirmed"
                routes = _record_route(response)
                self.route_set = tuple(reversed(routes))

    def receive_request(self, request: Request) -> bool:
        """Accept an in-dialog request from the peer (§12.2.2).

        Returns ``False`` when the CSeq is not higher than the last one seen;
        the caller should answer ``500 Server Internal Error``. ACK and CANCEL
        reuse their INVITE's CSeq and are always accepted. A target refresh
        request with a Contact updates :attr:`remote_target`.
        """
        with _malformed():
            if request.method not in ("ACK", "CANCEL"):
                number = request.cseq.number
                if self.remote_cseq is not None and number <= self.remote_cseq:
                    return False
                self.remote_cseq = number
            if request.method in _TARGET_REFRESH and "Contact" in request.headers:
                self.remote_target = _contact_uri(request)
            if request.method == "ACK" and self.state == "early":
                self.state = "confirmed"
            return True

    def confirm(self) -> None:
        """Mark an early dialog confirmed (UAS, after sending a 2xx)."""
        if self.state == "early":
            self.state = "confirmed"

    def terminate(self) -> None:
        """Mark the dialog terminated, e.g. after BYE."""
        self.state = "terminated"

    def create_request(
        self, method: str, *, headers: HeaderInput = (), body: bytes = b""
    ) -> Request:
        """Build a request inside this dialog (§12.2.1.1).

        Sets the Request-URI and Route from the route set (loose or strict
        routing), From, To, Call-ID and CSeq. CSeq increments for every method
        except ACK, which takes the last INVITE's number. Extra ``headers`` are
        appended; add Contact for target refresh requests. Via is left to the
        driver.

        Raises:
            DialogError: the dialog is terminated.
        """
        if self.state == "terminated":
            raise DialogError("dialog is terminated")
        if method == "ACK":
            cseq = self.invite_cseq
        else:
            self.local_cseq += 1
            cseq = self.local_cseq
            if method == "INVITE":
                self.invite_cseq = cseq
        uri, routes = self._target_and_routes()
        fields = Headers()
        for route in routes:
            fields.add("Route", route)
        fields.add("Max-Forwards", "70")
        fields.add("From", self.local.to_wire())
        fields.add("To", self.remote.to_wire())
        fields.add("Call-ID", self.id.call_id)
        fields.add("CSeq", str(CSeq(cseq, method)))
        for name, value in Headers(headers):
            fields.add(name, value)
        return Request(method, uri, fields, body)

    def _target_and_routes(self) -> tuple[URI, list[str]]:
        routes = [route.to_wire() for route in self.route_set]
        first = self.route_set[0].uri if self.route_set else None
        if first is None or first.has_parameter("lr"):
            return self.remote_target, routes
        # Strict routing (RFC 2543 proxy): the first route becomes the
        # Request-URI and the remote target goes last in Route (§12.2.1.1).
        bare = replace(first, headers=())
        target = NameAddress(uri=self.remote_target).to_wire()
        return bare, [*routes[1:], target]
