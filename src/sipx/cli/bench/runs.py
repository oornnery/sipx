"""Runs of the workbench: started as ``sipx`` commands, kept in ``runs/``.

A run is a process of its own, so a scenario that hangs, prints or changes a
module cannot reach the screen. ``runs/<when>/run.jsonl`` keeps a line that
says what ran, then the lines of ``--json``, which mask the
credentials SIP knows but not a secret put in another header.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import signal
import subprocess  # nosec B404 # only its constants
import sys
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

from sipx.cli.bench.project import inside
from sipx.cli.ladder import Row, row
from sipx.cli.records import traced
from sipx.cli.text import clean

_FILE = "run.jsonl"
_COMMAND = "from sipx.cli import main; raise SystemExit(main())"
_NEW_GROUP = 0
if sys.platform == "win32":
    # Windows can interrupt only a group of processes, and only with Ctrl+Break
    _NEW_GROUP = subprocess.CREATE_NEW_PROCESS_GROUP
    _COMMAND = (
        "import signal; signal.signal(signal.SIGBREAK, "
        "lambda *_: signal.raise_signal(signal.SIGINT)); " + _COMMAND
    )
_LINE = 2**24  # bytes of the longest line a run may print
_FIELDS: dict[str, dict[str, type]] = {
    "run": {"file": str, "env": str, "started": str},
    "message": {"scenario": str, "at": float, "sent": bool, "text": str},
    "result": {
        "scenario": str,
        "passed": bool,
        "seconds": float,
        "failure": list,
        "printed": list,
    },
}
_BAD = (ValueError, LookupError, TypeError, OverflowError, RecursionError)
_GOODBYE = 5  # seconds for a stopped run to hang up


@dataclass(frozen=True)
class Run:
    """One scenario or request that ran, or is running."""

    folder: Path
    file: str
    env: str
    started: str
    """When, as ISO 8601."""
    name: str
    passed: bool | None = None
    """Nothing while it runs."""
    seconds: float = 0.0
    failure: tuple[str, ...] = ()
    printed: tuple[str, ...] = ()
    rows: tuple[Row, ...] = ()

    @property
    def key(self) -> tuple[str, str]:
        return self.folder.name, self.name

    @property
    def clock(self) -> str:
        return self.started[11:16]


def add(runs: tuple[Run, ...], start: Run, record: dict[str, Any]) -> tuple[Run, ...]:
    """``runs`` after one line of ``--json``; ``start`` is what they begin as."""
    if not runs or runs[-1].name != record["scenario"]:
        runs = (*runs, replace(start, name=record["scenario"]))
    *done, last = runs
    if record["type"] == "message":
        new = row(record["at"], record["sent"], record["text"])
        new.local = clean(record.get("local", ""))  # none before 5.0.11
        new.remote = clean(record.get("remote", ""))
        return (*done, replace(last, rows=(*last.rows, new), seconds=new.seconds))
    return (
        *done,
        replace(
            last,
            passed=record["passed"],
            seconds=record["seconds"],
            failure=tuple(record["failure"]),
            printed=tuple(record["printed"]),
        ),
    )


def command(file: Path, env: str, *, auth: bool) -> list[str]:
    """The arguments of ``sipx`` that run ``file``."""
    # ./ keeps a file named like an option from being one
    argv = ["send" if file.suffix == ".sip" else "run", f"./{file.as_posix()}"]
    argv.append("--json")
    if env:
        argv += ["--env", f"./envs/{env}.toml"]
    if auth and file.suffix == ".sip":
        argv.append("--auth")
    return argv


def _begin(root: Path, file: Path, env: str) -> tuple[Run, TextIO]:
    home = root / "runs"
    home.mkdir(exist_ok=True)
    if not home.resolve().is_relative_to(root.resolve()):
        raise OSError("runs/ is a link out of this folder")
    with (
        contextlib.suppress(FileExistsError),
        (home / ".gitignore").open("x") as ignore,
    ):
        ignore.write("*\n")  # the messages may hold what the environment does
    now = datetime.now().astimezone()
    stamp, number = now.strftime("%Y-%m-%d-%H%M%S"), 1
    while True:  # two runs in one second get a folder each
        folder = home / (stamp if number == 1 else f"{stamp}-{number}")
        try:
            folder.mkdir(parents=True)
        except FileExistsError:
            number += 1
            continue
        break
    start = Run(folder, file.as_posix(), env, now.isoformat(timespec="seconds"), "")
    out = (folder / _FILE).open("w", encoding="utf-8")
    head = {"type": "run", "file": start.file, "env": env, "started": start.started}
    out.write(json.dumps(head) + "\n")
    return start, out


async def execute(
    root: Path, file: Path, env: str, *, auth: bool
) -> AsyncIterator[Run | dict[str, Any]]:
    """Run ``file``: what the run is, then each line it prints."""
    start, out = _begin(root, file, env)
    with out:
        yield start
        process = await asyncio.create_subprocess_exec(
            *(sys.executable, "-P", "-c", _COMMAND),
            *command(file, env, auth=auth),
            cwd=root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            limit=_LINE,
            start_new_session=True,  # the terminal and its keys are the screen's
            creationflags=_NEW_GROUP,
        )
        assert process.stdout is not None and process.stderr is not None  # noqa: S101 # nosec B101 # both are pipes
        errors = asyncio.create_task(process.stderr.read())
        runs: tuple[Run, ...] = ()
        try:
            async for line in process.stdout:
                record = json.loads(line)
                out.write(line.decode())
                runs = add(runs, start, record)
                yield record
            said = (await errors).decode(errors="replace").splitlines()
            if record := _unfinished(runs, file, await process.wait(), said):
                out.write(json.dumps(record) + "\n")
                yield record
        finally:
            errors.cancel()
            await _stop(process)


def _unfinished(
    runs: tuple[Run, ...], file: Path, code: int, said: list[str]
) -> dict[str, Any] | None:
    """The result of a run that ended without giving one."""
    if code == 0 or any(run.passed is False for run in runs):
        return None
    last = runs[-1] if runs and runs[-1].passed is None else None
    return {
        "type": "result",
        "scenario": last.name if last else file.stem,
        "passed": False,
        "seconds": last.seconds if last else 0.0,
        "failure": said or [f"ended with exit code {code}"],
        "printed": [],
    }


async def _stop(process: asyncio.subprocess.Process) -> None:
    """End a run that still goes, after the time to say BYE or CANCEL."""
    if process.returncode is not None:
        return
    with contextlib.suppress(OSError):  # already gone, or killed below
        if sys.platform == "win32":
            process.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            process.send_signal(signal.SIGINT)
    cancelled = False
    while process.returncode is None:
        try:
            async with asyncio.timeout(_GOODBYE):
                await process.wait()
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
        except asyncio.CancelledError:  # quitting cancels twice: the app, its loop
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError


def history(root: Path) -> tuple[Run, ...]:
    """The runs kept in ``runs/``, newest first."""
    # shortcut: the last 200, an index when somebody needs older ones
    found = sorted((root / "runs").glob(f"*/{_FILE}"), reverse=True)[:200]
    home = root.resolve() / "runs"
    kept = (
        file
        for file in found
        if inside(root, file) and file.parent.resolve() == home / file.parent.name
    )
    return tuple(run for file in kept for run in reversed(_read(file)))


def _checked(line: str) -> dict[str, Any]:
    """A line of a run file, which may have come with somebody's project."""
    record = json.loads(line)
    if "\\u0000" in line:
        raise ValueError("a NUL character")
    json.dumps(record, ensure_ascii=False).encode()  # refuses half a character
    for name, kind in _FIELDS[record["type"]].items():
        value = record[name]
        if kind is float:
            record[name] = float(value)
        elif not isinstance(value, kind) or (
            kind is list and not all(isinstance(item, str) for item in value)
        ):
            raise TypeError(name)
    for name in ("local", "remote"):
        if not isinstance(record.get(name, ""), str):
            raise TypeError(name)
    scenario = record.get("scenario", "x")
    if Path(scenario).name != scenario:  # it names the exported file
        raise ValueError(scenario)
    return record


def _read(file: Path) -> tuple[Run, ...]:
    start, runs = None, ()
    for line in file.read_text("utf-8", errors="replace").splitlines():
        try:
            record = _checked(line)
            if record["type"] == "run":
                start = Run(
                    file.parent, record["file"], record["env"], record["started"], ""
                )
            elif start is not None:
                runs = add(runs, start, record)
        except _BAD:  # cut short when the run was killed, or not written here
            continue
    return runs


def export(run: Run) -> Path:
    """Write the messages of ``run`` as a text file beside it."""
    path = run.folder / f"{run.name}.sip"
    text = "\n".join(traced(r.seconds, r.sent, r.message) for r in run.rows)
    path.unlink(missing_ok=True)
    with path.open("x", encoding="utf-8") as file:  # never through a link
        file.write(text)
    return path


def last_passed(run: Run, runs: Iterable[Run]) -> Run | None:
    """The newest run of the same scenario that passed before ``run``."""
    same = (
        other
        for other in runs
        if other.passed and (other.file, other.name) == (run.file, run.name)
    )
    earlier = [other for other in same if other.folder.name < run.folder.name]
    return max(earlier, key=lambda other: other.folder.name, default=None)


def outline(run: Run) -> str:
    """Who sent what, without what changes on every run."""
    return "\n".join(f"{'→' if r.sent else '←'} {r.text}" for r in run.rows)
