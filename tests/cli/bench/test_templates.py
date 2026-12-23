"""What new files start from: every template works as it is."""

import asyncio
import sys
from pathlib import Path

import pytest

from sipx import AsyncUserAgent, IncomingCall, Request
from sipx.cli import main
from sipx.cli.bench import project
from sipx.cli.bench.templates import BUILT_IN, of_project, scenario_of
from sipx.cli.run import load
from sipx.cli.send import MADE, fill
from sipx.core.message import parse_message
from sipx.rtp import RtpSession

SCENARIOS = [t for t in BUILT_IN if t.suffix == ".py"]
REQUESTS = [t for t in BUILT_IN if t.suffix == ".sip"]
ENVIRONMENT = next(t for t in BUILT_IN if t.suffix == ".toml")
VALUES = {
    "local": "127.0.0.1:5060",
    "local_ip": "127.0.0.1",
    "transport": "UDP",
    "branch": "z9hG4bK1",
    "tag": "1",
    "call_id": "1",
}


@pytest.fixture(autouse=True)
def path_as_it_was(monkeypatch) -> None:
    monkeypatch.setattr(sys, "path", [*sys.path])


@pytest.fixture
def env(tmp_path) -> dict[str, str]:
    project.create(tmp_path, "envs", "lab", ".toml", ENVIRONMENT.text)
    return project.environment(tmp_path, "lab")


@pytest.mark.parametrize("template", REQUESTS, ids=lambda t: t.title)
def test_a_request_has_every_value(template, env) -> None:
    data = fill(template.text, VALUES | env)
    assert b"{{" not in data
    if template.title != "Malformed request":
        assert isinstance(parse_message(data), Request)
    else:
        with pytest.raises(ValueError, match="CSeq"):
            parse_message(data)


@pytest.mark.parametrize("template", SCENARIOS, ids=lambda t: t.title)
def test_a_scenario_loads(template, tmp_path) -> None:
    path = tmp_path / "x.py"
    path.write_text(template.text)
    assert len(load(str(path))) == 1


async def test_the_scenarios_pass(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("SIPX_PASSWORD", "pw")
    async with AsyncUserAgent(local_address=("127.0.0.1", 0)) as pbx:

        @pbx.on("REGISTER")
        async def registrar(request: Request) -> int:
            return 200

        @pbx.on_call
        async def incoming(call: IncomingCall) -> None:
            if call.request.uri.user == "slow":
                await asyncio.sleep(9)
            async with RtpSession(("127.0.0.1", 0)) as rtp:
                await (await call.answer(rtp)).wait()

        host = f"127.0.0.1:{pbx.transport.local_address[1]}"
        for template in SCENARIOS:
            if template.title == "Blind transfer":  # needs a third side
                continue
            user = "slow" if "CANCEL" in template.title else "bob"
            path = tmp_path / "x.py"
            path.write_text(template.text)
            argv = ["run", str(path), "--aor", f"sip:me@{host}"]
            argv += ["--var", f"target=sip:{user}@{host}"]
            assert await asyncio.to_thread(main, argv) == 0, template.title


@pytest.mark.parametrize(
    ("first", "expected"),
    [
        ("INVITE {{target}} SIP/2.0", "ua.call(env.target, rtp)"),
        ("OPTIONS sip:1@h SIP/2.0", 'ua.options("sip:1@h")'),
        ("INFO sip:{{who}}@h SIP/2.0", 'ua.request("INFO", f"sip:{env.who}@h")'),
        ("OPTIONS {{not-a-name}} SIP/2.0", "ua.options(env.target)"),
        ("OPTIONS {{class}} SIP/2.0", "ua.options(env.target)"),
        ('OPTIONS sip:"+evil()+" SIP/2.0', "ua.options(env.target)"),
        ("REGISTER sip:h SIP/2.0", "ua.register(expires=60)"),
    ],
)
def test_a_request_becomes_a_scenario(first: str, expected: str) -> None:
    text = scenario_of(f"{first}\nVia: x\n")
    assert expected in text
    compile(text, "x.py", "exec")


def test_a_response_is_not_a_scenario() -> None:
    with pytest.raises(ValueError, match="not a request"):
        scenario_of("SIP/2.0 200 OK\n")


def test_templates_of_the_project(tmp_path) -> None:
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates/ours.sip").write_text("OPTIONS x SIP/2.0\n")
    (tmp_path / "templates/notes.txt").write_text("no")
    (found,) = of_project(tmp_path)
    assert (found.title, found.folder, found.suffix) == ("ours.sip", "requests", ".sip")


def test_files_and_environments(tmp_path) -> None:
    path = project.create(tmp_path, "requests", "a-b.sip", ".sip", "x")
    assert path == Path("requests/a-b.sip")
    with pytest.raises(FileExistsError):
        project.create(tmp_path, "requests", "a-b", ".sip", "y")
    assert (tmp_path / path).read_text() == "x"
    for wrong in ("", "../x", "a/b", ".hidden", "a b"):
        with pytest.raises(ValueError, match="letters"):
            project.create(tmp_path, "requests", wrong, ".sip", "y")
    assert project.files(tmp_path) == {"requests": (path,)}
    assert project.environments(tmp_path) == ()


def test_a_link_out_of_the_project_is_not_a_file_of_it(tmp_path) -> None:
    root, outside = tmp_path / "project", tmp_path / "secrets.toml"
    outside.write_text('token = "x"\n')
    (root / "envs").mkdir(parents=True)
    try:
        (root / "envs/lab.toml").symlink_to(outside)
    except OSError:
        pytest.skip("no links for this user")
    assert project.environments(root) == ()
    assert project.files(root) == {"envs": ()}
    for name in ("lab", "../../secrets"):
        with pytest.raises(FileNotFoundError):
            project.environment(root, name)


def test_variables_say_where_they_come_from() -> None:
    env = {"target": "sip:1", "password": "x", "transport": "tcp"}
    text = "{{target}} {{password}} {{transport}} {{nowhere}} {{target}} {{tag}}"
    found = {v.name: v for v in project.variables(text, "lab", env)}
    assert list(found) == ["target", "password", "transport", "nowhere", "tag"]
    assert (found["target"].value, found["target"].origin) == ("sip:1", "lab.toml")
    assert found["password"].value == "••••••"
    assert found["transport"].value == "TCP" and "transport" in MADE
    assert found["nowhere"].missing and found["nowhere"].origin == "not in lab.toml"
