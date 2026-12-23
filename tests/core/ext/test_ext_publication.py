import pytest

from sipx.core.errors import ParseError
from sipx.core.ext.publication import (
    etag_of,
    expires_of,
    min_expires_of,
    set_if_match,
)
from sipx.core.message import Request, Response

PUBLISH = Request(
    "PUBLISH",
    "sip:alice@example.com",
    headers=[
        ("Via", "SIP/2.0/UDP 192.0.2.1;branch=z9hG4bK1"),
        ("From", "<sip:alice@example.com>;tag=a"),
        ("To", "<sip:alice@example.com>"),
        ("Call-ID", "c"),
        ("CSeq", "1 PUBLISH"),
    ],
)


def response(status: int, *headers: tuple[str, str]) -> Response:
    return Response.for_request(PUBLISH, status, to_tag="t", headers=list(headers))


def test_etag_and_if_match() -> None:
    assert etag_of(response(200, ("SIP-ETag", "dx200xyz"))) == "dx200xyz"
    assert etag_of(response(200)) is None
    assert etag_of(response(412, ("SIP-ETag", "x"))) is None
    with pytest.raises(ParseError):
        etag_of(response(200, ("SIP-ETag", "a b")))
    request = Request("PUBLISH", PUBLISH.uri, headers=list(PUBLISH.headers))
    set_if_match(request, "dx200xyz")
    assert request.headers["SIP-If-Match"] == "dx200xyz"
    with pytest.raises(ParseError):
        set_if_match(request, "")


def test_expires() -> None:
    assert expires_of(response(200, ("Expires", "1800"))) == 1800
    assert min_expires_of(response(423, ("Min-Expires", "60"))) == 60
    assert expires_of(response(200)) is None
    for bad in ("soon", "9" * 5000, str(2**32)):
        with pytest.raises(ParseError):
            expires_of(response(200, ("Expires", bad)))
