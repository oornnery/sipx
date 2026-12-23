"""``sipx run``: what passes, what fails and what it says about it."""

import argparse
import asyncio
import re
import sys
from pathlib import Path

import pytest
from tuitela.testing import Tester

from sipx import AsyncUserAgent
from sipx.bench import Env, scenario
from sipx.cli import main
from sipx.cli.live import screen
from sipx.cli.run import RunJob, load

HEAD = "import asyncio\nfrom sipx.bench import scenario\n\n"


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [*sys.path])
    monkeypatch.delenv("SIPX_PASSWORD", raising=False)
    return tmp_path


def write(name: str, body: str) -> str:
    Path(name).write_text(HEAD + body)
    return name


def write_env(name: str, text: str) -> None:
    Path("envs").mkdir()
    Path(f"envs/{name}.toml").write_text(text)


def traces() -> list[Path]:
    return sorted(Path("runs").rglob("*.sip"))


async def run(*argv: str) -> int:
    return await asyncio.to_thread(main, ["run", *argv])


async def test_the_example_passes(capsys) -> None:
    path = Path(__file__).parents[2] / "examples" / "scenarios"
    assert await run(str(path)) == 0
    shown = capsys.readouterr().out
    assert "✓ call_with_a_digit" in shown and "✓ busy" in shown
    assert shown.endswith("2 passed\n")
    assert traces() == []


async def test_a_failure_says_where_why_and_keeps_the_trace(capsys) -> None:
    write(
        "options.py",
        "@scenario\nasync def refused(ua, env):\n"
        "    result = await ua.options(env.pbx)\n"
        "    wanted = 200\n"
        "    assert result.status_code == wanted\n\n"
        "@scenario\nasync def fine(ua, env):\n    pass\n",
    )
    async with AsyncUserAgent(local_address=("127.0.0.1", 0)) as pbx:

        @pbx.on("OPTIONS")
        async def refuse(request) -> int:
            return 603

        port = pbx.transport.local_address[1]
        assert await run("options.py", "--var", f"pbx=sip:127.0.0.1:{port}") == 1
    shown = capsys.readouterr().out
    assert "options.py:8" in shown
    assert "assert result.status_code == wanted" in shown
    assert "result.status_code = 603" in shown and "wanted = 200" in shown
    assert "✓ fine" in shown and "1 passed  1 failed" in shown
    (trace,) = traces()
    assert trace.name == "refused.sip"
    assert str(trace) in shown
    text = trace.read_text()
    assert re.search(r"^--- 0\.\d+ sent\nOPTIONS sip:127", text, re.MULTILINE)
    assert re.search(r"^--- 0\.\d+ received\nSIP/2.0 603", text, re.MULTILINE)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("    assert 1 == 2, 'one is not two'\n", "one is not two"),
        ("    raise ValueError('odd')\n", "ValueError: odd"),
        ("    env.nowhere\n", "no value for env.nowhere: use --var or --env"),
        ("    await ua.options('not a uri')\n", "bad.py:6"),
        ("    await asyncio.sleep(9)\n", "did not end in 0.3 s"),
        ("    await asyncio.sleep(9)\n", "bad.py:6"),
        ("    raise asyncio.CancelledError\n", "CancelledError"),
        ("    raise SystemExit(0)\n", "SystemExit: 0"),
        (
            "    try:\n        await asyncio.sleep(9)\n"
            "    except asyncio.CancelledError:\n        pass\n",
            "did not end in 0.3 s",
        ),
        (
            "    async def check(word):\n        assert word == 'b'\n"
            "    async with asyncio.TaskGroup() as group:\n"
            "        group.create_task(check('a'))\n",
            "word = 'a'",
        ),
        ("    assert (\n        1 ==\n        2\n    )\n", "1 =="),
    ],
)
async def test_what_a_failure_says(capsys, body: str, expected: str) -> None:
    write("bad.py", "@scenario\nasync def bad(ua, env):\n" + body)
    assert await run("bad.py", "--timeout", "0.3") == 1
    shown = capsys.readouterr().out
    assert expected in shown and "1 failed" in shown


async def test_an_assert_in_a_handler_or_a_task_fails_the_scenario(capsys) -> None:
    write(
        "hidden.py",
        "from sipx import AsyncUserAgent\n\n"
        "@scenario\nasync def handler(ua, env):\n"
        "    async with AsyncUserAgent(local_address=('127.0.0.1', 0)) as peer:\n"
        "        @peer.on('OPTIONS')\n"
        "        async def options(request):\n"
        "            assert request.method == 'INFO'\n"
        "        port = peer.transport.local_address[1]\n"
        "        await ua.options(f'sip:127.0.0.1:{port}')\n\n"
        "@scenario\nasync def task(ua, env):\n"
        "    async def check():\n"
        "        assert env.word == 'b'\n"
        "    ua.spawn(check())\n"
        "    await asyncio.sleep(0.01)\n",
    )
    assert await run("hidden.py", "--var", "word=a") == 1
    shown = capsys.readouterr().out
    assert "request.method = 'OPTIONS'" in shown
    assert "env.word = 'a'" in shown and "2 failed" in shown


async def test_an_assert_in_a_shared_file_or_only_logged_fails(capsys) -> None:
    write(
        "_shared.py",
        "import logging\n\n"
        "async def spawned(word):\n    assert word == 'b'\n\n"
        "def logged(word):\n"
        "    try:\n        assert word == 'c'\n"
        "    except AssertionError:\n"
        "        logging.getLogger('sipx').exception('the handler failed')\n",
    )
    write(
        "uses.py",
        "from _shared import logged, spawned\n\n"
        "@scenario\nasync def task(ua, env):\n"
        "    ua.spawn(spawned('a'))\n    await asyncio.sleep(0.01)\n\n"
        "@scenario\nasync def log(ua, env):\n    logged('a')\n\n"
        "@scenario\nasync def both(ua, env):\n"
        "    logged('a')\n    raise ValueError('after it')\n",
    )
    assert await run("uses.py") == 1
    shown = capsys.readouterr().out
    assert "0 passed  3 failed" in shown
    assert "_shared.py:7" in shown and "assert word == 'b'" in shown
    both = shown.split("both", 1)[1]
    assert "ValueError: after it" in both and "assert word == 'c'" in both


@pytest.mark.parametrize(
    "body",
    [
        "raise SystemExit(0)\n",
        "@scenario\nasync def task(ua, env):\n"
        "    async def leave():\n        raise SystemExit(0)\n"
        "    ua.spawn(leave())\n    await asyncio.sleep(0.1)\n",
    ],
)
async def test_leaving_python_is_not_a_success(capsys, body: str) -> None:
    write("leaves.py", body)
    assert await run("leaves.py") == 1
    assert "called sys.exit()" in capsys.readouterr().err


async def test_env_gives_the_account_and_an_option_wins(capsys) -> None:
    write_env("lab", 'aor = "sip:1001@pbx.example"\ntransport = "tcp"\nivr = 700\n')
    write(
        "account.py",
        "@scenario\nasync def account(ua, env):\n"
        "    assert (str(ua.settings.aor), ua.transport.name, env.ivr) == "
        "(env.aor, env.wanted, '700')\n",
    )
    lab = ("account.py", "--env", "lab")
    assert await run(*lab, "--var", "wanted=tcp") == 0
    assert await run(*lab, "--var", "wanted=udp", "--transport", "udp") == 0
    capsys.readouterr()


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"a.py": "x = 1\n"}, "no @scenario in "),
        ({"a.py": "x = missing\n"}, "a.py:4: NameError"),
        ({"a.py": "@scenario\ndef plain(ua, env): ...\n"}, "TypeError"),
        (
            dict.fromkeys(
                ("a.py", "b.py"), "@scenario\nasync def same(ua, env): ...\n"
            ),
            "same is also in",
        ),
    ],
)
async def test_files_that_cannot_run(capsys, files, expected: str) -> None:
    for name, body in files.items():
        write(name, body)
    assert await run(".") == 1
    assert expected in capsys.readouterr().err


async def test_a_folder_shares_helpers_and_skips_them() -> None:
    write("_marked.py", "@scenario\nasync def not_here(ua, env): ...\n")
    write(
        "one.py",
        "from _marked import not_here\n@scenario\nasync def one(ua, env): ...\n",
    )
    assert list(load(".")) == ["one"]


async def test_the_live_screen_shows_the_running_scenario(capsys) -> None:
    write("one.py", "@scenario\nasync def one(ua, env):\n    print('hello')\n")
    write("two.py", "@scenario\nasync def two(ua, env):\n    await asyncio.sleep(9)\n")
    job = RunJob(
        argparse.Namespace(path=".", timeout=30.0, json=False),
        {},
        lambda hooks: AsyncUserAgent(local_address=("127.0.0.1", 0), event_hooks=hooks),
    )
    job.live = True
    running = asyncio.create_task(job.work())
    async with asyncio.timeout(5):
        while len(job.results) < 2:  # noqa: ASYNC110 - state another task changes
            await asyncio.sleep(0.01)
    shown = Tester(screen(job, job.work), (80, 24)).screen()
    assert "✓ one" in shown and "two" in shown
    assert "    hello" in shown and capsys.readouterr().out == ""
    assert "1 passed  1 not finished" in shown
    running.cancel()
    await asyncio.wait({running})
    assert running.cancelled() and job.stopped() == 130


def test_env_and_scenario() -> None:
    assert Env({"a": "1"}).a == "1"
    with pytest.raises(AttributeError, match=r"env\.b"):
        _ = Env({}).b
    with pytest.raises(TypeError):
        scenario(lambda ua, env: None)  # ty: ignore[invalid-argument-type]
