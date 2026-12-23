"""The ``sipx`` command: register, options, message and call.

The password comes from ``SIPX_PASSWORD`` or a prompt, never from a flag.
The exit code is 0 after a 2xx, 1 on a failure and 2 on bad arguments.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import getpass
import os
import sys
from collections.abc import Sequence

from sipx import (
    URI,
    AsyncUserAgent,
    EventHooks,
    HookEvent,
    Request,
    Response,
    SipError,
    redact,
)
from sipx.rtp import RtpSession

_EVENTS: tuple[HookEvent, ...] = (
    "request",
    "provisional",
    "response",
    "incoming_request",
    "outgoing_response",
)


def _trace(message: Request | Response) -> None:
    print(redact(message), file=sys.stderr)


def _final(response: Response) -> int:
    print(response.status_code, response.reason)
    return 0 if response.is_success else 1


async def _register(ua: AsyncUserAgent, args: argparse.Namespace) -> int:
    async with ua.register(args.uri, expires=args.expires) as registration:
        print(f"registered, expires in {registration.expires} s")
    return 0


async def _options(ua: AsyncUserAgent, args: argparse.Namespace) -> int:
    return _final(await ua.options(args.uri))


async def _message(ua: AsyncUserAgent, args: argparse.Namespace) -> int:
    return _final(await ua.message(args.uri, args.text))


async def _call(ua: AsyncUserAgent, args: argparse.Namespace) -> int:
    async with RtpSession() as rtp, ua.call(args.uri, rtp) as call:
        for digit in args.dtmf:
            await rtp.send_dtmf(digit)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(args.duration):
                await call.wait()
    report = await call.wait()
    print(
        f"{report.status_code} {report.reason}, {report.duration:.1f} s, "
        f"ended by {report.ended_by}"
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--aor", help="this side's address, sip:user@domain")
    common.add_argument("--user", help="auth username (default: the --aor user)")
    common.add_argument("--proxy", help="SIP URI every request is sent to")
    common.add_argument("--transport", choices=("udp", "tcp"), default="udp")
    common.add_argument("--trace", action="store_true", help="print SIP to stderr")

    parser = argparse.ArgumentParser(
        prog="sipx",
        description="SIP from the command line.",
        epilog="The password is read from SIPX_PASSWORD; register and --user "
        "ask for it when that is unset.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, run: object, text: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name, parents=[common], help=text)
        added.set_defaults(run=run)
        return added

    register = command("register", _register, "register, then unregister")
    register.add_argument("uri", nargs="?", help="registrar (default: --aor domain)")
    register.add_argument("--expires", type=int, default=3600)
    command("options", _options, "send OPTIONS").add_argument("uri")
    message = command("message", _message, "send an instant message")
    message.add_argument("uri")
    message.add_argument("text")
    call = command("call", _call, "place a call")
    call.add_argument("uri")
    call.add_argument("--dtmf", default="", help="digits to send once answered")
    call.add_argument(
        "--duration", type=float, default=10.0, help="seconds before hanging up"
    )
    return parser


def _auth(args: argparse.Namespace) -> tuple[str, str] | None:
    """Credentials; asks for the password when one is evidently needed."""
    user = args.user or (URI.parse(args.aor).user if args.aor else None)
    password = os.environ.get("SIPX_PASSWORD")
    if password is None and (args.user or args.command == "register"):
        password = getpass.getpass("SIP password: ")
    if not password:
        return None
    if not user:
        raise ValueError("a password needs --user, or a user in --aor")
    return user, password


async def _run(args: argparse.Namespace, auth: tuple[str, str] | None) -> int:
    hooks: EventHooks = {name: [_trace] for name in _EVENTS} if args.trace else {}
    async with AsyncUserAgent(
        args.aor,
        auth=auth,
        event_hooks=hooks,
        transport=args.transport,
        outbound_proxy=args.proxy,
    ) as ua:
        return await args.run(ua, args)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return the exit code."""
    args = _parser().parse_args(argv)
    try:
        return asyncio.run(_run(args, _auth(args)))
    except (SipError, ValueError, OSError, EOFError) as error:
        print(f"sipx: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
