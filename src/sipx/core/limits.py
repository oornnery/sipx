"""Size and count limits applied to untrusted input.

SIP messages arrive from the network, so every parser in sipx.core is bounded. The
defaults are generous for real traffic and small enough that a hostile peer
cannot make the parser allocate without bound.

Pass a custom :class:`Limits` to tighten or relax them::

    from sipx.core.limits import Limits
    from sipx.core.message.uri import URI

    URI.parse(text, limits=Limits(max_uri_bytes=512))
"""

from dataclasses import dataclass, fields


@dataclass(frozen=True, slots=True, kw_only=True)
class Limits:
    """Upper bounds for parsed input. Every field must be a positive int."""

    max_uri_bytes: int = 2048
    """Longest accepted URI or name-address, in bytes."""

    max_uri_parameters: int = 64
    """Most ``;name=value`` parameters on one URI or name-address."""

    max_start_line_bytes: int = 4096
    """Longest request line or status line."""

    max_header_line_bytes: int = 8192
    """Longest single header field, after unfolding."""

    max_header_block_bytes: int = 65536
    """Total size of all header fields in one message."""

    max_headers: int = 256
    """Most header fields in one message."""

    max_body_bytes: int = 196608
    """Largest message body."""

    max_datagram_bytes: int = 65535
    """Largest SIP message accepted from UDP."""

    max_stream_message_bytes: int = 262144
    """Largest SIP message accepted from TCP or TLS."""

    max_stream_connections: int = 1024
    """Most TCP or TLS connections one transport keeps; past that a server
    closes each new connection as soon as it is accepted."""

    max_stream_message_seconds: int = 32
    """Seconds a TCP or TLS peer has to send its first message after the
    connection opens, and to finish each message once it starts one; a
    connection that does not is closed. A send waits as long for a peer that
    does not read."""

    max_server_transactions: int = 10_000
    """Most received requests the agent keeps a transaction for at once; past
    that a new request is answered ``503 Service Unavailable``."""

    max_sdp_lines: int = 1024
    """Most lines in one SDP body."""

    max_sdp_line_bytes: int = 4096
    """Longest SDP line."""

    max_sdp_media: int = 64
    """Most ``m=`` sections in one SDP body."""

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            if type(value) is not int or value <= 0:
                raise ValueError(f"{field.name} must be a positive integer")


DEFAULT_LIMITS = Limits()
