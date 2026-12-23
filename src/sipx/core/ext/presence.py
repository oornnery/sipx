"""PIDF presence documents (RFC 3863), sans-I/O.

The body of a ``presence`` NOTIFY or PUBLISH::

    open_line = PresenceTuple("t1", "open", contact="sip:alice@192.0.2.1")
    body = Presence("pres:alice@example.com", (open_line,)).to_xml()
    assert parse_pidf(body).tuples == (open_line,)

Extension elements are ignored.

RFCs observed:

 * RFC 3863: Presence Information Data Format (PIDF)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, cast
from xml.etree.ElementTree import Element, SubElement  # nosec B405 # it only builds

from sipx.core.errors import ParseError
from sipx.core.ext import _xml
from sipx.core.limits import DEFAULT_LIMITS, Limits

CONTENT_TYPE = "application/pidf+xml"
NAMESPACE = "urn:ietf:params:xml:ns:pidf"
_CATEGORY = "invalid-pidf"
_NS = f"{{{NAMESPACE}}}"

type Basic = Literal["open", "closed"]


@dataclass(frozen=True, slots=True)
class PresenceTuple:
    """One ``<tuple>``. ``basic`` is ``None`` when the status omits it (§4.1.4)."""

    id: str
    basic: Basic | None = None
    contact: str | None = None
    note: str | None = None

    def __post_init__(self) -> None:
        if not self.id:
            raise ParseError("PIDF tuple needs an id", category=_CATEGORY)
        if self.basic not in (None, "open", "closed"):
            raise ParseError("PIDF basic is not open or closed", category=_CATEGORY)


@dataclass(frozen=True, slots=True)
class Presence:
    """A PIDF document: the presentity and its tuples."""

    entity: str
    tuples: tuple[PresenceTuple, ...] = ()

    def __post_init__(self) -> None:
        if not self.entity:
            raise ParseError("PIDF needs an entity", category=_CATEGORY)

    def to_xml(self) -> bytes:
        """The document as UTF-8 bytes.

        Raises:
            ParseError: a value holds a character XML cannot carry.
        """
        root = Element("presence", xmlns=NAMESPACE, entity=self.entity)
        for item in self.tuples:
            node = SubElement(root, "tuple", id=item.id)
            status = SubElement(node, "status")
            if item.basic is not None:
                SubElement(status, "basic").text = item.basic
            for name, value in (("contact", item.contact), ("note", item.note)):
                if value is not None:
                    SubElement(node, name).text = value
        return _xml.serialize(root, category=_CATEGORY)


def _tuple(node: Element) -> PresenceTuple:
    status = node.find(f"{_NS}status")
    if status is None:
        raise ParseError("PIDF tuple has no status", category=_CATEGORY)
    basic = status.findtext(f"{_NS}basic")
    contact = node.findtext(f"{_NS}contact")
    return PresenceTuple(
        node.get("id", ""),
        None if basic is None else cast(Basic, basic.strip()),
        None if contact is None else contact.strip(),
        node.findtext(f"{_NS}note"),
    )


def parse_pidf(data: bytes, *, limits: Limits = DEFAULT_LIMITS) -> Presence:
    """Parse an ``application/pidf+xml`` body.

    Raises:
        ParseError: not a PIDF document (``category == "invalid-pidf"``), or
            larger than ``limits.max_body_bytes`` (``LimitError``).
    """
    root = _xml.parse(data, limits=limits, category=_CATEGORY)
    if root.tag != f"{_NS}presence":
        raise ParseError("not a PIDF document", category=_CATEGORY)
    tuples = tuple(_tuple(node) for node in root.findall(f"{_NS}tuple"))
    return Presence(root.get("entity", ""), tuples)
