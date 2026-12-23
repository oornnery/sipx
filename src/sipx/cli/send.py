"""``sipx send``: send the SIP message of a file exactly as written.

``{{name}}`` in the file is replaced by a value from ``--var``, from the TOML
file of ``--env``, or by one made for each run (:func:`_made`). Nothing else is
changed, checked or answered: a wrong CSeq goes out wrong, a challenge is
shown and not answered, and a 2xx to an INVITE gets no ACK. ``--auth`` answers
one challenge, which needs a message without mistakes.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import tomllib
from collections.abc import Callable, Mapping
from pathlib import Path

from sipx import (
    URI,
    Request,
    Response,
    SipError,
    SipTimeoutError,
    TransportError,
    redact,
)
from sipx.cli.records import Records
from sipx.cli.text import Ends, Line, address, clean, emit
from sipx.core.auth import AuthDigest
from sipx.core.message import (
    new_branch,
    new_call_id,
    new_tag,
    parse_message,
)
from sipx.core.message.status import reason_phrase
from sipx.core.transaction import make_ack
from sipx.transport import (
    DEFAULT_PORT,
    DEFAULT_TLS_PORT,
    Address,
    Transport,
    create_transport,
    resolve,
    route_source,
)

type Show = Callable[[bytes, bool, str], None]
"""Gets each message, whether it was sent, and where to or after how long."""
type ShowBetween = Callable[[bytes, bool, str, Ends], None]
"""The same, and the addresses of both sides."""

VARIABLE = re.compile(r"\{\{\s*([\w.-]+)\s*\}\}")
_STATUS = re.compile(rb"SIP/2\.0 (\d{3})")
MADE = ("local", "local_ip", "transport", "branch", "tag", "call_id", "length")
"""The variables made for each run."""
_LENGTH = "length"  # known only once the rest of the body is


def load_env(name: str) -> dict[str, str]:
    """The variables of ``name``: a TOML file, or ``envs/<name>.toml``.

    Raises:
        ValueError: not flat TOML.
        OSError: no such file.
    """
    path = Path(name)
    if not path.suffix:
        path = Path("envs") / f"{name}.toml"
    with path.open("rb") as file:
        try:
            values = tomllib.load(file)
        except tomllib.TOMLDecodeError as error:
            raise ValueError(f"{path}: {error}") from None
    for key, value in values.items():
        if not isinstance(value, str | int):
            raise ValueError(f"{path}: {key} must be text or a number")
    return {key: str(value) for key, value in values.items()}


def fill(text: str, values: Mapping[str, str]) -> bytes:
    """``text`` as a message: variables replaced, lines ended by CRLF.

    Raises:
        ValueError: a variable has no value.
    """

    def value(match: re.Match[str]) -> str:
        name = match[1]
        if name in values:
            return values[name]
        if name == _LENGTH:
            return match[0]
        raise ValueError(_no_value(name))

    filled = re.sub(r"\r?\n", "\r\n", VARIABLE.sub(value, text))
    head, blank, body = filled.partition("\r\n\r\n")
    if not blank:  # the file ends right after its last header
        head, blank = head.rstrip("\r\n"), "\r\n\r\n"
    length = str(len(body.encode()))
    head = VARIABLE.sub(lambda m: length if m[1] == _LENGTH else m[0], head)
    return (head + blank + body).encode()


def _no_value(name: str) -> str:
    return f"no value for {{{{{name}}}}}: use --var or --env"


def _made(local: Address, transport: str) -> dict[str, str]:
    return {
        "local": address(local),
        "local_ip": local[0],
        "transport": transport.upper(),
        "branch": new_branch(),
        "tag": new_tag(),
        "call_id": new_call_id(),
    }


async def _destination(
    text: str, args: argparse.Namespace, env: Mapping[str, str]
) -> Address:
    """``--to``, or the Request-URI of the file."""
    target = args.to
    if target is None:
        words = VARIABLE.sub(lambda m: env.get(m[1], m[0]), text).split(None, 2)
        target = words[1] if len(words) > 1 else ""
        if missing := VARIABLE.search(target):
            raise ValueError(_no_value(missing[1]))
    try:
        uri = URI.parse(target)
    except ValueError as error:
        raise ValueError(f"no destination, use --to: {error}") from None
    if args.transport == "tls":  # the name, which the certificate is checked for
        return uri.host.strip("[]").lower(), uri.port or DEFAULT_TLS_PORT
    if uri.scheme == "sips":
        raise TransportError("sips: destinations need --transport tls")
    return await resolve(uri.host, uri.port or DEFAULT_PORT)


async def send(
    text: str,
    env: dict[str, str],
    args: argparse.Namespace,
    auth: tuple[str, str] | None = None,
) -> int:
    """Send ``text`` and show what comes back, up to a final response."""
    records = Records() if args.json else None
    name = Path(args.file).stem
    loop = asyncio.get_running_loop()
    started = loop.time()

    def show(data: bytes, sent: bool, where: str, ends: Ends) -> None:
        if records:
            text = "\n".join(redact(data).splitlines()).rstrip()
            records.message(name, loop.time() - started, sent, text, ends)
        else:
            mark = "→" if sent else "←"
            emit([[(f"{mark} {where}", "muted")], *_shown(data), []])

    try:
        status = await _exchange(text, env, args, auth, show)
    except (SipError, ValueError, OSError) as error:
        if records is None:
            raise
        records.result(name, loop.time() - started, failure=[str(error)])
        return 1
    passed = 200 <= status < 300
    if records:
        failure = [] if passed else [f"answered {status} {reason_phrase(status)}"]
        records.result(name, loop.time() - started, failure=failure)
    return 0 if passed else 1


async def _exchange(
    text: str,
    env: Mapping[str, str],
    args: argparse.Namespace,
    auth: tuple[str, str] | None,
    show_between: ShowBetween,
) -> int:
    remote = await _destination(text, args, env)
    bind = None
    if args.transport == "udp":
        bind = ("::" if ":" in remote[0] else "0.0.0.0", 0)
    async with create_transport(args.transport, bind, tls_ca=args.tls_ca) as transport:
        local = await _local(transport, remote)

        def show(data: bytes, sent: bool, where: str) -> None:
            show_between(data, sent, where, (local, remote))

        where = f"{args.transport} {remote[0]}:{remote[1]}"

        async def put(data: bytes) -> None:
            show(data, True, where)
            await transport.send(data, remote)

        data = fill(text, _made(local, args.transport) | dict(env))
        await put(data)
        status, answer = await _answer(transport, remote, args.timeout, show)
        if auth and status in (401, 407):
            for message in _authorized(data, answer, auth):
                await put(message)
            status, _ = await _answer(transport, remote, args.timeout, show, answer)
        return status


def _authorized(data: bytes, answer: bytes, auth: tuple[str, str]) -> list[bytes]:
    """The request again with credentials, after the ACK an INVITE needs."""
    request, response = parse_message(data), parse_message(answer)
    if not isinstance(request, Request) or not isinstance(response, Response):
        raise ValueError("--auth needs a request in the file")
    again = AuthDigest(*auth).authorize(request, response).to_bytes()
    if request.method != "INVITE":
        return [again]
    return [make_ack(request, response).to_bytes(), again]


async def _local(transport: Transport, remote: Address) -> Address:
    connect = getattr(transport, "connect", None)
    if connect is not None:
        return await connect(remote)
    return route_source(remote[0]), transport.local_address[1]


async def _answer(
    transport: Transport,
    remote: Address,
    timeout: float,
    show: Show,
    seen: bytes = b"",
) -> tuple[int, bytes]:
    """The final response; ``seen`` is one that may come again."""
    loop = asyncio.get_running_loop()
    started = loop.time()
    try:
        async with asyncio.timeout_at(started + timeout):
            while True:
                packet = await transport.receive()
                if transport.name == "udp" and packet.remote[0] != remote[0]:
                    continue
                if packet.data == seen:
                    continue
                show(packet.data, False, f"{(loop.time() - started) * 1000:.0f} ms")
                status = _STATUS.match(packet.data)
                if status and int(status[1]) >= 200:
                    return int(status[1]), packet.data
    except TimeoutError:
        raise SipTimeoutError(f"no final response in {timeout:g} s") from None


def _shown(data: bytes) -> list[Line]:
    """A message with its credentials masked, the start line in colour."""
    first, *rest = redact(data).rstrip().splitlines() or [""]
    status = _STATUS.match(data)
    color = "blue"
    if status:
        color = "green" if status[1].startswith(b"2") else "yellow"
    lines: list[Line] = [[(clean(first), color)]]
    return lines + [[clean(line)] for line in rest]
