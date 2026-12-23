"""The arguments of the ``sipx`` command, and its one-shot requests.

The password comes from ``SIPX_PASSWORD`` or a prompt, never from a flag.
The exit code is 0 after a 2xx, or when every scenario passed, 1 on a failure
and 2 on bad arguments.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import importlib.util
import os
import sys
from collections.abc import Sequence
from pathlib import Path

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
from sipx.cli import live
from sipx.cli.answer import AnswerJob
from sipx.cli.audio import DIGITS, PAUSE, PAUSE_SECONDS
from sipx.cli.call import DEFAULT_DURATION, CallJob
from sipx.cli.job import Job
from sipx.cli.run import RunJob
from sipx.cli.send import load_env, send
from sipx.cli.text import clean
from sipx.cli.watch import WatchJob
from sipx.settings import Hook

_EVENTS: tuple[HookEvent, ...] = (
    "request",
    "provisional",
    "response",
    "incoming_request",
    "outgoing_response",
)
_TRANSPORTS = ("udp", "tcp", "tls")
# What --env may say of the account and the server, when no option does.
_ACCOUNT = ("aor", "user", "proxy", "transport", "tls_ca", "tls_cert", "tls_key")


def _trace(message: Request | Response) -> None:
    lines = redact(message).splitlines()
    print(*(clean(line) for line in lines), "", sep="\n", file=sys.stderr)


def _final(response: Response) -> int:
    print(clean(f"{response.status_code} {response.reason}"))
    return 0 if response.is_success else 1


async def _register(ua: AsyncUserAgent, args: argparse.Namespace) -> int:
    async with ua.register(args.uri, expires=args.expires) as registration:
        print(f"registered, expires in {registration.expires} s")
    return 0


async def _options(ua: AsyncUserAgent, args: argparse.Namespace) -> int:
    return _final(await ua.options(args.uri))


async def _message(ua: AsyncUserAgent, args: argparse.Namespace) -> int:
    return _final(await ua.message(args.uri, args.text))


def _digits(text: str) -> str:
    if wrong := set(text.upper()) - set(DIGITS + PAUSE):
        raise argparse.ArgumentTypeError(f"not DTMF digits: {''.join(sorted(wrong))}")
    return text.upper()


def _variable(text: str) -> tuple[str, str]:
    name, equals, value = text.partition("=")
    if not name or not equals:
        raise argparse.ArgumentTypeError(f"expected NAME=VALUE, got {text!r}")
    return name, value


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--aor", help="this side's address, sip:user@domain")
    common.add_argument("--user", help="auth username (default: the --aor user)")
    common.add_argument("--proxy", help="SIP URI every request is sent to")
    _add_transport(common)
    common.add_argument("--tls-cert", metavar="PEM", help="this side's certificate")
    common.add_argument("--tls-key", metavar="PEM", help="its private key")
    common.add_argument("--trace", action="store_true", help="print SIP to stderr")

    parser = argparse.ArgumentParser(
        prog="sipx",
        description="SIP from the command line.",
        epilog="The password is read from SIPX_PASSWORD; register and --user "
        "ask for it when that is unset.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, text: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name, parents=[common], help=text)
        added.set_defaults(run=None, job=None)
        return added

    register = command("register", "register, then unregister")
    register.set_defaults(run=_register)
    register.add_argument("uri", nargs="?", help="registrar (default: --aor domain)")
    register.add_argument("--expires", type=int, default=3600)
    options = command("options", "send OPTIONS")
    options.set_defaults(run=_options)
    options.add_argument("uri")
    message = command("message", "send an instant message")
    message.set_defaults(run=_message)
    message.add_argument("uri")
    message.add_argument("text")
    _add_call(command("call", "place a call"))
    answer = command("answer", "answer calls and list them")
    answer.set_defaults(job=AnswerJob)
    answer.add_argument("--port", type=int, default=0, help="port to listen on")
    answer.add_argument("--play", metavar="WAV", help=_PLAY)
    answer.add_argument(
        "--ring", type=float, default=1.0, help="seconds before answering (default: 1)"
    )
    watch = command("watch", "show who is in a call (BLF)")
    watch.set_defaults(job=WatchJob)
    watch.add_argument("names", nargs="+", metavar="uri", help="URI, or 1002 at --aor")
    _add_run(command("run", "run the test scenarios of a folder"))
    _add_send(commands.add_parser("send", help="send the SIP message of a file"))
    bench = commands.add_parser("bench", help="edit and run SIP tests, full screen")
    bench.set_defaults(transport=None)
    bench.add_argument("folder", nargs="?", default=".", help="default: this one")
    bench.add_argument("--env", metavar="NAME", help="environment to start with")
    bench.add_argument("--vi", action="store_true", help="start with vi keys")
    return parser


_PLAY = "8 kHz 16-bit mono WAV to play once"


def _add_transport(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--transport", choices=_TRANSPORTS, help="default: udp")
    parser.add_argument(
        "--tls-ca", metavar="PEM", help="authorities to trust, not the system's"
    )


def _add_call(call: argparse.ArgumentParser) -> None:
    call.set_defaults(job=CallJob)
    call.add_argument("uri")
    call.add_argument(
        "--dtmf",
        type=_digits,
        default="",
        help="digits to send once answered; a comma waits "
        f"{PAUSE_SECONDS} seconds, as in ,42#",
    )
    call.add_argument(
        "--duration",
        type=float,
        help=f"seconds before hanging up (default: {DEFAULT_DURATION:g}, "
        "or until q on the live screen)",
    )
    call.add_argument("--play", metavar="WAV", help=_PLAY)
    output = call.add_mutually_exclusive_group()
    output.add_argument("--ladder", action="store_true", help="show the SIP ladder")
    output.add_argument("--json", action="store_true", help="print the result as JSON")


def _add_variables(added: argparse.ArgumentParser) -> None:
    added.add_argument("--env", help="variables: a TOML file, or NAME in envs/")
    added.add_argument(
        "--var", type=_variable, action="append", default=[], metavar="NAME=VALUE"
    )


def _add_run(run: argparse.ArgumentParser) -> None:
    run.add_argument("path", help="a .py file with scenarios, or a folder of them")
    _add_variables(run)
    run.add_argument(
        "--timeout", type=float, default=30.0, help="seconds for each scenario"
    )
    _add_json(run)


def _add_json(added: argparse.ArgumentParser) -> None:
    added.add_argument(
        "--json",
        action="store_true",
        help="print each message and each result as a line of JSON",
    )


def _add_send(added: argparse.ArgumentParser) -> None:
    added.set_defaults(command="send")
    added.add_argument("file", help="the message, with {{variables}}")
    added.add_argument("--to", metavar="URI", help="default: the Request-URI")
    _add_variables(added)
    _add_transport(added)
    added.add_argument("--timeout", type=float, default=5.0, help="seconds to wait")
    added.add_argument(
        "--auth", action="store_true", help="answer a 401 or 407 as aor or user"
    )
    added.add_argument("--aor", help="this side's address, for the auth username")
    added.add_argument("--user", help="auth username (default: the aor user)")
    _add_json(added)


def _registers(args: argparse.Namespace) -> bool:
    return args.command == "register" or (args.command == "answer" and bool(args.aor))


def _auth(args: argparse.Namespace) -> tuple[str, str] | None:
    """Credentials; asks for the password when one is evidently needed."""
    user = args.user or (URI.parse(args.aor).user if args.aor else None)
    password = os.environ.get("SIPX_PASSWORD")
    if password is None and (args.user or _registers(args)):
        try:
            if args.command in ("run", "send") and args.json:  # nobody to ask
                raise EOFError
            password = getpass.getpass("SIP password: ")
        except EOFError:
            raise ValueError("no password: set SIPX_PASSWORD") from None
    if not password:
        return None
    if not user:
        raise ValueError("a password needs --user, or a user in --aor")
    return user, password


def _agent(
    args: argparse.Namespace, auth: tuple[str, str] | None, *added: EventHooks
) -> AsyncUserAgent:
    hooks: dict[HookEvent, list[Hook]] = {name: [] for name in _EVENTS}
    if args.trace:
        hooks = {name: [_trace] for name in _EVENTS}
    for more in added:
        for name, functions in more.items():
            hooks[name] += functions
    return AsyncUserAgent(
        args.aor,
        auth=auth,
        event_hooks=hooks,
        transport=args.transport,
        local_address=("0.0.0.0", getattr(args, "port", 0)),
        outbound_proxy=args.proxy,
        tls_ca=args.tls_ca,
        tls_cert=args.tls_cert,
        tls_key=args.tls_key,
    )


async def _run(
    args: argparse.Namespace, auth: tuple[str, str] | None, job: Job | None
) -> int:
    added = [job.ladder.hooks()] if isinstance(job, CallJob) else []
    async with _agent(args, auth, *added) as ua:
        return await (args.run(ua, args) if job is None else job.run(ua))


def _account(args: argparse.Namespace, env: dict[str, str]) -> None:
    """Take from ``env`` what no option says of the account and the server."""
    for name in _ACCOUNT:
        if getattr(args, name, "") is None:
            setattr(args, name, env.get(name))
    if args.transport:
        args.transport = args.transport.lower()
    if args.transport not in (None, *_TRANSPORTS):
        raise ValueError(f"transport must be one of {', '.join(_TRANSPORTS)}")


def _send(args: argparse.Namespace, env: dict[str, str]) -> int:
    auth = None
    if args.auth:
        auth = _auth(args)
        if auth is None:
            raise ValueError("--auth needs the password in SIPX_PASSWORD")
    if env.get("transport", "").lower() in _TRANSPORTS:  # {{transport}} is written UDP
        del env["transport"]
    text = Path(args.file).read_text(encoding="utf-8")
    return asyncio.run(send(text, env, args, auth))


def _scenarios(args: argparse.Namespace, env: dict[str, str]) -> int:
    auth = _auth(args)
    try:
        job = RunJob(args, env, lambda hooks: _agent(args, auth, hooks))
        if not (args.trace or args.json) and live.available():
            return live.show(job, job.work)
        return asyncio.run(job.work())
    except SystemExit as error:  # in a file being loaded, a handler or a task
        raise ValueError("a scenario file called sys.exit()") from error


def _bench(args: argparse.Namespace) -> int:
    if importlib.util.find_spec("tuitela") is None:
        raise ValueError("sipx bench needs the tui extra: uv add 'sipx[tui]'")
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError("sipx bench needs a terminal")
    from sipx.cli.bench import app

    app(Path(args.folder), args.env, vi=args.vi).run()
    return 0


def _start(args: argparse.Namespace) -> int:
    env: dict[str, str] = {}
    if args.command in ("send", "run"):
        env = (load_env(args.env) if args.env else {}) | dict(args.var)
        _account(args, env)
    args.transport = args.transport or "udp"
    if args.command == "run":
        return _scenarios(args, env)
    if args.command == "send":
        return _send(args, env)
    if args.command == "bench":
        return _bench(args)
    auth = _auth(args)
    job: Job | None = args.job(args) if args.job else None
    plain = args.trace or getattr(args, "json", False)
    if job is not None and not plain and live.available():
        return live.show(job, lambda: _run(args, auth, job))
    return asyncio.run(_run(args, auth, job))


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return the exit code."""
    args = _parser().parse_args(argv)
    try:
        return _start(args)
    except (SipError, ValueError, OSError, EOFError) as error:
        print(f"sipx: {clean(error)}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
