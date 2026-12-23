"""``sipx send``: send the SIP message of a file exactly as written.

``{{name}}`` in the file is replaced by a value from ``--var``, from the TOML
file of ``--env``, or by one made for each run (:func:`_made`). Nothing else is
changed, checked or answered: a wrong CSeq goes out wrong, a challenge is
shown and not answered, and a 2xx to an INVITE gets no ACK.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path

from sipx import URI, SipTimeoutError, TransportError, redact
from sipx.cli.text import Line, clean, emit
from sipx.core.message import new_branch, new_call_id, new_tag
from sipx.transport import (
    DEFAULT_PORT,
    DEFAULT_TLS_PORT,
    Address,
    Transport,
    create_transport,
    resolve,
    route_source,
)

_VARIABLE = re.compile(r"\{\{\s*([\w.-]+)\s*\}\}")
_STATUS = re.compile(rb"SIP/2\.0 (\d{3})")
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

    filled = re.sub(r"\r?\n", "\r\n", _VARIABLE.sub(value, text))
    head, blank, body = filled.partition("\r\n\r\n")
    if not blank:  # the file ends right after its last header
        head, blank = head.rstrip("\r\n"), "\r\n\r\n"
    length = str(len(body.encode()))
    head = _VARIABLE.sub(lambda m: length if m[1] == _LENGTH else m[0], head)
    return (head + blank + body).encode()


def _no_value(name: str) -> str:
    return f"no value for {{{{{name}}}}}: use --var or --env"


def _made(local: Address, transport: str) -> dict[str, str]:
    host = f"[{local[0]}]" if ":" in local[0] else local[0]
    return {
        "local": f"{host}:{local[1]}",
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
        words = _VARIABLE.sub(lambda m: env.get(m[1], m[0]), text).split(None, 2)
        target = words[1] if len(words) > 1 else ""
        if missing := _VARIABLE.search(target):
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


async def send(text: str, env: dict[str, str], args: argparse.Namespace) -> int:
    """Send ``text`` and print what comes back, up to a final response."""
    remote = await _destination(text, args, env)
    bind = None
    if args.transport == "udp":
        bind = ("::" if ":" in remote[0] else "0.0.0.0", 0)
    async with create_transport(args.transport, bind, tls_ca=args.tls_ca) as transport:
        local = await _local(transport, remote)
        data = fill(text, _made(local, args.transport) | dict(env))
        emit([[(f"→ {args.transport} {remote[0]}:{remote[1]}", "muted")]])
        emit(_shown(data))
        started = asyncio.get_running_loop().time()
        await transport.send(data, remote)
        return await _answers(transport, remote, started, args.timeout)


async def _local(transport: Transport, remote: Address) -> Address:
    connect = getattr(transport, "connect", None)
    if connect is not None:
        return await connect(remote)
    return route_source(remote[0]), transport.local_address[1]


async def _answers(
    transport: Transport, remote: Address, started: float, timeout: float
) -> int:
    loop = asyncio.get_running_loop()
    try:
        async with asyncio.timeout_at(started + timeout):
            while True:
                packet = await transport.receive()
                if transport.name == "udp" and packet.remote[0] != remote[0]:
                    continue
                elapsed = (loop.time() - started) * 1000
                emit([[], [(f"← {elapsed:.0f} ms", "muted")], *_shown(packet.data)])
                status = _STATUS.match(packet.data)
                if status and int(status[1]) >= 200:
                    return 0 if status[1].startswith(b"2") else 1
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
