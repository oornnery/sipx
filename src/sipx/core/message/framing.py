"""Split a TCP/TLS byte stream into SIP messages (RFC 3261 §18.3).

On a stream there are no datagram boundaries: a message ends after its
header block plus ``Content-Length`` body bytes, and the next one starts
right after. :class:`StreamFramer` buffers what has arrived and returns each
complete message as bytes; :func:`sipx.core.message.parse_message` then validates
it.

It also recognises the RFC 5626 keepalive: a double CRLF ping between
messages is returned as :data:`PING` (the reader answers with a single CRLF),
and a lone CRLF pong is dropped.

A framing error cannot be recovered from, because the start of the next
message is unknown. The caller must close the connection when :meth:`feed`
raises.

RFCs observed:

 * RFC 3261: SIP: Session Initiation Protocol (§18.3, §20.14)
 * RFC 5626: Managing Client-Initiated Connections in SIP (§4.4.1)
"""

from __future__ import annotations

from sipx.core.errors import LimitError, ParseError
from sipx.core.limits import DEFAULT_LIMITS, Limits
from sipx.core.message.headers import canonical_name, parse_decimal

PING = b"\r\n\r\n"
"""Returned by :meth:`StreamFramer.feed` for an RFC 5626 keepalive ping."""
PONG = b"\r\n"
"""What to send back for a :data:`PING`."""


class StreamFramer:
    """Incremental framer for one connection."""

    __slots__ = ("_buffer", "_limits", "_scanned", "_total")

    def __init__(self, *, limits: Limits = DEFAULT_LIMITS) -> None:
        self._buffer = bytearray()
        self._limits = limits
        # Remembered across feeds, so small reads do not rescan the buffer:
        # where the CRLFCRLF search resumes, and the current message's size
        # once its header block is complete.
        self._scanned = 0
        self._total: int | None = None

    @property
    def pending(self) -> int:
        """Bytes buffered that do not yet form a complete message.

        A lone CRLF does not count: it is a pong, or half a ping.
        """
        return 0 if self._buffer == PONG else len(self._buffer)

    def feed(self, data: bytes) -> list[bytes]:
        """Add received bytes and return every message they complete.

        Raises:
            ParseError: the header block has no usable Content-Length.
            LimitError: a header block or message exceeds ``limits``.
        """
        buffer = self._buffer
        buffer += data
        frames: list[bytes] = []
        while buffer:
            if self._total is None:
                if buffer.startswith(PING):
                    del buffer[:4]
                    frames.append(PING)
                    continue
                if buffer.startswith(b"\r\n"):
                    if len(buffer) < 4 and PING.startswith(bytes(buffer)):
                        break  # might still become a ping
                    del buffer[:2]  # pong, or stray CRLF before a message
                    continue
                end = buffer.find(b"\r\n\r\n", self._scanned)
                header_limit = (
                    self._limits.max_start_line_bytes
                    + self._limits.max_header_block_bytes
                )
                if end < 0:
                    if len(buffer) > header_limit:
                        raise LimitError(
                            "stream header block",
                            limit=header_limit,
                            actual=len(buffer),
                        )
                    # The terminator may straddle reads: keep its first 3 bytes.
                    self._scanned = max(0, len(buffer) - 3)
                    break
                if end > header_limit:
                    raise LimitError(
                        "stream header block", limit=header_limit, actual=end
                    )
                total = end + 4 + _content_length(bytes(buffer[:end]), self._limits)
                maximum = self._limits.max_stream_message_bytes
                if total > maximum:
                    raise LimitError("stream message", limit=maximum, actual=total)
                self._total = total
            total = self._total
            if len(buffer) < total:
                break
            frames.append(bytes(buffer[:total]))
            del buffer[:total]
            self._scanned, self._total = 0, None
        return frames


def _content_length(header: bytes, limits: Limits) -> int:
    """Read Content-Length from a raw header block; it is required on streams."""
    found: int | None = None
    for line in header.split(b"\r\n")[1:]:
        name, colon, value = line.partition(b":")
        if not colon or line[:1] in (b" ", b"\t"):
            continue  # folded continuation or junk; parse_message will judge
        try:
            key = canonical_name(name.decode("ascii").strip(" \t"))
            text = value.decode("ascii")
        except UnicodeDecodeError:
            continue
        if key != "content-length":
            continue
        length = parse_decimal(
            text, field="Content-Length", maximum=limits.max_body_bytes
        )
        if found is not None and found != length:
            raise ParseError(
                "stream message has conflicting Content-Length headers",
                category="duplicate-content-length",
            )
        found = length
    if found is None:
        raise ParseError(
            "stream message has no Content-Length", category="content-length"
        )
    return found
