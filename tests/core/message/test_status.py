import pytest

from sipx.core.message import Response
from sipx.core.message.status import SIPMethod, SIPStatus, reason_phrase


def test_status_members() -> None:
    assert SIPStatus.BUSY_HERE == 486
    assert SIPStatus(486) is SIPStatus.BUSY_HERE
    assert SIPStatus.BUSY_HERE.phrase == "Busy Here"
    assert SIPStatus.BUSY_HERE.description
    assert SIPStatus.NOT_ACCEPTABLE_ANYWHERE.phrase == "Not Acceptable"


@pytest.mark.parametrize(
    ("status", "property_name"),
    [
        (SIPStatus.RINGING, "is_provisional"),
        (SIPStatus.OK, "is_success"),
        (SIPStatus.MOVED_TEMPORARILY, "is_redirection"),
        (SIPStatus.NOT_FOUND, "is_client_error"),
        (SIPStatus.SERVICE_UNAVAILABLE, "is_server_error"),
        (SIPStatus.DECLINE, "is_global_failure"),
    ],
)
def test_status_classes(status: SIPStatus, property_name: str) -> None:
    flags = [
        "is_provisional",
        "is_success",
        "is_redirection",
        "is_client_error",
        "is_server_error",
        "is_global_failure",
    ]
    assert [getattr(status, flag) for flag in flags] == [
        flag == property_name for flag in flags
    ]


def test_every_status_has_phrase_and_description() -> None:
    for status in SIPStatus:
        assert 100 <= status < 700
        assert status.phrase
        assert status.description


def test_reason_phrase() -> None:
    assert reason_phrase(180) == "Ringing"
    assert reason_phrase(401) == "Unauthorized"
    assert reason_phrase(418) == ""  # an HTTP code, not a SIP one
    assert Response(486).reason == "Busy Here"
    assert Response(SIPStatus.DECLINE).status_code == 603


def test_methods() -> None:
    assert SIPMethod.INVITE == "INVITE"
    assert SIPMethod("REGISTER") is SIPMethod.REGISTER
    assert all(method.description for method in SIPMethod)
    assert str(SIPMethod.BYE) == "BYE"
