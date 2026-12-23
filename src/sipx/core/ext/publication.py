"""PUBLISH headers (RFC 3903), sans-I/O, publisher side.

The 2xx to a PUBLISH carries ``SIP-ETag``; the refresh, change or removal of
that publication sends it back in ``SIP-If-Match``. A ``423`` answers with
``Min-Expires``.

RFCs observed:

 * RFC 3903: SIP Extension for Event State Publication
"""

from __future__ import annotations

from sipx.core.errors import ParseError
from sipx.core.message import Request, Response
from sipx.core.message.headers import is_token, parse_decimal

MAX_EXPIRES = 2**32 - 1


def _checked_etag(value: str) -> str:
    if not is_token(value):
        raise ParseError("entity-tag is not a token", category="invalid-etag")
    return value


def etag_of(response: Response) -> str | None:
    """The ``SIP-ETag`` of a 2xx; ``None`` if absent or not a 2xx.

    Raises:
        ParseError: it is not a token (``category == "invalid-etag"``).
    """
    value = response.headers.get("SIP-ETag")
    if value is None or not 200 <= response.status_code < 300:
        return None
    return _checked_etag(value.strip())


def set_if_match(request: Request, etag: str) -> None:
    """Set ``SIP-If-Match`` so ``request`` updates that publication.

    Raises:
        ParseError: ``etag`` is not a token.
    """
    request.headers["SIP-If-Match"] = _checked_etag(etag)


def _delta(message: Request | Response, name: str) -> int | None:
    value = message.headers.get(name)
    if value is None:
        return None
    return parse_decimal(value, field=name, maximum=MAX_EXPIRES)


def expires_of(message: Request | Response) -> int | None:
    """``Expires`` in seconds, or ``None``.

    Raises:
        ParseError: not a number up to 2**32-1.
    """
    return _delta(message, "Expires")


def min_expires_of(response: Response) -> int | None:
    """``Min-Expires`` of a ``423``, or ``None``.

    Raises:
        ParseError: not a number up to 2**32-1.
    """
    return _delta(response, "Min-Expires")
