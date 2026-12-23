"""SIP transaction state machines, sans-I/O (RFC 3261 §17).

A transaction is one request plus every response to it, together with the
retransmissions and timeouts that make that exchange reliable over UDP. The
four machines here cover the client and server side of INVITE and
non-INVITE transactions.

They never touch a socket or a clock. Every method that can change state
takes ``now`` (any monotonic seconds value) and returns a list of actions for
the driver to perform:

* :class:`Send`: put this message on the wire.
* :class:`Deliver`: hand this response to the transaction user (client side).
* :class:`TimedOut`: the transaction failed for lack of an answer.

Between events the driver waits until :attr:`next_deadline` and then calls
:meth:`poll`. A typical client loop::

    tx = ClientTransactionMachine(request, reliable=False)
    perform(tx.start(clock()))
    while not tx.terminated:
        response = await receive(timeout=tx.next_deadline - clock())
        actions = tx.receive(response, clock()) if response else tx.poll(clock())
        perform(actions)

Over reliable transports (TCP, TLS) pass ``reliable=True``: retransmission
timers A, E and G are not started and the wait timers D, I, J and K are zero.

A 2xx to INVITE moves both sides to the RFC 6026 "Accepted" state, where the
client keeps delivering retransmitted 2xx responses (so the dialog layer can
re-send its ACK) and the server absorbs INVITE retransmissions. Building the
ACK for a 2xx and retransmitting a 2xx are dialog-layer jobs (RFC 3261 §13);
the ACK for a non-2xx final response is built here, as §17.1.1.3 requires.

:func:`client_key` and :func:`server_key` compute the matching keys of
§17.1.3 and §17.2.3. Only RFC 3261 branches (``z9hG4bK`` prefix) are matched;
RFC 2543 peers without one are not supported.

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§17)
 * RFC 6026: Correct Transaction Handling for 2xx Responses to INVITE
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sipx.core.errors import TransactionError
from sipx.core.message import Request, Response
from sipx.core.message.headers import BRANCH_MAGIC_COOKIE, CSeq, Headers

T1 = 0.5
"""RTT estimate, seconds (RFC 3261 §17.1.1.1)."""
T2 = 4.0
"""Maximum retransmit interval for non-INVITE requests and INVITE responses."""
T4 = 5.0
"""Maximum time a message can remain in the network."""

type State = Literal[
    "calling",
    "trying",
    "proceeding",
    "completed",
    "confirmed",
    "accepted",
    "terminated",
]


@dataclass(frozen=True, slots=True)
class Send:
    """Send ``message`` to the transaction's peer."""

    message: Request | Response


@dataclass(frozen=True, slots=True)
class Deliver:
    """Pass ``response`` up to the transaction user."""

    response: Response


@dataclass(frozen=True, slots=True)
class TimedOut:
    """The transaction timed out (timer B, F or H)."""


type Action = Send | Deliver | TimedOut


def client_key(message: Request | Response) -> tuple[str, str]:
    """Key that matches a response to its client transaction (§17.1.3).

    It is the top Via branch plus the CSeq method, so a CANCEL and the INVITE
    it cancels, which share a branch, stay apart.
    """
    return message.via.branch or "", message.cseq.method


def server_key(request: Request) -> tuple[str, str, str]:
    """Key that matches a request to its server transaction (§17.2.3).

    It is the top Via branch, sent-by and method, with ACK folded into INVITE
    so the ACK for a non-2xx response finds its INVITE transaction.

    Raises:
        TransactionError: the top Via has no RFC 3261 branch.
    """
    via = request.via
    branch = via.branch or ""
    if not branch.startswith(BRANCH_MAGIC_COOKIE):
        raise TransactionError("Via branch lacks the RFC 3261 magic cookie")
    method = "INVITE" if request.method == "ACK" else request.method
    return branch, f"{via.host.lower()}:{via.port or ''}", method


def make_ack(request: Request, response: Response) -> Request:
    """Build the ACK for a non-2xx final response to ``request`` (§17.1.1.3).

    The ACK reuses the INVITE's Request-URI, top Via, From, Call-ID, CSeq
    number and Route set, and takes To (with the remote tag) from the
    response.
    """
    headers = Headers([("Via", str(request.via))])
    for name in ("Max-Forwards", "From"):
        if name in request.headers:
            headers.add(name, request.headers[name])
    headers.add("To", response.headers["To"])
    headers.add("Call-ID", request.headers["Call-ID"])
    headers.add("CSeq", str(CSeq(request.cseq.number, "ACK")))
    for route in request.headers.get_all("Route"):
        headers.add("Route", route)
    return Request("ACK", request.uri, headers)


class _Transaction:
    """Timer bookkeeping shared by all four machines."""

    __slots__ = ("_timers", "reliable", "request", "state", "t1", "t2", "t4")

    def __init__(
        self,
        request: Request,
        state: State,
        *,
        reliable: bool,
        t1: float,
        t2: float,
        t4: float,
    ) -> None:
        if not 0 < t1 <= t2:
            raise ValueError("timers need 0 < T1 <= T2")
        self.request = request
        self.state: State = state
        self.reliable = reliable
        self.t1, self.t2, self.t4 = t1, t2, t4
        # name -> (deadline, interval). The interval drives retransmit backoff.
        self._timers: dict[str, tuple[float, float]] = {}

    @property
    def terminated(self) -> bool:
        """True once the transaction is over and can be discarded."""
        return self.state == "terminated"

    @property
    def next_deadline(self) -> float | None:
        """When :meth:`poll` should next be called, or ``None`` if never."""
        return min((deadline for deadline, _ in self._timers.values()), default=None)

    def poll(self, now: float) -> list[Action]:
        """Fire every timer due at ``now`` and return the resulting actions."""
        actions: list[Action] = []
        while self._timers:
            name, (deadline, interval) = min(
                self._timers.items(), key=lambda item: item[1][0]
            )
            if deadline > now:
                break
            del self._timers[name]
            actions += self._fire(name, interval, now)
        return actions

    def _start(self, name: str, interval: float, now: float) -> None:
        self._timers[name] = (now + interval, interval)

    def _stop(self, *names: str) -> None:
        for name in names:
            self._timers.pop(name, None)

    def _wait(self, name: str, interval: float, now: float) -> None:
        """Start a wait timer, zero on reliable transports."""
        self._start(name, 0.0 if self.reliable else interval, now)

    def _terminate(self) -> None:
        self.state = "terminated"
        self._timers.clear()

    def _fire(self, name: str, interval: float, now: float) -> list[Action]:
        raise NotImplementedError


class ClientTransactionMachine(_Transaction):
    """Client transaction for ``request`` (§17.1).

    INVITE requests get the INVITE machine (calling, proceeding, completed or
    accepted, terminated); every other method gets the non-INVITE machine
    (trying, proceeding, completed, terminated). ACK never has a transaction.

    Call :meth:`start` once to get the initial send.
    """

    __slots__ = ("_started", "abandoned", "ack")

    def __init__(
        self,
        request: Request,
        *,
        reliable: bool = False,
        t1: float = T1,
        t2: float = T2,
        t4: float = T4,
    ) -> None:
        if request.method == "ACK":
            raise TransactionError("ACK does not create a transaction")
        invite = request.method == "INVITE"
        super().__init__(
            request,
            "calling" if invite else "trying",
            reliable=reliable,
            t1=t1,
            t2=t2,
            t4=t4,
        )
        self.ack: Request | None = None
        """The ACK this transaction sent for a non-2xx final response."""
        self.abandoned = False
        """:meth:`abandon` was called."""
        self._started = False

    @property
    def is_invite(self) -> bool:
        """``True`` for an INVITE transaction (§17.1.1)."""
        return self.request.method == "INVITE"

    def start(self, now: float) -> list[Action]:
        """Send the request and start timers A/B (INVITE) or E/F."""
        if self._started:
            raise TransactionError("transaction already started")
        self._started = True
        retransmit, timeout = ("A", "B") if self.is_invite else ("E", "F")
        if not self.reliable:
            self._start(retransmit, self.t1, now)
        self._start(timeout, 64 * self.t1, now)
        return [Send(self.request)]

    def abandon(self, now: float) -> None:
        """Stop sending an INVITE nobody waits for and end within 64*T1 (§9.1).

        Responses still match, so the caller can CANCEL on a provisional and
        end a 2xx. Call it again when the CANCEL goes out: 64*T1 start over.
        """
        if self.is_invite and self.state in ("calling", "proceeding"):
            self.abandoned = True
            self._stop("A")
            self._start("B", 64 * self.t1, now)

    def receive(self, response: Response, now: float) -> list[Action]:
        """Process a response that matched this transaction."""
        if self.is_invite:
            return self._receive_invite(response, now)
        return self._receive_non_invite(response, now)

    def _receive_invite(self, response: Response, now: float) -> list[Action]:
        status = response.status_code
        if self.state in ("calling", "proceeding"):
            if status < 200:
                self.state = "proceeding"
                if not self.abandoned:
                    self._stop("A", "B")
                return [Deliver(response)]
            self._stop("A", "B")
            if status < 300:
                self.state = "accepted"
                self._start("M", 64 * self.t1, now)
                return [Deliver(response)]
            self.state = "completed"
            self.ack = make_ack(self.request, response)
            self._wait("D", 32.0, now)
            return [Send(self.ack), Deliver(response)]
        if self.state == "completed" and status >= 300 and self.ack is not None:
            return [Send(self.ack)]  # our ACK was lost; the peer retransmitted
        if self.state == "accepted" and 200 <= status < 300:
            return [Deliver(response)]  # 2xx retransmission or another fork
        return []

    def _receive_non_invite(self, response: Response, now: float) -> list[Action]:
        if self.state not in ("trying", "proceeding"):
            return []
        if response.status_code < 200:
            self.state = "proceeding"
            return [Deliver(response)]
        self.state = "completed"
        self._stop("E", "F")
        self._wait("K", self.t4, now)
        return [Deliver(response)]

    def _fire(self, name: str, interval: float, now: float) -> list[Action]:
        match name:
            case "A":
                self._start("A", interval * 2, now)
                return [Send(self.request)]
            case "E":
                # Proceeding retransmits every T2 (§17.1.2.2).
                if self.state == "proceeding":
                    interval = self.t2
                self._start("E", min(interval * 2, self.t2), now)
                return [Send(self.request)]
            case "B" | "F":
                self._terminate()
                return [TimedOut()]
            case _:  # D, K, M
                self._terminate()
                return []


class ServerTransactionMachine(_Transaction):
    """Server transaction for a received ``request`` (§17.2).

    The transaction user answers with :meth:`respond`. Retransmissions of the
    request go to :meth:`receive`, which re-sends the latest response, and an
    ACK for a non-2xx final response also goes to :meth:`receive`.

    Generating ``100 Trying`` for INVITE is left to the transaction user,
    which knows whether it will answer within 200 ms (§17.2.1).
    """

    __slots__ = ("last_response",)

    def __init__(
        self,
        request: Request,
        *,
        reliable: bool = False,
        t1: float = T1,
        t2: float = T2,
        t4: float = T4,
    ) -> None:
        if request.method == "ACK":
            raise TransactionError("ACK does not create a transaction")
        invite = request.method == "INVITE"
        super().__init__(
            request,
            "proceeding" if invite else "trying",
            reliable=reliable,
            t1=t1,
            t2=t2,
            t4=t4,
        )
        self.last_response: Response | None = None

    @property
    def is_invite(self) -> bool:
        """``True`` for an INVITE transaction (§17.2.1)."""
        return self.request.method == "INVITE"

    def respond(self, response: Response, now: float) -> list[Action]:
        """Send ``response`` through the transaction.

        Raises:
            TransactionError: a final response was already sent.
        """
        if self.state not in ("trying", "proceeding"):
            raise TransactionError("a final response was already sent")
        self.last_response = response
        status = response.status_code
        if status < 200:
            self.state = "proceeding"
        elif not self.is_invite:
            self.state = "completed"
            self._wait("J", 64 * self.t1, now)
        elif status < 300:
            self.state = "accepted"
            self._start("L", 64 * self.t1, now)
        else:
            self.state = "completed"
            if not self.reliable:
                self._start("G", self.t1, now)
            self._start("H", 64 * self.t1, now)
        return [Send(response)]

    def receive(self, request: Request, now: float) -> list[Action]:
        """Process a retransmitted request, or the ACK for a non-2xx final."""
        if request.method == "ACK":
            if self.is_invite and self.state == "completed":
                self.state = "confirmed"
                self._stop("G", "H")
                self._wait("I", self.t4, now)
            return []
        if self.state in ("proceeding", "completed") and self.last_response:
            return [Send(self.last_response)]
        return []  # Trying, Accepted, Confirmed: absorb

    def _fire(self, name: str, interval: float, now: float) -> list[Action]:
        match name:
            case "G":
                self._start("G", min(interval * 2, self.t2), now)
                assert self.last_response is not None  # noqa: S101 # nosec B101 # G runs only after a response
                return [Send(self.last_response)]
            case "H":
                self._terminate()
                return [TimedOut()]
            case _:  # I, J, L
                self._terminate()
                return []
