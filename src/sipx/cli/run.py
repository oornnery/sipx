"""``sipx run``: run the scenarios of a folder and show where each one failed."""

from __future__ import annotations

import argparse
import ast
import asyncio
import contextlib
import gc
import importlib.util
import io
import linecache
import logging
import sys
import time
import traceback
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from types import TracebackType
from typing import Any

from sipx import AsyncUserAgent, EventHooks, Request, Response, redact
from sipx.bench import Env, Scenario, is_scenario
from sipx.cli.job import Job
from sipx.cli.records import Records, traced
from sipx.cli.text import Ends, Line, ansi, clean
from sipx.trace import ENDS

_RUNS = Path("runs")
_SPIN = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_WIDTH = 28  # the name column

type OpenAgent = Callable[[EventHooks], AsyncUserAgent]


def load(path: str) -> dict[str, tuple[Path, Scenario]]:
    """The scenarios of a file, or of every ``.py`` in a folder, in order.

    Files whose name starts with ``_`` are for the others to import.

    Raises:
        ValueError: no scenario, a file that cannot be imported, or a name
            used twice.
        OSError: no such file.
    """
    root = Path(path)
    files = [root]
    if root.is_dir():
        files = sorted(f for f in root.rglob("*.py") if not f.name.startswith("_"))
    found: dict[str, tuple[Path, Scenario]] = {}
    for number, file in enumerate(files):
        name = f"sipx_scenarios_{number}"
        for value in vars(_module(name, file)).values():
            if not is_scenario(value) or value.__module__ != name:
                continue
            title = value.__name__
            if title in found:
                raise ValueError(f"{file}: {title} is also in {found[title][0]}")
            found[title] = file, value
    if not found:
        raise ValueError(f"no @scenario in {path}")
    return found


def _module(name: str, file: Path) -> object:
    spec = importlib.util.spec_from_file_location(name, file.resolve())
    if spec is None or spec.loader is None:
        raise ValueError(f"{file}: not a Python file")
    folder = str(file.resolve().parent)
    # shortcut: one `_name.py` per run, packages if folders need the same name
    if folder not in sys.path:
        sys.path.append(folder)
    module = sys.modules[name] = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except OSError:
        raise
    except Exception as error:
        at = _frame(error.__traceback__, file)
        line = f":{at.tb_lineno}" if at else ""
        raise ValueError(f"{file}{line}: {type(error).__name__}: {error}") from error
    return module


@dataclass(slots=True)
class _Result:
    name: str
    started: float
    seconds: float | None = None
    """How long it took, once it ended."""
    failure: list[Line] | None = None
    printed: io.StringIO = field(default_factory=io.StringIO)
    """What it printed, where a live screen owns the terminal."""


@dataclass(slots=True)
class _Trace:
    """Every message of one scenario, credentials masked."""

    started: float
    tell: Callable[[float, bool, str, Ends], None] | None = None
    """Gets each message as it goes by."""
    messages: list[str] = field(default_factory=list)

    def hooks(self) -> EventHooks:
        return {
            "request": [self._sent],
            "outgoing_response": [self._sent],
            "provisional": [self._received],
            "response": [self._received],
            "incoming_request": [self._received],
        }

    def _sent(self, message: Request | Response) -> None:
        self._add(True, message)

    def _received(self, message: Request | Response) -> None:
        self._add(False, message)

    def _add(self, sent: bool, message: Request | Response) -> None:
        at = asyncio.get_running_loop().time() - self.started
        text = "\n".join(redact(message).splitlines()).rstrip()
        self.messages.append(traced(at, sent, text))
        if self.tell is not None:
            self.tell(at, sent, text, ENDS.get())

    def save(self, folder: Path, name: str) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{name}.sip"
        path.write_text("\n".join(self.messages), encoding="utf-8")
        return path


class _Lost(logging.Handler):
    """The errors of one scenario that nothing raises to it.

    A task tells the event loop, and the library logs what a handler raises
    when there is no response left to carry it.
    """

    def __init__(self, file: Path) -> None:
        super().__init__(logging.WARNING)
        self.errors: list[BaseException] = []
        self._file = file

    @contextlib.contextmanager
    def watch(self) -> Iterator[None]:
        loop, logger = asyncio.get_running_loop(), logging.getLogger("sipx")
        loop.set_exception_handler(self._from_loop)
        logger.addHandler(self)
        try:
            yield
        finally:
            gc.collect()  # a task tells its error when it is collected
            logger.removeHandler(self)
            loop.set_exception_handler(None)

    def _from_loop(
        self, loop: asyncio.AbstractEventLoop, context: dict[str, Any]
    ) -> None:
        if not self._keep(context.get("exception")):
            loop.default_exception_handler(context)

    def emit(self, record: logging.LogRecord) -> None:
        kept = self._keep(record.exc_info[1] if record.exc_info else None)
        if not kept and not logging.getLogger().handlers and logging.lastResort:
            logging.lastResort.handle(record)  # as without this handler

    def _keep(self, error: BaseException | None) -> bool:
        if error is None or not any(
            isinstance(leaf, AssertionError) or _frame(leaf.__traceback__, self._file)
            for leaf in _leaves(error)
        ):
            return False
        self.errors.append(error)
        return True


class RunJob(Job):
    """Runs every scenario, one after the other, each with its own agent."""

    def __init__(
        self,
        args: argparse.Namespace,
        env: Mapping[str, str],
        open_agent: OpenAgent,
    ) -> None:
        self.args = args
        self.env = Env(env)
        self.open_agent = open_agent
        # what a file prints as it loads is not one of the lines of JSON
        out = sys.stderr if args.json else sys.stdout
        with contextlib.redirect_stdout(out):
            self.scenarios = load(args.path)
        self.results: list[_Result] = []
        self._folder = _RUNS / time.strftime("%Y-%m-%d-%H%M%S")
        self._out = Records() if args.json else None

    async def work(self) -> int:
        for name, (file, function) in self.scenarios.items():
            result = _Result(name, asyncio.get_running_loop().time())
            self.results.append(result)
            with contextlib.ExitStack() as stack:
                if self.live or self._out:
                    stack.enter_context(contextlib.redirect_stdout(result.printed))
                    stack.enter_context(contextlib.redirect_stderr(result.printed))
                await self._one(result, file, function)
            if self._out is None:
                self.say(*self._shown(result))
            else:
                self._out.result(
                    result.name,
                    result.seconds or 0.0,
                    failure=[ansi(line, color=False) for line in result.failure or []],
                    printed=result.printed.getvalue().splitlines(),
                )
        if self._out is None:
            self.say([], self._count())
        return 1 if any(result.failure for result in self.results) else 0

    async def _one(self, result: _Result, file: Path, function: Scenario) -> None:
        loop = asyncio.get_running_loop()
        tell = partial(self._out.message, result.name) if self._out else None
        trace = _Trace(result.started, tell)
        lost = _Lost(file)
        error: BaseException | None = None
        try:
            with lost.watch():
                async with asyncio.timeout(self.args.timeout) as limit:
                    async with self.open_agent(trace.hooks()) as ua:
                        await function(ua, self.env)
        except asyncio.CancelledError as cancelled:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise  # the user stopped the run
            error = cancelled
        except (Exception, SystemExit) as raised:  # noqa: BLE001 - what a scenario raises is its result
            error = raised
        result.seconds = loop.time() - result.started
        failure: list[Line] = []
        if limit.expired() and (error is None or isinstance(error, TimeoutError)):
            what = f"did not end in {self.args.timeout:g} s"
            failure += _explain(error and (error.__cause__ or error), file, what)
        elif error is not None:
            failure += _explain(error, file)
        for hidden in lost.errors:  # in a handler or a spawned task
            if hidden is not error:
                failure += _explain(hidden, file)
        if not failure:
            return
        result.failure = failure
        if trace.messages and self._out is None:
            path = trace.save(self._folder, result.name)
            result.failure.append([(f"trace: {path}", "muted")])

    # -- what is shown ---------------------------------------------------------

    def _shown(self, result: _Result, frame: int = 0) -> list[Line]:
        seconds, mark, color = result.seconds, "✓", "green"
        if seconds is None:
            seconds = asyncio.get_running_loop().time() - result.started
            mark, color = _SPIN[frame % len(_SPIN)], "blue"
        elif result.failure:
            mark, color = "✗", "red"
        head: Line = [(mark, color), f" {result.name:<{_WIDTH}}"]
        head.append((f"{seconds:6.1f} s", "muted"))
        printed = [[clean(line)] for line in result.printed.getvalue().splitlines()]
        return [head, *(["    ", *line] for line in printed + (result.failure or []))]

    def _count(self) -> Line:
        failed = sum(bool(result.failure) for result in self.results)
        ended = sum(result.seconds is not None for result in self.results)
        line: Line = [(f"{ended - failed} passed", "green")]
        if failed:
            line.append((f"  {failed} failed", "red"))
        if left := len(self.scenarios) - ended:
            line.append((f"  {left} not finished", "muted"))
        return line

    def lines(self, width: int, height: int) -> list[Line]:
        frame = int(asyncio.get_running_loop().time() * 10)
        shown = [line for r in self.results for line in self._shown(r, frame)]
        keys: Line = ["  q", (" stop", "muted")]
        return [*shown[-max(1, height - 4) :], [], self._count(), keys]

    def summary(self) -> list[Line]:
        ended = [result for result in self.results if result.seconds is not None]
        shown = [line for result in ended for line in self._shown(result)]
        return [*shown, [], self._count()]

    def stopped(self) -> int:
        return 130


def _frame(at: TracebackType | None, file: Path) -> TracebackType | None:
    """The innermost step of a traceback in ``file`` or a file beside it."""
    found, folder = None, file.resolve().parent
    while at is not None:
        if Path(at.tb_frame.f_code.co_filename).parent == folder:
            found = at
        at = at.tb_next
    return found


def _leaves(error: BaseException) -> list[BaseException]:
    """The errors inside an exception group, or the error itself."""
    if not isinstance(error, BaseExceptionGroup):
        return [error]
    return [leaf for inner in error.exceptions for leaf in _leaves(inner)]


def _explain(
    error: BaseException | None, file: Path, what: str | None = None
) -> list[Line]:
    """Where it failed, the source there and why."""
    if error is None:
        return [[(what or "", "red")]]
    if isinstance(error, BaseExceptionGroup):
        return [line for leaf in _leaves(error) for line in _explain(leaf, file, what)]
    lines: list[Line] = []
    at = _frame(error.__traceback__, file)
    if at is not None:
        step = traceback.extract_tb(at, 1)[0]
        first = step.lineno or at.tb_lineno
        source = [
            linecache.getline(step.filename, number).rstrip()
            for number in range(first, (step.end_lineno or first) + 1)
        ]
        indent = len(source[0]) - len(source[0].lstrip())
        lines.append([(f"{file.with_name(Path(step.filename).name)}:{first}", "muted")])
        lines += [[clean(text[indent:])] for text in source]
        if isinstance(error, AssertionError):
            text = "\n".join(line[indent:] for line in source)
            lines += [[(f"  {got}", "red")] for got in _values(text, at)]
    if what is None and not (isinstance(error, AssertionError) and not str(error)):
        name = "" if isinstance(error, AssertionError) else f"{type(error).__name__}: "
        what = f"{name}{error}"
    if what:
        lines += [[(clean(text), "red")] for text in what.splitlines()]
    elif at is None:
        lines.append([(type(error).__name__, "red")])
    return lines


def _values(source: str, at: TracebackType) -> list[str]:
    """``name.attribute = value`` for each one an ``assert`` compares."""
    try:
        statement = ast.parse(source).body[0]
    except SyntaxError, IndexError:
        return []  # the step is a part of the statement
    if not isinstance(statement, ast.Assert):
        return []
    names = at.tb_frame.f_globals | at.tb_frame.f_locals
    return list(dict.fromkeys(_named(statement.test, names)))


def _named(node: ast.AST, names: dict[str, Any]) -> list[str]:
    root = node
    while isinstance(root, ast.Attribute):
        root = root.value
    if isinstance(node, ast.Name | ast.Attribute) and isinstance(root, ast.Name):
        text = ast.unparse(node)
        try:
            value = eval(text, {"__builtins__": {}}, names)  # noqa: S307 # nosec B307 # only names and attributes of the user's own file
        except Exception:  # noqa: BLE001 - a property may raise; the assert is shown anyway
            return []
        return [] if callable(value) else [clean(f"{text} = {value!r}")]
    children = ast.iter_child_nodes(node)
    if isinstance(node, ast.Call):  # the name of what is called says nothing
        children = iter([*node.args, *(word.value for word in node.keywords)])
    return [text for child in children for text in _named(child, names)]
