"""``run --json``, ``send --json`` and ``send --auth``, which the workbench uses."""

import asyncio
import contextlib
import io
import json
import os
import sys
from pathlib import Path

import pytest

from sipx import AsyncUserAgent, Request
from sipx.cli import main
from sipx.core.message import parse_message

HERE = ("127.0.0.1", 0)
MESSAGE = """{method} sip:bob@127.0.0.1 SIP/2.0
Via: SIP/2.0/{{{{transport}}}} {{{{local}}}};branch={{{{branch}}}};rport
Max-Forwards: 70
From: <{{{{aor}}}}>;tag={{{{tag}}}}
To: <sip:bob@127.0.0.1>
Call-ID: {{{{call_id}}}}
CSeq: 1 {method}
Contact: <sip:me@{{{{local}}}}>
Content-Length: {{{{length}}}}
"""


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [*sys.path])
    monkeypatch.delenv("SIPX_PASSWORD", raising=False)
    return tmp_path


def write(name: str, text: str) -> str:
    Path(name).parent.mkdir(exist_ok=True)
    Path(name).write_text(text)
    return name


async def run(*argv: str) -> int:
    return await asyncio.to_thread(main, list(argv))


def records(capsys) -> list[dict]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


class Challenging(asyncio.DatagramProtocol):
    """Answers 401 until a request has credentials, then 200."""

    def __init__(self) -> None:
        self.got: list[Request] = []

    def connection_made(self, transport) -> None:
        self.transport = transport
        self.uri = f"sip:127.0.0.1:{transport.get_extra_info('sockname')[1]}"

    def datagram_received(self, data, addr) -> None:
        request = parse_message(data)
        assert isinstance(request, Request)
        self.got.append(request)
        if request.method == "ACK":
            return
        first = "SIP/2.0 200 OK\r\n"
        if "Authorization" not in request.headers:
            first = (
                "SIP/2.0 401 Unauthorized\r\n"
                'WWW-Authenticate: Digest realm="pbx", nonce="abc", qop="auth"\r\n'
            )
        same = "".join(
            f"{name}: {request.headers[name]}\r\n"
            for name in ("Via", "From", "To", "Call-ID", "CSeq")
        )
        answer = f"{first}{same}Content-Length: 0\r\n\r\n"
        self.transport.sendto(answer.encode(), addr)


@contextlib.asynccontextmanager
async def challenging():
    loop = asyncio.get_running_loop()
    transport, server = await loop.create_datagram_endpoint(
        Challenging, local_addr=HERE
    )
    try:
        yield server
    finally:
        transport.close()


async def test_run_prints_each_message_and_result(capsys) -> None:
    write(
        "ask.py",
        "from sipx.bench import scenario\n\n"
        "@scenario\nasync def ask(ua, env):\n"
        "    print('asking')\n"
        "    result = await ua.options(env.pbx)\n"
        "    assert result.status_code == 603\n",
    )
    async with AsyncUserAgent(local_address=HERE) as pbx:
        port = pbx.transport.local_address[1]
        var = f"pbx=sip:127.0.0.1:{port}"
        assert await run("run", "ask.py", "--json", "--var", var) == 1
    sent, received, result = records(capsys)
    assert (sent["type"], sent["scenario"], sent["sent"]) == ("message", "ask", True)
    assert sent["text"].startswith("OPTIONS sip:127.0.0.1")
    assert received["text"].startswith("SIP/2.0 200") and not received["sent"]
    assert received["at"] >= sent["at"]
    assert sent["remote"] == received["remote"] == f"127.0.0.1:{port}"
    assert sent["local"] == received["local"] != sent["remote"]
    assert not result["passed"] and result["printed"] == ["asking"]
    assert "assert result.status_code == 603" in result["failure"]
    assert "runs" not in os.listdir()


async def test_a_file_that_prints_as_it_loads(capsys) -> None:
    write(
        "x.py",
        "from sipx.bench import scenario\n\nprint('loading')\n\n"
        "@scenario\nasync def a(ua, env): ...\n",
    )
    assert await run("run", "x.py", "--json") == 0
    assert [record["type"] for record in records(capsys)] == ["result"]


@pytest.mark.parametrize("method", ["REGISTER", "INVITE"])
async def test_send_answers_one_challenge(capsys, monkeypatch, method: str) -> None:
    monkeypatch.setenv("SIPX_PASSWORD", "secret-word")
    write("x.sip", MESSAGE.format(method=method))
    write("envs/lab.toml", 'aor = "sip:me@127.0.0.1"\ntransport = "udp"\n')
    async with challenging() as server:
        argv = ("send", "x.sip", "--env", "lab", "--to", server.uri)
        assert await run(*argv, "--auth", "--json") == 0
    methods = [request.method for request in server.got]
    assert methods == ([method, "ACK", method] if method == "INVITE" else [method] * 2)
    assert 'username="me"' in server.got[-1].headers["Authorization"]
    assert server.got[-1].headers["CSeq"] == f"2 {method}"
    assert "SIP/2.0/UDP" in server.got[0].headers["Via"]
    shown = capsys.readouterr().out
    assert json.loads(shown.splitlines()[-1])["passed"]
    response = server.got[-1].headers["Authorization"].partition('response="')[2]
    assert "secret-word" not in shown and response[:32] not in shown


async def test_send_says_what_refused_it(capsys) -> None:
    write("x.sip", MESSAGE.format(method="REGISTER"))
    async with challenging() as server:
        argv = ("send", "x.sip", "--json", "--var", "aor=sip:me@h", "--to")
        assert await run(*argv, server.uri) == 1
        assert len(server.got) == 1
    assert records(capsys)[-1]["failure"] == ["answered 401 Unauthorized"]
    assert await run("send", "x.sip", "--json") == 1
    result = records(capsys)[-1]
    assert result["failure"] == ["no value for {{aor}}: use --var or --env"]


async def test_json_never_asks_for_the_password(capsys, monkeypatch) -> None:
    monkeypatch.setattr("getpass.getpass", lambda _: pytest.fail("asked"))
    write("x.sip", MESSAGE.format(method="REGISTER"))
    assert await run("send", "x.sip", "--json", "--auth", "--user", "me") == 1
    assert "set SIPX_PASSWORD" in capsys.readouterr().err


async def test_a_reader_that_is_gone_does_not_stop_the_scenario(monkeypatch) -> None:
    class Gone(io.StringIO):
        def write(self, text: str) -> int:
            raise BrokenPipeError

    write(
        "x.py", "from sipx.bench import scenario\n@scenario\nasync def a(ua, env): ..."
    )
    monkeypatch.setattr(sys, "stdout", Gone())
    assert await run("run", "x.py", "--json") == 0


async def test_an_unknown_transport_in_the_environment(capsys) -> None:
    write("x.sip", MESSAGE.format(method="OPTIONS"))
    assert await run("send", "x.sip", "--var", "transport=sctp") == 1
    assert "transport must be one of udp" in capsys.readouterr().err
