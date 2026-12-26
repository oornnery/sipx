"""``call``, ``answer``, ``watch`` and ``send``, as text and on the live screen."""

import argparse
import asyncio
import contextlib
import json
import wave

import pytest
from tuitela.testing import Tester

from sipx import AsyncUserAgent, IncomingCall, Request, SipError, StatusError
from sipx.cli import main
from sipx.cli.answer import AnswerJob
from sipx.cli.audio import read_wav
from sipx.cli.call import CallJob
from sipx.cli.live import _Done, screen
from sipx.cli.send import fill, load_env
from sipx.cli.text import clean
from sipx.cli.watch import WatchJob, call_state, target_uri
from sipx.core.ext.dialoginfo import DialogEntry, DialogInfo
from sipx.rtp import RtpSession

HERE = ("127.0.0.1", 0)


def agent(**options) -> AsyncUserAgent:
    return AsyncUserAgent(local_address=HERE, **options)


def uri_of(ua: AsyncUserAgent, user: str = "bob") -> str:
    host, port = ua.transport.local_address
    return f"sip:{user}@{host}:{port}"


def text(lines) -> str:
    return "\n".join(
        "".join(p if isinstance(p, str) else p[0] for p in line) for line in lines
    )


async def until(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():  # noqa: ASYNC110 - state another task changes
            await asyncio.sleep(0.01)


async def run(*argv: str) -> int:
    return await asyncio.to_thread(main, list(argv))


def call_job(uri: str, **changes) -> CallJob:
    args = {"uri": uri, "dtmf": "", "duration": 0.1, "play": None}
    args |= {"ladder": False, "json": False}
    return CallJob(argparse.Namespace(**args | changes))


def answering(ua: AsyncUserAgent, digits: list[str]) -> None:
    @ua.on_call
    async def incoming(call: IncomingCall) -> None:
        async with RtpSession(HERE) as rtp, call.answer(rtp) as active:
            reader = ua.spawn(_read(rtp, digits))
            await active.wait()
            reader.cancel()
        digits.append("hung up")


async def _read(rtp: RtpSession, digits: list[str]) -> None:
    while True:
        digits.append(await rtp.receive_dtmf())


async def test_call_as_json(capsys) -> None:
    digits: list[str] = []
    async with agent() as ua:
        answering(ua, digits)
        argv = ("call", uri_of(ua), "--dtmf", "42", "--duration", "0.1", "--json")
        assert await run(*argv) == 0
    found = json.loads(capsys.readouterr().out)
    assert digits[:2] == ["4", "2"]
    assert (found["status_code"], found["ended_by"]) == (200, "local")
    assert found["sent"] > 0 and found["codec"] == "PCMU"


async def test_a_comma_waits_before_the_digits(capsys) -> None:
    digits: list[str] = []
    async with agent() as ua:
        answering(ua, digits)
        argv = ("call", uri_of(ua), "--dtmf", ",4,2", "--duration", "0.1", "--json")
        assert await run(*argv) == 0
    found = json.loads(capsys.readouterr().out)
    assert digits[:2] == ["4", "2"]
    assert 4 < found["duration"] < 6  # two pauses
    assert found["sent"] > 180  # the audio goes on meanwhile


async def test_refused_call_as_json(capsys) -> None:
    async with agent() as ua:

        @ua.on_call
        async def busy(call: IncomingCall) -> None:
            await call.reject(486)

        assert await run("call", uri_of(ua), "--json") == 1
    printed = capsys.readouterr()
    assert json.loads(printed.out)["status_code"] == 486
    assert "486" in printed.err


async def test_call_ladder(capsys) -> None:
    async with agent() as ua:
        answering(ua, [])
        assert await run("call", uri_of(ua), "--ladder", "--duration", "0.1") == 0
    rows = capsys.readouterr().out.splitlines()
    shown = [
        name
        for row in rows
        for name in ("INVITE (SDP)", "200 OK (SDP)", " ACK ", "RTP PCMU", " BYE ")
        if name in row
    ]
    assert shown == ["INVITE (SDP)", "200 OK (SDP)", " ACK ", "RTP PCMU", " BYE "]
    assert len({len(row) for row in rows[1:-2]}) == 1  # the columns line up


async def test_live_call_keys_hang_up_with_bye() -> None:
    digits: list[str] = []
    async with agent() as peer, contextlib.AsyncExitStack() as stack:
        answering(peer, digits)
        job = call_job(uri_of(peer), duration=None)
        job.live = True
        ua = await stack.enter_async_context(agent(event_hooks=job.ladder.hooks()))
        running = asyncio.create_task(job.run(ua))
        await until(lambda: job.audio is not None)
        job.key("5")
        await until(lambda: digits == ["5"])
        job.key("h")
        await until(lambda: job.held)
        shown = text(job.lines(80, 24))
        assert "on hold" in shown and "h resume" in shown and "INVITE" not in shown
        running.cancel()  # what q does
        await asyncio.wait({running})
        assert job.stopped() == 0
        assert "ended by us (BYE)" in text(job.summary())
        await until(lambda: digits[-1] == "hung up")


async def test_live_call_is_cancelled_while_ringing() -> None:
    cancelled = asyncio.Event()
    async with agent() as peer:

        @peer.on_call
        async def ring(call: IncomingCall) -> None:
            await call.ring()
            await call.wait_cancelled()
            cancelled.set()

        job = call_job(uri_of(peer))
        job.live = True

        async def session() -> None:  # as the command: the agent closes with it
            async with agent(event_hooks=job.ladder.hooks()) as ua:
                await job.run(ua)

        running = asyncio.create_task(session())
        await until(lambda: "180" in text(job.ladder.lines()))
        assert "calling" in text(job.lines(80, 24))
        running.cancel()
        await asyncio.wait({running})
        async with asyncio.timeout(2):
            await cancelled.wait()
        assert job.stopped() == 1
        assert "cancelled before an answer" in text(job.summary())


async def test_answer_lists_answered_and_cancelled_calls(tmp_path) -> None:
    args = argparse.Namespace(aor=None, play=None, ring=0.1)
    job = AnswerJob(args)
    job.live = True
    async with agent() as ua, agent() as caller:
        running = asyncio.create_task(job.run(ua))
        await until(lambda: job.where)
        async with (
            RtpSession(HERE) as rtp,
            caller.call(uri_of(ua), rtp) as call,
        ):
            await rtp.send_dtmf("7")
            await until(lambda: job.entries[0].digits == "7")
            assert "in call" in text(job.lines(80, 24))
            await call.bye()
        await until(lambda: job.entries[0].state == "answered")
        args.ring = 5.0
        async with RtpSession(HERE) as rtp:
            dialing = asyncio.ensure_future(caller.call(uri_of(ua), rtp))
            await until(lambda: len(job.entries) == 2)
            await asyncio.sleep(0.05)
            dialing.cancel()
            await asyncio.wait({dialing})
        await until(lambda: job.entries[1].state == "cancelled")
        running.cancel()
        await asyncio.wait({running})
    shown = text(job.summary())
    assert "caller hung up  dtmf 7" in shown and "487" in shown


async def test_stopping_answer_ends_its_calls() -> None:
    job = AnswerJob(argparse.Namespace(aor=None, play=None, ring=0.05))
    job.live = True
    async with agent() as caller:

        async def session() -> None:
            async with agent() as ua:
                job.where = uri_of(ua)
                await job.run(ua)

        running = asyncio.create_task(session())
        await until(lambda: job.where)
        target = "sip:x@" + job.where.rpartition(" ")[2].rpartition("@")[2]
        async with (
            RtpSession(HERE) as rtp,
            RtpSession(HERE) as other,
            caller.call(target, rtp) as call,
        ):
            job.args.ring = 5.0
            ringing = asyncio.ensure_future(caller.call(target, other))
            await until(lambda: len(job.entries) == 2)
            running.cancel()
            async with asyncio.timeout(2):
                report = await call.wait()
                with pytest.raises(StatusError, match="480"):
                    await ringing
            await asyncio.wait({running})
    assert report.ended_by == "remote"
    assert [entry.state for entry in job.entries] == ["answered", "refused"]


def test_watch_survives_a_dialog_that_ends_twice() -> None:
    job = WatchJob(argparse.Namespace(aor=None, names=["1002@pbx:5070"]))
    job.live = True
    assert job.uris == ["sip:1002@pbx:5070"]
    ended = DialogEntry("a", "terminated")
    body = DialogInfo("sip:x@h", 0, "partial", (ended, ended)).to_xml()
    job._notified(job.rows[0], Request("NOTIFY", "sip:x@h", body=body))
    assert job.rows[0].state == "free"


async def test_watch_follows_a_call_and_reports_a_refusal() -> None:
    async with agent() as ua, agent() as server:

        @server.on("SUBSCRIBE")
        async def subscribe(request: Request) -> int:
            if request.uri.user == "700":
                return 489
            server.spawn(notify(request))
            return 200

        async def notify(request: Request) -> None:
            ringing = DialogEntry(
                "a", "early", direction="recipient", remote="sip:1002@lab"
            )
            for version, state, dialogs in (
                (0, "full", ()),
                (1, "partial", (ringing,)),
                (2, "partial", (DialogEntry("a", "terminated"),)),
            ):
                body = DialogInfo("sip:1001@lab", version, state, dialogs).to_xml()
                await server.notify(
                    request, body, content_type="application/dialog-info+xml"
                )
                await asyncio.sleep(0.05)

        aor = uri_of(server, "me")
        job = WatchJob(argparse.Namespace(aor=aor, names=["1001", "700"]))
        job.live = True
        states: list[str] = []
        running = asyncio.create_task(job.run(ua))
        async with asyncio.timeout(5):
            while states[-1:] != ["free"] or "ringing" not in states:
                states.append(job.rows[0].state)
                if job.rows[0].state == "ringing":
                    assert "1002@lab" in text(job.lines(80, 24))
                await asyncio.sleep(0.01)
        assert "489 Bad Event" in text(job.lines(80, 24))
        running.cancel()
        await asyncio.wait({running})


def test_watch_states_and_names() -> None:
    assert call_state([]) == ("free", "")
    assert call_state([DialogEntry("a", "early")]) == ("ringing", "")
    dialing = DialogEntry("a", "trying", direction="initiator", remote="sip:x@h")
    assert call_state([dialing]) == ("calling", "sip:x@h")
    assert call_state([dialing, DialogEntry("b", "confirmed")]) == ("in call", "")
    assert target_uri("1002", "sip:1001@pbx:5070") == "sip:1002@pbx:5070"
    assert target_uri("1002@pbx", None) == "sip:1002@pbx"
    with pytest.raises(ValueError, match="needs --aor"):
        target_uri("1002", None)


@pytest.mark.parametrize("transport", ["udp", "tcp"])
async def test_send_prints_the_exchange(tmp_path, capsys, transport) -> None:
    message = tmp_path / "options.sip"
    message.write_text(
        "OPTIONS sip:bob@{{host}} SIP/2.0\n"
        "Via: SIP/2.0/{{transport}} {{local}};branch={{branch}};rport\n"
        "From: <sip:me@{{local}}>;tag={{tag}}\nTo: <sip:bob@{{host}}>\n"
        "Call-ID: {{call_id}}\nCSeq: 1 OPTIONS\n"
        'Authorization: Digest username="u", response="abcdef"\n'
        "Max-Forwards: 70\nContent-Length: {{length}}\n"
    )
    async with AsyncUserAgent(local_address=HERE, transport=transport) as ua:
        host = uri_of(ua).partition("@")[2]
        env = tmp_path / "lab.toml"
        env.write_text(f'host = "{host}"\n')
        argv = ("send", str(message), "--transport", transport)
        assert await run(*argv, "--env", str(env)) == 0
        printed = capsys.readouterr().out
        assert "SIP/2.0 200 OK" in printed and "Content-Length: 0" in printed
        assert "abcdef" not in printed
        assert await run(*argv) == 1
    assert "no value for {{host}}" in capsys.readouterr().err


async def test_the_command_line_over_tls(tmp_path, capsys, certificates) -> None:
    message = tmp_path / "options.sip"
    message.write_text(
        "OPTIONS sips:bob@localhost SIP/2.0\n"
        "Via: SIP/2.0/{{transport}} {{local}};branch={{branch}};rport\n"
        "From: <sip:me@{{local}}>;tag={{tag}}\nTo: <sip:bob@localhost>\n"
        "Call-ID: {{call_id}}\nCSeq: 1 OPTIONS\nMax-Forwards: 70\n"
        "Content-Length: {{length}}\n"
    )
    files = {"tls_cert": certificates.cert, "tls_key": certificates.key}
    tls = ("--transport", "tls")
    async with agent(transport="tls", **files) as ua:
        uri = f"sips:bob@localhost:{ua.transport.local_address[1]}"
        send = ("send", str(message), "--to", uri, *tls)
        assert await run(*send, "--tls-ca", certificates.ca) == 0
        assert await run("options", uri, *tls, "--tls-ca", certificates.ca) == 0
        assert await run(*send) == 1
        assert "certificate of localhost refused" in capsys.readouterr().err
    assert await run("options", uri) == 1
    assert "sips" in capsys.readouterr().err
    assert await run("answer", *tls) == 1
    assert "--tls-cert" in capsys.readouterr().err


async def test_send_times_out(tmp_path, capsys) -> None:
    message = tmp_path / "broken.sip"
    message.write_text("OPTIONS sip:bob@h SIP/2.0\n")
    async with RtpSession(HERE) as silent:
        to = f"sip:127.0.0.1:{silent.local_address[1]}"
        argv = ("send", str(message), "--to", to, "--timeout", "0.1")
        assert await run(*argv) == 1
    assert "no final response in 0.1 s" in capsys.readouterr().err


def test_fill_counts_the_body_in_bytes() -> None:
    raw = fill(
        "INFO x SIP/2.0\nContent-Length: {{length}}\n\n{{word}}\n", {"word": "é"}
    )
    assert raw == "INFO x SIP/2.0\r\nContent-Length: 4\r\n\r\né\r\n".encode()


def test_env_must_be_flat(tmp_path) -> None:
    path = tmp_path / "x.toml"
    path.write_text("[a]\nb = 1\n")
    with pytest.raises(ValueError, match="a must be text"):
        load_env(str(path))


def test_wav_format_is_checked(tmp_path) -> None:
    path = str(tmp_path / "x.wav")
    for rate, valid in ((8000, True), (16000, False)):
        with wave.open(path, "wb") as file:
            file.setnchannels(1)
            file.setsampwidth(2)
            file.setframerate(rate)
            file.writeframes(bytes(320))
        if valid:
            assert read_wav(path) == bytes(320)
        else:
            with pytest.raises(ValueError, match="needs 8000 Hz"):
                read_wav(path)


def test_control_characters_do_not_reach_the_terminal() -> None:
    assert clean("Bob\x1b[2J\r\n") == "Bob?[2J??"


async def test_screen_draws_the_job_and_reads_its_keys() -> None:
    job = call_job("sip:bob@127.0.0.1")
    never = asyncio.Event()

    async def work() -> int:
        await never.wait()
        return 0

    async with agent():
        job._since = asyncio.get_running_loop().time()
        tester = Tester(screen(job, work), (80, 24))
        assert "calling  sip:bob@127.0.0.1" in tester.screen()
        tester.press("l")
        assert job.show_ladder


def ladder_job(messages: int = 1) -> CallJob:
    job = call_job("sip:bob@h", ladder=True, duration=None)
    job._since = asyncio.get_running_loop().time()
    request = Request("OPTIONS", "sip:bob@h")
    request.headers.add("Call-ID", "one")
    request.headers.add(
        "Authorization", 'Digest username="me", realm="r", response="0123abcd"'
    )
    for number in range(30):
        request.headers.add(f"X-Line-{number}", "x " * 100 + f"end-{number}")
    for _ in range(messages):
        job.ladder._sent(request)
    return job


async def refused() -> int:
    raise SipError("486 Busy Here")


@pytest.mark.parametrize("width", [80, 140])
async def test_the_messages_of_the_ladder_can_be_read(width: int) -> None:
    job = ladder_job(12)
    job.ladder.media, job.ladder.media_at = "RTP PCMU", 11
    tester = Tester(screen(job, refused), (width, 30))
    assert "OPTIONS (auth)" in tester.screen()
    assert "Call-ID" not in tester.screen()
    tester.press("up")
    assert job.ladder.selected == 11
    tester.press("up")
    assert job.ladder.selected == 10
    shown = tester.screen()
    assert "Call-ID: one" in shown and "0123abcd" not in shown
    assert sum(line.startswith(">") for line in shown.splitlines()) == 1
    assert "cancel" in shown  # the keys stay in view
    tester.press("pgdn", "pgdn")
    shown = tester.screen()
    assert "Call-ID: one" not in shown
    tester.press(*["pgdn"] * 60)
    bottom = tester.screen()
    assert "end-29" in bottom  # the last line, below others that wrap
    tester.press("pgup")
    assert tester.screen() != bottom


async def test_an_open_ladder_stays_after_the_call() -> None:
    tester = Tester(screen(ladder_job(), refused), (100, 30))
    tester.send(_Done(SipError("486 Busy Here")))
    assert "486 Busy Here" in tester.screen() and "q close" in tester.screen()
    tester.press("up")
    assert "Call-ID: one" in tester.screen()
    tester.press("q")
    assert tester.model.closed and isinstance(tester.model.result, SipError)


async def test_json_and_ladder_exclude_each_other() -> None:
    with pytest.raises(SystemExit):
        main(["call", "sip:x@h", "--json", "--ladder"])
