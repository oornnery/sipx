from typing import cast

import pytest

import sipx.core.message.model as message_module
from sipx.core.errors import LimitError, ParseError, SipError
from sipx.core.limits import DEFAULT_LIMITS, Limits
from sipx.core.message import (
    Request,
    Response,
    new_branch,
    new_call_id,
    new_tag,
    parse_message,
    serialize_message,
)
from sipx.core.message.headers import Headers


def request_headers(*extra: tuple[str, str]) -> Headers:
    return Headers(
        [
            ("Via", "SIP/2.0/UDP client.example.com;branch=z9hG4bK-test"),
            ("Max-Forwards", "70"),
            ("From", "<sip:alice@example.com>;tag=from-tag"),
            ("To", "<sip:bob@example.com>"),
            ("Call-ID", "call@example.com"),
            ("CSeq", "1 OPTIONS"),
            *extra,
        ]
    )


def response_headers(*extra: tuple[str, str]) -> Headers:
    return Headers(
        [
            ("Via", "SIP/2.0/UDP client.example.com;branch=z9hG4bK-test"),
            ("From", "<sip:alice@example.com>;tag=from-tag"),
            ("To", "<sip:bob@example.com>;tag=to-tag"),
            ("Call-ID", "call@example.com"),
            ("CSeq", "1 OPTIONS"),
            *extra,
        ]
    )


def wire_request(
    *,
    headers: bytes = b"",
    body: bytes = b"",
    content_length: bytes | None = b"0",
) -> bytes:
    fields = (
        b"Via: SIP/2.0/UDP client.example.com;branch=z9hG4bK-test\r\n"
        b"Max-Forwards: 70\r\n"
        b"From: <sip:alice@example.com>;tag=from-tag\r\n"
        b"To: <sip:bob@example.com>\r\n"
        b"Call-ID: call@example.com\r\n"
        b"CSeq: 1 OPTIONS\r\n" + headers
    )
    if content_length is not None:
        fields += b"Content-Length: " + content_length + b"\r\n"
    return b"OPTIONS sip:bob@example.com SIP/2.0\r\n" + fields + b"\r\n" + body


def test_request_and_response_construction() -> None:
    request = Request("OPTIONS", "sip:bob@example.com", request_headers())
    response = Response(200, headers=response_headers())

    assert request.method == "OPTIONS"
    assert request.uri.host == "example.com"
    assert response.status_code == 200
    assert response.reason == "OK"
    assert request.issues == response.issues == ()


def test_new_request_fills_what_section_8_1_1_requires() -> None:
    request = Request.new(
        "INVITE",
        "sip:bob@example.com",
        from_='"Alice" <sip:alice@example.com>',
        contact="sip:alice@192.0.2.1:5070",
        content_type="application/sdp",
        headers={"Subject": "lunch"},
        body=b"v=0",
    )

    assert [name for name, _ in request.headers] == [
        "Max-Forwards",
        "From",
        "To",
        "Call-ID",
        "CSeq",
        "Contact",
        "Content-Type",
        "Subject",
    ]
    assert request.from_address.display_name == "Alice"
    assert request.from_address.tag
    assert request.to_address.uri == request.uri
    assert request.to_tag is None
    assert str(request.cseq) == "1 INVITE"
    assert request.headers["Contact"] == "<sip:alice@192.0.2.1:5070>"

    tagged = Request.new(
        "OPTIONS", "sip:bob@example.com", from_="<sip:a@x>;tag=t", call_id="c", cseq=7
    )
    assert tagged.from_address.tag == "t"
    assert (tagged.call_id, tagged.cseq.number) == ("c", 7)


def test_construction_accepts_incomplete_messages_for_testing() -> None:
    request = Request("OPTIONS", "sip:bob@example.com", {"Subject": "probe"})

    assert serialize_message(request) == (
        b"OPTIONS sip:bob@example.com SIP/2.0\r\n"
        b"Subject: probe\r\n"
        b"Content-Length: 0\r\n\r\n"
    )


@pytest.mark.parametrize(
    "factory",
    [
        lambda: Request("BAD METHOD", "sip:bob@example.com"),
        lambda: Response(99),
        lambda: Response(700),
        lambda: Response(200, "OK\r\nInjected: yes"),
    ],
)
def test_construction_rejects_unsafe_start_lines(factory) -> None:
    with pytest.raises(ParseError):
        factory()


def test_body_must_be_bytes() -> None:
    # No message match: a mypyc build rejects the type before our check.
    with pytest.raises(TypeError):
        Request("OPTIONS", "sip:bob@example.com", body=cast(bytes, bytearray()))


def test_serializer_replaces_caller_content_length_without_mutation() -> None:
    headers = request_headers(("l", "999"), ("Content-Length", "998"))
    request = Request("OPTIONS", "sip:bob@example.com", headers, b"hello")

    wire = serialize_message(request)

    assert wire.endswith(b"l: 5\r\n\r\nhello")
    assert wire.count(b"Content-Length") == 0
    assert headers.get_all("Content-Length") == ("999", "998")


def test_parse_request_response_and_round_trip() -> None:
    request = parse_message(wire_request())
    response_wire = (
        b"SIP/2.0 200 OK\r\n"
        b"Via: SIP/2.0/UDP client.example.com;branch=z9hG4bK-test\r\n"
        b"From: <sip:alice@example.com>;tag=from-tag\r\n"
        b"To: <sip:bob@example.com>;tag=to-tag\r\n"
        b"Call-ID: call@example.com\r\n"
        b"CSeq: 1 OPTIONS\r\n"
        b"Content-Length: 0\r\n\r\n"
    )
    response = parse_message(response_wire, transport="tcp")

    assert isinstance(request, Request)
    assert isinstance(response, Response)
    assert parse_message(request.to_bytes()) == request
    assert parse_message(response.to_bytes(), transport="tls") == response
    assert response.to_bytes() == response_wire


def test_compact_mixed_case_and_unknown_headers_are_preserved() -> None:
    wire = (
        b"OPTIONS sip:bob@example.com SIP/2.0\r\n"
        b"v: SIP/2.0/UDP client.example.com;branch=z9hG4bK-test\r\n"
        b"mAx-FoRwArDs: 70\r\n"
        b"f: <sip:alice@example.com>;tag=from-tag\r\n"
        b"t: <sip:bob@example.com>\r\n"
        b"i: call@example.com\r\n"
        b"CSeq: 1 OPTIONS\r\n"
        b"X-Unusual_Name: token%20value\r\n"
        b"l: 0\r\n\r\n"
    )

    message = parse_message(wire)

    assert next(iter(message.headers))[0] == "v"
    assert message.headers["Via"].startswith("SIP/2.0/UDP")
    assert message.headers["X-Unusual_Name"] == "token%20value"


def test_header_folding_is_unfolded_to_one_space() -> None:
    message = parse_message(wire_request(headers=b'X-Long: "one,\r\n\ttwo"\r\n'))

    assert message.headers["X-Long"] == '"one, two"'
    assert [issue.category for issue in message.issues] == ["header-folding"]


def test_udp_without_content_length_consumes_remaining_body() -> None:
    message = parse_message(wire_request(body=b"opaque\x00body", content_length=None))

    assert message.body == b"opaque\x00body"


@pytest.mark.parametrize("transport", ["tcp", "tls"])
def test_stream_transport_requires_content_length(transport) -> None:
    with pytest.raises(ParseError) as caught:
        parse_message(wire_request(content_length=None), transport=transport)

    assert caught.value.category == "content-length"


def test_udp_trailing_octets_are_discarded_with_safe_issue() -> None:
    message = parse_message(wire_request(body=b"bodyTRAIL", content_length=b"4"))

    assert message.body == b"body"
    assert [issue.category for issue in message.issues] == ["trailing-data"]
    assert "TRAIL" not in repr(message.issues[0])


@pytest.mark.parametrize(
    ("wire", "category"),
    [
        (wire_request(headers=b"l: 0\r\n"), "duplicate-content-length"),
        (wire_request(body=b"x", content_length=b"2"), "truncated-body"),
        (wire_request(content_length=b"999999999999"), "scalar-overflow"),
        (wire_request().replace(b"1 OPTIONS", b"1 INVITE"), "method-cseq-mismatch"),
        (
            wire_request().replace(b"Call-ID: call@example.com\r\n", b""),
            "missing-header",
        ),
        (
            wire_request(headers=b"CSeq: 2 OPTIONS\r\n"),
            "duplicate-header",
        ),
        (wire_request().replace(b"Via:", b"Broken Header:"), "invalid-header"),
        (wire_request().replace(b"\r\n", b"\n", 1), "line-ending"),
        (wire_request().replace(b"OPTIONS", b"OPT\x00IONS", 1), "control"),
        (wire_request().replace(b"SIP/2.0\r\n", b"SIP/3.0\r\n", 1), "version"),
        (wire_request().replace(b"sip:bob@", b"http:bob@", 1), "uri-scheme"),
        (wire_request().replace(b"branch", b"x;;", 1), "invalid-via"),
        (b"OPTIONS sip:bob@example.com SIP/2.0\r\nVia: x\r\n", "truncated-headers"),
    ],
)
def test_parser_rejects_unsafe_or_incoherent_wire(wire: bytes, category: str) -> None:
    with pytest.raises(ParseError) as caught:
        parse_message(wire)

    assert caught.value.category == category
    assert "example.com" not in str(caught.value)


def test_stream_parser_rejects_trailing_data() -> None:
    with pytest.raises(ParseError) as caught:
        parse_message(wire_request() + b"next", transport="tcp")

    assert caught.value.category == "trailing-data"


def test_message_repr_does_not_expose_peer_values() -> None:
    request = Request(
        "OPTIONS",
        "sip:private-user@secret.example",
        request_headers(("Authorization", "secret-token")),
        b"secret-body",
    )

    for text in (repr(request), repr(request.headers)):
        assert "private-user" not in text
        assert "secret" not in text


@pytest.mark.parametrize(
    ("limits", "wire", "transport", "resource"),
    [
        (Limits(max_start_line_bytes=34), wire_request(), "udp", "start line"),
        (
            Limits(max_body_bytes=3),
            wire_request(body=b"body", content_length=b"4"),
            "udp",
            "body",
        ),
        (Limits(max_datagram_bytes=10), wire_request(), "udp", "message"),
        (Limits(max_stream_message_bytes=10), wire_request(), "tcp", "message"),
        (Limits(max_headers=3), wire_request(), "udp", "header count"),
        (
            Limits(max_header_line_bytes=20),
            wire_request(headers=b"X-Long: " + b"a" * 20 + b"\r\n"),
            "udp",
            "header line",
        ),
    ],
)
def test_parser_applies_limits(
    limits: Limits, wire: bytes, transport, resource: str
) -> None:
    with pytest.raises(LimitError) as caught:
        parse_message(wire, transport=transport, limits=limits)

    assert caught.value.resource == resource


def test_serializer_enforces_body_and_message_limits() -> None:
    message = Request("OPTIONS", "sip:bob@example.com", request_headers(), b"body")

    with pytest.raises(LimitError, match="body"):
        serialize_message(message, limits=Limits(max_body_bytes=3))
    with pytest.raises(LimitError, match="message"):
        message.to_bytes(limits=Limits(max_stream_message_bytes=10))


def test_response_for_request_correlates_and_appends() -> None:
    request = Request(
        "OPTIONS", "sip:bob@example.com", request_headers(("X-Extra", "one"))
    )
    response = Response.for_request(
        request,
        200,
        to_tag="to-tag",
        headers={
            "Contact": "<sip:bob@client.example.com>",
            "Content-Type": "application/sdp",
        },
        body=b"answer",
    )

    assert response.reason == "OK"
    assert response.request is request
    assert response.body == b"answer"
    assert response.via.branch == "z9hG4bK-test"
    assert response.headers["To"] == "<sip:bob@example.com>;tag=to-tag"
    assert response.headers["CSeq"] == "1 OPTIONS"
    assert response.headers["Contact"] == "<sip:bob@client.example.com>"
    assert response.content_type == "application/sdp"
    assert "X-Extra" not in response.headers


def test_response_for_request_preserves_multiple_via_in_order() -> None:
    headers = Headers(
        [
            ("Via", "SIP/2.0/UDP proxy.example.com;branch=z9hG4bK-first"),
            *request_headers(),
        ]
    )
    request = Request("OPTIONS", "sip:bob@example.com", headers)

    response = Response.for_request(request, 100)

    assert response.headers.get_all("Via") == (
        "SIP/2.0/UDP proxy.example.com;branch=z9hG4bK-first",
        "SIP/2.0/UDP client.example.com;branch=z9hG4bK-test",
    )
    assert response.reason == "Trying"
    assert response.to_address.tag is None


def test_response_for_request_copies_record_route_in_dialog_responses() -> None:
    routes = ("<sip:p1.example.com;lr>", "<sip:p2.example.com;lr>")
    headers = Headers([*request_headers(), *(("Record-Route", r) for r in routes)])
    request = Request("INVITE", "sip:bob@example.com", headers)

    assert (
        Response.for_request(request, 180, to_tag="t").headers.get_all("Record-Route")
        == routes
    )
    assert (
        Response.for_request(request, 200, to_tag="t").headers.get_all("Record-Route")
        == routes
    )
    assert "Record-Route" not in Response.for_request(request, 100).headers
    assert "Record-Route" not in Response.for_request(request, 486).headers


@pytest.mark.parametrize("tag", ["tag", "TAG"])
def test_response_for_request_rejects_tagged_to(tag: str) -> None:
    headers = request_headers()
    headers.replace("To", f"<sip:bob@example.com>;{tag}=existing")
    request = Request("OPTIONS", "sip:bob@example.com", headers)

    with pytest.raises(ParseError, match="already has a tag"):
        Response.for_request(request, 200, to_tag="other")


def test_response_status_classes() -> None:
    assert Response(180).is_provisional and not Response(180).is_final
    assert Response(200).is_success and Response(200).is_final
    assert not Response(486).is_success


def test_message_views_expose_structured_headers() -> None:
    wire = wire_request(
        headers=b"Via: SIP/2.0/TCP proxy.example.com;branch=z9hG4bK-p2\r\n",
        body=b"hello",
        content_length=b"5",
    )
    request = parse_message(wire)

    assert request.call_id == "call@example.com"
    assert (request.cseq.number, request.cseq.method) == (1, "OPTIONS")
    assert request.from_address.uri.user == "alice"
    assert request.from_address.tag == "from-tag"
    assert [via.branch for via in request.vias] == ["z9hG4bK-test", "z9hG4bK-p2"]
    assert request.via.transport == "UDP"
    assert request.vias[1].host == "proxy.example.com"
    assert request.text() == "hello"


def test_message_text_is_strict_and_explicit() -> None:
    request = parse_message(wire_request(body=b"caf\xe9", content_length=b"4"))

    with pytest.raises(ParseError, match="utf-8"):
        request.text()
    assert request.text("latin-1") == "café"


def test_message_views_reject_invalid_header_values() -> None:
    request = Request(
        "OPTIONS",
        "sip:bob@example.com",
        {"From": "not a name-address", "Via": "garbage"},
    )

    with pytest.raises(SipError):
        _ = request.from_address
    with pytest.raises(SipError, match="Via"):
        _ = request.vias
    with pytest.raises(KeyError):
        _ = Request("OPTIONS", "sip:bob@example.com").via
    with pytest.raises(ParseError, match="To cannot"):
        _ = Request("OPTIONS", "sip:bob@example.com", {"To": "*"}).to_address


def test_identifiers_use_secrets_with_rfc_entropy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[int] = []

    def fake_token_hex(nbytes: int) -> str:
        seen.append(nbytes)
        return "ab" * nbytes

    monkeypatch.setattr(message_module, "token_hex", fake_token_hex)

    assert new_branch() == "z9hG4bK-" + "ab" * 12
    assert new_tag() == "ab" * 8
    assert new_call_id("example.com") == "ab" * 16 + "@example.com"
    assert new_call_id() == "ab" * 16
    assert seen == [12, 8, 16, 16]


def test_raise_for_status() -> None:
    from sipx.core.errors import StatusError
    from sipx.core.message import Response

    ok = Response(200)
    assert ok.raise_for_status() is ok
    assert Response(180).raise_for_status().status_code == 180
    with pytest.raises(StatusError) as caught:
        Response(486, "Busy <script>").raise_for_status()
    assert caught.value.response.status_code == 486
    assert "script" not in str(caught.value)


def test_response_status_classes_match_sipstatus() -> None:
    from sipx.core.message.status import SIPStatus

    names = ("provisional", "success", "redirection", "client_error")
    names += ("server_error", "global_failure")
    for status in SIPStatus:
        response = Response(status.value, status.phrase)
        for name in names:
            assert getattr(response, f"is_{name}") == getattr(status, f"is_{name}")
    assert Response(200, "OK").is_final and not Response(183, "x").is_final


def _refused(data: bytes, limits: Limits = DEFAULT_LIMITS) -> tuple[bytes, ParseError]:
    try:
        message_module.parse_message(data, limits=limits)
    except ParseError as error:
        return data, error
    raise AssertionError("expected a ParseError")


MALFORMED = (
    b"OPTIONS sip:bob@example.com SIP/2.0\r\n"
    b"v: SIP/2.0/UDP 192.0.2.1:5060;branch=z9hG4bK1\r\n"
    b"Via: SIP/2.0/UDP 192.0.2.9;branch=z9hG4bK0\r\n"
    b"From: <sip:alice@example.com>;tag=a\r\n"
    b"To: <sip:bob@example.com>\r\n"
    b"Call-ID: c1\r\n"
    b"CSeq: 1 OPTIONS\r\n"
    b"\r\n"
)  # no Max-Forwards


def test_bad_request_names_the_problem_and_echoes_the_routing_headers() -> None:
    response = message_module.bad_request(*_refused(MALFORMED))
    assert response is not None
    assert response.status_code == 400
    assert response.reason == "Max-Forwards header is missing"
    assert len(response.headers.get_all("Via")) == 2  # compact form included
    assert response.headers["Call-ID"] == "c1"
    assert response.headers["CSeq"] == "1 OPTIONS"
    assert response.to_address.tag is not None
    assert message_module.parse_message(response.to_bytes()).status_code == 400


@pytest.mark.parametrize(
    "data",
    [
        MALFORMED.replace(b"OPTIONS sip:bob@example.com", b"ACK sip:bob@example.com"),
        b"SIP/2.0 200 OK\r\nVia: SIP/2.0/UDP a;branch=z9hG4bK1\r\n\r\n",
        MALFORMED.replace(b"v: ", b"X-Not-Via: ").replace(b"Via: ", b"X-No: "),
        MALFORMED.replace(b"Call-ID: c1", b"Call-ID: c1\rInjected: yes"),
    ],
    ids=["ack", "response", "no-via", "bare-cr"],
)
def test_bad_request_drops_what_it_cannot_answer_safely(data: bytes) -> None:
    assert message_module.bad_request(*_refused(data)) is None


def test_bad_request_is_513_for_an_oversized_body() -> None:
    body = (
        MALFORMED.replace(
            b"CSeq: 1 OPTIONS\r\n",
            b"CSeq: 1 OPTIONS\r\nMax-Forwards: 70\r\nContent-Length: 50\r\n",
        )
        + b"x" * 50
    )
    data, error = _refused(body, Limits(max_body_bytes=10))
    response = message_module.bad_request(data, error)
    assert response is not None and response.status_code == 513


def test_bad_request_is_416_for_a_tel_request_uri() -> None:
    data = MALFORMED.replace(b"sip:bob@example.com SIP", b"tel:+15551234 SIP")
    response = message_module.bad_request(*_refused(data))
    assert response is not None and response.status_code == 416
    assert response.reason == "Unsupported URI Scheme"


def test_response_for_request_tags_a_tel_to() -> None:
    headers = request_headers()
    headers["To"] = "<tel:+5511>"
    request = Request("OPTIONS", "sip:+5511@example.com;user=phone", headers)
    response = Response.for_request(request, 404, to_tag="t")
    assert response.headers["To"] == "<tel:+5511>;tag=t"


def test_option_tags_reads_every_header_lower_cased() -> None:
    from sipx.core.message import Request, option_tags

    request = Request("INVITE", "sip:bob@example.com")
    request.headers.add("Require", "100rel, Timer")
    request.headers.add("Require", " ,path")
    request.headers.add("Supported", "replaces")
    assert option_tags(request) == {"100rel", "timer", "path"}
    assert option_tags(request, "Supported") == {"replaces"}
