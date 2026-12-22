import pytest

from sipx.core.errors import ParseError
from sipx.core.ext.events import Event, SubscriptionState, sipfrag, sipfrag_status


def test_event() -> None:
    assert Event.parse("Presence") == Event("presence")
    event = Event.parse("refer;id=93809824")
    assert (event.package, event.id, str(event)) == (
        "refer",
        "93809824",
        "refer;id=93809824",
    )
    assert event.matches(Event("refer", "93809824"))
    assert not event.matches(Event("refer"))
    for bad in ("", "a b", "x;=1"):
        with pytest.raises(ParseError):
            Event.parse(bad)


def test_subscription_state() -> None:
    state = SubscriptionState.parse("Active;expires=3600")
    assert (state.state, state.expires, state.is_terminated) == ("active", 3600, False)
    ended = SubscriptionState.parse("terminated;reason=timeout;retry-after=30")
    assert ended.is_terminated and ended.reason == "timeout" and ended.retry_after == 30
    assert str(ended) == "terminated;reason=timeout;retry-after=30"
    with pytest.raises(ParseError):
        SubscriptionState.parse("active;expires=soon")


def test_sipfrag() -> None:
    assert sipfrag_status(sipfrag(180, "Ringing")) == 180
    assert sipfrag_status(b"SIP/2.0 200 OK") == 200
    for bad in (b"", b"INVITE sip:a@b SIP/2.0", b"SIP/2.0 99 x"):
        with pytest.raises(ParseError):
            sipfrag_status(bad)


def test_huge_numbers_are_parse_errors() -> None:
    huge = "9" * 5000
    with pytest.raises(ParseError):
        sipfrag_status(f"SIP/2.0 {huge} x".encode())
    with pytest.raises(ParseError):
        SubscriptionState.parse(f"active;expires={huge}")
