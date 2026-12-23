"""The ``dialog`` event package (RFC 4235), sans-I/O: busy lamp field.

A subscriber to ``Event: dialog`` gets NOTIFY bodies that list the calls of
the watched user::

    ringing = DialogEntry("d1", "early", direction="recipient")
    body = DialogInfo("sip:bob@example.com", 0, "full", (ringing,)).to_xml()
    assert parse_dialog_info(body).dialogs == (ringing,)

Only the attributes below are kept; targets, display names, the local identity
and extensions are ignored.

RFCs observed:

 * RFC 4235: An INVITE-Initiated Dialog Event Package for SIP
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, cast, get_args
from xml.etree.ElementTree import Element, SubElement  # nosec B405 # it only builds

from sipx.core.errors import ParseError
from sipx.core.ext import _xml
from sipx.core.limits import DEFAULT_LIMITS, Limits
from sipx.core.message.headers import parse_decimal

CONTENT_TYPE = "application/dialog-info+xml"
NAMESPACE = "urn:ietf:params:xml:ns:dialog-info"
MAX_VERSION = 2**32 - 1
_CATEGORY = "invalid-dialog-info"
_NS = f"{{{NAMESPACE}}}"

type DocumentState = Literal["full", "partial"]
type CallState = Literal["trying", "proceeding", "early", "confirmed", "terminated"]
type Direction = Literal["initiator", "recipient"]


def _check(value: object, alias: object, name: str) -> None:
    if value not in get_args(alias):
        raise ParseError(f"dialog-info {name} is invalid", category=_CATEGORY)


@dataclass(frozen=True, slots=True)
class DialogEntry:
    """One ``<dialog>``, its ``<state>`` and the identity of the ``remote`` side."""

    id: str
    state: CallState
    call_id: str | None = None
    local_tag: str | None = None
    remote_tag: str | None = None
    direction: Direction | None = None
    remote: str | None = None

    def __post_init__(self) -> None:
        if not self.id:
            raise ParseError("dialog-info dialog needs an id", category=_CATEGORY)
        _check(self.state, CallState.__value__, "state")
        if self.direction is not None:
            _check(self.direction, Direction.__value__, "direction")


@dataclass(frozen=True, slots=True)
class DialogInfo:
    """A dialog-info document. ``partial`` lists only what changed (§4.1)."""

    entity: str
    version: int
    state: DocumentState
    dialogs: tuple[DialogEntry, ...] = ()

    def __post_init__(self) -> None:
        if not self.entity:
            raise ParseError("dialog-info needs an entity", category=_CATEGORY)
        if not 0 <= self.version <= MAX_VERSION:
            raise ParseError("dialog-info version out of range", category=_CATEGORY)
        _check(self.state, DocumentState.__value__, "document state")

    def to_xml(self) -> bytes:
        """The document as UTF-8 bytes.

        Raises:
            ParseError: a value holds a character XML cannot carry.
        """
        root = Element(
            "dialog-info",
            xmlns=NAMESPACE,
            version=str(self.version),
            state=self.state,
            entity=self.entity,
        )
        for item in self.dialogs:
            optional = {
                "call-id": item.call_id,
                "local-tag": item.local_tag,
                "remote-tag": item.remote_tag,
                "direction": item.direction,
            }
            present = {k: v for k, v in optional.items() if v is not None}
            node = SubElement(root, "dialog", {"id": item.id, **present})
            SubElement(node, "state").text = item.state
            if item.remote is not None:
                remote = SubElement(node, "remote")
                SubElement(remote, "identity").text = item.remote
        return _xml.serialize(root, category=_CATEGORY)


def _entry(node: Element) -> DialogEntry:
    return DialogEntry(
        node.get("id", ""),
        cast(CallState, node.findtext(f"{_NS}state", "").strip()),
        node.get("call-id"),
        node.get("local-tag"),
        node.get("remote-tag"),
        cast("Direction | None", node.get("direction")),
        node.findtext(f"{_NS}remote/{_NS}identity", "").strip() or None,
    )


def parse_dialog_info(data: bytes, *, limits: Limits = DEFAULT_LIMITS) -> DialogInfo:
    """Parse an ``application/dialog-info+xml`` body.

    Raises:
        ParseError: not a dialog-info document
            (``category == "invalid-dialog-info"``), a ``version`` that is not
            a bounded number, or too large (``LimitError``).
    """
    root = _xml.parse(data, limits=limits, category=_CATEGORY)
    if root.tag != f"{_NS}dialog-info":
        raise ParseError("not a dialog-info document", category=_CATEGORY)
    return DialogInfo(
        root.get("entity", ""),
        parse_decimal(root.get("version", ""), field="version", maximum=MAX_VERSION),
        cast(DocumentState, root.get("state", "")),
        tuple(_entry(node) for node in root.findall(f"{_NS}dialog")),
    )
