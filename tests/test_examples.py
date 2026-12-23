"""The scripts in ``examples/`` run, against an agent on 127.0.0.1."""

import asyncio
import contextlib
import runpy
import sys
from pathlib import Path

import pytest

from sipx import AsyncUserAgent, Call, IncomingCall, IncomingRefer, Request, Response
from sipx.core.ext.presence import Presence, PresenceTuple
from sipx.rtp import RtpSession

EXAMPLES = Path(__file__).parents[1] / "examples"


@pytest.fixture
def run(monkeypatch):
    monkeypatch.syspath_prepend(str(EXAMPLES))
    monkeypatch.delenv("SIPX_AOR", raising=False)
    monkeypatch.delenv("SIPX_PASSWORD", raising=False)

    async def script(name: str, *argv: str) -> None:
        monkeypatch.setattr(sys, "argv", [name, *argv])
        path = str(EXAMPLES / name)
        await asyncio.to_thread(runpy.run_path, path, run_name="__main__")

    return script


@contextlib.asynccontextmanager
async def peer():
    """An agent that answers what the examples send."""
    # Bound to every address: its NOTIFY goes to the example's Contact, which
    # is not on loopback, and Windows sends nothing off-loopback from 127.0.0.1.
    async with AsyncUserAgent(local_address=("0.0.0.0", 0)) as ua:

        @ua.on("MESSAGE")
        async def message(request: Request) -> int:
            return 200

        @ua.on("REGISTER")
        async def registrar(request: Request) -> int:
            return 200

        @ua.on("PUBLISH")
        async def publish(request: Request) -> Response:
            headers = [("SIP-ETag", "e"), ("Expires", "600")]
            return Response.for_request(request, 200, headers=headers)

        @ua.on("SUBSCRIBE")
        async def subscribe(request: Request) -> None:
            state = Presence("sip:bob@example.com", (PresenceTuple("t", "open"),))
            ua.spawn(ua.notify(request, state.to_xml()))

        async def transferred(refer: IncomingRefer) -> None:
            await refer.notify(200)

        @ua.on_call
        async def incoming(call: IncomingCall) -> None:
            async with RtpSession(("127.0.0.1", 0)) as rtp:
                active: Call = await call.answer(rtp)
                active.on_refer(transferred)
                await active.wait()

        yield f"sip:bob@127.0.0.1:{ua.transport.local_address[1]}"


async def test_loopback(run, capsys) -> None:
    await run("loopback.py")
    assert "DTMF echoed: 5" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["register.py", "0.1"], "unregistered"),
        (["options.py", "{uri}"], "200 OK"),
        (["message.py", "send", "{uri}", "hi"], "200 OK"),
        (["trace.py", "{uri}"], "OPTIONS sip:bob@"),
        (["call.py", "{uri}", "--dtmf", "1", "--hold"], "ended_by='local'"),
        (["transfer.py", "{uri}", "{uri}"], "transfer result: 200"),
        (["presence.py", "watch", "{uri}", "presence"], "presence: ['open']"),
        (["presence.py", "publish", "{uri}", "open"], "published open"),
    ],
)
async def test_example(
    run, capsys, monkeypatch, argv: list[str], expected: str
) -> None:
    # presence.py waits 10 s for news; a test needs less.
    real = runpy.run_path

    def quick(path: str, run_name: str) -> None:
        namespace = real(path, run_name="quick")
        namespace["watch"].__globals__["SECONDS"] = 0.5
        name, uri, last = sys.argv[1:]
        asyncio.run(namespace[name](uri, last))

    if argv[0] == "presence.py":
        monkeypatch.setattr(runpy, "run_path", quick)
    async with peer() as uri:
        if argv[0] == "register.py":
            monkeypatch.setenv("SIPX_AOR", uri)
        await run(*(part.format(uri=uri) for part in argv))
    assert expected in capsys.readouterr().out
