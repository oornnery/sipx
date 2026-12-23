"""Small message helpers shared by the client modules."""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Callable, Coroutine, Generator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sipx.core.dialog import Dialog, DialogId
from sipx.core.errors import ParseError, TransportError
from sipx.core.message import Request, Response
from sipx.core.message.headers import Headers, Via, parse_decimal
from sipx.core.message.uri import NameAddress
from sipx.core.transaction import ClientTransactionMachine, ServerTransactionMachine
from sipx.transport import DEFAULT_PORT, Address, is_ip

if TYPE_CHECKING:
    from sipx.settings import Reply

_SDP = "application/sdp"


def _is_sdp(message: Request | Response) -> bool:
    content_type = message.headers.get("Content-Type", "")
    return bool(message.body) and content_type.lower().startswith(_SDP)


def _allows(message: Request | Response, method: str) -> bool:
    """Whether ``message``'s Allow lists ``method``."""
    return method in {
        item.strip().upper()
        for value in message.headers.get_all("Allow")
        for item in value.split(",")
    }


@dataclass(slots=True)
class _SessionTimer:
    """The running RFC 4028 timer of one dialog."""

    task: asyncio.Task[object]
    delta: int
    refresh: bool  # this side is the refresher


def _q(contact: NameAddress) -> float:
    """A Contact's ``q`` preference (RFC 3261 §20.10); 1.0 when absent or bad."""
    try:
        q = float(contact.get_parameter("q") or 1.0)
    except ValueError:
        return 0.0
    return q if 0.0 <= q <= 1.0 else 0.0


def _encode(body: bytes | str) -> bytes:
    return body.encode() if isinstance(body, str) else body


def _seconds(value: str | None) -> int | None:
    """A peer's delta-seconds (RFC 3261 §20.19); ``None`` if absent or bad."""
    try:
        return parse_decimal(value or "", field="delta-seconds", maximum=2**32 - 1)
    except ParseError:
        return None


def _host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _reply_address(via: Via, source: Address) -> Address:
    """Where a response over UDP goes (RFC 3261 §18.2.2, RFC 3581 §4).

    ``source`` stands for the sent-by host: they are the same, or the
    response says so with ``received``.
    """
    maddr = (via.get_parameter("maddr") or "").strip("[]")
    # shortcut: a maddr that is a name is ignored; resolve it when a peer needs it.
    host = maddr if is_ip(maddr) else source[0]
    port = source[1] if via.has_parameter("rport") else via.port or DEFAULT_PORT
    return host, port


def _with_received(response: Response, request: Request, source: Address) -> Response:
    """Echo ``received``/``rport`` on the top Via (RFC 3581 §4)."""
    via = request.via
    if not via.has_parameter("rport") and via.host == source[0]:
        return response
    top = via.with_parameter("received", source[0])
    if via.has_parameter("rport"):
        top = top.with_parameter("rport", str(source[1]))
    vias = list(response.headers.get_all("Via"))
    if not vias:
        return response
    rest = vias[0].split(",", 1)[1:]  # other via-parms in the same field
    vias[0] = ", ".join([str(top), *(part.strip() for part in rest)])
    headers = Headers()
    replaced = False
    for name, value in response.headers:
        if name.lower() in ("via", "v"):
            if not replaced:
                for item in vias:
                    headers.add("Via", item)
                replaced = True
            continue
        headers.add(name, value)
    copy = Response(response.status_code, response.reason, headers, response.body)
    copy.request = response.request
    return copy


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


@dataclass(slots=True)
class _Exchange[T: (ClientTransactionMachine, ServerTransactionMachine)]:
    """One live client or server transaction and its timer task."""

    tx: T
    remote: Address  # where its messages go
    source: Address = ("", 0)  # server only: where the request came from
    inbox: asyncio.Queue[Response | None] = field(default_factory=asyncio.Queue)
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    finished: bool = False  # the UAC already has its final response
    # The ACK for each 2xx by To tag, re-sent when that 2xx is retransmitted;
    # None while it is being built.
    acks: dict[str | None, Request | None] = field(default_factory=dict)
    error: TransportError | None = None  # raised by the waiting UAC instead
    # INVITE only: the dialogs its 1xx made, by To tag; as a server, only its
    # reliable ones.
    early: dict[str | None, Dialog] = field(default_factory=dict)
    # Server INVITE only: the dialogs its 1xx named, the last RSeq (RFC 3262 §3),
    # the PRACKs awaited, and what to do once its 2xx is out.
    ringing: set[DialogId] = field(default_factory=set)
    rseq: int = 0
    unacked: set[asyncio.Future[Request]] = field(default_factory=set)
    accepted: Callable[[], None] | None = None


class Opening[T: AbstractAsyncContextManager[Any]](Coroutine[Any, Any, T]):
    """What ``ua.call()``, ``incoming.answer()`` and the managed handles return.

    ``await`` it for the object, or ``async with`` it to get the object and
    close it at the end, without ``async with await`` (as aiohttp does). It
    is a coroutine, so ``asyncio.create_task(ua.call(...))`` works too.
    """

    __slots__ = ("_coroutine", "_value")
    _value: T  # set by __aenter__

    def __init__(self, coroutine: Coroutine[Any, Any, T]) -> None:
        self._coroutine = coroutine

    def __await__(self) -> Generator[Any, None, T]:
        return self._coroutine.__await__()

    def send(self, value: Any) -> Any:
        return self._coroutine.send(value)

    def throw(self, *args: Any) -> Any:
        return self._coroutine.throw(*args)

    def close(self) -> None:
        self._coroutine.close()

    async def __aenter__(self) -> T:
        self._value = await self._coroutine
        return await self._value.__aenter__()

    async def __aexit__(self, *exc_info: Any) -> bool | None:
        return await self._value.__aexit__(*exc_info)


def opening[**P, T: AbstractAsyncContextManager[Any]](
    method: Callable[P, Coroutine[Any, Any, T]],
) -> Callable[P, Opening[T]]:
    """Make an ``async def`` that returns a handle return an :class:`Opening`."""

    @functools.wraps(method)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> Opening[T]:
        return Opening(method(*args, **kwargs))

    return wrapper
