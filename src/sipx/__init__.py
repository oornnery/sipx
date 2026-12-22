"""SIP for Python: a sans-I/O core and an async user agent.

A SIP user agent is both a client and a server on the same socket (RFC 3261
§6): the agent that sends REGISTER receives the INVITEs routed back over that
flow, and the agent that answers a call sends the BYE. So there is one class
for both roles, :class:`AsyncUserAgent`::

    import sipx

    async with sipx.AsyncUserAgent("sip:alice@example.com") as ua:
        print((await ua.options("sip:bob@example.com")).status_code)

Calls go out with :meth:`~AsyncUserAgent.call`, other requests with
:meth:`~AsyncUserAgent.options` and the rest; incoming requests go to the
handler registered for their method with :meth:`~AsyncUserAgent.on`, and new
calls to the :meth:`~AsyncUserAgent.on_call` handler.

The core types the API takes and returns (``Request``, ``Response``,
``URI``, ``AuthDigest``, the errors, ...) are importable from here too.
Everything else at the protocol level is imported from :mod:`sipx.core`,
:mod:`sipx.transport` and :mod:`sipx.rtp`.
"""

__version__ = "5.0.0.dev21"

from sipx.agent import AsyncUserAgent
from sipx.call import Call, IncomingCall, MediaSession
from sipx.core.auth import AuthDigest
from sipx.core.errors import (
    AuthError,
    ConnectTimeout,
    DialogError,
    LimitError,
    ParseError,
    SipError,
    SipTimeoutError,
    StatusError,
    TransactionError,
    TransportError,
)
from sipx.core.limits import Limits
from sipx.core.message import Request, Response, new_call_id, new_tag
from sipx.core.message.status import SIPMethod, SIPStatus
from sipx.core.message.uri import URI, NameAddress, TelURI
from sipx.core.report import CallReport
from sipx.managed import (
    IncomingRefer,
    Publication,
    Registration,
    Subscription,
    Transfer,
)
from sipx.settings import EventHooks, HookEvent, Settings
from sipx.trace import redact

__all__ = [
    "URI",
    "AsyncUserAgent",
    "AuthDigest",
    "AuthError",
    "Call",
    "CallReport",
    "ConnectTimeout",
    "DialogError",
    "EventHooks",
    "HookEvent",
    "IncomingCall",
    "IncomingRefer",
    "LimitError",
    "Limits",
    "MediaSession",
    "NameAddress",
    "ParseError",
    "Publication",
    "Registration",
    "Request",
    "Response",
    "SIPMethod",
    "SIPStatus",
    "Settings",
    "SipError",
    "SipTimeoutError",
    "StatusError",
    "Subscription",
    "TelURI",
    "TransactionError",
    "Transfer",
    "TransportError",
    "new_call_id",
    "new_tag",
    "redact",
]
