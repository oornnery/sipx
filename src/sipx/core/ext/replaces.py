"""The Replaces header (RFC 3891), sans-I/O: attended transfer and pickup.

An INVITE with ``Replaces: call-id;to-tag=..;from-tag=..`` asks its
recipient to swap an existing dialog for the new one. Attended transfer
is the common use: alice talks to bob and to carol, then sends bob a
REFER whose Refer-To carries ``?Replaces=`` naming her dialog with
carol. Bob's INVITE to carol replaces that dialog, carol answers it at
once, and alice's leg ends with BYE::

    replaces = Replaces.for_dialog(alice_carol_dialog)   # at alice
    refer_to = with_replaces(carol_uri, replaces)         # Refer-To URI

    match = Replaces.parse(invite.headers["Replaces"])    # at carol
    if match.matches(dialog): ...

The tags are named from the recipient's side: ``to-tag`` is the
recipient's local tag in the replaced dialog and ``from-tag`` the remote
one (§3). :meth:`Replaces.for_dialog` builds them from the side that
knows the dialog from the other end, the transferor.

:class:`~sipx.AsyncUserAgent` advertises ``Supported: replaces``,
answers INVITEs that carry the header (481, 486, 603 per §3), and ends
the replaced dialog with BYE once the new one is answered.

RFCs observed:

 * RFC 3891: The Session Initiation Protocol (SIP) "Replaces" Header
"""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from sipx.core.dialog import Dialog
from sipx.core.errors import ParseError
from sipx.core.message.uri import URI, _parse_header_parameters, unquote

OPTION_TAG = "replaces"


@dataclass(frozen=True, slots=True)
class Replaces:
    """``Replaces: call-id;to-tag=..;from-tag=..[;early-only]``.

    Attributes:
        to_tag: the recipient's local tag in the dialog to replace.
        from_tag: the recipient's remote tag in it.
        early_only: replace the dialog only while it is still early.
    """

    call_id: str
    to_tag: str
    from_tag: str
    early_only: bool = False

    @classmethod
    def parse(cls, value: str) -> Replaces:
        """Parse a header value.

        Raises:
            ParseError: no Call-ID, or a tag is missing
                (``category == "header"``).
        """
        call_id, _, rest = value.strip().partition(";")
        call_id = call_id.strip()
        if not call_id or any(c.isspace() for c in call_id):
            raise ParseError("bad Replaces", category="header")
        tags: dict[str, str] = {}
        early_only = False
        for name, argument in _parse_header_parameters(rest):
            name = name.lower()
            if name in ("to-tag", "from-tag") and argument:
                tags[name] = unquote(argument) or ""
            elif name == "early-only":
                early_only = True
        if not tags.get("to-tag") or not tags.get("from-tag"):
            raise ParseError("Replaces needs to-tag and from-tag", category="header")
        return cls(call_id, tags["to-tag"], tags["from-tag"], early_only)

    @classmethod
    def for_dialog(cls, dialog: Dialog, *, early_only: bool = False) -> Replaces:
        """The Replaces that names ``dialog`` to its peer.

        Seen from the peer, its local tag is this side's remote tag.
        """
        key = dialog.id
        return cls(key.call_id, key.remote_tag, key.local_tag, early_only)

    def matches(self, dialog: Dialog) -> bool:
        """Whether this names ``dialog`` as held by the recipient."""
        key = dialog.id
        return (key.call_id, key.local_tag, key.remote_tag) == (
            self.call_id,
            self.to_tag,
            self.from_tag,
        )

    def __str__(self) -> str:
        flag = ";early-only" if self.early_only else ""
        return f"{self.call_id};to-tag={self.to_tag};from-tag={self.from_tag}{flag}"


def with_replaces(target: str | URI, replaces: Replaces) -> URI:
    """``target`` with ``?Replaces=`` added, escaped for a Refer-To (§6.1).

    The agent that receives the REFER copies the header into its INVITE.
    """
    uri = target if isinstance(target, URI) else URI.parse(target)
    # hvalue keeps only unreserved and "[]/?:+$" (RFC 3261 §25.1).
    value = quote(str(replaces), safe="[]/?:+$!*'()")
    headers = [(n, v) for n, v in uri.headers if n.lower() != "replaces"]
    return URI(
        scheme=uri.scheme,
        host=uri.host,
        user=uri.user,
        password=uri.password,
        port=uri.port,
        parameters=uri.parameters,
        headers=[*headers, ("Replaces", value)],
    )
