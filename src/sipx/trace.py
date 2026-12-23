"""SIP trace without credentials: :func:`redact`.

The event hooks of :class:`~sipx.AsyncUserAgent` see every message, and
``message.to_bytes()`` gives its raw form. Print it through :func:`redact`::

    def trace(message):
        print(sipx.redact(message))

    events = ("request", "provisional", "response",
              "incoming_request", "outgoing_response")
    ua = sipx.AsyncUserAgent(aor, event_hooks={name: [trace] for name in events})
"""

from __future__ import annotations

import re
from contextvars import ContextVar

from sipx.core.message import Request, Response
from sipx.core.message.headers import canonical_name

ENDS: ContextVar[tuple[tuple[str, int] | None, tuple[str, int]]] = ContextVar("ENDS")
"""This side's address and the other one's, while an event hook runs. The first
is ``None`` when the connection is gone."""

_AUTH = frozenset(
    {
        "authorization", "proxy-authorization", "www-authenticate",
        "proxy-authenticate", "authentication-info",
        "proxy-authentication-info",
    }
)  # fmt: skip
# Every other parameter of those headers is masked.
_SHOWN = frozenset(
    {"username", "realm", "uri", "algorithm", "qop", "nc", "stale", "userhash",
     "domain"}
)  # fmt: skip
# One comma-separated item; a quoted string keeps its commas.
_ITEM = re.compile(r'(?:"(?:\\.|[^"\\])*"?|[^,"])+')
_PARAMETER = re.compile(r'([\w.-]+)\s*=\s*("(?:\\.|[^"\\])*"|[^\s",]*)')
_PASSWORD = re.compile(r'(sips?:[^\s<>"@:]+):[^\s<>"@]*@', re.IGNORECASE)
# Credentials carried as a URI header field, as in a Refer-To.
_URI_AUTH = re.compile(
    r'([?&](?:proxy-)?authorization=)[^&>\s"]+', re.IGNORECASE
)  # fmt: skip
_TEXT = re.compile(
    r"(text/|message/sipfrag|application/(sdp|xml|json|dtmf|[\w.-]+\+(xml|json)))",
    re.IGNORECASE,
)


def redact(message: Request | Response | bytes) -> str:
    """The raw text of ``message`` with its credentials replaced by ``***``.

    Masked: every parameter of the authentication headers (``response``,
    ``nonce``, ``cnonce``, ``opaque``...) except the ones that only name the
    account and the algorithm; all the credentials of a scheme other than
    Digest; passwords in URIs. A body is shown as it is, SDP keys included,
    or as ``<N bytes>`` when it is not text, SDP, XML or JSON.
    """
    data = message if isinstance(message, bytes) else message.to_bytes()
    head, *rest = re.split(rb"\r?\n\r?\n", data, maxsplit=1)
    body = rest[0] if rest else b""
    text = re.sub(r"\r?\n[ \t]+", " ", head.decode(errors="replace"))
    lines = re.split(r"\r?\n", text)
    content_type = ""
    for index, line in enumerate(lines):
        name, colon, value = line.partition(":")
        key = canonical_name(name.strip())
        if key == "content-type":
            content_type = value.strip()
        if key in _AUTH:
            line = f"{name}{colon} {_mask(value.strip())}"
        lines[index] = _URI_AUTH.sub(r"\1***", _PASSWORD.sub(r"\1:***@", line))
    shown = body.decode(errors="replace")
    if body and not _TEXT.match(content_type):
        shown = f"<{len(body)} bytes>"
    return "\r\n".join([*lines, "", shown])


def _mask(value: str) -> str:
    scheme, *rest = value.split(None, 1) or [""]
    if "=" in scheme:  # Authentication-Info has no scheme
        return _parameters(value)
    if not rest:
        return "***"
    if scheme.lower() != "digest":
        return f"{scheme} ***"
    return f"{scheme} {_parameters(rest[0])}"


def _parameters(text: str) -> str:
    shown = []
    for item in _ITEM.findall(text):
        match = _PARAMETER.fullmatch(item.strip())
        if match is None:  # something else, another scheme's token perhaps
            shown.append("***")
        elif match[1].lower() in _SHOWN:
            shown.append(item.strip())
        else:
            shown.append(f"{match[1]}=***")
    return ", ".join(shown)
