"""SIP, SIPS and tel URIs, and name-addresses.

Three types cover every address that appears in a SIP message:

* :class:`URI` is a ``sip:`` or ``sips:`` URI (RFC 3261 §19.1).
* :class:`TelURI` is a ``tel:`` URI (RFC 3966).
* :class:`NameAddress` is the ``"Display" <uri>;param`` form used by From, To,
  Contact, Route and similar headers (RFC 3261 §20.10).

Parsing is strict. Components are validated against the RFC 3261 character
sets, control characters are rejected (they would allow header injection),
percent-encoding must be well formed and sizes are bounded by
:class:`~sipx.core.limits.Limits`. Values are kept exactly as written, still
percent-encoded, so ``to_wire()`` reproduces the input byte for byte.

Equality follows RFC 3261 §19.1.4 rather than string comparison: scheme and
host are case-insensitive, user is case-sensitive, a missing port equals the
scheme default, and routing parameters (``transport``, ``user``, ``method``,
``ttl``, ``maddr``, ``lr``) must match when present on either side. URIs are
deliberately unhashable, because a hash consistent with these rules would be
surprising and slow.

Passwords in the user part are redacted from ``str()`` and ``repr()``.
``to_wire()`` is the only way to get them back.

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§19.1, §20.10, §25.1)
 * RFC 3966: The tel URI for Telephone Numbers
 * RFC 3986: Uniform Resource Identifier (URI): Generic Syntax
 * RFC 5954: Essential Correction for IPv6 ABNF and URI Comparison in RFC 3261
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from ipaddress import IPv6Address
from string import ascii_letters, digits

from sipx.core.errors import LimitError, ParseError
from sipx.core.limits import DEFAULT_LIMITS, Limits

type Parameters = tuple[tuple[str, str | None], ...]
"""Ordered ``(name, value)`` pairs. ``None`` means a flag such as ``;lr``."""

# Character sets from RFC 3261 §25.1. Anything else must be percent-encoded.
_UNRESERVED = frozenset(ascii_letters + digits + "-_.!~*'()")
_USER = _UNRESERVED | frozenset("&=+$,;?/")
_PASSWORD = _UNRESERVED | frozenset("&=+$,")
_PARAM = _UNRESERVED | frozenset("[]/:&+$")
# Header parameters are token / host (§25.1): a token's characters, plus
# the colons and brackets of an IPv6 host. "%" is literal there.
_HEADER_TOKEN = frozenset(ascii_letters + digits + "-.!%*_+`'~")
_HEADER_VALUE = _HEADER_TOKEN | frozenset(":[]")
_HEADER = _UNRESERVED | frozenset("[]/?:+$")
_HEX = frozenset("0123456789abcdefABCDEF")

# Parameters that change where a request is routed (RFC 3261 §19.1.4).
_ROUTING_PARAMETERS = frozenset({"transport", "user", "method", "ttl", "maddr", "lr"})

_DEFAULT_PORTS = {"sip": 5060, "sips": 5061}


_URI_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _reject_controls(value: str) -> None:
    if not value.isascii():
        raise ParseError("URI components must be ASCII")
    if _URI_CONTROL.search(value):
        raise ParseError("URI contains a control character")


def _check_size(resource: str, value: str, limits: Limits) -> None:
    size = len(value) if value.isascii() else len(value.encode())
    if size > limits.max_uri_bytes:
        raise LimitError(resource, limit=limits.max_uri_bytes, actual=size)


def _check_count(resource: str, items: tuple[object, ...], limits: Limits) -> None:
    if len(items) > limits.max_uri_parameters:
        raise LimitError(resource, limit=limits.max_uri_parameters, actual=len(items))


def _validate_escaped(value: str, allowed: frozenset[str], component: str) -> None:
    """Check that ``value`` uses only ``allowed`` characters or ``%XX`` escapes."""
    index = 0
    while index < len(value):
        character = value[index]
        if character == "%":
            if index + 2 >= len(value) or not _HEX.issuperset(
                value[index + 1 : index + 3]
            ):
                raise ParseError(f"{component} contains invalid percent-encoding")
            index += 3
            continue
        if character not in allowed:
            raise ParseError(f"{component} contains an invalid character")
        index += 1


def _split_once(value: str, delimiter: str) -> tuple[str, str | None]:
    head, found, tail = value.partition(delimiter)
    return (head, tail) if found else (value, None)


def _parse_pairs(
    value: str,
    *,
    separator: str,
    require_value: bool,
    allowed: frozenset[str],
    component: str,
) -> Parameters:
    if not value:
        return ()
    pairs: list[tuple[str, str | None]] = []
    for item in value.split(separator):
        if not item:
            raise ParseError(f"{component} contains an empty item")
        name, item_value = _split_once(item, "=")
        if not name or (require_value and item_value is None):
            raise ParseError(f"{component} contains an invalid item")
        _validate_escaped(name, allowed, component)
        if item_value is not None:
            _validate_escaped(item_value, allowed, component)
        pairs.append((name, item_value))
    return tuple(pairs)


_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')


def _validate_header_parameter(name: str, value: str | None) -> None:
    """A header parameter: ``token [= token / host / quoted-string]`` (§25.1)."""
    if not name:
        raise ParseError("name-address parameter name cannot be empty")
    if not _HEADER_TOKEN.issuperset(name):
        raise ParseError("name-address parameter name is not a token")
    if value is None:
        return
    if value.startswith('"'):
        if not _QUOTED.fullmatch(value):
            raise ParseError("name-address parameter has a bad quoted string")
        return
    if not value or not _HEADER_VALUE.issuperset(value):
        raise ParseError("name-address parameter value is not a token or host")


def _parse_header_parameters(value: str) -> Parameters:
    """Split ``;name=value`` pairs, keeping quoted values (with quotes) whole."""
    if not value:
        return ()
    items: list[str] = []
    start = 0
    quoted = escaped = False
    for index, character in enumerate(value):
        if escaped:
            escaped = False
        elif quoted and character == "\\":
            escaped = True
        elif character == '"':
            quoted = not quoted
        elif character == ";" and not quoted:
            items.append(value[start:index])
            start = index + 1
    items.append(value[start:])
    pairs: list[tuple[str, str | None]] = []
    for item in items:
        name, item_value = _split_once(item.strip(" \t"), "=")
        name = name.strip(" \t")
        if item_value is not None:
            item_value = item_value.strip(" \t")
        _validate_header_parameter(name, item_value)
        pairs.append((name, item_value))
    return tuple(pairs)


def unquote(value: str | None) -> str | None:
    """A header parameter value without its quotes and backslash escapes."""
    if value is None or not value.startswith('"'):
        return value
    return re.sub(r"\\(.)", r"\1", value[1:-1])


def _format_parameters(parameters: Parameters) -> str:
    return "".join(
        f";{name}" if value is None else f";{name}={value}"
        for name, value in parameters
    )


def _validate_host(host: str) -> None:
    if not host:
        raise ParseError("URI host is required")
    if ":" in host:
        if "%" in host:
            raise ParseError("IPv6 zone identifiers are not supported")
        try:
            IPv6Address(host)
        except ValueError as exc:
            raise ParseError("URI contains an invalid IPv6 host") from exc
        return
    if len(host) > 253:
        raise ParseError("URI host is too long")
    for label in host.split("."):
        if (
            not label
            or len(label) > 63
            or not label[0].isalnum()
            or not label[-1].isalnum()
            or any(character not in ascii_letters + digits + "-" for character in label)
        ):
            raise ParseError("URI contains an invalid host")


def _normalize_percent(value: str) -> str:
    """Decode escapes of unreserved characters and upper-case the rest.

    ``%61`` and ``a`` are the same character for comparison purposes, and so are
    ``%2f`` and ``%2F``.
    """
    result: list[str] = []
    index = 0
    while index < len(value):
        if value[index] != "%":
            result.append(value[index])
            index += 1
            continue
        octet = int(value[index + 1 : index + 3], 16)
        character = chr(octet)
        result.append(character if character in _UNRESERVED else f"%{octet:02X}")
        index += 3
    return "".join(result)


@dataclass(frozen=True, slots=True, init=False, eq=False)
class URI:
    """A ``sip:`` or ``sips:`` URI.

    Build one from text with :meth:`parse`, or from parts::

        URI(scheme="sip", user="alice", host="example.com", parameters=[("lr", None)])

    Attributes:
        scheme: ``"sip"`` or ``"sips"``, always lower case.
        host: domain name or IP address. IPv6 is stored without brackets.
        user: user part, still percent-encoded, or ``None``.
        password: password part, or ``None``. Hidden from ``str()``.
        port: explicit port, or ``None`` for the scheme default.
        parameters: URI parameters in their original order.
        headers: ``?name=value`` header fields in their original order.
    """

    scheme: str
    host: str
    user: str | None
    password: str | None
    port: int | None
    parameters: Parameters
    headers: tuple[tuple[str, str], ...]

    def __init__(
        self,
        *,
        scheme: str,
        host: str,
        user: str | None = None,
        password: str | None = None,
        port: int | None = None,
        parameters: Iterable[tuple[str, str | None]] = (),
        headers: Iterable[tuple[str, str]] = (),
        limits: Limits = DEFAULT_LIMITS,
    ) -> None:
        parameters = tuple(parameters)
        headers = tuple(headers)
        _reject_controls(scheme + host)
        if scheme.lower() not in _DEFAULT_PORTS:
            raise ParseError("URI scheme must be sip or sips")
        _validate_host(host)
        if user is not None:
            _reject_controls(user)
            if not user:
                raise ParseError("URI user cannot be empty")
            _validate_escaped(user, _USER, "URI user")
        if password is not None:
            if user is None:
                raise ParseError("URI password requires a user")
            _reject_controls(password)
            _validate_escaped(password, _PASSWORD, "URI password")
        if port is not None and (type(port) is not int or not 0 <= port <= 65535):
            raise ParseError("URI port must be between 0 and 65535")
        _check_count("URI parameters", parameters, limits)
        _validate_uri_pairs(parameters, headers)
        object.__setattr__(self, "scheme", scheme.lower())
        object.__setattr__(self, "host", host)
        object.__setattr__(self, "user", user)
        object.__setattr__(self, "password", password)
        object.__setattr__(self, "port", port)
        object.__setattr__(self, "parameters", parameters)
        object.__setattr__(self, "headers", headers)
        _check_size("URI", self.to_wire(), limits)

    @classmethod
    def parse(cls, value: str, *, limits: Limits = DEFAULT_LIMITS) -> URI:
        """Parse ``sip:user:password@host:port;params?headers``.

        Raises:
            ParseError: the text is not a valid SIP or SIPS URI.
            LimitError: the text or its parameter count exceeds ``limits``.
        """
        _reject_controls(value)
        _check_size("URI", value, limits)
        scheme, remainder = _split_once(value, ":")
        if remainder is None:
            raise ParseError("URI is missing its scheme")

        # Find the "@" that ends the user part. A literal "@" may appear inside
        # an IPv6 bracket only by mistake, so brackets are skipped.
        at_indexes: list[int] = []
        bracketed = False
        for index, character in enumerate(remainder):
            if character == "[":
                bracketed = True
            elif character == "]":
                bracketed = False
            elif character == "@" and not bracketed:
                at_indexes.append(index)
        if len(at_indexes) > 1:
            raise ParseError("URI contains more than one '@'")

        user = password = None
        authority_start = 0
        if at_indexes:
            authority_start = at_indexes[0] + 1
            user, password = _split_once(remainder[: at_indexes[0]], ":")

        # The host[:port] part ends at the first ";" or "?" outside brackets.
        authority_end = len(remainder)
        bracketed = False
        for index in range(authority_start, len(remainder)):
            character = remainder[index]
            if character == "[":
                bracketed = True
            elif character == "]":
                bracketed = False
            elif character in ";?" and not bracketed:
                authority_end = index
                break
        host, port = _parse_host_port(remainder[authority_start:authority_end])

        tail = remainder[authority_end:]
        parameter_text = header_text = ""
        if tail.startswith(";"):
            parameter_text, header_part = _split_once(tail[1:], "?")
            if not parameter_text:
                raise ParseError("URI contains an empty parameter")
            if header_part is not None:
                header_text = header_part
                if not header_text:
                    raise ParseError("URI contains an empty header section")
        elif tail.startswith("?"):
            header_text = tail[1:]
            if not header_text:
                raise ParseError("URI contains an empty header section")

        parameters = _parse_pairs(
            parameter_text,
            separator=";",
            require_value=False,
            allowed=_PARAM,
            component="URI parameters",
        )
        _check_count("URI parameters", parameters, limits)
        headers = _parse_pairs(
            header_text,
            separator="&",
            require_value=True,
            allowed=_HEADER,
            component="URI headers",
        )
        return cls(
            scheme=scheme,
            host=host,
            user=user,
            password=password,
            port=port,
            parameters=parameters,
            headers=tuple((name, item or "") for name, item in headers),
            limits=limits,
        )

    @property
    def default_port(self) -> int:
        """The port to use when :attr:`port` is ``None``: 5060 or 5061."""
        return _DEFAULT_PORTS[self.scheme]

    def get_parameter(self, name: str) -> str | None:
        """Return the first value of parameter ``name`` (case-insensitive).

        Returns ``None`` both for a missing parameter and for a flag such as
        ``;lr``. Use :meth:`has_parameter` to tell them apart.
        """
        name = name.lower()
        return next(
            (value for key, value in self.parameters if key.lower() == name), None
        )

    def has_parameter(self, name: str) -> bool:
        """Return whether parameter ``name`` is present (case-insensitive)."""
        name = name.lower()
        return any(key.lower() == name for key, _ in self.parameters)

    def to_wire(self) -> str:
        """Serialize for a SIP message, password included."""
        user_info = ""
        if self.user is not None:
            password = "" if self.password is None else f":{self.password}"
            user_info = f"{self.user}{password}@"
        host = f"[{self.host}]" if ":" in self.host else self.host
        port = "" if self.port is None else f":{self.port}"
        headers = ""
        if self.headers:
            headers = "?" + "&".join(f"{name}={value}" for name, value in self.headers)
        return (
            f"{self.scheme}:{user_info}{host}{port}"
            f"{_format_parameters(self.parameters)}{headers}"
        )

    def __str__(self) -> str:
        if self.password is None:
            return self.to_wire()
        return self.to_wire().replace(f":{self.password}@", ":***@", 1)

    def __repr__(self) -> str:
        return f"URI({str(self)!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, URI):
            return NotImplemented
        if (
            self.scheme != other.scheme
            or _normalize_percent(self.user or "")
            != _normalize_percent(other.user or "")
            or _normalize_percent(self.password or "")
            != _normalize_percent(other.password or "")
            or self.host.lower() != other.host.lower()
            or self.port != other.port  # sip:a@b is not sip:a@b:5060 (§19.1.4)
        ):
            return False
        mine = self._grouped_parameters()
        theirs = other._grouped_parameters()
        # Routing parameters must be on both sides or neither. Any other
        # parameter only has to match when both sides have it.
        if any((name in mine) != (name in theirs) for name in _ROUTING_PARAMETERS):
            return False
        if any(mine[name] != theirs[name] for name in mine.keys() & theirs.keys()):
            return False
        return self._normalized_headers() == other._normalized_headers()

    def __hash__(self) -> int:
        raise TypeError("URI is unhashable; compare with ==, or key by to_wire()")

    def _grouped_parameters(self) -> dict[str, tuple[str, ...]]:
        grouped: dict[str, list[str]] = {}
        for name, value in self.parameters:
            grouped.setdefault(name.lower(), []).append(
                _normalize_percent(value or "").lower()
            )
        return {name: tuple(sorted(values)) for name, values in grouped.items()}

    def _normalized_headers(self) -> list[tuple[str, str]]:
        return sorted(
            (_normalize_percent(name).lower(), _normalize_percent(value))
            for name, value in self.headers
        )


def _validate_uri_pairs(
    parameters: Parameters, headers: tuple[tuple[str, str], ...]
) -> None:
    seen_routing: set[str] = set()
    for name, value in parameters:
        _reject_controls(name + (value or ""))
        if not name:
            raise ParseError("URI parameter name cannot be empty")
        _validate_escaped(name, _PARAM, "URI parameter")
        if value is not None:
            _validate_escaped(value, _PARAM, "URI parameter")
        normalized = name.lower()
        if normalized in _ROUTING_PARAMETERS and normalized in seen_routing:
            raise ParseError("URI repeats a routing parameter")
        seen_routing.add(normalized)
    for name, value in headers:
        _reject_controls(name + value)
        if not name:
            raise ParseError("URI header name cannot be empty")
        _validate_escaped(name, _HEADER, "URI header")
        _validate_escaped(value, _HEADER, "URI header")


def _parse_host_port(authority: str) -> tuple[str, int | None]:
    if not authority:
        raise ParseError("URI host is required")
    port_text: str | None = None
    if authority.startswith("["):
        close = authority.find("]")
        if close < 0:
            raise ParseError("URI IPv6 host is missing ']'")
        host = authority[1:close]
        rest = authority[close + 1 :]
        if rest:
            if not rest.startswith(":"):
                raise ParseError("URI has data after its IPv6 host")
            port_text = rest[1:]
    else:
        if authority.count(":") > 1:
            raise ParseError("URI IPv6 hosts must be in brackets")
        host, port_text = _split_once(authority, ":")
    if port_text is None:
        return host, None
    if not port_text.isascii() or not port_text.isdecimal():
        raise ParseError("URI contains an invalid port")
    if len(port_text) > 5:  # bounded before int(): a peer chooses this text
        raise ParseError("URI port must be between 0 and 65535")
    port = int(port_text)
    if port > 65535:
        raise ParseError("URI port must be between 0 and 65535")
    return host, port


_GLOBAL_PHONE_DIGITS = frozenset(digits)
_LOCAL_PHONE_DIGITS = frozenset(digits + "abcdefABCDEF")
_VISUAL_SEPARATORS = frozenset("-.()")
_STRIP_SEPARATORS = {ord(separator): None for separator in _VISUAL_SEPARATORS}

TEL_DOMAIN = "invalid"
"""Domain of the SIP URI a ``tel:`` From or To is read as: it has none."""

# URI parameters that describe SIP routing and have no meaning in a tel: URI.
_SIP_ONLY_PARAMETERS = frozenset({"user", "transport", "maddr", "ttl", "lr", "method"})


@dataclass(frozen=True, slots=True, init=False, eq=False)
class TelURI:
    """A ``tel:`` URI (RFC 3966).

    A global number starts with ``+`` and contains only digits and visual
    separators (``-``, ``.``, ``(``, ``)``). A local number may also contain
    hex digits and requires a ``phone-context`` parameter.
    """

    number: str
    parameters: Parameters

    def __init__(
        self,
        *,
        number: str,
        parameters: Iterable[tuple[str, str | None]] = (),
        limits: Limits = DEFAULT_LIMITS,
    ) -> None:
        parameters = tuple(parameters)
        _reject_controls(number + "".join(f"{n}={v or ''}" for n, v in parameters))
        if not number:
            raise ParseError("tel URI number cannot be empty")
        body = number.removeprefix("+")
        allowed = (
            _GLOBAL_PHONE_DIGITS if number.startswith("+") else _LOCAL_PHONE_DIGITS
        )
        if not body or not (allowed | _VISUAL_SEPARATORS).issuperset(body):
            raise ParseError("tel URI number contains an invalid character")
        _check_count("tel URI parameters", parameters, limits)
        phone_contexts = [
            value for name, value in parameters if name.lower() == "phone-context"
        ]
        if not number.startswith("+") and not phone_contexts:
            raise ParseError("local tel URI requires a phone-context parameter")
        if len(phone_contexts) > 1:
            raise ParseError("tel URI repeats phone-context")
        for name, value in parameters:
            if not name:
                raise ParseError("tel URI parameter name cannot be empty")
            if name.lower() == "phone-context" and not value:
                raise ParseError("phone-context requires a value")
            _validate_escaped(name, _PARAM, "tel URI parameter")
            if value is not None:
                _validate_escaped(value, _PARAM, "tel URI parameter")
        object.__setattr__(self, "number", number)
        object.__setattr__(self, "parameters", parameters)
        _check_size("tel URI", self.to_wire(), limits)

    @classmethod
    def parse(cls, value: str, *, limits: Limits = DEFAULT_LIMITS) -> TelURI:
        """Parse ``tel:number;params``.

        Raises:
            ParseError: the text is not a valid tel URI.
            LimitError: the text or its parameter count exceeds ``limits``.
        """
        _reject_controls(value)
        _check_size("tel URI", value, limits)
        scheme, remainder = _split_once(value, ":")
        if remainder is None or scheme.lower() != "tel":
            raise ParseError("tel URI must start with 'tel:'")
        number, parameter_text = _split_once(remainder, ";")
        parameters = _parse_pairs(
            parameter_text or "",
            separator=";",
            require_value=False,
            allowed=_PARAM,
            component="tel URI parameter",
        )
        return cls(number=number, parameters=parameters, limits=limits)

    @property
    def is_global(self) -> bool:
        """``True`` for an E.164 number written with a leading ``+``."""
        return self.number.startswith("+")

    def canonical_number(self) -> str:
        """The number without visual separators and without the leading ``+``."""
        return self.number.removeprefix("+").translate(_STRIP_SEPARATORS)

    def to_wire(self) -> str:
        """The URI as it is written in a message."""
        return f"tel:{self.number}{_format_parameters(self.parameters)}"

    def __str__(self) -> str:
        return self.to_wire()

    def __repr__(self) -> str:
        return f"TelURI({self.to_wire()!r})"

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, TelURI):
            return NotImplemented
        return self.canonical_number() == other.canonical_number() and {
            name.lower(): value for name, value in self.parameters
        } == {name.lower(): value for name, value in other.parameters}

    def __hash__(self) -> int:
        raise TypeError("TelURI is unhashable; compare with ==")


def _address_uri(text: str, limits: Limits, tel_domain: str | None) -> URI:
    if tel_domain is not None and text[:4].lower() == "tel:":
        return tel_to_sip(TelURI.parse(text, limits=limits), tel_domain)
    return URI.parse(text, limits=limits)


def tel_to_sip(tel: TelURI, host: str, *, scheme: str = "sip") -> URI:
    """Turn a ``tel:`` URI into a ``user=phone`` SIP URI (RFC 3261 §19.1.6).

    Visual separators are removed from the number; tel parameters such as
    ``phone-context`` are kept as SIP URI parameters.
    """
    parameters = list(tel.parameters)
    if not any(name.lower() == "user" for name, _ in parameters):
        parameters.append(("user", "phone"))
    return URI(
        scheme=scheme,
        host=host,
        user=tel.number.translate(_STRIP_SEPARATORS),
        parameters=parameters,
    )


def sip_to_tel(uri: URI) -> TelURI:
    """Turn a ``user=phone`` SIP URI back into a ``tel:`` URI.

    Raises:
        ParseError: ``uri`` has no ``user=phone`` parameter or no user part.
    """
    if uri.get_parameter("user") != "phone":
        raise ParseError("URI is not a user=phone URI")
    if uri.user is None:
        raise ParseError("URI has no user part")
    return TelURI(
        number=uri.user,
        parameters=[
            (name, value)
            for name, value in uri.parameters
            if name.lower() not in _SIP_ONLY_PARAMETERS
        ],
    )


@dataclass(frozen=True, slots=True, init=False, repr=False)
class NameAddress:
    """An address with an optional display name and header parameters.

    This is the value of From, To, Contact, Route, Record-Route and similar
    headers: ``"Alice" <sip:alice@example.com>;tag=1928301774``. The
    parameters after ``>`` belong to the header, not to the URI.

    A Contact of ``*`` (used to remove all registrations) is represented with
    ``wildcard=True`` and no URI: check :attr:`wildcard` before reading
    :attr:`uri` of a Contact.
    """

    _uri: URI | None
    display_name: str | None
    parameters: Parameters
    wildcard: bool
    _tel: str | None

    def __init__(
        self,
        *,
        uri: str | URI | None = None,
        display_name: str | None = None,
        parameters: Iterable[tuple[str, str | None]] = (),
        wildcard: bool = False,
        limits: Limits = DEFAULT_LIMITS,
    ) -> None:
        parameters = tuple(parameters)
        if wildcard:
            if uri is not None or display_name is not None or parameters:
                raise ParseError("wildcard name-address cannot have other parts")
        elif uri is None:
            raise ParseError("name-address requires a URI")
        elif isinstance(uri, str):
            uri = URI.parse(uri, limits=limits)
        if display_name is not None and _URI_CONTROL.search(display_name):
            raise ParseError("display name contains a control character")
        for name, value in parameters:
            _reject_controls(name + (value or ""))
            _validate_header_parameter(name, value)
        _check_count("name-address parameters", parameters, limits)
        object.__setattr__(self, "_uri", uri)
        object.__setattr__(self, "display_name", display_name)
        object.__setattr__(self, "parameters", parameters)
        object.__setattr__(self, "wildcard", wildcard)
        object.__setattr__(self, "_tel", None)
        _check_size("name-address", self.to_wire(), limits)

    @classmethod
    def parse(
        cls,
        value: str,
        *,
        limits: Limits = DEFAULT_LIMITS,
        tel_domain: str | None = None,
    ) -> NameAddress:
        """Parse ``"Display" <uri>;params``, a bare ``uri``, or ``*``.

        Without angle brackets (the ``addr-spec`` form) the URI ends at the
        first ``;`` and what follows are header parameters, such as ``tag``:
        a URI with parameters must be bracketed (RFC 3261 §20).

        With ``tel_domain``, a ``tel:`` URI is read as its ``user=phone`` SIP
        URI at that domain (:func:`tel_to_sip`), and ``to_wire()`` still
        writes the ``tel:`` URI; without it, it is an error.

        Raises:
            ParseError: the text is not a valid name-address.
            LimitError: the text or its parameter count exceeds ``limits``.
        """
        # A quoted display name may be UTF-8 (RFC 3261 §25.1, TEXT-UTF8);
        # URI.parse still requires the URI itself to be ASCII.
        # A tab is linear white space around "<" and ";" (§25.1).
        if _URI_CONTROL.search(value.replace("\t", " ")):
            raise ParseError("name-address contains a control character")
        _check_size("name-address", value, limits)
        if value == "*":
            return cls(wildcard=True, limits=limits)
        left, right = _angle_bounds(value)
        if left is None or right is None:
            if left is not None or right is not None:
                raise ParseError("name-address has an unmatched angle bracket")
            uri, _, remainder = value.partition(";")
            parameters = _parse_header_parameters(remainder) if remainder else ()
            _check_count("name-address parameters", parameters, limits)
            return cls(
                uri=_address_uri(uri.strip(" \t"), limits, tel_domain),
                parameters=parameters,
                limits=limits,
            )._keeping_tel(uri.strip(" \t"))
        remainder = value[right + 1 :].lstrip(" \t")
        if remainder and not remainder.startswith(";"):
            raise ParseError("name-address has data after its URI")
        parameters = _parse_header_parameters(remainder[1:])
        _check_count("name-address parameters", parameters, limits)
        return cls(
            uri=_address_uri(value[left + 1 : right], limits, tel_domain),
            display_name=_parse_display_name(value[:left].strip()),
            parameters=parameters,
            limits=limits,
        )._keeping_tel(value[left + 1 : right])

    def _keeping_tel(self, text: str) -> NameAddress:
        """Write a ``tel:`` URI back as it came, not as :attr:`uri` reads it."""
        if text[:4].lower() == "tel:":
            object.__setattr__(self, "_tel", text)
        return self

    @classmethod
    def parse_all(
        cls, values: str | Iterable[str], *, limits: Limits = DEFAULT_LIMITS
    ) -> tuple[NameAddress, ...]:
        """Parse comma-separated name-addresses from one or more header values.

        Commas inside quoted display names and inside ``<...>`` do not split.
        This is how Route, Record-Route and Contact lists are read.

        Raises:
            ParseError: an element is malformed or empty.
            LimitError: an element exceeds ``limits``.
        """
        if isinstance(values, str):
            values = (values,)
        return tuple(
            cls.parse(part.strip(" \t"), limits=limits)
            for value in values
            for part in _split_list(value)
        )

    @property
    def uri(self) -> URI:
        """The address. Every name-address has one except the ``*`` Contact.

        Raises:
            ValueError: this is the ``*`` Contact (:attr:`wildcard`).
        """
        if self._uri is None:
            raise ValueError("the '*' Contact has no URI")
        return self._uri

    def __repr__(self) -> str:
        return f"NameAddress({self.to_wire()!r})"

    def get_parameter(self, name: str) -> str | None:
        """Return the first value of header parameter ``name`` (case-insensitive)."""
        name = name.lower()
        return next(
            (value for key, value in self.parameters if key.lower() == name), None
        )

    @property
    def tag(self) -> str | None:
        """The ``tag`` parameter used to identify dialogs, or ``None``."""
        return self.get_parameter("tag")

    def to_wire(self) -> str:
        """Serialize for a SIP header. Always uses angle brackets."""
        return self._render(self._tel or (self._uri.to_wire() if self._uri else ""))

    def __str__(self) -> str:
        return self._render(self._tel or (str(self._uri) if self._uri else ""))

    def _render(self, uri_text: str) -> str:
        if self.wildcard:
            return "*"
        display = ""
        if self.display_name is not None:
            escaped = self.display_name.replace("\\", "\\\\").replace('"', '\\"')
            display = f'"{escaped}" '
        return f"{display}<{uri_text}>{_format_parameters(self.parameters)}"


def _split_list(value: str) -> list[str]:
    """Split on commas outside quoted strings and angle brackets."""
    parts: list[str] = []
    start = 0
    quoted = escaped = angled = False
    for index, character in enumerate(value):
        if escaped:
            escaped = False
        elif quoted and character == "\\":
            escaped = True
        elif character == '"' and not angled:
            quoted = not quoted
        elif not quoted and character in "<>":
            angled = character == "<"
        elif not quoted and not angled and character == ",":
            parts.append(value[start:index])
            start = index + 1
    parts.append(value[start:])
    if any(not part.strip(" \t") for part in parts):
        raise ParseError("name-address list has an empty element")
    return parts


def _angle_bounds(value: str) -> tuple[int | None, int | None]:
    """Find ``<`` and ``>`` outside quoted strings."""
    quoted = escaped = False
    left = right = None
    for index, character in enumerate(value):
        if escaped:
            escaped = False
        elif quoted and character == "\\":
            escaped = True
        elif character == '"':
            quoted = not quoted
        elif not quoted and character == "<":
            if left is not None:
                raise ParseError("name-address contains more than one '<'")
            left = index
        elif not quoted and character == ">":
            if right is not None:
                raise ParseError("name-address contains more than one '>'")
            right = index
    if quoted or escaped:
        raise ParseError("name-address has an unterminated quoted string")
    if left is not None and right is not None and right < left:
        raise ParseError("name-address angle brackets are out of order")
    return left, right


def _parse_display_name(value: str) -> str | None:
    if not value:
        return None
    if not value.startswith('"'):
        if any(character in '<>"' for character in value):
            raise ParseError("display name contains an invalid character")
        return value
    if len(value) < 2 or not value.endswith('"'):
        raise ParseError("display name has an unterminated quoted string")
    result: list[str] = []
    escaped = False
    for character in value[1:-1]:
        if escaped:
            result.append(character)
            escaped = False
        elif character == "\\":
            escaped = True
        elif character == '"':
            raise ParseError("display name contains an unescaped quote")
        else:
            result.append(character)
    if escaped:
        raise ParseError("display name ends with an incomplete escape")
    return "".join(result)
