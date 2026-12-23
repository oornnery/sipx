"""User agent configuration: :class:`Settings`, and the handler and event hook types."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from importlib.metadata import version
from typing import Literal, TypedDict

from sipx.core.ext import timer as session_timer
from sipx.core.limits import DEFAULT_LIMITS, Limits
from sipx.core.message import Request, Response
from sipx.core.transaction import T1, T2, T4
from sipx.transport import DEFAULT_CONNECT_TIMEOUT, Address, TransportName

type Reply = Response | int | tuple[int, str] | None
"""What a handler returns: a :class:`Response`, a status code, a
``(status, reason)`` pair, or ``None`` for ``200 OK``."""

type Handler = Callable[[Request], Awaitable[Reply]]

type OfferHandler = Callable[[bytes], Awaitable[bytes | str] | bytes | str]
"""Gets the peer's SDP offer and returns the SDP answer (RFC 3264), or
raises to refuse it with ``488``. The offer is ``b""`` for a re-INVITE
that asks for this side's offer."""


type Hook = Callable[..., object]
"""Called with the message; may return an awaitable, which is awaited."""

type HookEvent = Literal[
    "request", "provisional", "response", "incoming_request", "outgoing_response"
]
"""When a hook runs. As a client: ``request`` sent (but not the ACK the
transaction sends for a 3xx-6xx), ``provisional`` (1xx) and final
``response`` received. As a server: ``incoming_request``
received (ACK included, retransmissions not) and ``outgoing_response``
sent, 1xx and final, each once."""

type EventHooks = Mapping[HookEvent, list[Hook]]


class TLSFiles(TypedDict):
    """Paths of PEM files; see :class:`Settings`."""

    tls_ca: str | None
    tls_cert: str | None
    tls_key: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Settings:
    """Defaults for an :class:`AsyncUserAgent`.

    Attributes:
        transport: ``"udp"``, ``"tcp"`` or ``"tls"``. ``sips:`` URIs need TLS.
        local_address: UDP bind address, or TCP listen address. Port 0
            picks a free port. For TCP ``None`` means "do not listen". TLS
            listens only with ``tls_cert``; without it calls come in over
            the connection to the registrar.
        public_address: host and port to advertise in Via and Contact.
            ``None`` uses the local address, then what the first response's
            Via ``received``/``rport`` reports (RFC 3581).
        aor: address-of-record (RFC 3261 §10.2), the URI this agent is
            known by: From of every request and To of REGISTER. Defaults to
            ``sip:anonymous@<public host>``.
        contact_uri: Contact for dialog-creating requests and REGISTER.
            Defaults to the From user at the public address.
        user_agent: User-Agent header value; ``None`` omits it.
        headers: extra headers added to every request.
        timeout: seconds before a non-INVITE request fails with
            :class:`~sipx.core.errors.SipTimeoutError`. Transaction timers
            already give up after 64*T1 (Timer F, 32 s with the default
            T1); this can only shorten it.
        invite_timeout: seconds an INVITE may ring before it is cancelled
            (RFC 3261 Timer C).
        connect_timeout: seconds to open a TCP or TLS connection.
        tls_ca: PEM file of the certificate authorities to trust, instead of
            the system's. A server's certificate must come from one of them
            and be valid for the host of the URI; the check cannot be
            turned off.
        tls_cert: PEM file with this side's certificate chain, to accept
            connections and for servers that ask for one.
        tls_key: PEM file with its private key, not encrypted; ``None`` when
            ``tls_cert`` holds it.
        rport: add ``rport`` to Via so responses come back through NAT.
        limits: parser bounds for everything received.
        outbound_proxy: SIP URI every request is sent to, whatever its
            Request-URI and Route say (RFC 3261 §8.1.2). No Route header is
            added, and in-dialog requests stay on it even when the peer's
            Contact is an address this host cannot reach.
        supported: option tags (RFC 3261 §19.2) this agent supports beyond
            the ones sipx implements itself, for incoming requests that
            ``Require`` them; any other required extension is answered
            ``420 Bad Extension`` (§8.2.2.3) before handlers run.
        t1: RFC 3261 Timer T1, the round-trip estimate (default 0.5 s).
            Retransmissions start at T1 and transactions give up after
            64*T1 (Timers B, F, H, J).
        t2: longest retransmission interval for non-INVITE requests and
            INVITE responses (default 4 s).
        t4: how long the network may keep a message (default 5 s; Timers
            I and K).
        max_redirects: 3xx responses (300-302) followed per request by
            resending it to the redirect's Contact (RFC 3261 §8.1.3.4).
            ``0`` returns the 3xx to the caller.
        session_expires: session timer interval in seconds proposed in
            INVITEs and granted to peers that ask for none (RFC 4028).
            The refresher re-INVITEs or UPDATEs every half interval; the
            other side sends BYE when no refresh comes. The default,
            ``None``, sends no ``Session-Expires`` and runs a timer only
            when the peer demands one: ``Require: timer``, or a ``422`` to
            our INVITE.
        min_se: shortest session interval accepted; shorter requests get
            ``422`` with this ``Min-SE``.
        info_packages: INFO packages this side accepts (RFC 6086), sent as
            ``Recv-Info`` in INVITEs and their 2xx. An INFO for any other
            package gets ``469 Bad Info Package``.
    """

    transport: TransportName = "udp"
    local_address: Address | None = ("0.0.0.0", 0)
    public_address: Address | None = None
    aor: str | None = None
    contact_uri: str | None = None
    user_agent: str | None = f"sipx/{version('sipx')}"
    headers: tuple[tuple[str, str], ...] = ()
    timeout: float = 32.0
    invite_timeout: float = 180.0
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT
    tls_ca: str | None = None
    tls_cert: str | None = None
    tls_key: str | None = None
    rport: bool = True
    limits: Limits = DEFAULT_LIMITS
    outbound_proxy: str | None = None
    supported: frozenset[str] = frozenset()
    session_expires: int | None = None
    min_se: int = session_timer.MIN_SE
    info_packages: frozenset[str] = frozenset()
    t1: float = T1
    t2: float = T2
    t4: float = T4
    max_redirects: int = 0

    def __post_init__(self) -> None:
        if not 0 < self.t1 <= self.t2 or self.t4 <= 0:
            raise ValueError("timers need 0 < t1 <= t2 and t4 > 0")
        if self.max_redirects < 0:
            raise ValueError("max_redirects must not be negative")
        tls = self.transport.lower() == "tls"
        if not tls and (self.tls_ca or self.tls_cert or self.tls_key):
            raise ValueError("tls_ca, tls_cert and tls_key need transport='tls'")
        if self.tls_key and not self.tls_cert:
            raise ValueError("tls_key needs tls_cert")
        if tls and not self.tls_cert and self.local_address and self.local_address[1]:
            raise ValueError("listening on a TLS port needs tls_cert")

    @property
    def tls_files(self) -> TLSFiles:
        """The ``tls_*`` settings, as keywords of ``create_transport``."""
        return {
            "tls_ca": self.tls_ca,
            "tls_cert": self.tls_cert,
            "tls_key": self.tls_key,
        }

    @property
    def listen_address(self) -> Address | None:
        """``local_address``, or ``None`` for TLS without a certificate."""
        if self.transport.lower() == "tls" and not self.tls_cert:
            return None
        return self.local_address


class Options(TypedDict, total=False):
    """Keyword arguments of :class:`AsyncUserAgent`: each :class:`Settings` field but ``aor``."""

    transport: TransportName
    local_address: Address | None
    public_address: Address | None
    contact_uri: str | None
    user_agent: str | None
    headers: tuple[tuple[str, str], ...]
    timeout: float
    invite_timeout: float
    connect_timeout: float
    tls_ca: str | None
    tls_cert: str | None
    tls_key: str | None
    rport: bool
    limits: Limits
    outbound_proxy: str | None
    supported: frozenset[str]
    session_expires: int | None
    min_se: int
    info_packages: frozenset[str]
    t1: float
    t2: float
    t4: float
    max_redirects: int
