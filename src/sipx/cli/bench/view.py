"""How the workbench looks. Nothing here changes it."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any

from tuitela import (
    Col,
    Diff,
    Fit,
    Footer,
    List,
    Modal,
    ModalEditor,
    ModalEditorState,
    Panel,
    Row,
    Spinner,
    SplitPane,
    SplitPaneState,
    Text,
    TextArea,
    Tree,
    Viewport,
)
from tuitela.render.geometry import Rect
from tuitela.render.syntax import highlight_line

from sipx import URI
from sipx.cli import ladder
from sipx.cli.bench import project, runs
from sipx.cli.bench.runs import Run
from sipx.cli.bench.state import LANGUAGES, Bench, follow, mark
from sipx.cli.live import styled
from sipx.cli.text import clean

_WIDE = 110  # columns that fit the message beside the ladder
_ARROWS = {"up": -1, "down": 1}
_TIME = 18  # columns of the ladder panel that are not the arrow


def view(
    m: Bench,
    open_file: Callable[..., Any],
    open_message: Callable[..., Any],
    on_command: Callable[..., Any],
):
    yield _header(m)
    ladder_of = partial(_ladder, m, open_message)
    if m.editing:
        body = partial(_editor, m, open_file, on_command)
    else:
        body = partial(_runs, m)
    yield Fit(
        {
            0: lambda: body(False, ladder_of),
            _WIDE: lambda: body(True, ladder_of),
        },
        grow=1,
    )
    yield Footer()


def _header(m: Bench) -> Row:
    values = dict(m.values)
    where = "runs" if m.browsing else str(m.path or m.root.resolve().name)
    details = [m.env or "no environment", values.get("transport", "udp")]
    if user := _user(values):
        details.append(user)
    if m.request:
        details.append(f"auth: {'Digest' if m.auth else 'off'}")
    return Row(
        Text(
            ("sipx bench", "bold $primary"),
            f" · {where}{' (not saved)' if m.dirty else ''}",
            wrap=False,
            grow=1,
        ),
        Spinner() if m.running else None,
        Text(("env: " if m.env else "") + clean(" · ".join(details)), style="$muted"),
        gap=1,
    )


def _user(values: dict[str, str]) -> str:
    try:
        return values.get("user") or URI.parse(values["aor"]).user or ""
    except KeyError, ValueError:
        return ""


# -- the editor page -----------------------------------------------------------


class Reader(Viewport):
    """Text to scroll, with the arrows too, and to copy with the mouse."""

    def __init__(self, text: Col, **options: Any) -> None:
        super().__init__(text, selectable=True, **options)

    def handles(self, msg: Any) -> bool:
        return getattr(msg, "name", None) in _ARROWS or super().handles(msg)

    def react(self, msg: Any) -> Any:
        if step := _ARROWS.get(getattr(msg, "name", "")):
            return self.state.set(offset=max(0, self.state.offset + step)), ()
        return super().react(msg)


class Code(TextArea):
    """The editor; the mouse copies its text without the line numbers."""

    def text_area(self, rect: Rect) -> Rect:
        numbers = min(len(str(self.text.count("\n") + 1)) + 1, rect.w)
        return Rect(rect.x + numbers, rect.y, rect.w - numbers, rect.h)


def _beside(width: int, split: SplitPaneState) -> int:
    """The columns right of the divider of ``split``, in ``width`` of them."""
    return width - 1 - round((width - 1) * split.ratio)


def _editor(
    m: Bench, open_file: Any, on_command: Any, wide: bool, ladder_of: Any
) -> Any:
    tree = Panel(
        Tree(m.tree, on_pick=open_file, empty="ctrl+n: a new file"),
        title="project",
    )
    below = _variables(m) if m.request else _checks(m)
    editor = Panel(_file(m, on_command), title=str(m.path or "editor"), grow=1)
    low = max(m.height // 3, 6)
    if wide:
        top = SplitPane(editor, below, m.checks_split, grow=1)
        return SplitPane(tree, Col(top, ladder_of(True), grow=1), m.tree_split, grow=1)
    bottom = SplitPane(below, ladder_of(False), m.ladder_split, height=low)
    return Col(SplitPane(tree, editor, m.tree_split, grow=1), bottom, grow=1)


def _file(m: Bench, on_command: Any) -> Any:
    if m.path is None:
        return Text("Pick a file, or ctrl+n for a new one.", style="$muted")
    language = LANGUAGES.get(m.path.suffix)
    if isinstance(m.editor, ModalEditorState):
        return ModalEditor(m.editor, on_command=on_command, language=language, grow=1)
    return Code(m.editor, language=language, line_numbers=True, selectable=True, grow=1)


def _checks(m: Bench) -> Panel:
    count = sum(run.passed is not None for run in m.results)
    title = "checks"
    if count:
        good = sum(bool(run.passed) for run in m.results)
        title = f"checks: {good} of {count} passed, {m.results[0].clock}"
    tree = Tree(
        m.checks,
        on_move=_picked,
        empty="f5 runs the open file",
        height=min(max(len(m.results), 1), max(m.height // 3 - 4, 1)),
    )
    return Panel(tree, _said(m.shown), title=title, grow=1)


def _picked(m: Bench, _node: Any) -> Bench:
    return follow(m)


def _said(run: Run | None) -> Viewport:
    """Why the picked run failed and what it printed."""
    lines = []
    if run is not None:
        lines += [Text(clean(line), style="$error") for line in run.failure]
        lines += [Text(clean(line), style="$muted") for line in run.printed]
    return Reader(Col(*lines), focusable=bool(lines), grow=1, key="said")


def _variables(m: Bench) -> Panel:
    used = project.variables(m.editor.text, m.env, dict(m.values))
    width = max((len(v.name) for v in used), default=0)
    lines = [
        Text(
            f"{v.name:<{width}}  ",
            (v.value and f"{clean(v.value)}  ", "$success"),
            (v.origin, "$error" if v.missing else "$muted"),
            wrap=False,
        )
        for v in used
    ]
    result = m.results[-1] if m.results else None
    if result is not None and result.failure:
        lines.insert(0, Text(clean(result.failure[0]), style="$error"))
    lines = lines or [Text("no {{variables}} in this request", style="$muted")]
    return Panel(Viewport(Col(*lines), grow=1), title="variables", grow=1)


# -- the runs page -------------------------------------------------------------


def _runs(m: Bench, wide: bool, ladder_of: Any) -> Any:
    past = Panel(
        Tree(m.history, on_move=_picked, empty="nothing ran yet: f2, then f5"),
        title=f"runs: {len(m.past)}",
        grow=1,
    )
    why = _why(m)
    if wide:
        return SplitPane(past, Col(why, ladder_of(True)), m.runs_split, grow=1)
    low = max(m.height // 2 - 2, 6)
    bottom = SplitPane(why, ladder_of(False), m.ladder_split, height=low)
    return Col(past, bottom, grow=1)


def _why(m: Bench) -> Panel:
    run = m.shown
    if run is None:
        return Panel(Text(""), title="result", grow=1)
    sign, color = mark(run)
    word = {None: "stopped", True: "passed", False: "failed"}[run.passed]
    lines: list[Any] = [
        Text((f"{sign} {word}", color), f" in {run.seconds:.1f} s"),
        Text(run.file, style="$muted"),
        *(Text(clean(line), style="$error") for line in run.failure),
        *(Text(clean(line), style="$muted") for line in run.printed),
    ]
    if run.passed is False:
        lines += _changed(run, runs.last_passed(run, m.past))
    return Panel(
        Reader(Col(*lines), focusable=True, grow=1, key="why"),
        title=run.name,
        grow=1,
    )


def _changed(run: Run, before: Run | None) -> list[Any]:
    if before is None:
        return [Text(" "), Text("It has not passed yet.", style="$muted")]
    old, new = runs.outline(before), runs.outline(run)
    when = f"Last passed {before.started[5:10]} {before.clock}."
    if old == new:
        return [Text(" "), Text(f"{when} Same messages.", style="$muted")]
    return [
        Text(" "),
        Text(f"{when} What changed:", style="$muted"),
        Diff(old, new),
    ]


# -- the ladder ----------------------------------------------------------------


def _ladder(m: Bench, open_message: Any, wide: bool) -> Any:
    width = _beside(m.width, m.ladder_split)
    if wide:
        room = _beside(m.width, m.tree_split if m.editing else m.runs_split)
        width = room - 1 - _beside(room, m.ladder_split)
    inner = max(width - _TIME, 1)

    def drawn(row: ladder.Row) -> Text:
        return styled(ladder.arrow(row, inner))

    rows = List(
        m.messages,
        render=drawn,
        on_pick=open_message,
        empty="no messages",
        grow=1,
    )
    picked = m.messages.current
    panel = Panel(*_ends(picked, width - 4), rows, title="ladder", grow=1)
    if not wide:
        return panel
    message = Panel(Text(""), title="message", grow=1)
    if picked is not None:
        at = m.messages.index  # in the key: each message starts at its top
        body = _text(picked.message)
        message = Panel(
            Reader(body, focusable=True, grow=1, key=("message", at, picked.message)),
            title=f"message {at + 1}: {picked.text}",
            grow=1,
        )
    return SplitPane(panel, message, m.ladder_split, grow=1)


def _ends(row: ladder.Row | None, width: int) -> list[Text]:
    """The addresses of both sides, over the arrows."""
    if row is None or not row.remote or width < 1:
        return []
    room = width - len(row.local) - len(row.remote)
    if room < 1:
        lines = [row.local, f"{row.remote:>{width}}"]
    else:
        start = min(_TIME - 7, room - 1)
        lines = [" " * start + row.local + " " * (room - start) + row.remote]
    return [Text(line or " ", style="$muted", wrap=False) for line in lines]


def _text(message: str) -> Col:
    lines = message.splitlines()
    return Col(*(Text(*highlight_line(line, "sip") or " ") for line in lines))


def message_dialog(row: ladder.Row) -> Modal:
    body = Reader(_text(row.message), focusable=True, max_height=30)
    return Modal(body, title=row.text, width=90)


def diff_dialog(pair: tuple[Run, Run]) -> Modal:
    """Every message of two runs, line by line."""
    old, new = ("\n\n".join(row.message for row in run.rows) for run in pair)
    body = Reader(Col(Diff(old, new)), focusable=True, max_height=30)
    when = [f"{run.started[5:10]} {run.clock}" for run in pair]
    title = f"{pair[1].name}: passed {when[0]}, failed {when[1]}"
    if pair[1].passed is not False:
        title = f"{pair[1].name}: {when[0]} and {when[1]}"
    return Modal(body, title=title, width=110)
