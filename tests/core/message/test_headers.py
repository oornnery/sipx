import pytest

from sipx.core.errors import LimitError, ParseError
from sipx.core.limits import Limits
from sipx.core.message import headers as headers_module
from sipx.core.message.headers import CSeq, Headers, Via, canonical_name


def test_headers_preserve_order_multiplicity_and_wire_names() -> None:
    headers = Headers(
        [
            ("v", "SIP/2.0/UDP first.example.com"),
            ("X-Trace", "one"),
            ("Via", "SIP/2.0/TCP second.example.com"),
        ]
    )

    assert list(headers) == [
        ("v", "SIP/2.0/UDP first.example.com"),
        ("X-Trace", "one"),
        ("Via", "SIP/2.0/TCP second.example.com"),
    ]
    assert headers.first("VIA") == "SIP/2.0/UDP first.example.com"
    assert headers["via"] == "SIP/2.0/UDP first.example.com"
    assert headers.get_all("Via") == (
        "SIP/2.0/UDP first.example.com",
        "SIP/2.0/TCP second.example.com",
    )


def test_replace_keeps_first_position_and_removes_aliases() -> None:
    headers = Headers([("X-A", "1"), ("l", "4"), ("X-B", "2"), ("Content-Length", "5")])

    headers.replace("Content-Length", "9")

    assert list(headers) == [("X-A", "1"), ("Content-Length", "9"), ("X-B", "2")]


def test_get_returns_first_alias_or_default() -> None:
    missing = object()
    headers = Headers([("v", "first"), ("Via", "second")])

    assert headers.get("VIA") == "first"
    assert headers.get("Contact") is None
    assert headers.get("Contact", missing) is missing


def test_prepend_preserves_wire_name_and_validates_atomically() -> None:
    headers = Headers([("Via", "second")], limits=Limits(max_headers=2))

    headers.prepend("v", "first")

    assert list(headers) == [("v", "first"), ("Via", "second")]
    with pytest.raises(LimitError):
        headers.prepend("X-Extra", "blocked")
    assert list(headers) == [("v", "first"), ("Via", "second")]


def test_delete_removes_all_aliases_and_missing_is_safe() -> None:
    headers = Headers([("X-A", "1"), ("l", "4"), ("Content-Length", "5")])

    del headers["CONTENT-LENGTH"]

    assert list(headers) == [("X-A", "1")]
    with pytest.raises(KeyError, match="header not found"):
        del headers["Content-Length"]
    with pytest.raises(ParseError):
        del headers["Bad Name"]


def test_mutations_and_copy_are_independent() -> None:
    headers = Headers([("X-A", "1")])
    copied = headers.copy()

    headers.add("X-A", "2")
    headers.add("X-B", "3")
    headers.update([("X-A", "4"), ("X-C", "5")])
    headers["X-B"] = "6"

    assert headers.get_all("X-A") == ("4",)
    assert headers["X-B"] == "6"
    assert headers["X-C"] == "5"
    assert list(copied) == [("X-A", "1")]


def test_bulk_update_is_atomic_on_invalid_input() -> None:
    headers = Headers([("X-A", "1")])

    with pytest.raises(ParseError):
        headers.update([("X-A", "2"), ("X-B", "bad\r\nvalue")])

    assert list(headers) == [("X-A", "1")]


def test_update_keeps_every_value_of_a_repeated_name() -> None:
    headers = Headers([("Route", "<sip:old>"), ("X-A", "1")])

    headers.update([("Route", "<sip:p1;lr>"), ("Route", "<sip:p2;lr>")])

    assert headers.get_all("Route") == ("<sip:p1;lr>", "<sip:p2;lr>")
    assert headers["X-A"] == "1"


def test_a_list_in_a_mapping_is_a_repeated_field() -> None:
    headers = Headers({"Via": ["SIP/2.0/UDP a", "SIP/2.0/UDP b"], "Max-Forwards": "70"})

    assert list(headers) == [
        ("Via", "SIP/2.0/UDP a"),
        ("Via", "SIP/2.0/UDP b"),
        ("Max-Forwards", "70"),
    ]
    headers.update({"Via": ("SIP/2.0/UDP c",)})
    assert headers.get_all("Via") == ("SIP/2.0/UDP c",)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("Bad Name", "safe"),
        ("Bad:Name", "safe"),
        ("X-Test", "one\r\nInjected: yes"),
        ("X-Test", "one\nInjected: yes"),
        ("X-Test", "one\x00two"),
        ("X-Test", "one\x1ftwo"),
    ],
)
def test_constructor_rejects_invalid_or_injectable_fields(
    name: str, value: str
) -> None:
    with pytest.raises(ParseError):
        Headers([(name, value)])


@pytest.mark.parametrize("operation", ["add", "prepend", "replace", "set", "update"])
def test_every_mutation_path_rejects_injection(operation: str) -> None:
    headers = Headers([("X-Safe", "value")])

    with pytest.raises(ParseError):
        match operation:
            case "add":
                headers.add("X-Bad", "value\r\nInjected: yes")
            case "prepend":
                headers.prepend("X-Bad", "value\r\nInjected: yes")
            case "replace":
                headers.replace("X-Bad", "value\r\nInjected: yes")
            case "set":
                headers["X-Bad"] = "value\r\nInjected: yes"
            case "update":
                headers.update([("X-Bad", "value\r\nInjected: yes")])


@pytest.mark.parametrize(
    ("count", "accepted"),
    [(1, True), (2, True), (3, False)],
)
def test_header_count_limit_boundaries(count: int, accepted: bool) -> None:
    fields = [(f"X-{index}", "value") for index in range(count)]
    limits = Limits(max_headers=2)

    if accepted:
        assert len(Headers(fields, limits=limits)) == count
    else:
        with pytest.raises(LimitError):
            Headers(fields, limits=limits)


@pytest.mark.parametrize(
    ("size", "accepted"),
    [(19, True), (20, True), (21, False)],
)
def test_header_line_limit_boundaries(size: int, accepted: bool) -> None:
    value = "a" * (size - len("X-Test: "))
    limits = Limits(max_header_line_bytes=20)

    if accepted:
        assert Headers([("X-Test", value)], limits=limits)["X-Test"] == value
    else:
        with pytest.raises(LimitError):
            Headers([("X-Test", value)], limits=limits)


@pytest.mark.parametrize(
    ("size", "accepted"),
    [(19, True), (20, True), (21, False)],
)
def test_header_block_limit_boundaries(size: int, accepted: bool) -> None:
    value = "a" * (size - len("X: \r\n"))
    limits = Limits(max_header_block_bytes=20)

    if accepted:
        assert Headers([("X", value)], limits=limits)["X"] == value
    else:
        with pytest.raises(LimitError):
            Headers([("X", value)], limits=limits)


def test_missing_header_raises_key_error_without_peer_value() -> None:
    headers = Headers()

    with pytest.raises(KeyError, match="header not found"):
        headers.first("Authorization")


def test_mutation_block_accounting_matches_fresh_construction() -> None:
    limits = Limits(max_header_block_bytes=23, max_headers=10)
    headers = Headers([("X-A", "123456")], limits=limits)

    headers.add("X-D", "9")
    del headers["X-A"]
    headers.replace("X-D", "replaced")
    headers.prepend("X-C", "3")
    headers.update([("X-C", "3")])

    assert list(headers) == [("X-C", "3"), ("X-D", "replaced")]
    assert list(Headers(list(headers), limits=limits)) == list(headers)
    with pytest.raises(LimitError):
        headers.add("X-E", "")


def test_headers_accept_a_mapping_and_hide_values_in_repr() -> None:
    headers = Headers({"Authorization": "Digest secret", "Subject": "hi"})

    assert list(headers) == [("Authorization", "Digest secret"), ("Subject", "hi")]
    assert "secret" not in repr(headers)
    assert "Subject" in headers
    assert "s" in headers
    assert canonical_name("I") == "call-id"


def test_cseq_parses_and_formats() -> None:
    cseq = CSeq.parse(" 314159   INVITE ")

    assert cseq == CSeq(314159, "INVITE")
    assert str(cseq) == "314159 INVITE"


@pytest.mark.parametrize(
    "value", ["", "INVITE", "1", "x INVITE", "2147483648 INVITE", "1 IN VITE"]
)
def test_cseq_rejects_malformed_values(value: str) -> None:
    with pytest.raises(ParseError):
        CSeq.parse(value)


def test_via_parses_sent_by_and_parameters() -> None:
    via = Via.parse(
        "SIP/2.0/udp Client.Example.com:5070;branch=z9hG4bK776;rport=5071"
        ";received=192.0.2.4;lr"
    )

    assert via.transport == "UDP"
    assert via.host == "client.example.com"
    assert via.port == 5070
    assert via.branch == "z9hG4bK776"
    assert via.rport == 5071
    assert via.received == "192.0.2.4"
    assert via.has_parameter("lr")
    assert via.get_parameter("lr") is None


def test_via_handles_ipv6_lws_and_multiple_via_parms() -> None:
    first, second = Via.parse_all(
        "SIP / 2.0 / TCP [2001:db8::1]:5060 ;branch=z9hG4bKa, "
        "SIP/2.0/UDP proxy.example.com;rport"
    )

    assert (first.transport, first.host, first.port) == ("TCP", "2001:db8::1", 5060)
    assert first.branch == "z9hG4bKa"
    assert second.rport is None and second.has_parameter("rport")
    assert str(first) == "SIP/2.0/TCP [2001:db8::1]:5060;branch=z9hG4bKa"


def test_via_with_parameter_replaces_existing_value() -> None:
    via = Via.parse("SIP/2.0/UDP host;rport;branch=z9hG4bK1")

    updated = via.with_parameter("rport", "5099")

    assert updated.rport == 5099
    assert str(updated) == "SIP/2.0/UDP host;branch=z9hG4bK1;rport=5099"


@pytest.mark.parametrize(
    "value",
    [
        "garbage",
        "SIP/3.0/UDP host",
        "SIP/2.0/UDP",
        "SIP/2.0/UDP host:99999",
        "SIP/2.0/UDP host;branch=a;branch=b",
        "SIP/2.0/UDP host,",
        "SIP/2.0/UDP [::1",
    ],
)
def test_via_rejects_malformed_values(value: str) -> None:
    with pytest.raises(ParseError):
        Via.parse_all(value)


def test_building_is_linear_in_the_field_count(monkeypatch) -> None:
    sizes = 0
    field_size = headers_module._field_size

    def counting(name: str, value: str) -> int:
        nonlocal sizes
        sizes += 1
        return field_size(name, value)

    monkeypatch.setattr(headers_module, "_field_size", counting)
    fields = [(f"X-{index}", "v" * 200) for index in range(250)]
    headers = Headers(fields)
    headers.add("X-Last", "v")
    headers.prepend("X-First", "v")
    assert sizes == 252  # each field measured once, not once per later add
    assert len(headers) == 252 and list(headers)[1:-1] == fields
    with pytest.raises(LimitError):
        Headers(fields, limits=Limits(max_header_block_bytes=250 * 206 - 1))


@pytest.mark.parametrize("digits", ["9" * 5000, "65536", "٥٠٦٠"])
def test_via_rport_out_of_range_reads_as_absent(digits: str) -> None:
    # Issue 24: a 5,000-digit rport used to raise ValueError in int().
    via = Via.parse(f"SIP/2.0/UDP host;rport={digits};branch=z9hG4bK1")
    assert via.rport is None
