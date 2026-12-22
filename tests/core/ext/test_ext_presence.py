import pytest

from sipx.core.errors import LimitError, ParseError
from sipx.core.ext.presence import Presence, PresenceTuple, parse_pidf
from sipx.core.limits import Limits

LAUGHS = (
    '<?xml version="1.0"?><!DOCTYPE presence [<!ENTITY a "ha">'
    '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
    '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>'
    '<presence xmlns="urn:ietf:params:xml:ns:pidf" entity="pres:a@b">'
    "<note>&c;</note></presence>"
)


def test_round_trip() -> None:
    document = Presence(
        "pres:alice@example.com",
        (
            PresenceTuple("t1", "open", "sip:alice@192.0.2.1", "<at & desk> é"),
            PresenceTuple("t2"),
        ),
    )
    assert parse_pidf(document.to_xml()) == document


def test_prefixed_namespace() -> None:
    body = (
        b'<p:presence xmlns:p="urn:ietf:params:xml:ns:pidf" entity="pres:a@b">'
        b'<p:tuple id="x"><p:status><p:basic> closed </p:basic></p:status>'
        b"</p:tuple></p:presence>"
    )
    assert parse_pidf(body).tuples == (PresenceTuple("x", "closed"),)


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16", "utf-16-le"])
def test_doctype_is_refused(encoding: str) -> None:
    with pytest.raises(ParseError, match="DOCTYPE"):
        parse_pidf(LAUGHS.encode(encoding))


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"<presence/>",
        b'<?xml version="1.0" encoding="nope"?><a/>',
        b'<?xml version="1.0" encoding="utf-32"?><a/>',
        b'<presence xmlns="urn:ietf:params:xml:ns:pidf"/>',
        b'<presence xmlns="urn:ietf:params:xml:ns:pidf" entity="a">'
        b'<tuple id="1"/></presence>',
        b'<presence xmlns="urn:ietf:params:xml:ns:pidf" entity="a">'
        b'<tuple id="1"><status><basic>busy</basic></status></tuple></presence>',
    ],
)
def test_bad_documents(body: bytes) -> None:
    with pytest.raises(ParseError) as error:
        parse_pidf(body)
    assert error.value.category == "invalid-pidf"


def test_limit_and_unserializable_value() -> None:
    with pytest.raises(LimitError):
        parse_pidf(Presence("pres:a@b").to_xml(), limits=Limits(max_body_bytes=10))
    with pytest.raises(ParseError):
        Presence("pres:\x00").to_xml()
