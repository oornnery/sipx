"""The ``sipx`` command against an agent on 127.0.0.1."""

import asyncio
import contextlib

import pytest

from sipx import AsyncUserAgent, IncomingCall, Request
from sipx.cli import main
from sipx.rtp import RtpSession


@contextlib.asynccontextmanager
async def server():
    async with AsyncUserAgent(local_address=("127.0.0.1", 0)) as ua:
        host, port = ua.transport.local_address
        yield ua, f"sip:bob@{host}:{port}"


async def run(*argv: str) -> int:
    return await asyncio.to_thread(main, list(argv))


async def test_options(capsys) -> None:
    async with server() as (_, uri):
        assert await run("options", uri) == 0
    assert capsys.readouterr().out == "200 OK\n"


async def test_message_and_trace(capsys) -> None:
    seen: list[str] = []
    async with server() as (ua, uri):

        @ua.on("MESSAGE")
        async def received(request: Request) -> int:
            seen.append(request.text())
            return 200 if seen[-1] == "hello" else 403

        assert await run("message", uri, "hello", "--trace") == 0
        assert await run("message", uri, "other") == 1
    assert seen == ["hello", "other"]
    assert "MESSAGE sip:bob@127.0.0.1" in capsys.readouterr().err


async def test_register_takes_the_password_from_the_environment(
    monkeypatch, capsys
) -> None:
    monkeypatch.setenv("SIPX_PASSWORD", "pw")
    seen: list[str] = []
    async with server() as (ua, uri):

        @ua.on("REGISTER")
        async def registrar(request: Request) -> int:
            seen.append(request.headers["Expires"])
            return 200

        aor = uri.replace("bob@", "alice@")
        assert await run("register", uri, "--aor", aor, "--expires", "60") == 0
    assert seen == ["60", "0"]
    assert "expires in 60 s" in capsys.readouterr().out


async def test_register_asks_for_the_password(monkeypatch) -> None:
    monkeypatch.delenv("SIPX_PASSWORD", raising=False)
    asked: list[str] = []
    monkeypatch.setattr("getpass.getpass", lambda prompt: asked.append(prompt) or "")
    async with server() as (ua, uri):

        @ua.on("REGISTER")
        async def registrar(request: Request) -> int:
            return 403

        assert await run("register", uri) == 1
    assert asked


async def test_call_with_dtmf(capsys) -> None:
    digits: list[str] = []
    async with server() as (ua, uri):

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            async with RtpSession(("127.0.0.1", 0)) as rtp:
                active = await call.answer(rtp)
                digits.append(await rtp.receive_dtmf(timeout=5))
                await active.wait()

        assert await run("call", uri, "--dtmf", "7", "--duration", "0.3") == 0
    assert digits == ["7"]
    assert "ended by local" in capsys.readouterr().out


async def test_a_failure_exits_1(capsys) -> None:
    assert await run("options", "not a uri") == 1
    assert capsys.readouterr().err.startswith("sipx: ")


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["options"],
        ["message", "sip:bob@127.0.0.1"],
        ["options", "sip:bob@127.0.0.1", "--transport", "sctp"],
        ["register", "--password", "x"],
    ],
)
def test_bad_arguments_exit_2(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as error:
        main(argv)
    assert error.value.code == 2
