"""Audio offer/answer (RFC 3264, RFC 6337).

Builds offers and answers for one audio stream, re-offers for hold and
resume, and reads the agreed codec and DTMF payload from an offer/answer
pair. Plain RTP (``RTP/AVP``) only.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterable
from dataclasses import dataclass, replace

from sipx.core.errors import ParseError
from sipx.core.sdp.model import (
    _REVERSED_DIRECTION,
    OPUS,
    STATIC_CODECS,
    TELEPHONE_EVENT,
    Attribute,
    Codec,
    Connection,
    Direction,
    MediaDescription,
    Origin,
    SessionDescription,
)

_PROFILE = "RTP/AVP"


def new_session_id() -> int:
    """A random ``o=`` session id. 62 bits keeps it inside a signed 64-bit int."""
    return secrets.randbits(62)


def create_audio_offer(
    address: str,
    port: int,
    *,
    codecs: Iterable[Codec | str] = ("PCMU", "PCMA"),
    telephone_event: int | None = 101,
    direction: Direction = "sendrecv",
    ptime: int | None = 20,
    session_id: int | None = None,
    session_version: int = 0,
    username: str = "-",
) -> SessionDescription:
    """Build an offer with one audio section.

    Args:
        address: local IP literal that receives RTP.
        port: local RTP port.
        codecs: codec names from :data:`STATIC_CODECS` (``"PCMU"``), ``"opus"``
            (:data:`OPUS`), or
            :class:`Codec` objects for dynamic formats, in preference order.
        telephone_event: payload type for RFC 4733 DTMF events 0-16, or
            ``None`` to leave DTMF out. Events run on the audio clock, so a
            codec with another RTP clock (Opus, 48 kHz) gets its own
            ``telephone-event/<rate>`` on the next free dynamic number.
        session_id: ``o=`` session id; random when ``None``. Keep the same id
            and increase ``session_version`` when re-offering (RFC 3264 §8).
    """
    formats = [_resolve_codec(codec) for codec in codecs]
    if not formats:
        raise ValueError("an audio offer needs at least one codec")
    if telephone_event is not None:
        formats += _telephone_events(formats, telephone_event)
    connection = Connection.for_address(address)
    media = MediaDescription(
        "audio",
        port,
        _PROFILE,
        [str(codec.payload_type) for codec in formats],
        attributes=_codec_attributes(formats),
    )
    if ptime is not None:
        media.attributes.append(("ptime", str(ptime)))
    media.set_direction(direction)
    return SessionDescription(
        origin=Origin(
            username,
            new_session_id() if session_id is None else session_id,
            session_version,
            address,
            "IN",
            connection.address_type,
        ),
        connection=connection,
        media=[media],
    )


def _telephone_events(formats: list[Codec], payload_type: int) -> list[Codec]:
    """One ``telephone-event`` per RTP clock rate among ``formats`` (RFC 4733 §2.1)."""
    rates = [
        8000,
        *dict.fromkeys(c.clock_rate for c in formats if c.clock_rate != 8000),
    ]
    used = {c.payload_type for c in formats} | {payload_type}
    free = (pt for pt in range(96, 128) if pt not in used)
    return [
        Codec(
            payload_type if rate == 8000 else next(free),
            TELEPHONE_EVENT,
            rate,
            fmtp="0-16",
        )
        for rate in rates
    ]


def _resolve_codec(codec: Codec | str) -> Codec:
    if isinstance(codec, Codec):
        return codec
    for known in (*STATIC_CODECS.values(), OPUS):
        if known.is_named(codec):
            return known
    raise ValueError(f"unknown static codec {codec!r}; pass a Codec instead")


def _codec_attributes(codecs: Iterable[Codec]) -> list[Attribute]:
    attributes: list[Attribute] = []
    for codec in codecs:
        attributes.append(("rtpmap", codec.rtpmap))
        if codec.fmtp is not None:
            attributes.append(("fmtp", f"{codec.payload_type} {codec.fmtp}"))
    return attributes


def create_audio_answer(
    offer: SessionDescription,
    address: str,
    port: int,
    *,
    codecs: Iterable[Codec | str] = ("PCMU", "PCMA"),
    telephone_event: bool = True,
    direction: Direction = "sendrecv",
    session_id: int | None = None,
    session_version: int = 0,
    username: str = "-",
) -> SessionDescription:
    """Answer ``offer`` per RFC 3264 §6.

    The first acceptable audio section is accepted; every other section is
    rejected with port 0. A section is acceptable when it is plain
    ``RTP/AVP``. Accepted codecs are the offered ones whose name matches
    ``codecs``, any name, dynamic formats included (and telephone-event when
    ``telephone_event`` is true), in the offerer's order and with the
    offerer's payload numbers. ``direction`` is combined with the offered
    direction: if the offer is ``sendonly`` the answer can only be
    ``recvonly`` or ``inactive``.

    An offer whose audio is SRTP only (``RTP/SAVP``) gets every section
    rejected.

    Raises:
        ParseError: no audio section has a codec in common
            (``category == "sdp-negotiation"``).
    """
    wanted = _names(codecs)
    connection = Connection.for_address(address)
    answer = SessionDescription(
        origin=Origin(
            username,
            new_session_id() if session_id is None else session_id,
            session_version,
            address,
            "IN",
            connection.address_type,
        ),
        connection=connection,
        times=list(offer.times),
    )
    accepted = False
    for offered in offer.media:
        common = [] if accepted else _common_codecs(offered, wanted, telephone_event)
        if not common:
            answer.media.append(_rejected(offered))
            continue
        accepted = True
        media = MediaDescription(
            "audio",
            port,
            offered.protocol,
            [str(codec.payload_type) for codec in common],
            attributes=_codec_attributes(common),
        )
        if offered.ptime is not None:
            media.attributes.append(("ptime", str(offered.ptime)))
        media.set_direction(_answer_direction(offer.direction_for(offered), direction))
        answer.media.append(media)
    audio = [m for m in offer.media if m.media == "audio" and not m.is_rejected]
    srtp_only = bool(audio) and all("SAVP" in m.protocol for m in audio)
    if not accepted and not srtp_only:
        raise ParseError(
            "offer has no audio section with a supported profile and codec",
            category="sdp-negotiation",
        )
    return answer


def reject_offer(
    offer: SessionDescription, address: str, *, username: str = "-"
) -> SessionDescription:
    """An answer that refuses every section of ``offer`` with port 0 (RFC 3264 §6).

    For an offer that must be answered but cannot be accepted: one in a 2xx,
    which the ACK has to answer before the BYE that ends the session (RFC
    3261 §13.2.2.4). ``address`` fills ``o=`` and ``c=``.
    """
    connection = Connection.for_address(address)
    return SessionDescription(
        origin=Origin(
            username, new_session_id(), 0, address, "IN", connection.address_type
        ),
        connection=connection,
        times=list(offer.times),
        media=[_rejected(m) for m in offer.media],
    )


def _names(codecs: Iterable[Codec | str]) -> set[str]:
    # Names only: an offer already carries each format's number and clock.
    return {(c if isinstance(c, str) else c.name).lower() for c in codecs}


def _common_codecs(
    offered: MediaDescription, wanted: set[str], telephone_event: bool
) -> list[Codec]:
    """The codecs to accept from ``offered``; empty means reject the section."""
    if offered.media != "audio" or offered.protocol != _PROFILE or offered.is_rejected:
        return []
    common = [
        codec
        for codec in offered.codecs()
        if codec.name.lower() in wanted
        or (telephone_event and codec.is_named(TELEPHONE_EVENT))
    ]
    if all(codec.is_named(TELEPHONE_EVENT) for codec in common):
        return []
    return common


def _rejected(offered: MediaDescription) -> MediaDescription:
    return MediaDescription(offered.media, 0, offered.protocol, offered.formats[:1])


def _answer_direction(offered: Direction, wanted: Direction) -> Direction:
    """Intersect what the offerer allows with what the answerer wants."""
    can_send = offered in ("sendrecv", "recvonly") and wanted in (
        "sendrecv",
        "sendonly",
    )
    can_receive = offered in ("sendrecv", "sendonly") and wanted in (
        "sendrecv",
        "recvonly",
    )
    if can_send and can_receive:
        return "sendrecv"
    if can_send:
        return "sendonly"
    if can_receive:
        return "recvonly"
    return "inactive"


def next_version(
    description: SessionDescription, direction: Direction | None = None
) -> SessionDescription:
    """A copy of our ``description`` for a new offer in the same session.

    The ``o=`` version goes up by one (RFC 3264 §8). With ``direction``,
    every section that is not rejected gets it: ``sendonly`` puts the peer
    on hold, ``sendrecv`` resumes (RFC 6337 §5.3).
    """
    copy = description.copy()
    origin = copy.origin
    copy.origin = replace(origin, session_version=origin.session_version + 1)
    if direction is not None:
        for media in copy.media:
            if not media.is_rejected:
                media.set_direction(direction)
    return copy


def answer_update(
    previous: SessionDescription,
    offer: SessionDescription,
    *,
    codecs: Iterable[Codec | str] | None = None,
    telephone_event: bool = True,
    holding: bool = False,
) -> SessionDescription:
    """Answer a new offer in an established session (RFC 3264 §6, §8).

    Keeps our addresses, ports and other attributes from ``previous``, our
    last SDP. Each accepted section takes the offered codecs that we support,
    in the offer's order and with its payload numbers, and the direction that
    answers the offered one, so hold (``sendonly``) gets ``recvonly`` and
    resume gets ``sendrecv``. A section is rejected with port 0 when the
    offer disables it, has no codec in common or is not ``RTP/AVP``, or when
    we had rejected it before. The ``o=`` version goes up only when the
    answer differs from ``previous``.

    Args:
        codecs: the codecs we support, as for :func:`create_audio_answer`;
            ``None`` means those of the section in ``previous``.
        telephone_event: accept RFC 4733 events when offered.
        holding: this side has the peer on hold, so the answer never goes
            beyond ``sendonly``: ``sendrecv`` gets ``sendonly`` and
            ``sendonly`` gets ``inactive``.

    Raises:
        ParseError: the offer adds or removes media sections
            (``category == "sdp-negotiation"``).
    """
    if len(offer.media) != len(previous.media):
        raise ParseError(
            "offer changes the number of media sections",
            category="sdp-negotiation",
        )
    supported = None if codecs is None else _names(codecs)
    answer = previous.copy()
    for index, (offered, media) in enumerate(
        zip(offer.media, answer.media, strict=True)
    ):
        common: list[Codec] = []
        if not media.is_rejected and media.media == offered.media:
            wanted = _names(media.codecs()) if supported is None else supported
            # telephone-event is governed by the flag alone.
            wanted = wanted - {TELEPHONE_EVENT}
            common = _common_codecs(offered, wanted, telephone_event)
        if not common:
            answer.media[index] = _rejected(offered)
            continue
        direction = _answer_direction(
            offer.direction_for(offered), "sendonly" if holding else "sendrecv"
        )
        media.formats = [str(codec.payload_type) for codec in common]
        media.attributes = _codec_attributes(common) + [
            item for item in media.attributes if item[0] not in ("rtpmap", "fmtp")
        ]
        media.set_direction(direction)
    if answer.to_bytes() != previous.to_bytes():
        origin = answer.origin
        answer.origin = replace(origin, session_version=origin.session_version + 1)
    return answer


@dataclass(frozen=True, slots=True)
class NegotiatedAudio:
    """The audio stream both sides agreed on, seen from one side.

    Attributes:
        codec: the first codec in the answer that the offer also contained.
        telephone_event: payload type for RFC 4733 events, if both sides have
            it; the one at the codec's clock rate when there are several.
        remote_address: where the peer receives RTP.
        remote_port: the peer's RTP port.
        direction: the local direction (what this side may do).
        ptime: packet duration in ms from the answer, else the offer, else 20.
        codecs: every agreed audio codec, ``codec`` first; the peer may send
            any of them.
    """

    codec: Codec
    telephone_event: int | None
    remote_address: str
    remote_port: int
    direction: Direction
    ptime: int
    codecs: tuple[Codec, ...] = ()


def negotiate_audio(
    offer: SessionDescription, answer: SessionDescription, *, local_is_offerer: bool
) -> NegotiatedAudio | None:
    """Read the agreed audio stream from an offer/answer pair.

    Returns ``None`` when the answer accepted no audio stream.

    Raises:
        ParseError: the answer does not match the offer: different number of
            media sections, a section that changed media type or was
            reactivated, or an accepted audio section with no codec in common
            (``category == "sdp-negotiation"``).
    """
    if len(answer.media) != len(offer.media):
        raise ParseError(
            "answer has a different number of media sections",
            category="sdp-negotiation",
        )
    for offered, answered in zip(offer.media, answer.media, strict=True):
        if offered.media != answered.media:
            raise ParseError("answer changed a media type", category="sdp-negotiation")
        if offered.is_rejected and not answered.is_rejected:
            raise ParseError(
                "answer reactivated a rejected stream", category="sdp-negotiation"
            )
        if offered.media != "audio" or answered.is_rejected:
            continue
        if answered.protocol != _PROFILE:
            raise ParseError(
                "answer has an unsupported transport profile",
                category="sdp-negotiation",
            )
        offered_codecs = offered.codecs()
        common = [
            codec
            for codec in answered.codecs()
            if any(
                c.payload_type == codec.payload_type and c.is_named(codec.name)
                for c in offered_codecs
            )
        ]
        media_codecs = [c for c in common if not c.is_named(TELEPHONE_EVENT)]
        if not media_codecs:
            raise ParseError(
                "answer has no codec in common with the offer",
                category="sdp-negotiation",
            )
        events = [c for c in common if c.is_named(TELEPHONE_EVENT)]
        events.sort(key=lambda c: c.clock_rate != media_codecs[0].clock_rate)
        remote_session, remote_media = (
            (answer, answered) if local_is_offerer else (offer, offered)
        )
        connection = remote_session.connection_for(remote_media)
        if connection is None:
            raise ParseError("media has no connection", category="sdp-negotiation")
        direction = answer.direction_for(answered)
        if local_is_offerer:
            direction = _REVERSED_DIRECTION[direction]
        return NegotiatedAudio(
            codec=media_codecs[0],
            telephone_event=events[0].payload_type if events else None,
            remote_address=connection.address.split("/")[0],
            remote_port=remote_media.port,
            direction=direction,
            ptime=answered.ptime or offered.ptime or 20,
            codecs=tuple(media_codecs),
        )
    return None
