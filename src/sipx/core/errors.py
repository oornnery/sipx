"""Exception hierarchy.

Every exception raised on purpose by sipx.core derives from :class:`SipError`, so
``except sipx.core.SipError`` catches anything the library reports. Input errors also
derive from :class:`ValueError`, and timeouts from the built-in
:class:`TimeoutError`, so generic handlers keep working.

Messages never echo raw peer input. A malformed header from the network is
described ("Via header is malformed"), not quoted, so logs and tracebacks
cannot be used to inject text.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sipx.core.message import Response
    from sipx.core.report import CallReport


class SipError(Exception):
    """Base class for every error raised by sipx.core.

    Attributes:
        report: the :class:`~sipx.core.report.CallReport` of a call that
            :meth:`~sipx.AsyncUserAgent.call` could not set up, else ``None``.
    """

    report: CallReport | None = None


class ParseError(SipError, ValueError):
    """Text or wire input is not valid SIP, SDP or URI syntax.

    Attributes:
        category: short machine-readable reason, such as ``"missing-header"``
            or ``"truncated-body"``. Useful for choosing a 400 reason phrase
            or for asserting on a specific failure in tests.
    """

    def __init__(self, message: str, *, category: str = "invalid") -> None:
        self.category = category
        super().__init__(message)


class LimitError(ParseError):
    """Input exceeded a configured size or count limit.

    Attributes:
        resource: what was being measured, e.g. ``"URI"`` or ``"body"``.
        limit: the configured maximum.
        actual: the measured value.
    """

    def __init__(self, resource: str, *, limit: int, actual: int) -> None:
        self.resource = resource
        self.limit = limit
        self.actual = actual
        super().__init__(
            f"{resource} exceeds limit {limit} (actual {actual})", category="limit"
        )


class TransportError(SipError):
    """A socket operation failed: connect, send, receive or close."""


class SipTimeoutError(SipError, TimeoutError):
    """A transaction or connection did not complete in time."""


class ConnectTimeout(TransportError, SipTimeoutError):
    """A TCP or TLS connection was not established within ``connect_timeout``."""


class StatusError(SipError):
    """A final response was not 2xx; raised by :meth:`Response.raise_for_status`.

    Attributes:
        response: the response that failed.
    """

    def __init__(self, response: Response, message: str) -> None:
        self.response = response
        super().__init__(message)


class AuthError(SipError):
    """Digest authentication could not be completed."""


class TransactionError(SipError):
    """An operation is not valid in the current transaction state."""


class DialogError(SipError):
    """An operation is not valid in the current dialog state."""
