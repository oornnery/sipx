"""The runs of the workbench: another process, and what ``runs/`` keeps."""

import asyncio
import json
from pathlib import Path

import pytest

from sipx.cli.bench import runs
from sipx.cli.bench.runs import Run

HEAD = "import asyncio\nfrom pathlib import Path\nfrom sipx.bench import scenario\n\n"


def write(root: Path, body: str) -> Path:
    (root / "x.py").write_text(HEAD + body)
    return Path("x.py")


def record(kind: str, **values: object) -> str:
    return json.dumps({"type": kind, "scenario": "ask", **values})


async def execute(root: Path, file: Path, env: str = "") -> tuple[Run, ...]:
    found: tuple[Run, ...] = ()
    start = None
    async for value in runs.execute(root, file, env, auth=False):
        if isinstance(value, Run):
            start = value
        else:
            assert start is not None
            found = runs.add(found, start, value)
    return found


async def test_a_run_is_kept_as_it_was_shown(tmp_path) -> None:
    (tmp_path / "envs").mkdir()
    (tmp_path / "envs/lab.toml").write_text('word = "hello"\n')
    file = write(
        tmp_path,
        "@scenario\nasync def one(ua, env):\n    print(env.word)\n\n"
        "@scenario\nasync def two(ua, env):\n    assert env.word == 'bye'\n",
    )
    one, two = await execute(tmp_path, file, "lab")
    assert (one.name, one.passed, one.printed) == ("one", True, ("hello",))
    assert two.passed is False and "assert env.word == 'bye'" in two.failure
    assert runs.history(tmp_path) == (two, one)
    again = await execute(tmp_path, file, "lab")
    assert again[0].folder != one.folder
    assert len(runs.history(tmp_path)) == 4


async def test_a_file_that_does_not_load_is_a_failure(tmp_path) -> None:
    (found,) = await execute(tmp_path, write(tmp_path, "import nowhere\n"))
    assert found.passed is False
    assert "nowhere" in "\n".join(found.failure)


@pytest.mark.parametrize("times", [1, 2])
async def test_a_stopped_run_ends_its_call_first(tmp_path, times: int) -> None:
    file = write(
        tmp_path,
        "@scenario\nasync def slow(ua, env):\n"
        "    Path('started').touch()\n"
        "    try:\n        await asyncio.sleep(30)\n"
        "    finally:\n"
        "        await asyncio.sleep(0.3)\n        Path('ended').touch()\n",
    )
    running = asyncio.create_task(execute(tmp_path, file))
    async with asyncio.timeout(10):
        while not (tmp_path / "started").exists():  # noqa: ASYNC110 - another process
            await asyncio.sleep(0.01)
    for _ in range(times):  # quitting the screen cancels twice
        running.cancel()
        await asyncio.sleep(0.05)
    await asyncio.wait({running})
    assert running.cancelled()
    assert (tmp_path / "ended").exists()


def test_the_command() -> None:
    scenario, request = Path("scenarios/-a.py"), Path("requests/b.sip")
    assert runs.command(scenario, "", auth=True) == [
        "run",
        "./scenarios/-a.py",
        "--json",
    ]
    assert runs.command(request, "lab", auth=True) == [
        *("send", "./requests/b.sip", "--json"),
        *("--env", "./envs/lab.toml", "--auth"),
    ]


def linked(link: Path, target: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("no links for this user")


def test_export_stays_in_the_folder_of_the_run(tmp_path) -> None:
    root, outside = tmp_path / "project", tmp_path / "outside"
    outside.write_text("mine")
    keep(root, "2026-01-01", message("OPTIONS sip:h SIP/2.0", sent=True))
    linked(root / "runs/2026-01-01/ask.sip", outside)
    (run,) = runs.history(root)
    runs.export(run)
    assert outside.read_text() == "mine"
    assert runs.export(run).read_text().startswith("--- 0.500 sent\n")


def test_a_run_folder_that_is_a_link_is_left_out(tmp_path) -> None:
    keep(tmp_path, "2026-01-01", message("OPTIONS sip:h SIP/2.0", sent=True))
    (tmp_path / "runs/2026-01-01").rename(tmp_path / "requests")
    linked(tmp_path / "runs/2026-01-02", tmp_path / "requests")
    assert runs.history(tmp_path) == ()


@pytest.mark.parametrize(
    "line",
    [
        record("result", scenario="../../victim", passed=True, seconds=1),
        record("result", passed=True, seconds="x", failure=[], printed=[]),
        record("result", passed=True, seconds=1, failure=[5], printed=[]),
        record("message", at=0, sent=True, text=5),
        record("message", at=0, sent=True, text="x", remote=5),
        record("message", scenario=["a"], at=0, sent=True, text="x"),
        record("result", passed=True, seconds=1, failure=["\ud800"], printed=[]),
        record("message", scenario="a\0", at=0, sent=True, text="x"),
        "[" * 100_000,
        "5",
    ],
    ids=lambda line: line[:40].encode("ascii", "replace").decode(),
)
def test_a_run_file_that_was_not_written_here(tmp_path, line: str) -> None:
    keep(tmp_path, "2026-01-01", line)
    assert runs.history(tmp_path) == ()


async def test_runs_stay_in_the_project(tmp_path) -> None:
    root, outside = tmp_path / "project", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    linked(root / "runs", outside)
    with pytest.raises(OSError, match="out of this folder"):
        await execute(root, Path("x.py"))
    assert not list(outside.iterdir())


def keep(root: Path, day: str, *lines: str) -> None:
    head = {"type": "run", "file": "a.py", "env": "", "started": f"{day}T10:20:30"}
    folder = root / "runs" / day
    folder.mkdir(parents=True)
    text = "\n".join([json.dumps(head), *lines])
    (folder / "run.jsonl").write_text(text)


def result(passed: bool) -> str:
    return record("result", passed=passed, seconds=1.0, failure=[], printed=[])


def message(text: str, *, sent: bool) -> str:
    return record("message", at=0.5, sent=sent, text=text)


def test_history_compares_with_the_last_that_passed(tmp_path) -> None:
    ask = message("OPTIONS sip:h SIP/2.0\nCSeq: 1 OPTIONS", sent=True)
    ok = message("SIP/2.0 200 OK\nCSeq: 1 OPTIONS", sent=False)
    no = message("SIP/2.0 603 Decline\nCSeq: 1 OPTIONS", sent=False)
    keep(tmp_path, "2026-01-01", ask, ok, result(True))
    keep(tmp_path, "2026-01-02", ask, ok, result(True))
    keep(tmp_path, "2026-01-03", ask, no, result(False))
    keep(tmp_path, "2026-01-04", ask, '{"type": "resu')  # killed as it wrote
    past = runs.history(tmp_path)
    assert [run.passed for run in past] == [None, False, True, True]
    failed = past[1]
    assert failed.clock == "10:20"
    assert runs.last_passed(failed, past) == past[2]
    assert runs.last_passed(past[3], past) is None
    assert runs.outline(failed) == "→ OPTIONS\n← 603 Decline"
    path = runs.export(failed)
    assert path == tmp_path / "runs/2026-01-03/ask.sip"
    assert path.read_text().startswith("--- 0.500 sent\nOPTIONS sip:h SIP/2.0\n")
