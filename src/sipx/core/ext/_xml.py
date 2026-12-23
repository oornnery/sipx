"""Bounded XML for the event package bodies: no DOCTYPE, so no entities."""

from __future__ import annotations

import re
from typing import Any
from xml.etree import ElementTree  # nosec B405 # expat parses, and refuses DOCTYPE
from xml.parsers import expat

from sipx.core.errors import LimitError, ParseError
from sipx.core.limits import Limits

_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _qualified(name: str) -> str:
    return "{" + name if "}" in name else name


def parse(data: bytes, *, limits: Limits, category: str) -> ElementTree.Element:
    """The root element of ``data``, with ``{namespace}local`` tags.

    Raises:
        LimitError: larger than ``limits.max_body_bytes``.
        ParseError: not well formed, or it declares a DOCTYPE.
    """
    if len(data) > limits.max_body_bytes:
        raise LimitError("XML body", limit=limits.max_body_bytes, actual=len(data))

    def refuse(*_: Any) -> None:
        raise ParseError("XML DOCTYPE is not allowed", category=category)

    builder = ElementTree.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    # Expat decodes first, so this holds in every encoding.
    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.StartElementHandler = lambda tag, attributes: builder.start(
        _qualified(tag), {_qualified(k): v for k, v in attributes.items()}
    )
    parser.EndElementHandler = lambda tag: builder.end(_qualified(tag))
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(data, True)
    except ParseError:
        raise
    except expat.ExpatError, LookupError, ValueError:
        # LookupError and ValueError: an encoding expat cannot decode.
        raise ParseError("XML is not well formed", category=category) from None
    return builder.close()


def serialize(root: ElementTree.Element, *, category: str) -> bytes:
    """``root`` as a UTF-8 document.

    Raises:
        ParseError: a value holds a character XML cannot carry.
    """
    for element in root.iter():
        for value in (element.text or "", *element.attrib.values()):
            if _NOT_XML.search(value):
                raise ParseError("value is not valid in XML", category=category)
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
