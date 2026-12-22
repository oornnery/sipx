"""Caller identity, privacy and call history headers.

Readers for the headers that say who is calling and how the call got here,
and the pieces a UA needs to call anonymously:

* :func:`asserted_identities` and :func:`preferred_identities`: the
  :class:`Identity` values (SIP or ``tel:`` URI) of the
  ``P-Asserted-Identity`` a trusted proxy sets and the
  ``P-Preferred-Identity`` a UA asks for (RFC 3325). Trust the asserted one
  only when the message came from a proxy you trust.
* :func:`privacy`: the ``Privacy`` values (RFC 3323, RFC 3325 ``id``).
  :data:`ANONYMOUS` is the From to use when hiding the caller.
* :func:`history_info`: the ``History-Info`` entries (RFC 7044), in order,
  with the index, the cause from the embedded ``Reason`` and the ``rc``,
  ``mp`` or ``np`` tag.
* :func:`diversions`: the ``Diversion`` entries (RFC 5806), newest first.

Identity
--------

The calling side sends the headers with the call::

    call = await ua.call(uri, offer, headers={
        "From": ANONYMOUS,
        "Privacy": "id",
        "P-Preferred-Identity": "<sip:alice@example.com>",
    })

The called side reads them from the INVITE::

    @ua.on_call
    async def incoming(call: IncomingCall) -> None:
        hidden = "id" in privacy(call.request)
        asserted = asserted_identities(call.request)  # from a trusted proxy
        wanted = preferred_identities(call.request)  # what the caller asked

RFCs observed:

 * RFC 3323: A Privacy Mechanism for SIP
 * RFC 3325: Private Extensions for Asserted Identity in Trusted Networks
 * RFC 7044: An Extension to SIP for Request History Information
 * RFC 5806: Diversion Indication in SIP (historic, still widely sent)
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass

from sipx.core.errors import ParseError
from sipx.core.message import Request, Response
from sipx.core.message.uri import (
    URI,
    NameAddress,
    TelURI,
    _angle_bounds,
    _parse_display_name,
    _split_list,
    unquote,
)

ANONYMOUS = '"Anonymous" <sip:anonymous@anonymous.invalid>'
"""The From of an anonymous request (RFC 3323 §4.1.1.3)."""

PRIVACY_VALUES = frozenset({"header", "session", "user", "none", "critical", "id"})
"""Privacy values of RFC 3323 §4.2 and RFC 3325 §9.3; ``history`` is RFC 7044."""

_CAUSE = re.compile(r"cause=(\d{3})")


@dataclass(frozen=True, slots=True)
class Identity:
    """One ``P-Asserted-Identity`` or ``P-Preferred-Identity`` value.

    Unlike From, these may carry a ``tel:`` URI (RFC 3325 §9.1).
    """

    uri: URI | TelURI
    display_name: str | None = None

    def __str__(self) -> str:
        if self.display_name is None:
            return f"<{self.uri}>"
        escaped = self.display_name.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}" <{self.uri}>'


def asserted_identities(message: Request | Response) -> tuple[Identity, ...]:
    """The ``P-Asserted-Identity`` values: at most one SIP and one tel.

    Raises:
        ParseError: a value is not a name-address list.
    """
    return _identities(message, "P-Asserted-Identity")


def preferred_identities(message: Request | Response) -> tuple[Identity, ...]:
    """The ``P-Preferred-Identity`` values a UA asked its proxy to assert.

    Raises:
        ParseError: a value is not a name-address list.
    """
    return _identities(message, "P-Preferred-Identity")


def _identities(message: Request | Response, header: str) -> tuple[Identity, ...]:
    result: list[Identity] = []
    for value in message.headers.get_all(header):
        for part in _split_list(value):
            part = part.strip(" \t")
            left, right = _angle_bounds(part)
            if left is None or right is None:
                if left is not None or right is not None:
                    raise ParseError(f"bad {header}", category="header")
                text, display = part, None
            else:
                if part[right + 1 :].strip():
                    raise ParseError(f"bad {header}", category="header")
                text = part[left + 1 : right]
                display = _parse_display_name(part[:left].strip())
            uri = TelURI.parse(text) if text[:4].lower() == "tel:" else URI.parse(text)
            result.append(Identity(uri, display))
    return tuple(result)


def privacy(message: Request | Response) -> frozenset[str]:
    """The ``Privacy`` values, lower-cased (``;`` separated, RFC 3323 §4.2)."""
    return frozenset(
        item.strip().lower()
        for value in message.headers.get_all("Privacy")
        for item in value.split(";")
        if item.strip()
    )


@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """One ``History-Info`` entry (RFC 7044 §4).

    Attributes:
        target: the address the request was sent to at this step, with any
            ``?Reason=`` and ``?Privacy=`` headers still in its URI.
        index: hierarchical position such as ``"1.1.2"``.
        cause: the SIP status of the ``Reason`` embedded in the URI, which
            says why the request was retargeted from here, if any.
        tag: ``"rc"`` (retargeted, same user), ``"mp"`` (mapped to another
            user) or ``"np"`` (no change), and the index it refers to.
    """

    target: NameAddress
    index: str
    cause: int | None = None
    tag: tuple[str, str | None] | None = None


def history_info(message: Request | Response) -> list[HistoryEntry]:
    """``History-Info`` entries in header order.

    Raises:
        ParseError: an entry is malformed or has no ``index``.
    """
    entries: list[HistoryEntry] = []
    for address in NameAddress.parse_all(message.headers.get_all("History-Info")):
        if address.wildcard:
            raise ParseError("History-Info entry cannot be '*'", category="header")
        index = address.get_parameter("index")
        if not index or not re.fullmatch(r"\d+(\.\d+)*", index):
            raise ParseError("History-Info entry has no valid index", category="header")
        tag = next(
            (
                (name.lower(), value)
                for name, value in address.parameters
                if name.lower() in ("rc", "mp", "np")
            ),
            None,
        )
        entries.append(HistoryEntry(address, index, _reason_cause(address.uri), tag))
    return entries


@dataclass(frozen=True, slots=True)
class Diversion:
    """One ``Diversion`` entry: who diverted the call, why, how many times."""

    address: NameAddress
    reason: str | None = None
    counter: int | None = None


def diversions(message: Request | Response) -> list[Diversion]:
    """``Diversion`` entries, the most recent diversion first.

    Raises:
        ParseError: an entry is malformed.
    """
    result: list[Diversion] = []
    for address in NameAddress.parse_all(message.headers.get_all("Diversion")):
        counter = unquote(address.get_parameter("counter"))
        result.append(
            Diversion(
                address,
                unquote(address.get_parameter("reason")),
                int(counter)
                if counter and len(counter) <= 10 and counter.isdecimal()
                else None,
            )
        )
    return result


def _reason_cause(uri: URI | None) -> int | None:
    for name, value in uri.headers if uri else ():
        if name.lower() == "reason":
            match = _CAUSE.search(urllib.parse.unquote(value))
            if match:
                return int(match.group(1))
    return None
