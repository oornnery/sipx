"""SIP header fields: an ordered collection plus typed Via and CSeq values.

:class:`Headers` stores fields exactly as they appear on the wire: in order,
with repeated names kept as separate fields, and with the name spelled as the
sender spelled it. Lookups are case-insensitive and understand the compact
forms from RFC 3261 §7.3.3 (``v`` is Via, ``f`` is From, and so on), so
``headers["Via"]`` finds a field written as ``v:``.

Every mutation validates its input. Names must be RFC 3261 tokens, values may
not contain CR, LF or other control characters, and count and size are bounded
by :class:`~sipx.core.limits.Limits`. A value from user code therefore cannot inject
an extra header line, and a peer cannot make the collection grow without
bound. A mutation that fails leaves the collection unchanged.

:class:`Via` and :class:`CSeq` parse the two headers the transaction layer
depends on (RFC 3261 §20.42 and §20.16).

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§7.3, §20, §25.1)
 * RFC 3581: An Extension to SIP for Symmetric Response Routing (rport)
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from string import ascii_letters, digits
from typing import cast, overload

from sipx.core.errors import LimitError, ParseError
from sipx.core.limits import DEFAULT_LIMITS, Limits

TOKEN_CHARACTERS = frozenset(ascii_letters + digits + "-.!%*_+`'~")
"""Characters allowed in an RFC 3261 token: header names, methods, tags."""

# RFC 3261 §7.3.3 and the IANA SIP header registry.
_COMPACT_NAMES = {
    "a": "accept-contact",
    "b": "referred-by",
    "c": "content-type",
    "d": "request-disposition",
    "e": "content-encoding",
    "f": "from",
    "i": "call-id",
    "j": "reject-contact",
    "k": "supported",
    "l": "content-length",
    "m": "contact",
    "o": "event",
    "r": "refer-to",
    "s": "subject",
    "t": "to",
    "u": "allow-events",
    "v": "via",
    "x": "session-expires",
    "y": "identity",
}

MAX_CSEQ = (1 << 31) - 1
"""Largest CSeq number allowed by RFC 3261 §8.1.1.5."""


def canonical_name(name: str) -> str:
    """Return the lookup key for a header name: lower case, compact form expanded.

    >>> canonical_name("v")
    'via'
    >>> canonical_name("Call-ID")
    'call-id'
    """
    lowered = name.lower()
    return _COMPACT_NAMES.get(lowered, lowered)


def is_token(value: str) -> bool:
    """Return whether ``value`` is a non-empty RFC 3261 token."""
    return bool(value) and value.isascii() and TOKEN_CHARACTERS.issuperset(value)


def _validate_name(name: str) -> None:
    if not isinstance(name, str) or not is_token(name):
        raise ParseError("header name is not a valid token", category="invalid-header")


_HEADER_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")  # HTAB is allowed


def _validate_value(value: str) -> None:
    if not isinstance(value, str):
        raise ParseError("header value must be text", category="invalid-header")
    if _HEADER_CONTROL.search(value):
        raise ParseError(
            "header value contains a control character", category="invalid-header"
        )


def _field_size(name: str, value: str) -> int:
    """Bytes the field takes on the wire, including ``": "`` and CRLF."""
    return len(name) + 2 + len(value.encode()) + 2


type HeaderInput = Mapping[str, str | Sequence[str]] | Iterable[tuple[str, str]]
"""Anything :class:`Headers` accepts: a mapping or ``(name, value)`` pairs.

In a mapping a value may be a list, for a field that repeats: only the order
of fields with the same name matters (RFC 3261 §7.3.1), and a list keeps it.
"""


def _pairs(fields: HeaderInput) -> Iterable[tuple[str, str]]:
    if not isinstance(fields, Mapping):
        return fields
    # A Mapping of pairs would also be iterable; the alias rules that out.
    mapping = cast(Mapping[str, str | Sequence[str]], fields)
    return [
        (name, value)
        for name, values in mapping.items()
        for value in ((values,) if isinstance(values, str) else values)
    ]


class Headers:
    """Ordered, case-insensitive, injection-safe collection of header fields.

    Build it from a mapping, with a list for a field that repeats, or from
    ``(name, value)`` pairs when the exact order across names matters::

        Headers({"Subject": "hello", "Route": ["<sip:p1;lr>", "<sip:p2;lr>"]})
        Headers([("Via", "SIP/2.0/UDP a;branch=z9hG4bK1"), ("Via", "SIP/2.0/UDP b")])

    Iterating yields ``(name, value)`` pairs in wire order. Indexing returns the
    first value for a name; :meth:`get_all` returns every value.
    """

    __slots__ = ("_fields", "_limits", "_size")

    def __init__(
        self, fields: HeaderInput = (), *, limits: Limits = DEFAULT_LIMITS
    ) -> None:
        self._limits = limits
        self._fields: list[tuple[str, str]] = []
        self._size = 0
        for name, value in _pairs(fields):
            self.add(name, value)

    def __len__(self) -> int:
        return len(self._fields)

    def __iter__(self) -> Iterator[tuple[str, str]]:
        # A snapshot: fields are added in place, and adding while iterating
        # must not change what the iteration sees.
        return iter(tuple(self._fields))

    def __contains__(self, name: object) -> bool:
        if not isinstance(name, str):
            return False
        key = canonical_name(name)
        return any(canonical_name(field) == key for field, _ in self._fields)

    def __getitem__(self, name: str) -> str:
        return self.first(name)

    def __setitem__(self, name: str, value: str) -> None:
        self.replace(name, value)

    def __delitem__(self, name: str) -> None:
        _validate_name(name)
        key = canonical_name(name)
        kept = [field for field in self._fields if canonical_name(field[0]) != key]
        if len(kept) == len(self._fields):
            raise KeyError("header not found")
        self._fields = kept
        self._size = sum(_field_size(*field) for field in kept)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Headers):
            return NotImplemented
        return self._fields == other._fields

    def __repr__(self) -> str:
        # Values may carry credentials or peer data, so only names are shown.
        return f"Headers({[name for name, _ in self._fields]!r})"

    def first(self, name: str) -> str:
        """Return the first value for ``name``.

        Raises:
            KeyError: no field has that name.
        """
        _validate_name(name)
        key = canonical_name(name)
        for field, value in self._fields:
            if canonical_name(field) == key:
                return value
        raise KeyError("header not found")

    @overload
    def get(self, name: str) -> str | None: ...

    @overload
    def get[T](self, name: str, default: T) -> str | T: ...

    def get(self, name: str, default: object = None) -> object:
        """Return the first value for ``name``, or ``default`` if absent."""
        try:
            return self.first(name)
        except KeyError:
            return default

    def get_all(self, name: str) -> tuple[str, ...]:
        """Return every value for ``name``, in wire order."""
        _validate_name(name)
        key = canonical_name(name)
        return tuple(
            value for field, value in self._fields if canonical_name(field) == key
        )

    def add(self, name: str, value: str) -> None:
        """Append a field after all existing ones."""
        self._insert(len(self._fields), name, value)

    def prepend(self, name: str, value: str) -> None:
        """Insert a field before all existing ones, e.g. a new top Via."""
        self._insert(0, name, value)

    def replace(self, name: str, value: str) -> None:
        """Set ``name`` to a single ``value``.

        The new field takes the position of the first existing field with that
        name (or goes last if there was none), and every other field with that
        name, including compact aliases, is removed.
        """
        _validate_name(name)
        _validate_value(value)
        key = canonical_name(name)
        fields: list[tuple[str, str]] = []
        position: int | None = None
        for field in self._fields:
            if canonical_name(field[0]) == key:
                if position is None:
                    position = len(fields)
            else:
                fields.append(field)
        fields.insert(len(fields) if position is None else position, (name, value))
        self._commit(fields)

    def update(self, fields: HeaderInput) -> None:
        """Replace the fields named in ``fields`` with the given values.

        Existing fields with those names are removed; every given field is
        kept, so ``[("Route", a), ("Route", b)]`` sets two Routes. All or
        nothing on error.
        """
        candidate = self.copy()
        seen: set[str] = set()
        for name, value in _pairs(fields):
            key = canonical_name(name)
            if key in seen:
                candidate.add(name, value)
            else:
                candidate.replace(name, value)
                seen.add(key)
        self._fields = candidate._fields
        self._size = candidate._size

    def copy(self) -> Headers:
        """Return an independent copy with the same limits."""
        copied = Headers(limits=self._limits)
        copied._fields = self._fields.copy()
        copied._size = self._size
        return copied

    def _insert(self, index: int, name: str, value: str) -> None:
        _validate_name(name)
        _validate_value(value)
        # Only the new field is measured: the others passed the checks
        # already, so building a message stays linear in its field count.
        field = (name, value)
        self._size = self._measure(len(self._fields) + 1, [field], self._size)
        self._fields.insert(index, field)

    def _commit(self, fields: list[tuple[str, str]]) -> None:
        self._size = self._measure(len(fields), fields, 0)
        self._fields = fields

    def _measure(self, count: int, fields: list[tuple[str, str]], size: int) -> int:
        """Return ``size`` plus the size of ``fields``, checked against the limits.

        Raises:
            LimitError: ``count`` fields, a line, or the block are too large.
        """
        limits = self._limits
        if count > limits.max_headers:
            raise LimitError("header count", limit=limits.max_headers, actual=count)
        for name, value in fields:
            line = _field_size(name, value)
            if line - 2 > limits.max_header_line_bytes:
                raise LimitError(
                    "header line", limit=limits.max_header_line_bytes, actual=line - 2
                )
            size += line
        if size > limits.max_header_block_bytes:
            raise LimitError(
                "header block", limit=limits.max_header_block_bytes, actual=size
            )
        return size


_PORT_DIGITS = 5
_MAX_PORT = 65535


def parse_decimal(value: str, *, field: str, maximum: int) -> int:
    """Parse a bounded non-negative decimal header value such as Content-Length."""
    text = value.strip(" \t")
    if not text or not text.isascii() or not text.isdecimal():
        raise ParseError(f"{field} must be a decimal number", category="invalid-scalar")
    if len(text) > 10 or int(text) > maximum:
        raise ParseError(f"{field} is out of range", category="scalar-overflow")
    return int(text)


@dataclass(frozen=True, slots=True)
class CSeq:
    """A CSeq header value: sequence number and method (RFC 3261 §20.16)."""

    number: int
    method: str

    def __post_init__(self) -> None:
        if not 0 <= self.number <= MAX_CSEQ:
            raise ParseError("CSeq number is out of range", category="invalid-cseq")
        if not is_token(self.method):
            raise ParseError("CSeq method is not a token", category="invalid-cseq")

    @classmethod
    def parse(cls, value: str) -> CSeq:
        """Parse ``"314159 INVITE"``."""
        number, _, method = value.strip(" \t").partition(" ")
        method = method.strip(" \t")
        if not number or not method:
            raise ParseError(
                "CSeq must contain a number and a method", category="invalid-cseq"
            )
        return cls(parse_decimal(number, field="CSeq", maximum=MAX_CSEQ), method)

    def __str__(self) -> str:
        return f"{self.number} {self.method}"


BRANCH_MAGIC_COOKIE = "z9hG4bK"
"""Prefix of an RFC 3261 branch parameter (§8.1.1.7)."""


@dataclass(frozen=True, slots=True)
class Via:
    """One via-parm of a Via header (RFC 3261 §20.42).

    A single Via header value may hold several comma-separated via-parms;
    :meth:`parse_all` returns one :class:`Via` for each.

    Attributes:
        transport: ``"UDP"``, ``"TCP"``, ``"TLS"``, ... as written, upper-cased.
        host: the sent-by host. IPv6 is stored without brackets.
        port: the sent-by port, or ``None`` if absent.
        parameters: every parameter in order, names lower-cased.
    """

    transport: str
    host: str
    port: int | None = None
    parameters: tuple[tuple[str, str | None], ...] = ()

    @classmethod
    def parse(cls, value: str) -> Via:
        """Parse a value that holds exactly one via-parm."""
        vias = cls.parse_all(value)
        if len(vias) != 1:
            raise ParseError("expected a single Via", category="invalid-via")
        return vias[0]

    @classmethod
    def parse_all(cls, value: str) -> tuple[Via, ...]:
        """Parse a Via header value into one :class:`Via` per via-parm."""
        return tuple(cls._parse_one(part) for part in _split_commas(value))

    @classmethod
    def _parse_one(cls, text: str) -> Via:
        text = text.strip(" \t")
        protocol, _, rest = text.partition("/")
        version, _, rest = rest.partition("/")
        transport, _, rest = rest.strip(" \t").partition(" ")
        if "\t" in transport:
            transport, _, tail = transport.partition("\t")
            rest = f"{tail} {rest}"
        if (
            protocol.strip().upper() != "SIP"
            or version.strip() != "2.0"
            or not is_token(transport)
        ):
            raise ParseError("Via has no valid sent-protocol", category="invalid-via")
        sent_by, *raw_parameters = rest.strip(" \t").split(";")
        host, port = _parse_sent_by(sent_by.strip(" \t"))
        parameters: list[tuple[str, str | None]] = []
        for item in raw_parameters:
            name, has_value, item_value = item.strip(" \t").partition("=")
            name = name.strip(" \t").lower()
            if not is_token(name):
                raise ParseError("Via parameter is malformed", category="invalid-via")
            parameters.append((name, item_value.strip(" \t") if has_value else None))
        if sum(1 for name, _ in parameters if name == "branch") > 1:
            raise ParseError("Via repeats the branch parameter", category="invalid-via")
        return cls(transport.upper(), host, port, tuple(parameters))

    def get_parameter(self, name: str) -> str | None:
        """Return the value of parameter ``name``, or ``None``."""
        name = name.lower()
        return next((value for key, value in self.parameters if key == name), None)

    def has_parameter(self, name: str) -> bool:
        """``True`` when the parameter is present, with or without a value."""
        name = name.lower()
        return any(key == name for key, _ in self.parameters)

    @property
    def branch(self) -> str | None:
        """The transaction identifier, or ``None`` for an RFC 2543 peer."""
        return self.get_parameter("branch")

    @property
    def received(self) -> str | None:
        """The source address the next hop saw (RFC 3261 §18.2.1)."""
        return self.get_parameter("received")

    @property
    def rport(self) -> int | None:
        """The source port the next hop saw (RFC 3581), if it filled it in."""
        value = self.get_parameter("rport")
        if value is None or not value.isascii() or not value.isdecimal():
            return None
        # Bounded before int(): a peer chooses this text (issue 24).
        if len(value) > _PORT_DIGITS or int(value) > _MAX_PORT:
            return None
        return int(value)

    def with_parameter(self, name: str, value: str | None) -> Via:
        """Return a copy with ``name`` set, replacing any previous value."""
        name = name.lower()
        kept = tuple(item for item in self.parameters if item[0] != name)
        return Via(self.transport, self.host, self.port, (*kept, (name, value)))

    def __str__(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        port = "" if self.port is None else f":{self.port}"
        parameters = "".join(
            f";{name}" if value is None else f";{name}={value}"
            for name, value in self.parameters
        )
        return f"SIP/2.0/{self.transport} {host}{port}{parameters}"


def _split_commas(value: str) -> list[str]:
    """Split on commas that are outside double quotes and brackets."""
    parts: list[str] = []
    start = 0
    quoted = bracketed = False
    for index, character in enumerate(value):
        if character == '"':
            quoted = not quoted
        elif not quoted and character in "[]":
            bracketed = character == "["
        elif not quoted and not bracketed and character == ",":
            parts.append(value[start:index])
            start = index + 1
    parts.append(value[start:])
    if quoted or any(not part.strip(" \t") for part in parts):
        raise ParseError("header list is malformed", category="invalid-via")
    return parts


def _parse_sent_by(text: str) -> tuple[str, int | None]:
    if text.startswith("["):
        host, found, rest = text[1:].partition("]")
        if not found or (rest and not rest.startswith(":")):
            raise ParseError("Via sent-by is malformed", category="invalid-via")
        port_text = rest[1:] if rest else None
    else:
        host, found, port_text = text.partition(":")
        port_text = port_text if found else None
    if not host or any(character in " \t,;" for character in host):
        raise ParseError("Via sent-by is malformed", category="invalid-via")
    if port_text is None:
        return host.lower(), None
    port = parse_decimal(port_text, field="Via port", maximum=65535)
    return host.lower(), port
