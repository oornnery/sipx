"""SIP requests and responses: model, parser and serializer (RFC 3261 §7).

:class:`Request` and :class:`Response` hold a start line, a
:class:`~sipx.core.message.headers.Headers` collection and a body as raw bytes. Typed views
(``cseq``, ``vias``, ``from_address``, ...) parse the underlying header on
access, so the headers stay the single source of truth.

Construction only checks what keeps the wire format sound: the method is a
token, the reason phrase has no control characters, the body is bytes. It does
not require Via, CSeq or any other header, so tests can build deliberately
incomplete messages. :func:`parse_message` is the strict side: a message read
from the network must be complete and self-consistent, or it raises
:class:`~sipx.core.errors.ParseError` with a ``category`` that says why.

:func:`serialize_message` (and ``to_bytes()``) always writes a Content-Length
computed from the body, replacing whatever the caller put there.

The ``new_branch``, ``new_tag`` and ``new_call_id`` helpers produce identifiers
from :mod:`secrets`, with the entropy RFC 3261 asks for.

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§7, §8.1.1, §18.3, §25)
 * RFC 4475: SIP Torture Test Messages
 * RFC 5954: Essential Correction for IPv6 ABNF and URI Comparison in RFC 3261
"""

from __future__ import annotations

from dataclasses import dataclass
from secrets import token_hex

from sipx.core.errors import LimitError, ParseError, SipError, StatusError
from sipx.core.limits import DEFAULT_LIMITS, Limits
from sipx.core.message.headers import (
    BRANCH_MAGIC_COOKIE,
    CSeq,
    HeaderInput,
    Headers,
    Via,
    canonical_name,
    is_token,
    parse_decimal,
)
from sipx.core.message.status import reason_phrase
from sipx.core.message.uri import TEL_DOMAIN, URI, NameAddress

type TransportName = str
"""A transport token in lower case, as in Via and ``;transport=`` (RFC 3261
§18): ``"udp"``, ``"tcp"``, ``"tls"``, or one added with
:func:`sipx.core.transport.register_transport`."""

_MAX_CONTENT_LENGTH = (1 << 31) - 1


def new_branch() -> str:
    """Return a fresh Via branch: the RFC 3261 magic cookie plus 96 random bits."""
    return f"{BRANCH_MAGIC_COOKIE}-{token_hex(12)}"


def new_tag() -> str:
    """Return a fresh From/To tag with 64 random bits."""
    return token_hex(8)


def new_call_id(host: str | None = None) -> str:
    """Return a fresh Call-ID with 128 random bits, optionally ``@host``."""
    value = token_hex(16)
    return f"{value}@{host}" if host else value


@dataclass(frozen=True, slots=True)
class ParseIssue:
    """Something the parser accepted but had to fix, e.g. folded headers.

    The summary never contains peer data.
    """

    category: str
    summary: str


def _address(value: str, name: str) -> NameAddress:
    """From or To, which always carry a URI (only a Contact can be ``*``).

    Either may be ``tel:``; ``uri`` then reads it at :data:`TEL_DOMAIN`.
    """
    address = NameAddress.parse(value, tel_domain=TEL_DOMAIN)
    if address.wildcard:
        raise ParseError(f"{name} cannot be '*'", category="header")
    return address


def _validate_reason(reason: str) -> None:
    if any(
        (ord(character) < 32 and character != "\t") or ord(character) == 127
        for character in reason
    ):
        raise ParseError("reason phrase contains a control character")


class _Message:
    """Behavior shared by requests and responses."""

    __slots__ = ("body", "headers", "issues")

    headers: Headers
    body: bytes
    issues: tuple[ParseIssue, ...]

    @property
    def call_id(self) -> str:
        return self.headers.first("Call-ID")

    @property
    def cseq(self) -> CSeq:
        return CSeq.parse(self.headers.first("CSeq"))

    @property
    def from_address(self) -> NameAddress:
        return _address(self.headers.first("From"), "From")

    @property
    def to_address(self) -> NameAddress:
        return _address(self.headers.first("To"), "To")

    @property
    def to_tag(self) -> str | None:
        """The To tag; on a request it means the request is inside a dialog."""
        return self.to_address.tag

    @property
    def vias(self) -> tuple[Via, ...]:
        """Every via-parm, top first, across all Via fields."""
        return tuple(
            via for value in self.headers.get_all("Via") for via in Via.parse_all(value)
        )

    @property
    def via(self) -> Via:
        """The top Via. Raises :class:`KeyError` if there is none."""
        vias = self.vias
        if not vias:
            raise KeyError("header not found")
        return vias[0]

    @property
    def content_type(self) -> str | None:
        """The media type without parameters, lower-cased, e.g. ``application/sdp``."""
        value = self.headers.get("Content-Type")
        if value is None:
            return None
        return value.partition(";")[0].strip().lower()

    def text(self, encoding: str = "utf-8") -> str:
        """Decode the body. Raises :class:`ParseError` on undecodable bytes."""
        try:
            return self.body.decode(encoding)
        except UnicodeDecodeError as exc:
            raise ParseError(f"body is not valid {encoding}") from exc

    def to_bytes(self, *, limits: Limits = DEFAULT_LIMITS) -> bytes:
        """Serialize; see :func:`serialize_message`."""
        assert isinstance(self, Request | Response)  # noqa: S101 # nosec B101 # narrows self for ty
        return serialize_message(self, limits=limits)


class Request(_Message):
    """A SIP request.

    ``uri`` accepts text or a :class:`~sipx.core.message.uri.URI`. ``headers`` accepts a
    :class:`Headers` (used as is) or anything ``Headers()`` accepts (copied).
    """

    __slots__ = ("method", "uri")

    def __init__(
        self,
        method: str,
        uri: str | URI,
        headers: Headers | HeaderInput = (),
        body: bytes = b"",
    ) -> None:
        if not is_token(method):
            raise ParseError("method is not a token", category="invalid-start-line")
        if type(body) is not bytes:
            raise TypeError("body must be bytes")
        self.method = method
        self.uri = URI.parse(uri) if isinstance(uri, str) else uri
        self.headers = headers if isinstance(headers, Headers) else Headers(headers)
        self.body = body
        self.issues: tuple[ParseIssue, ...] = ()

    @classmethod
    def new(
        cls,
        method: str,
        uri: str | URI,
        *,
        from_: str | URI,
        to: str | URI | None = None,
        contact: str | URI | None = None,
        call_id: str | None = None,
        cseq: int = 1,
        content_type: str | None = None,
        headers: HeaderInput = (),
        body: bytes = b"",
    ) -> Request:
        """Build a request outside a dialog with the fields §8.1.1 requires.

        From gets a new tag unless it has one, To defaults to ``uri``,
        Call-ID to a new one, and Max-Forwards is 70. ``headers`` are
        appended after them. There is no Via: ``ClientTransaction`` adds it
        when it sends, and the serializer writes Content-Length. In a
        dialog, use :meth:`sipx.core.Dialog.create_request` instead.
        """
        target = URI.parse(uri) if isinstance(uri, str) else uri
        sender = NameAddress.parse(str(from_))
        fields = Headers(
            [
                ("Max-Forwards", "70"),
                (
                    "From",
                    sender.to_wire()
                    if sender.tag is not None
                    else f"{sender.to_wire()};tag={new_tag()}",
                ),
                ("To", NameAddress.parse(str(to or target)).to_wire()),
                ("Call-ID", call_id or new_call_id()),
                ("CSeq", str(CSeq(cseq, method))),
            ]
        )
        if contact is not None:
            fields.add("Contact", NameAddress.parse(str(contact)).to_wire())
        if content_type is not None:
            fields.add("Content-Type", content_type)
        for name, value in Headers(headers):
            fields.add(name, value)
        return cls(method, target, fields, body)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Request):
            return NotImplemented
        return (
            self.method == other.method
            and self.uri == other.uri
            and self.headers == other.headers
            and self.body == other.body
        )

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        # The URI and headers may identify users or carry credentials.
        return (
            f"<Request {self.method} headers={len(self.headers)} body={len(self.body)}>"
        )


class Response(_Message):
    """A SIP response.

    ``reason`` defaults to the standard phrase for ``status_code``.

    Attributes:
        request: the request this answers, when known. Set by the client.
        history: earlier responses to the same request, oldest first:
            provisional 1xx answers and 401/407 challenges that were retried.
            Set by the client.
    """

    __slots__ = ("history", "reason", "request", "status_code")

    def __init__(
        self,
        status_code: int,
        reason: str | None = None,
        headers: Headers | HeaderInput = (),
        body: bytes = b"",
    ) -> None:
        # SIPStatus members are ints; bool is not a status code.
        if (
            not isinstance(status_code, int)
            or isinstance(status_code, bool)
            or not 100 <= status_code <= 699
        ):
            raise ParseError(
                "status code must be between 100 and 699",
                category="invalid-start-line",
            )
        if reason is None:
            reason = reason_phrase(status_code)
        _validate_reason(reason)
        if type(body) is not bytes:
            raise TypeError("body must be bytes")
        self.status_code = int(status_code)
        self.reason = reason
        self.headers = headers if isinstance(headers, Headers) else Headers(headers)
        self.body = body
        self.issues: tuple[ParseIssue, ...] = ()
        self.request: Request | None = None
        self.history: list[Response] = []

    @classmethod
    def for_request(
        cls,
        request: Request,
        status_code: int,
        reason: str | None = None,
        *,
        to_tag: str | None = None,
        headers: HeaderInput = (),
        body: bytes = b"",
    ) -> Response:
        """Build a response that matches ``request`` (RFC 3261 §8.2.6.2).

        Copies every Via in order, plus From, To, Call-ID and CSeq. ``to_tag``
        adds a tag to the To header; it is an error if To already has one.
        A 101-299 response also copies Record-Route, so the caller learns
        the route set of the dialog (§12.1.1). ``headers`` are appended
        after the copied fields.
        """
        to_value = request.headers.first("To")
        if to_tag is not None:
            # Only the tag is read: a tel: To (RFC 3966) is fine here.
            if NameAddress.parse(to_value, tel_domain=TEL_DOMAIN).tag is not None:
                raise ParseError("To header already has a tag")
            to_value = f"{to_value};tag={to_tag}"
        copied = Headers([("Via", value) for value in request.headers.get_all("Via")])
        copied.add("From", request.headers.first("From"))
        copied.add("To", to_value)
        copied.add("Call-ID", request.headers.first("Call-ID"))
        copied.add("CSeq", request.headers.first("CSeq"))
        if 100 < status_code < 300:
            for value in request.headers.get_all("Record-Route"):
                copied.add("Record-Route", value)
        for name, value in Headers(headers):
            copied.add(name, value)
        response = cls(status_code, reason, copied, body)
        response.request = request
        return response

    @property
    def is_provisional(self) -> bool:
        """1xx."""
        return self.status_code < 200

    @property
    def is_final(self) -> bool:
        """2xx to 6xx."""
        return self.status_code >= 200

    @property
    def is_success(self) -> bool:
        """2xx."""
        return 200 <= self.status_code < 300

    @property
    def is_redirection(self) -> bool:
        """3xx: try the Contact URIs instead (RFC 3261 §21.3)."""
        return 300 <= self.status_code < 400

    @property
    def is_client_error(self) -> bool:
        """4xx: this request fails as sent; another may succeed (§21.4)."""
        return 400 <= self.status_code < 500

    @property
    def is_server_error(self) -> bool:
        """5xx: this server failed; another may succeed (§21.5)."""
        return 500 <= self.status_code < 600

    @property
    def is_global_failure(self) -> bool:
        """6xx: the request fails everywhere; do not try other servers (§21.6)."""
        return self.status_code >= 600

    def raise_for_status(self) -> Response:
        """Return ``self`` if 1xx or 2xx, else raise :class:`StatusError`."""
        if self.status_code >= 300:
            raise StatusError(self, f"request failed with status {self.status_code}")
        return self

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Response):
            return NotImplemented
        return (
            self.status_code == other.status_code
            and self.reason == other.reason
            and self.headers == other.headers
            and self.body == other.body
        )

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        return f"<Response {self.status_code} {self.reason}>"


type Message = Request | Response


def serialize_message(message: Message, *, limits: Limits = DEFAULT_LIMITS) -> bytes:
    """Encode ``message`` for the wire.

    Content-Length is always derived from the body. An existing Content-Length
    (or ``l``) field keeps its position and spelling; otherwise one is appended.

    Raises:
        LimitError: the start line, body or whole message exceeds ``limits``.
    """
    if len(message.body) > limits.max_body_bytes:
        raise LimitError("body", limit=limits.max_body_bytes, actual=len(message.body))
    if isinstance(message, Request):
        start_line = f"{message.method} {message.uri.to_wire()} SIP/2.0"
    else:
        start_line = f"SIP/2.0 {message.status_code:03d} {message.reason}"
    encoded_start = start_line.encode()
    if len(encoded_start) > limits.max_start_line_bytes:
        raise LimitError(
            "start line", limit=limits.max_start_line_bytes, actual=len(encoded_start)
        )

    fields = list(message.headers)
    lengths = [
        index
        for index, (name, _) in enumerate(fields)
        if canonical_name(name) == "content-length"
    ]
    length_field = ("Content-Length", str(len(message.body)))
    if lengths:
        length_field = (fields[lengths[0]][0], length_field[1])
        fields[lengths[0]] = length_field
        for index in reversed(lengths[1:]):
            del fields[index]
    else:
        fields.append(length_field)

    wire = bytearray(encoded_start + b"\r\n")
    for name, value in fields:
        wire += f"{name}: {value}\r\n".encode()
    wire += b"\r\n"
    wire += message.body
    if len(wire) > limits.max_stream_message_bytes:
        raise LimitError(
            "message", limit=limits.max_stream_message_bytes, actual=len(wire)
        )
    return bytes(wire)


def parse_message(
    data: bytes, *, transport: TransportName = "udp", limits: Limits = DEFAULT_LIMITS
) -> Message:
    """Parse exactly one complete SIP message.

    ``transport`` changes two rules (RFC 3261 §18.3): on TCP and TLS a
    Content-Length is required and no bytes may follow the body, because the
    next message starts there. On UDP a missing Content-Length means "the rest
    of the datagram", and trailing bytes are dropped with a :class:`ParseIssue`.
    WebSocket (``ws``, ``wss``) frames each message, so Content-Length is
    optional as on UDP, but trailing bytes are an error as on TCP.

    The message must have Via, From, To, Call-ID and CSeq (requests also need
    Max-Forwards, and a CSeq method equal to the request method), with exactly
    one of each except Via.

    Raises:
        ParseError: the data is not one valid SIP message. ``category`` says why.
        LimitError: the data exceeds ``limits``.
    """
    maximum = (
        limits.max_datagram_bytes
        if transport == "udp"
        else limits.max_stream_message_bytes
    )
    if len(data) > maximum:
        raise LimitError("message", limit=maximum, actual=len(data))

    boundary = data.find(b"\r\n\r\n")
    if boundary < 0:
        raise ParseError(
            "header section is not terminated by an empty line",
            category="truncated-headers",
        )
    head = data[:boundary]
    remaining = data[boundary + 4 :]
    if b"\x00" in head:
        raise ParseError("header section contains NUL", category="control")
    if b"\r" in head.replace(b"\r\n", b"") or b"\n" in head.replace(b"\r\n", b""):
        raise ParseError("header section has a bare CR or LF", category="line-ending")

    start_line, *header_lines = head.split(b"\r\n")
    if not start_line:
        raise ParseError("start line is missing", category="invalid-start-line")
    if len(start_line) > limits.max_start_line_bytes:
        raise LimitError(
            "start line", limit=limits.max_start_line_bytes, actual=len(start_line)
        )
    headers, issues = _parse_headers(header_lines, limits)
    length = _content_length(headers, transport, len(remaining), limits)
    if len(remaining) < length:
        raise ParseError(
            "body is shorter than Content-Length", category="truncated-body"
        )
    if len(remaining) > length:
        if transport != "udp":
            # On a stream, extra bytes belong to the next message. Accepting
            # them here would desynchronize the framing.
            raise ParseError(
                "data follows the body on a stream", category="trailing-data"
            )
        issues.append(
            ParseIssue("trailing-data", f"dropped {len(remaining) - length} bytes")
        )

    message = _parse_start_line(start_line, headers, remaining[:length], limits)
    _check_required_headers(message)
    message.issues = tuple(issues)
    return message


_ECHOED = ("Via", "From", "To", "Call-ID", "CSeq")


def bad_request(
    data: bytes, error: ParseError, *, limits: Limits = DEFAULT_LIMITS
) -> Response | None:
    """The response to a request :func:`parse_message` refused, or ``None``.

    RFC 3261 §8.2 and §21.4.1: a malformed request is answered ``400`` with
    a reason phrase naming the problem (the :class:`ParseError` text, which
    never quotes peer data); one larger than ``limits`` allows is answered
    ``513 Message Too Large`` (§21.5.11), and one for a ``tel:`` or other
    non-SIP Request-URI ``416 Unsupported URI Scheme`` (§8.2.2.1). Via, From, To, Call-ID and CSeq
    are copied as found, the first value of each, so the response reaches
    the sender and matches its transaction; To gets a tag (§8.2.6.2).

    ``None`` means drop the data silently: it is a response (§18.1.2), an
    ACK (never answered, §17.1.1.3), or it has no Via to answer through.
    Values that would not be safe to send back, such as ones carrying
    control characters, end in ``None`` too.
    """
    boundary = data.find(b"\r\n\r\n")
    lines = (data if boundary < 0 else data[:boundary]).split(b"\r\n")
    method = lines[0].split(b" ", 1)[0]
    if method.startswith(b"SIP/") or method == b"ACK":
        return None
    found: dict[str, list[str]] = {}
    wanted = {canonical_name(name): name for name in _ECHOED}
    for line in lines[1:]:
        field, colon, value = line.partition(b":")
        try:
            key = canonical_name(field.strip(b" \t").decode())
            text = value.strip(b" \t").decode()
        except UnicodeDecodeError:
            continue
        if colon and key in wanted:
            found.setdefault(key, []).append(text)
    if "via" not in found:
        return None
    too_large = isinstance(error, LimitError) and error.resource in ("message", "body")
    if too_large:
        status, reason = 513, "Message Too Large"
    elif error.category == "uri-scheme":
        status, reason = 416, "Unsupported URI Scheme"
    else:
        status, reason = 400, str(error)
    try:
        headers = Headers([("Via", via) for via in found["via"]], limits=limits)
        for key, name in wanted.items():
            if key != "via" and key in found:
                headers.add(name, found[key][0])
        to = headers.get("To")
        if to is not None and ";tag=" not in to.lower():
            headers.replace("To", f"{to};tag={new_tag()}")
        response = Response(status, reason[:1].upper() + reason[1:], headers)
    except SipError:
        return None
    return response


def _decode(value: bytes, category: str) -> str:
    try:
        return value.decode()
    except UnicodeDecodeError as exc:
        raise ParseError("text is not valid UTF-8", category=category) from exc


def _parse_headers(
    lines: list[bytes], limits: Limits
) -> tuple[Headers, list[ParseIssue]]:
    unfolded: list[bytes] = []
    issues: list[ParseIssue] = []
    for line in lines:
        if line.startswith((b" ", b"\t")):
            # Obsolete line folding (RFC 3261 §7.3.1): join with one space.
            if not unfolded:
                raise ParseError(
                    "continuation line has no header", category="invalid-header"
                )
            unfolded[-1] += b" " + line.lstrip(b" \t")
            issues.append(ParseIssue("header-folding", "unfolded a folded header"))
        else:
            unfolded.append(line)
        if len(unfolded[-1]) > limits.max_header_line_bytes:
            raise LimitError(
                "header line",
                limit=limits.max_header_line_bytes,
                actual=len(unfolded[-1]),
            )
    headers = Headers(limits=limits)
    for line in unfolded:
        name, colon, value = line.partition(b":")
        if not colon:
            raise ParseError("header has no colon", category="invalid-header")
        headers.add(
            _decode(name.rstrip(b" \t"), "invalid-header"),
            _decode(value.strip(b" \t"), "invalid-header"),
        )
    return headers, issues


def _content_length(
    headers: Headers, transport: TransportName, available: int, limits: Limits
) -> int:
    values = headers.get_all("Content-Length")
    if len(values) > 1:
        raise ParseError(
            "more than one Content-Length", category="duplicate-content-length"
        )
    if not values:
        # Datagrams and WebSocket messages are framed already (RFC 7118 §5).
        if transport in ("tcp", "tls"):
            raise ParseError(
                "Content-Length is required on streams", category="content-length"
            )
        length = available
    else:
        length = parse_decimal(
            values[0], field="Content-Length", maximum=_MAX_CONTENT_LENGTH
        )
    if length > limits.max_body_bytes:
        raise LimitError("body", limit=limits.max_body_bytes, actual=length)
    return length


def _parse_start_line(
    line: bytes, headers: Headers, body: bytes, limits: Limits
) -> Message:
    if line.startswith(b"SIP/"):
        version, _, rest = line.partition(b" ")
        status, _, reason = rest.partition(b" ")
        if version != b"SIP/2.0":
            raise ParseError("unsupported SIP version", category="version")
        if len(status) != 3 or not status.isdigit():  # bytes: ASCII only
            raise ParseError("status code is malformed", category="invalid-start-line")
        return Response(
            int(status), _decode(reason, "invalid-start-line"), headers, body
        )

    parts = line.split(b" ")
    if len(parts) != 3:
        raise ParseError("request line is malformed", category="invalid-start-line")
    method, uri, version = parts
    if version != b"SIP/2.0":
        raise ParseError("unsupported SIP version", category="version")
    scheme = uri.partition(b":")[0].lower()
    if scheme not in (b"sip", b"sips") and scheme.isalpha():
        # Any absoluteURI is a valid Request-URI; this UA serves only SIP
        # ones, which §8.2.2.1 answers with 416.
        raise ParseError("Request-URI scheme is not supported", category="uri-scheme")
    try:
        parsed_uri = URI.parse(_decode(uri, "invalid-uri"), limits=limits)
    except LimitError:
        raise
    except ParseError as exc:
        raise ParseError("Request-URI is invalid", category="invalid-uri") from exc
    return Request(_decode(method, "invalid-start-line"), parsed_uri, headers, body)


def _check_required_headers(message: Message) -> None:
    required = ["Via", "From", "To", "Call-ID", "CSeq"]
    if isinstance(message, Request):
        required.append("Max-Forwards")
    headers = message.headers
    for name in required:
        count = len(headers.get_all(name))
        if count == 0:
            raise ParseError(f"{name} header is missing", category="missing-header")
        if count > 1 and name != "Via":
            raise ParseError(f"{name} header is repeated", category="duplicate-header")
    call_id = headers.first("Call-ID")
    if not call_id or any(character.isspace() for character in call_id):
        raise ParseError("Call-ID is malformed", category="invalid-call-id")
    cseq = message.cseq
    if isinstance(message, Request):
        parse_decimal(headers.first("Max-Forwards"), field="Max-Forwards", maximum=255)
        if cseq.method != message.method:
            raise ParseError(
                "CSeq method does not match the request method",
                category="method-cseq-mismatch",
            )
    message.vias  # noqa: B018 - validates every Via value


def option_tags(message: Request | Response, name: str = "Require") -> set[str]:
    """Option tags listed in all ``name`` headers, lower-cased (RFC 3261 §20.32)."""
    return {
        tag.strip().lower()
        for value in message.headers.get_all(name)
        for tag in value.split(",")
        if tag.strip()
    }
