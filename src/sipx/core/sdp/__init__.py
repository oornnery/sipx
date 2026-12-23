"""SDP session descriptions and audio offer/answer (RFC 8866, RFC 3264).

:func:`parse_sdp` turns a message body into a :class:`SessionDescription`.
The parser is bounded by :class:`~sipx.core.limits.Limits`, accepts CRLF or bare
LF line endings (both appear in the wild), and keeps every attribute and
unrecognized line in order, so ``to_bytes()`` writes back what was read
(normalized to CRLF).

Media sections are :class:`MediaDescription` objects. Helpers read the parts
an audio stack cares about: :attr:`MediaDescription.direction`,
:meth:`MediaDescription.codecs` (``rtpmap``/``fmtp`` merged, with static
payload types such as 0/PCMU and 8/PCMA filled in) and ``ptime``.

Offer/answer for a single audio stream:

* :func:`create_audio_offer` builds an offer for a local RTP address.
* :func:`create_audio_answer` answers an offer per RFC 3264 §6: one media
  section per offered section, unsupported ones rejected with port 0
  (any profile but plain ``RTP/AVP`` included, so no SRTP), codecs
  limited to the common set in the offerer's order, direction mirrored.
  :func:`reject_offer` refuses every section, for an offer that must be
  answered anyway.
* :func:`next_version` copies our SDP for a re-offer (hold, resume, session
  refresh) and :func:`answer_update` answers a peer's re-offer from our
  last SDP (RFC 3264 §8).
* :func:`negotiate_audio` reads an offer/answer pair (from either side) and
  returns the agreed codec and the peer's RTP endpoint.

Everything is imported from ``sipx.core.sdp``; the submodules only split the
code: ``model`` (types and parser) and ``offer`` (offer/answer).

Addresses in SDP come from the peer. sipx.core reports them; deciding whether it is
acceptable to send media there is up to the caller.

RFCs observed:

 * RFC 8866: SDP: Session Description Protocol
 * RFC 3264: An Offer/Answer Model with SDP
 * RFC 3551: RTP Profile for Audio and Video Conferences (static payload types)
 * RFC 4733: RTP Payload for DTMF Digits (telephone-event)
 * RFC 6337: SIP Usage of the Offer/Answer Model (hold and resume)
"""

from sipx.core.sdp.model import (
    DIRECTIONS,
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
    parse_sdp,
)
from sipx.core.sdp.offer import (
    NegotiatedAudio,
    answer_update,
    create_audio_answer,
    create_audio_offer,
    negotiate_audio,
    new_session_id,
    next_version,
    reject_offer,
)

__all__ = [
    "DIRECTIONS",
    "OPUS",
    "STATIC_CODECS",
    "TELEPHONE_EVENT",
    "Attribute",
    "Codec",
    "Connection",
    "Direction",
    "MediaDescription",
    "NegotiatedAudio",
    "Origin",
    "SessionDescription",
    "answer_update",
    "create_audio_answer",
    "create_audio_offer",
    "negotiate_audio",
    "new_session_id",
    "next_version",
    "parse_sdp",
    "reject_offer",
]
