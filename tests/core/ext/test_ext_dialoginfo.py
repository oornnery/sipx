import pytest

from sipx.core.errors import ParseError
from sipx.core.ext.dialoginfo import DialogEntry, DialogInfo, parse_dialog_info

HEAD = '<dialog-info xmlns="urn:ietf:params:xml:ns:dialog-info" entity="sip:a@b" '


def test_round_trip() -> None:
    document = DialogInfo(
        "sip:bob@example.com",
        3,
        "partial",
        (
            DialogEntry("d1", "confirmed", "c@h", "l", "r", "initiator"),
            DialogEntry("d2", "trying", remote="sip:alice@example.com"),
        ),
    )
    assert parse_dialog_info(document.to_xml()) == document


def test_doctype_is_refused() -> None:
    body = '<!DOCTYPE dialog-info [<!ENTITY a "x">]>' + HEAD + "/>"
    for encoding in ("utf-8", "utf-16"):
        with pytest.raises(ParseError, match="DOCTYPE"):
            parse_dialog_info(body.encode(encoding))


@pytest.mark.parametrize(
    "rest",
    [
        'version="0" state="some"/>',
        'state="full"/>',
        f'version="{"9" * 5000}" state="full"/>',
        'version="0" state="full"><dialog id="1"/></dialog-info>',
        'version="0" state="full"><dialog id="1" direction="up">'
        "<state>early</state></dialog></dialog-info>",
    ],
)
def test_bad_documents(rest: str) -> None:
    with pytest.raises(ParseError):
        parse_dialog_info((HEAD + rest).encode())
