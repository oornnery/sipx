"""SDP data model and parser (RFC 8866).

:class:`SessionDescription` holds the session-level lines and a list of
:class:`MediaDescription`; :func:`parse_sdp` builds one from a message body
within :class:`~sipx.core.limits.Limits`. ``to_bytes()`` writes it back in order.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from ipaddress import ip_address
from typing import Literal, cast

from sipx.core.errors import LimitError, ParseError
from sipx.core.limits import DEFAULT_LIMITS, Limits

type Direction = Literal["sendrecv", "sendonly", "recvonly", "inactive"]

DIRECTIONS: frozenset[str] = frozenset({"sendrecv", "sendonly", "recvonly", "inactive"})

_REVERSED_DIRECTION: dict[str, Direction] = {
    "sendrecv": "sendrecv",
    "sendonly": "recvonly",
    "recvonly": "sendonly",
    "inactive": "inactive",
}

TELEPHONE_EVENT = "telephone-event"
_MAX_PTIME = 200


@dataclass(frozen=True, slots=True)
class Codec:
    """One RTP payload format of a media section.

    ``name`` keeps the case used in the SDP; compare with :meth:`is_named`.
    """

    payload_type: int
    name: str
    clock_rate: int
    channels: int = 1
    fmtp: str | None = None

    def is_named(self, name: str) -> bool:
        """Case-insensitive name comparison, e.g. ``codec.is_named("pcmu")``."""
        return self.name.lower() == name.lower()

    @property
    def rtpmap(self) -> str:
        """The ``a=rtpmap`` value: ``"0 PCMU/8000"``."""
        channels = f"/{self.channels}" if self.channels != 1 else ""
        return f"{self.payload_type} {self.name}/{self.clock_rate}{channels}"


# Static audio payload types from RFC 3551 §6 that are still in use.
STATIC_CODECS = {
    0: Codec(0, "PCMU", 8000),
    3: Codec(3, "GSM", 8000),
    4: Codec(4, "G723", 8000),
    8: Codec(8, "PCMA", 8000),
    9: Codec(9, "G722", 8000),
    18: Codec(18, "G729", 8000),
}

OPUS = Codec(111, "opus", 48000, channels=2, fmtp="useinbandfec=1")
"""Opus with a customary dynamic payload type. RFC 7587 §7: the rtpmap
always says two channels, whatever is sent."""


@dataclass(frozen=True, slots=True)
class Origin:
    """The ``o=`` line (RFC 8866 §5.2)."""

    username: str
    session_id: int
    session_version: int
    address: str
    network_type: str = "IN"
    address_type: str = "IP4"

    def __str__(self) -> str:
        return (
            f"{self.username} {self.session_id} {self.session_version} "
            f"{self.network_type} {self.address_type} {self.address}"
        )


@dataclass(frozen=True, slots=True)
class Connection:
    """A ``c=`` line (RFC 8866 §5.7). ``address`` may carry ``/ttl`` suffixes."""

    address: str
    network_type: str = "IN"
    address_type: str = "IP4"

    @classmethod
    def for_address(cls, address: str) -> Connection:
        """Build ``IN IP4 address`` or ``IN IP6 address`` from an IP literal."""
        version = ip_address(address).version
        return cls(address, "IN", f"IP{version}")

    def __str__(self) -> str:
        return f"{self.network_type} {self.address_type} {self.address}"


type Attribute = tuple[str, str | None]
"""``a=name:value`` as ``(name, value)``; a flag such as ``a=sendrecv`` has ``None``."""


@dataclass(slots=True)
class MediaDescription:
    """One ``m=`` section and the lines that follow it."""

    media: str
    port: int
    protocol: str
    formats: list[str]
    port_count: int | None = None
    connection: Connection | None = None
    attributes: list[Attribute] = field(default_factory=list)
    other: list[tuple[str, str]] = field(default_factory=list)
    """Lines other than ``c=`` and ``a=`` (``i=``, ``b=``, ``k=``), in order."""

    def get_attribute(self, name: str) -> str | None:
        """Value of the first ``a=name``, or ``None``."""
        return next((value for key, value in self.attributes if key == name), None)

    def get_attributes(self, name: str) -> list[str | None]:
        """Values of every ``a=name`` line, in order; ``None`` for a flag."""
        return [value for key, value in self.attributes if key == name]

    @property
    def direction(self) -> Direction:
        """This section's direction; ``sendrecv`` when it has no direction attribute.

        In a session, :meth:`SessionDescription.direction_for` also applies the
        session-level one.
        """
        return _direction(self.attributes) or "sendrecv"

    def set_direction(self, direction: Direction) -> None:
        """Replace any direction attribute with ``direction``."""
        self.attributes = [
            item
            for item in self.attributes
            if not (item[1] is None and item[0] in DIRECTIONS)
        ]
        self.attributes.append((direction, None))

    @property
    def ptime(self) -> int | None:
        """Packet duration in milliseconds from ``a=ptime``, if valid.

        Values above 200 ms (no audio payload uses more, RFC 3551 §4.2;
        Opus stops at 120) are ignored like malformed ones: the session
        sizes every frame from it.
        """
        value = self.get_attribute("ptime")
        if value is None or not value.strip().isdecimal():
            return None
        ptime = int(value)
        return ptime if 0 < ptime <= _MAX_PTIME else None

    @property
    def is_rejected(self) -> bool:
        """Port 0 means the stream was rejected or disabled (RFC 3264 §6)."""
        return self.port == 0

    def codecs(self) -> list[Codec]:
        """Payload formats in ``m=`` order, with rtpmap and fmtp merged.

        Static payload types without an rtpmap use :data:`STATIC_CODECS`.
        Dynamic payload types without an rtpmap are skipped, since their
        encoding is unknown.
        """
        rtpmaps: dict[int, Codec] = {}
        fmtps: dict[int, str] = {}
        for name, value in self.attributes:
            if value is None:
                continue
            if name == "rtpmap":
                codec = _parse_rtpmap(value)
                if codec is not None:
                    rtpmaps.setdefault(codec.payload_type, codec)
            elif name == "fmtp":
                payload, _, parameters = value.partition(" ")
                if payload.isdecimal():
                    fmtps.setdefault(int(payload), parameters.strip())
        result: list[Codec] = []
        for item in self.formats:
            if not item.isdecimal():
                continue
            payload_type = int(item)
            codec = rtpmaps.get(payload_type) or STATIC_CODECS.get(payload_type)
            if codec is None:
                continue
            if payload_type in fmtps:
                codec = replace(codec, fmtp=fmtps[payload_type])
            result.append(codec)
        return result


@dataclass(slots=True)
class SessionDescription:
    """A parsed SDP body.

    Session-level lines that sipx.core does not model (``i=``, ``u=``, ``e=``,
    ``p=``, ``b=``, ``r=``, ``z=``, ``k=``) are kept in :attr:`other` and
    written back in RFC order.
    """

    origin: Origin
    session_name: str = "-"
    connection: Connection | None = None
    times: list[tuple[int, int]] = field(default_factory=lambda: [(0, 0)])
    attributes: list[Attribute] = field(default_factory=list)
    media: list[MediaDescription] = field(default_factory=list)
    other: list[tuple[str, str]] = field(default_factory=list)

    def copy(self) -> SessionDescription:
        """An independent copy: changing it never touches this description.

        Only the lists and media sections are copied; origin, connections
        and attribute tuples are immutable and shared. Unlike
        ``copy.deepcopy`` this also works when the module is compiled with
        mypyc, whose frozen classes cannot be rebuilt field by field.
        """
        media = [
            replace(
                m,
                formats=list(m.formats),
                attributes=list(m.attributes),
                other=list(m.other),
            )
            for m in self.media
        ]
        return replace(
            self,
            times=list(self.times),
            attributes=list(self.attributes),
            media=media,
            other=list(self.other),
        )

    @property
    def audio(self) -> MediaDescription | None:
        """The first audio section that was not rejected, or ``None``."""
        return next(
            (m for m in self.media if m.media == "audio" and not m.is_rejected), None
        )

    def connection_for(self, media: MediaDescription) -> Connection | None:
        """The connection that applies to ``media``: its own, else the session's."""
        return media.connection or self.connection

    def direction_for(self, media: MediaDescription) -> Direction:
        """The direction of ``media``: its own, else the session's (RFC 8866 §6.7)."""
        return _direction(media.attributes) or _direction(self.attributes) or "sendrecv"

    def to_bytes(self) -> bytes:
        """Serialize with CRLF line endings."""
        lines = ["v=0", f"o={self.origin}", f"s={self.session_name}"]
        lines += [f"{k}={v}" for k, v in self.other if k in "iuep"]
        if self.connection is not None:
            lines.append(f"c={self.connection}")
        lines += [f"b={v}" for k, v in self.other if k == "b"]
        for start, stop in self.times:
            lines.append(f"t={start} {stop}")
            lines += [f"r={v}" for k, v in self.other if k == "r"]
        lines += [f"{k}={v}" for k, v in self.other if k in "zk"]
        lines += _attribute_lines(self.attributes)
        for media in self.media:
            port = (
                media.port
                if media.port_count is None
                else (f"{media.port}/{media.port_count}")
            )
            lines.append(
                f"m={media.media} {port} {media.protocol} {' '.join(media.formats)}"
            )
            lines += [f"i={v}" for k, v in media.other if k == "i"]
            if media.connection is not None:
                lines.append(f"c={media.connection}")
            lines += [f"{k}={v}" for k, v in media.other if k in "bk"]
            lines += _attribute_lines(media.attributes)
        return ("\r\n".join(lines) + "\r\n").encode()

    def __str__(self) -> str:
        return self.to_bytes().decode()


def _direction(attributes: Iterable[Attribute]) -> Direction | None:
    for name, value in attributes:
        if value is None and name in DIRECTIONS:
            return cast(Direction, name)
    return None


def _attribute_lines(attributes: Iterable[Attribute]) -> list[str]:
    return [
        f"a={name}" if value is None else f"a={name}:{value}"
        for name, value in attributes
    ]


def _parse_rtpmap(value: str) -> Codec | None:
    payload, _, encoding = value.strip().partition(" ")
    parts = encoding.strip().split("/")
    if (
        not payload.isdecimal()
        or int(payload) > 127
        or len(parts) not in (2, 3)
        or not parts[0]
        or not parts[1].isdecimal()
        or (len(parts) == 3 and not parts[2].isdecimal())
    ):
        return None
    channels = int(parts[2]) if len(parts) == 3 else 1
    return Codec(int(payload), parts[0], int(parts[1]), channels)


def _error(message: str) -> ParseError:
    return ParseError(f"SDP {message}", category="sdp")


def parse_sdp(
    data: bytes | str, *, limits: Limits = DEFAULT_LIMITS
) -> SessionDescription:
    """Parse an SDP body.

    Raises:
        ParseError: the body is not valid SDP (``category == "sdp"``).
        LimitError: the body, a line, the line count or the media count
            exceeds ``limits``.
    """
    raw = data.encode() if isinstance(data, str) else data
    if len(raw) > limits.max_body_bytes:
        raise LimitError("SDP body", limit=limits.max_body_bytes, actual=len(raw))
    try:
        text = raw.decode()
    except UnicodeDecodeError as exc:
        raise _error("is not valid UTF-8") from exc
    lines = text.replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) > limits.max_sdp_lines:
        raise LimitError("SDP lines", limit=limits.max_sdp_lines, actual=len(lines))

    fields: list[tuple[str, str]] = []
    for line in lines:
        if len(line) > limits.max_sdp_line_bytes:
            raise LimitError(
                "SDP line", limit=limits.max_sdp_line_bytes, actual=len(line)
            )
        if len(line) < 2 or line[1] != "=" or not line[0].isalpha():
            raise _error("line is not 'x=value'")
        if any(ord(c) < 32 and c != "\t" for c in line) or "\r" in line:
            raise _error("line contains a control character")
        fields.append((line[0], line[2:]))

    if len(fields) < 3 or [k for k, _ in fields[:3]] != ["v", "o", "s"]:
        raise _error("must start with v=, o= and s=")
    if fields[0][1] != "0":
        raise _error("version must be 0")
    session = SessionDescription(
        origin=_parse_origin(fields[1][1]), session_name=fields[2][1], times=[]
    )
    current: MediaDescription | None = None
    for letter, value in fields[3:]:
        if letter == "m":
            if len(session.media) >= limits.max_sdp_media:
                raise LimitError(
                    "SDP media",
                    limit=limits.max_sdp_media,
                    actual=len(session.media) + 1,
                )
            current = _parse_media(value)
            session.media.append(current)
        elif letter == "a":
            name, colon, attribute_value = value.partition(":")
            if not name:
                raise _error("attribute has no name")
            target = current.attributes if current else session.attributes
            target.append((name, attribute_value if colon else None))
        elif letter == "c":
            connection = _parse_connection(value)
            if current is None:
                session.connection = connection
            else:
                current.connection = connection
        elif letter == "t" and current is None:
            session.times.append(_parse_time(value))
        elif letter in "vos":
            raise _error(f"repeats {letter}=")
        elif current is None:
            session.other.append((letter, value))
        else:
            current.other.append((letter, value))
    if not session.times:
        raise _error("has no t= line")
    for media in session.media:
        if session.connection_for(media) is None and not media.is_rejected:
            raise _error("media section has no connection address")
    return session


def _parse_origin(value: str) -> Origin:
    parts = value.split()
    if len(parts) != 6 or not parts[1].isdecimal() or not parts[2].isdecimal():
        raise _error("o= line is malformed")
    username, session_id, version, network_type, address_type, address = parts
    return Origin(
        username, int(session_id), int(version), address, network_type, address_type
    )


def _parse_connection(value: str) -> Connection:
    parts = value.split()
    if len(parts) != 3:
        raise _error("c= line is malformed")
    network_type, address_type, address = parts
    return Connection(address, network_type, address_type)


def _parse_time(value: str) -> tuple[int, int]:
    parts = value.split()
    if len(parts) != 2 or not all(part.isdecimal() for part in parts):
        raise _error("t= line is malformed")
    return int(parts[0]), int(parts[1])


def _parse_media(value: str) -> MediaDescription:
    parts = value.split()
    if len(parts) < 4:
        raise _error("m= line is malformed")
    media, port_text, protocol, *formats = parts
    port_text, slash, count_text = port_text.partition("/")
    if (
        not port_text.isdecimal()
        or int(port_text) > 65535
        or (slash and not count_text.isdecimal())
    ):
        raise _error("m= port is malformed")
    return MediaDescription(
        media=media,
        port=int(port_text),
        protocol=protocol,
        formats=formats,
        port_count=int(count_text) if slash else None,
    )
