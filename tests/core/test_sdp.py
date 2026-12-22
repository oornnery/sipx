import pytest

from sipx.core.errors import LimitError, ParseError
from sipx.core.limits import Limits
from sipx.core.sdp import (
    Codec,
    Connection,
    MediaDescription,
    SessionDescription,
    answer_update,
    create_audio_answer,
    create_audio_offer,
    negotiate_audio,
    next_version,
    parse_sdp,
    reject_offer,
)

ASTERISK_OFFER = (
    b"v=0\r\n"
    b"o=- 1234 5678 IN IP4 192.0.2.10\r\n"
    b"s=Asterisk\r\n"
    b"c=IN IP4 192.0.2.10\r\n"
    b"b=AS:64\r\n"
    b"t=0 0\r\n"
    b"m=audio 10000 RTP/AVP 8 0 9 101\r\n"
    b"a=rtpmap:8 PCMA/8000\r\n"
    b"a=rtpmap:0 PCMU/8000\r\n"
    b"a=rtpmap:101 telephone-event/8000\r\n"
    b"a=fmtp:101 0-16\r\n"
    b"a=ptime:20\r\n"
    b"a=maxptime:150\r\n"
    b"a=sendrecv\r\n"
    b"m=video 0 RTP/AVP 96\r\n"
)


def test_parse_reads_session_and_media_fields() -> None:
    session = parse_sdp(ASTERISK_OFFER)

    assert session.origin.session_id == 1234
    assert session.origin.session_version == 5678
    assert session.session_name == "Asterisk"
    assert session.connection == Connection("192.0.2.10")
    assert session.times == [(0, 0)]
    assert session.other == [("b", "AS:64")]
    audio = session.audio
    assert audio is not None
    assert (audio.port, audio.protocol) == (10000, "RTP/AVP")
    assert audio.formats == ["8", "0", "9", "101"]
    assert audio.direction == "sendrecv"
    assert audio.ptime == 20
    assert audio.get_attribute("maxptime") == "150"
    assert session.media[1].is_rejected


def test_codecs_merge_rtpmap_fmtp_and_static_payloads() -> None:
    codecs = parse_sdp(ASTERISK_OFFER).media[0].codecs()

    assert [(c.payload_type, c.name) for c in codecs] == [
        (8, "PCMA"),
        (0, "PCMU"),
        (9, "G722"),
        (101, "telephone-event"),
    ]
    assert codecs[3].fmtp == "0-16"


def test_round_trip_is_byte_identical_for_crlf_input() -> None:
    assert parse_sdp(ASTERISK_OFFER).to_bytes() == ASTERISK_OFFER


def test_bare_lf_input_is_accepted_and_written_back_as_crlf() -> None:
    session = parse_sdp(ASTERISK_OFFER.replace(b"\r\n", b"\n"))

    assert session.to_bytes() == ASTERISK_OFFER


def test_media_level_connection_overrides_session() -> None:
    session = parse_sdp(
        "v=0\r\no=- 1 1 IN IP4 192.0.2.1\r\ns=-\r\nt=0 0\r\n"
        "m=audio 4000 RTP/AVP 0\r\nc=IN IP6 2001:db8::5\r\n"
    )

    audio = session.audio
    assert audio is not None
    assert session.connection is None
    assert session.connection_for(audio) == Connection("2001:db8::5", "IN", "IP6")


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"v=0\r\ns=-\r\n",
        b"v=1\r\no=- 1 1 IN IP4 h\r\ns=-\r\nt=0 0\r\n",
        b"v=0\r\no=- x 1 IN IP4 h\r\ns=-\r\nt=0 0\r\n",
        b"v=0\r\no=- 1 1 IN IP4 h\r\ns=-\r\n",
        b"v=0\r\no=- 1 1 IN IP4 h\r\ns=-\r\nt=0 0\r\nm=audio x RTP/AVP 0\r\n",
        b"v=0\r\no=- 1 1 IN IP4 h\r\ns=-\r\nt=0 0\r\nm=audio 4000 RTP/AVP 0\r\n",
        b"v=0\r\no=- 1 1 IN IP4 h\r\ns=-\r\nt=0 0\r\nbad line\r\n",
        b"v=0\r\no=- 1 1 IN IP4 h\r\ns=-\r\ns=again\r\nt=0 0\r\n",
        b"v=0\r\no=- 1 1 IN IP4 h\r\ns=\xff\r\nt=0 0\r\n",
    ],
)
def test_parse_rejects_malformed_bodies(body: bytes) -> None:
    with pytest.raises(ParseError) as caught:
        parse_sdp(body)

    assert caught.value.category == "sdp"


def test_parse_applies_limits() -> None:
    with pytest.raises(LimitError):
        parse_sdp(ASTERISK_OFFER, limits=Limits(max_sdp_lines=5))
    with pytest.raises(LimitError):
        parse_sdp(ASTERISK_OFFER, limits=Limits(max_sdp_media=1))
    with pytest.raises(LimitError):
        parse_sdp(ASTERISK_OFFER, limits=Limits(max_sdp_line_bytes=20))


def test_create_audio_offer_lists_codecs_dtmf_and_direction() -> None:
    offer = create_audio_offer("192.0.2.20", 30000, session_id=7, direction="sendonly")

    assert offer.to_bytes() == (
        b"v=0\r\n"
        b"o=- 7 0 IN IP4 192.0.2.20\r\n"
        b"s=-\r\n"
        b"c=IN IP4 192.0.2.20\r\n"
        b"t=0 0\r\n"
        b"m=audio 30000 RTP/AVP 0 8 101\r\n"
        b"a=rtpmap:0 PCMU/8000\r\n"
        b"a=rtpmap:8 PCMA/8000\r\n"
        b"a=rtpmap:101 telephone-event/8000\r\n"
        b"a=fmtp:101 0-16\r\n"
        b"a=ptime:20\r\n"
        b"a=sendonly\r\n"
    )


def test_create_audio_offer_supports_ipv6_and_dynamic_codecs() -> None:
    opus = Codec(111, "opus", 48000, 2, "useinbandfec=1")
    offer = create_audio_offer(
        "2001:db8::20", 30000, codecs=[opus], telephone_event=None
    )

    audio = offer.audio
    assert audio is not None
    assert offer.origin.address_type == "IP6"
    assert audio.codecs() == [opus]
    assert parse_sdp(offer.to_bytes()).media[0].codecs() == [opus]


def test_create_audio_offer_rejects_unknown_static_names() -> None:
    with pytest.raises(ValueError, match="speex"):
        create_audio_offer("192.0.2.20", 30000, codecs=["speex"])
    opus = create_audio_offer("192.0.2.20", 30000, codecs=["opus"]).audio
    assert opus is not None
    assert ("rtpmap", "111 opus/48000/2") in opus.attributes


def test_answer_keeps_offer_order_and_rejects_other_media() -> None:
    answer = create_audio_answer(
        parse_sdp(ASTERISK_OFFER), "192.0.2.30", 40000, session_id=9
    )

    assert answer.to_bytes() == (
        b"v=0\r\n"
        b"o=- 9 0 IN IP4 192.0.2.30\r\n"
        b"s=-\r\n"
        b"c=IN IP4 192.0.2.30\r\n"
        b"t=0 0\r\n"
        b"m=audio 40000 RTP/AVP 8 0 101\r\n"
        b"a=rtpmap:8 PCMA/8000\r\n"
        b"a=rtpmap:0 PCMU/8000\r\n"
        b"a=rtpmap:101 telephone-event/8000\r\n"
        b"a=fmtp:101 0-16\r\n"
        b"a=ptime:20\r\n"
        b"a=sendrecv\r\n"
        b"m=video 0 RTP/AVP 96\r\n"
    )


@pytest.mark.parametrize(
    ("offered", "wanted", "expected"),
    [
        ("sendrecv", "sendrecv", "sendrecv"),
        ("sendonly", "sendrecv", "recvonly"),
        ("recvonly", "sendrecv", "sendonly"),
        ("inactive", "sendrecv", "inactive"),
        ("sendrecv", "recvonly", "recvonly"),
        ("sendonly", "sendonly", "inactive"),
    ],
)
def test_answer_direction_respects_offer(offered, wanted, expected) -> None:
    offer = create_audio_offer("192.0.2.20", 30000, direction=offered)

    answer = create_audio_answer(offer, "192.0.2.30", 40000, direction=wanted)

    assert answer.media[0].direction == expected


def _session_level(
    description: SessionDescription, direction: str
) -> SessionDescription:
    """``description`` with its direction moved above the first ``m=``."""
    for media in description.media:
        media.attributes.remove((media.direction, None))
    description.attributes.append((direction, None))
    return parse_sdp(description.to_bytes())


@pytest.mark.parametrize(
    ("offered", "expected"), [("sendonly", "recvonly"), ("inactive", "inactive")]
)
def test_session_level_direction_applies_to_media_without_one(
    offered, expected
) -> None:
    peer = create_audio_offer("192.0.2.2", 5000)
    ours = create_audio_answer(peer, "192.0.2.1", 4000)
    held = _session_level(peer.copy(), offered)
    wire = held.to_bytes()

    answer = create_audio_answer(held, "192.0.2.1", 4000)
    assert answer.media[0].direction == expected
    assert answer_update(ours, held).media[0].direction == expected
    assert held.to_bytes() == wire

    theirs = _session_level(answer.copy(), expected)
    agreed = negotiate_audio(peer, theirs, local_is_offerer=False)
    assert agreed is not None and agreed.direction == expected


def test_media_level_direction_overrides_the_session_one() -> None:
    offer = create_audio_offer("192.0.2.2", 5000)
    offer.attributes.append(("inactive", None))

    assert create_audio_answer(offer, "192.0.2.1", 4000).media[0].direction == (
        "sendrecv"
    )


@pytest.mark.parametrize(
    ("offered", "expected"),
    [
        ("sendrecv", "sendonly"),
        ("sendonly", "inactive"),
        ("recvonly", "sendonly"),
        ("inactive", "inactive"),
    ],
)
def test_answer_update_while_holding_never_exceeds_sendonly(offered, expected) -> None:
    peer = create_audio_offer("192.0.2.2", 5000)
    ours = create_audio_answer(peer, "192.0.2.1", 4000)

    answer = answer_update(ours, next_version(peer, offered), holding=True)

    assert answer.media[0].direction == expected


def test_answer_without_common_codec_fails() -> None:
    offer = create_audio_offer("192.0.2.20", 30000, codecs=["G729"])

    with pytest.raises(ParseError) as caught:
        create_audio_answer(offer, "192.0.2.30", 40000)

    assert caught.value.category == "sdp-negotiation"


def test_answer_takes_a_dynamic_codec_by_name() -> None:
    offer = create_audio_offer("192.0.2.20", 30000, codecs=[Codec(96, "L16", 8000)])

    answer = create_audio_answer(offer, "192.0.2.30", 40000, codecs=["l16"])

    assert answer.audio is not None
    assert answer.audio.codecs()[0].payload_type == 96


def test_negotiate_from_both_sides() -> None:
    offer = create_audio_offer("192.0.2.20", 30000, direction="sendonly")
    answer = create_audio_answer(offer, "192.0.2.30", 40000, codecs=["PCMA"])

    caller = negotiate_audio(offer, answer, local_is_offerer=True)
    callee = negotiate_audio(offer, answer, local_is_offerer=False)

    assert caller is not None and callee is not None
    assert caller.codec.name == callee.codec.name == "PCMA"
    assert caller.telephone_event == 101
    assert (caller.remote_address, caller.remote_port) == ("192.0.2.30", 40000)
    assert (callee.remote_address, callee.remote_port) == ("192.0.2.20", 30000)
    assert caller.direction == "sendonly"
    assert callee.direction == "recvonly"
    assert caller.ptime == 20


def test_negotiate_returns_none_when_audio_rejected() -> None:
    offer = create_audio_offer("192.0.2.20", 30000)
    answer = create_audio_answer(offer, "192.0.2.30", 40000)
    answer.media[0].port = 0

    assert negotiate_audio(offer, answer, local_is_offerer=True) is None


@pytest.mark.parametrize("mutation", ["count", "type", "codec"])
def test_negotiate_rejects_answers_that_do_not_match(mutation: str) -> None:
    offer = create_audio_offer("192.0.2.20", 30000)
    answer = create_audio_answer(offer, "192.0.2.30", 40000)
    if mutation == "count":
        answer.media.append(answer.media[0])
    elif mutation == "type":
        answer.media[0].media = "video"
    else:
        answer.media[0].formats = ["18"]
        answer.media[0].attributes = []

    with pytest.raises(ParseError) as caught:
        negotiate_audio(offer, answer, local_is_offerer=True)

    assert caught.value.category == "sdp-negotiation"


def test_copy_is_independent_of_the_original() -> None:
    original = parse_sdp(ASTERISK_OFFER)
    copy = original.copy()
    assert copy.to_bytes() == original.to_bytes()
    copy.attributes.append(("tool", "x"))
    copy.media[0].formats.append("18")
    copy.media[0].set_direction("inactive")
    copy.media[0].port = 1
    assert original.to_bytes() == parse_sdp(ASTERISK_OFFER).to_bytes()


def test_hold_and_resume_offers() -> None:
    ours = create_audio_offer("192.0.2.1", 4000, session_version=3)
    held = next_version(ours, "sendonly")
    assert held.origin.session_version == 4
    assert held.audio is not None and held.audio.direction == "sendonly"
    assert ours.audio is not None and ours.audio.direction == "sendrecv"
    resumed = next_version(held, "sendrecv")
    assert resumed.origin.session_version == 5
    assert resumed.audio is not None and resumed.audio.direction == "sendrecv"


def test_answer_update_mirrors_hold_and_bumps_version_on_change() -> None:
    peer = create_audio_offer("192.0.2.2", 5000)
    ours = create_audio_answer(peer, "192.0.2.1", 4000)
    same = answer_update(ours, peer)
    assert same.to_bytes() == ours.to_bytes()
    held = answer_update(ours, next_version(peer, "sendonly"))
    assert held.audio is not None and held.audio.direction == "recvonly"
    assert held.origin.session_version == ours.origin.session_version + 1
    resumed = answer_update(held, peer)
    assert resumed.audio is not None and resumed.audio.direction == "sendrecv"
    assert resumed.origin.session_version == held.origin.session_version + 1


def test_answer_update_keeps_the_version_of_an_unchanged_offer_of_ours() -> None:
    ours = create_audio_offer("192.0.2.1", 4000, codecs=["opus", "PCMU"])
    peer = create_audio_answer(ours, "192.0.2.2", 5000, codecs=["opus", "PCMU"])

    assert answer_update(ours, peer).to_bytes() == ours.to_bytes()


@pytest.mark.parametrize("change", ["added", "removed"])
def test_answer_update_rejects_a_changed_media_count(change: str) -> None:
    peer = create_audio_offer("192.0.2.2", 5000)
    ours = create_audio_answer(peer, "192.0.2.1", 4000)
    offer = next_version(peer)
    offer.media = offer.media * 2 if change == "added" else []

    with pytest.raises(ParseError) as caught:
        answer_update(ours, offer)

    assert caught.value.category == "sdp-negotiation"


def test_answer_update_answers_a_disabled_stream_with_port_zero() -> None:
    peer = create_audio_offer("192.0.2.2", 5000)
    ours = create_audio_answer(peer, "192.0.2.1", 4000)
    offer = next_version(peer)
    offer.media[0].port = 0

    answer = answer_update(ours, offer)

    assert answer.media[0].port == 0
    assert answer.origin.session_version == ours.origin.session_version + 1
    # A revived stream stays rejected, and nothing changes the second time.
    revived = answer_update(answer, next_version(offer))
    assert revived.media[0].port == 0
    again = answer_update(answer, peer)
    assert again.to_bytes() == answer.to_bytes()


def test_answer_update_takes_codecs_and_numbers_from_the_new_offer() -> None:
    peer = create_audio_offer("192.0.2.2", 5000)
    ours = create_audio_answer(peer, "192.0.2.1", 4000)
    offer = create_audio_offer("192.0.2.2", 5002, codecs=["PCMA"], telephone_event=96)

    answer = answer_update(ours, offer)

    audio = answer.audio
    assert audio is not None
    assert audio.formats == ["8", "96"]
    assert [c.name for c in audio.codecs()] == ["PCMA", "telephone-event"]
    assert audio.port == 4000
    assert answer.connection == ours.connection
    assert answer.origin.session_version == ours.origin.session_version + 1
    agreed = negotiate_audio(offer, answer, local_is_offerer=False)
    assert agreed is not None and agreed.codec.name == "PCMA"


def test_answer_update_rejects_a_stream_with_no_common_codec() -> None:
    peer = create_audio_offer("192.0.2.2", 5000)
    ours = create_audio_answer(peer, "192.0.2.1", 4000)
    offer = create_audio_offer("192.0.2.2", 5000, codecs=["G729"])

    assert answer_update(ours, offer).media[0].port == 0


def test_answer_update_can_use_a_supported_codec_not_used_before() -> None:
    peer = create_audio_offer("192.0.2.2", 5000, codecs=["PCMU"])
    ours = create_audio_answer(peer, "192.0.2.1", 4000)
    offer = create_audio_offer("192.0.2.2", 5000, codecs=["PCMA"])

    assert answer_update(ours, offer).media[0].port == 0
    answer = answer_update(ours, offer, codecs=["PCMU", "PCMA"])
    assert answer.media[0].formats == ["8", "101"]


def test_answer_update_rejects_a_switch_to_srtp() -> None:
    peer = create_audio_offer("192.0.2.2", 5000)
    ours = create_audio_answer(peer, "192.0.2.1", 4000)
    offer = next_version(peer)
    offer.media[0].protocol = "RTP/SAVP"

    answer = answer_update(ours, offer)

    assert (answer.media[0].port, answer.media[0].protocol) == (0, "RTP/SAVP")


def test_srtp_only_offer_is_answered_with_a_rejected_stream() -> None:
    offer = create_audio_offer("192.0.2.20", 30000)
    offer.media[0].protocol = "RTP/SAVP"
    offer.media[0].attributes.append(("crypto", "1 AES_CM_128_HMAC_SHA1_80 inline:x"))
    assert parse_sdp(offer.to_bytes()).to_bytes() == offer.to_bytes()

    answer = create_audio_answer(offer, "192.0.2.30", 40000)

    assert [(m.port, m.protocol) for m in answer.media] == [(0, "RTP/SAVP")]
    assert negotiate_audio(offer, answer, local_is_offerer=False) is None


def test_negotiate_refuses_an_answer_that_switches_to_srtp() -> None:
    offer = create_audio_offer("192.0.2.20", 30000)
    answer = create_audio_answer(offer, "192.0.2.30", 40000)
    answer.media[0].protocol = "RTP/SAVP"

    with pytest.raises(ParseError) as caught:
        negotiate_audio(offer, answer, local_is_offerer=True)

    assert caught.value.category == "sdp-negotiation"


def test_opus_gets_telephone_event_at_its_clock_rate() -> None:
    offer = create_audio_offer("192.0.2.20", 30000, codecs=["opus", "PCMU"])
    events = [c for c in offer.media[0].codecs() if c.is_named("telephone-event")]
    assert [(c.payload_type, c.clock_rate) for c in events] == [
        (101, 8000),
        (96, 48000),
    ]

    answer = create_audio_answer(offer, "192.0.2.30", 40000, codecs=["opus", "PCMU"])
    agreed = negotiate_audio(offer, answer, local_is_offerer=True)
    assert agreed is not None and agreed.codec.is_named("opus")
    assert agreed.telephone_event == 96  # the 48 kHz one, on the Opus clock

    answer = create_audio_answer(offer, "192.0.2.30", 40000, codecs=["PCMU"])
    agreed = negotiate_audio(offer, answer, local_is_offerer=True)
    assert agreed is not None and agreed.telephone_event == 101


@pytest.mark.parametrize(
    ("ptime", "expected"),
    [("30", 30), ("200", 200), ("0", None), ("201", None), ("100000000", None)],
)
def test_ptime_is_bounded(ptime: str, expected: int | None) -> None:
    offer = parse_sdp(ASTERISK_OFFER.replace(b"ptime:20", f"ptime:{ptime}".encode()))
    assert offer.media[0].ptime == expected
    answer = create_audio_answer(offer, "192.0.2.1", 4000)
    agreed = negotiate_audio(offer, answer, local_is_offerer=False)
    assert agreed is not None and agreed.ptime == (expected or 20)


def test_reject_offer_refuses_every_section() -> None:
    offer = create_audio_offer("192.0.2.1", 4000)
    offer.media.append(MediaDescription("video", 5000, "RTP/AVP", ["31"]))
    answer = parse_sdp(reject_offer(offer, "192.0.2.9").to_bytes())
    assert [(m.media, m.port) for m in answer.media] == [("audio", 0), ("video", 0)]
    assert answer.origin.address == "192.0.2.9"
