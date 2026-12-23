import pytest

from sipx.core.errors import LimitError, ParseError
from sipx.core.limits import Limits
from sipx.core.message.uri import (
    URI,
    NameAddress,
    TelURI,
    sip_to_tel,
    tel_to_sip,
    unquote,
)


def test_uri_parse_preserves_components_and_round_trips() -> None:
    value = "sips:alice@[2001:db8::1]:5061;transport=tcp;x=One?Subject=Hi&X=2"

    uri = URI.parse(value)

    assert uri.scheme == "sips"
    assert uri.user == "alice"
    assert uri.password is None
    assert uri.host == "2001:db8::1"
    assert uri.port == 5061
    assert uri.parameters == (("transport", "tcp"), ("x", "One"))
    assert uri.headers == (("Subject", "Hi"), ("X", "2"))
    assert str(uri) == value


def test_uri_can_be_constructed_from_validated_components() -> None:
    uri = URI(
        scheme="sip",
        user="alice",
        host="example.com",
        parameters=(("lr", None),),
    )

    assert str(uri) == "sip:alice@example.com;lr"


def test_uri_constructor_applies_limits() -> None:
    with pytest.raises(LimitError):
        URI(
            scheme="sip",
            host="long.example.com",
            limits=Limits(max_uri_bytes=10),
        )


def test_uri_password_is_redacted_from_implicit_representations() -> None:
    uri = URI.parse("sip:alice:dummy-password@example.com")

    assert "dummy-password" not in str(uri)
    assert "dummy-password" not in repr(uri)
    assert uri.to_wire() == "sip:alice:dummy-password@example.com"


def test_uri_semantic_equality_follows_sip_case_rules() -> None:
    assert URI.parse("SIP:Alice@EXAMPLE.com;transport=TCP") == URI.parse(
        "sip:Alice@example.COM;transport=tcp"
    )
    assert URI.parse("sip:Alice@example.com") != URI.parse("sip:alice@example.com")


@pytest.mark.parametrize(
    "value",
    [
        "http://example.com",
        "sip:example.com%",
        "sip:example.com%0G",
        "sip:[fe80::1%25eth0]",
        "sip:2001:db8::1",
        "sip:[2001:db8::1",
        "sip:example.com;",
        "sip:example.com?",
        "sip:alice@example.com\rX-Test: injected",
        "sip:alice@example.com\n",
        "sip:alice@exam\x00ple.com",
    ],
)
def test_uri_rejects_invalid_or_injectable_values(value: str) -> None:
    with pytest.raises(ParseError):
        URI.parse(value)


def test_uri_rejects_duplicate_routing_parameters() -> None:
    with pytest.raises(ParseError):
        URI.parse("sip:example.com;transport=udp;Transport=tcp")

    uri = URI.parse("sip:example.com;x=1;x=2")
    assert uri.parameters == (("x", "1"), ("x", "2"))


@pytest.mark.parametrize(
    ("size", "accepted"),
    [(19, True), (20, True), (21, False)],
)
def test_uri_limit_boundaries(size: int, accepted: bool) -> None:
    value = "sip:" + "a" * (size - 8) + ".com"
    limits = Limits(max_uri_bytes=20)

    if accepted:
        assert str(URI.parse(value, limits=limits)) == value
    else:
        with pytest.raises(LimitError):
            URI.parse(value, limits=limits)


@pytest.mark.parametrize(
    ("count", "accepted"),
    [(1, True), (2, True), (3, False)],
)
def test_uri_parameter_limit_boundaries(count: int, accepted: bool) -> None:
    value = "sip:example.com" + "".join(f";x{index}=1" for index in range(count))
    limits = Limits(max_uri_parameters=2)

    if accepted:
        assert len(URI.parse(value, limits=limits).parameters) == count
    else:
        with pytest.raises(LimitError):
            URI.parse(value, limits=limits)


def test_name_address_parses_quotes_escapes_and_wildcard() -> None:
    address = NameAddress.parse('"Alice \\"Ops\\"" <sip:alice@example.com>;tag=one')

    assert address.display_name == 'Alice "Ops"'
    assert str(address) == '"Alice \\"Ops\\"" <sip:alice@example.com>;tag=one'
    assert NameAddress.parse("*").wildcard is True
    assert (
        repr(address)
        == """NameAddress('"Alice \\\\"Ops\\\\"" <sip:alice@example.com>;tag=one')"""
    )


def test_the_wildcard_contact_has_no_uri() -> None:
    with pytest.raises(ValueError, match="no URI"):
        _ = NameAddress.parse("*").uri


def test_name_address_wire_serialization_is_explicit() -> None:
    address = NameAddress(uri=URI.parse("sip:alice:dummy-password@example.com"))

    assert "dummy-password" not in str(address)
    assert address.to_wire() == "<sip:alice:dummy-password@example.com>"


@pytest.mark.parametrize(
    "value",
    [
        "Alice <sip:alice@example.com",
        "<sip:alice@example.com>\rX: y",
        '"unterminated <sip:alice@example.com>',
        "*;expires=0",
    ],
)
def test_name_address_rejects_invalid_structure(value: str) -> None:
    with pytest.raises(ParseError):
        NameAddress.parse(value)


def test_tel_uri_parses_global_number_with_parameters() -> None:
    tel = TelURI.parse("tel:+1-555-8675;ext=2299")

    assert tel.is_global
    assert tel.number == "+1-555-8675"
    assert tel.parameters == (("ext", "2299"),)
    assert tel.canonical_number() == "15558675"
    assert tel.to_wire() == "tel:+1-555-8675;ext=2299"


def test_tel_uri_local_number_requires_phone_context() -> None:
    assert TelURI.parse("tel:8675;phone-context=+1555").number == "8675"
    with pytest.raises(ParseError):
        TelURI.parse("tel:8675")


def test_tel_uri_rejects_invalid_numbers_and_parameters() -> None:
    for value in (
        "tel:",
        "tel:+",
        "tel:+12A3",
        "tel:+1;phone-context",
        "tel:12 34",
        "tel:123;phone-context=",
        "tel:123;phone-context=one;PHONE-CONTEXT=two",
        "sip:+1@x",
    ):
        with pytest.raises(ParseError):
            TelURI.parse(value)


def test_tel_uri_round_trips_through_sip_user_phone() -> None:
    tel = TelURI.parse("tel:+1(555)8675.2299;phone-context=example.com")

    sip = tel_to_sip(tel, "proxy.example.net")

    assert sip.user == "+155586752299"
    assert sip.host == "proxy.example.net"
    assert ("user", "phone") in sip.parameters
    assert ("phone-context", "example.com") in sip.parameters
    assert sip_to_tel(sip) == TelURI.parse(
        "tel:+155586752299;phone-context=example.com"
    )


def test_sip_to_tel_requires_user_phone_parameter() -> None:
    with pytest.raises(ParseError):
        sip_to_tel(URI.parse("sip:alice@example.com"))


def test_uri_parameter_lookup_is_case_insensitive_and_distinguishes_flags() -> None:
    uri = URI.parse("sip:proxy.example.com;LR;Transport=tcp")

    assert uri.get_parameter("transport") == "tcp"
    assert uri.get_parameter("lr") is None
    assert uri.has_parameter("lr")
    assert not uri.has_parameter("maddr")


def test_uri_default_port_depends_on_scheme() -> None:
    assert URI.parse("sip:example.com").default_port == 5060
    assert URI.parse("sips:example.com").default_port == 5061
    # §19.1.4: an omitted port does not match the default written out.
    assert URI.parse("sip:example.com") != URI.parse("sip:example.com:5060")
    assert URI.parse("sip:example.com:5060") == URI.parse("sip:EXAMPLE.com:5060")


def test_uri_is_unhashable() -> None:
    with pytest.raises(TypeError):
        hash(URI.parse("sip:example.com"))


def test_name_address_exposes_tag_and_accepts_bare_uri() -> None:
    assert NameAddress.parse("<sip:bob@example.com>;tag=abc").tag == "abc"
    bare = NameAddress.parse("sip:bob@example.com")
    assert bare.tag is None
    assert bare.to_wire() == "<sip:bob@example.com>"


def test_bare_addr_spec_parameters_belong_to_the_header() -> None:
    # RFC 3261 §20: without <>, ;params after the URI are header parameters.
    bare = NameAddress.parse("sip:bob@example.com;tag=abc;expires=60")
    assert bare.tag == "abc"
    assert bare.get_parameter("expires") == "60"
    assert bare.uri.parameters == ()
    assert bare.to_wire() == "<sip:bob@example.com>;tag=abc;expires=60"


def test_name_address_parse_all_splits_lists() -> None:
    parsed = NameAddress.parse_all(['"A, b" <sip:a@x;lr>;p=1, <sip:b@y>', "sip:c@z"])
    assert [item.to_wire() for item in parsed] == [
        '"A, b" <sip:a@x;lr>;p=1',
        "<sip:b@y>",
        "<sip:c@z>",
    ]
    with pytest.raises(ParseError):
        NameAddress.parse_all("<sip:a@x>, ")


def test_header_parameters_with_quoted_values() -> None:
    value = (
        '<sip:a@192.0.2.1>;+sip.instance="<urn:uuid:f81d4fae-7dec-11d0-a765>"'
        ';reg-id=1;pub-gruu="sip:a@example.com;gr=urn:uuid:1", <sip:b@192.0.2.2>'
    )
    first, second = NameAddress.parse_all(value)
    assert (
        first.get_parameter("+sip.instance") == '"<urn:uuid:f81d4fae-7dec-11d0-a765>"'
    )
    assert unquote(first.get_parameter("pub-gruu")) == "sip:a@example.com;gr=urn:uuid:1"
    assert first.get_parameter("reg-id") == "1"
    assert second.uri.user == "b"
    assert NameAddress.parse(first.to_wire()) == first
    assert unquote('"a\\"b"') == 'a"b'
    for bad in ('<sip:a@b>;x="open', '<sip:a@b>;x="a"b"', "<sip:a@b>;;x"):
        with pytest.raises(ParseError):
            NameAddress.parse(bad)


def test_display_names_may_be_utf8_but_uris_stay_ascii() -> None:
    address = NameAddress.parse('"José Ñ" <sip:jose@example.com>;tag=1')
    assert address.display_name == "José Ñ"
    assert address.to_wire() == '"José Ñ" <sip:jose@example.com>;tag=1'
    with pytest.raises(ParseError):
        NameAddress.parse("<sip:jösé@example.com>")
    with pytest.raises(ParseError):
        NameAddress.parse('"a\x01" <sip:a@example.com>')


@pytest.mark.parametrize("tag", ["a%b", "1`2", "x'~*!+_-."])
def test_header_parameters_take_every_token_character(tag: str) -> None:
    assert NameAddress.parse(f"<sip:a@example.com>;tag={tag}").tag == tag


@pytest.mark.parametrize("bad", [";tag=a b", ";t@g=1", ";tag=", ";tag=a/b"])
def test_header_parameters_reject_non_tokens(bad: str) -> None:
    with pytest.raises(ParseError):
        NameAddress.parse(f"<sip:a@example.com>{bad}")


def test_name_address_reads_tel_as_user_phone_only_when_asked() -> None:
    value = '"a <b>" <tel:+55-11-9999>;tag=1'
    with pytest.raises(ParseError):
        NameAddress.parse(value)
    address = NameAddress.parse(value, tel_domain="example.com")
    assert address.uri.to_wire() == "sip:+55119999@example.com;user=phone"
    assert address.display_name == "a <b>"
    assert address.tag == "1"
    bare = NameAddress.parse("tel:+5511;tag=2", tel_domain="example.com")
    assert (bare.uri.user, bare.tag) == ("+5511", "2")


@pytest.mark.parametrize(
    "value",
    ["<sip:a@h.com> ;tag=1", "<sip:a@h.com>\t; tag=1", '"A"\t<sip:a@h.com>;tag=1'],
)
def test_white_space_around_brackets_and_parameters(value: str) -> None:
    address = NameAddress.parse(value)
    assert (address.uri.host, address.tag) == ("h.com", "1")


@pytest.mark.parametrize("value", ["<tel:+1-555;ext=2>;tag=1", "tel:+1555;tag=1"])
def test_a_tel_name_address_is_written_back_as_tel(value: str) -> None:
    wire = NameAddress.parse(value, tel_domain="invalid").to_wire()
    assert wire == (value if value.startswith("<") else "<tel:+1555>;tag=1")


def test_uri_port_with_too_many_digits_is_a_parse_error() -> None:
    with pytest.raises(ParseError):
        URI.parse(
            "sip:alice@example.com:" + "9" * 5000, limits=Limits(max_uri_bytes=6000)
        )
