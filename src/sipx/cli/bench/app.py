"""What each key of the workbench does."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Any

from tuitela import (
    App,
    AppKeys,
    EditorCommand,
    Field,
    Input,
    List,
    ListGroup,
    ListState,
    Modal,
    ModalEditorState,
    Model,
    Quit,
    Resize,
    Text,
    TreeNode,
    Update,
    fx,
)

from sipx.cli import ladder
from sipx.cli.bench import project, runs, templates
from sipx.cli.bench.state import (
    Bench,
    ended,
    follow,
    opened,
    received,
    with_files,
    with_results,
)
from sipx.cli.bench.templates import Template
from sipx.cli.bench.view import diff_dialog, message_dialog, view

type Result = Bench | tuple[Bench, Any]

update = Update()


def app(root: Path, env: str | None = None, *, vi: bool = False) -> App:
    """The workbench of the folder ``root``, to ``run()``.

    Raises:
        ValueError: ``env`` is not flat TOML.
        OSError: no such folder or environment.
    """
    return App(
        opened(root, env, vi=vi),
        update,
        partial(view, open_file=pick_file, open_message=open_message, on_command=typed),
        keys=AppKeys(quit=("q", "ctrl+c", "ctrl+q"), theme=None),
        confirm_quit=_unsaved,
        select=True,
    )


def _unsaved(m: Bench) -> str | None:
    return f"{m.path} is not saved. Quit without it?" if m.dirty else None


@update.on(Resize)
def resized(m: Bench, size: Resize) -> Bench:
    # the tree keeps its columns, the others their share
    ratio = m.tree_split.ratio * m.width / max(size.width, 1)
    split = m.tree_split.resize(ratio - m.tree_split.ratio)
    return m.set(width=size.width, height=size.height, tree_split=split)


# -- files ---------------------------------------------------------------------


def pick_file(m: Bench, node: TreeNode) -> Result:
    return _leave(m, node.data) if isinstance(node.data, Path) else m


def _leave(m: Bench, path: Path) -> Result:
    """Open ``path``, after asking about the changes of the open file."""
    if not m.dirty:
        return _open(m, path)
    return m, fx.choose(
        f"{m.path} has changes.",
        ("Save", "Discard", "Cancel"),
        title="Not saved",
        on_pick=partial(_left, path=path),
    )


def _left(m: Bench, answer: str, path: Path) -> Result:
    if answer == "Save":
        return _save(m, then=partial(_open, path=path))
    return _open(m, path) if answer == "Discard" else m


def _open(m: Bench, path: Path) -> Result:
    try:
        text = (m.root / path).read_text("utf-8")
    except (OSError, ValueError) as error:
        return m, fx.toast(str(error), "error")
    if isinstance(m.editor, ModalEditorState):
        editor: Any = m.editor.load(text)
    else:
        editor = Field(text, cursor=0, multiline=True)
    m = m.set(path=path, saved=text, editor=editor)
    return with_results(m, ()), fx.focus("editor")


@update.key("ctrl+s", help="save", when="dirty", keep=True)
def save(m: Bench) -> Result:
    return _save(m, then=lambda saved: (saved, fx.toast("saved", "success")))


def _save(m: Bench, then: Any) -> Result:
    """Write the open file, unless something else changed it, and go on."""
    assert m.path is not None  # noqa: S101 # nosec B101 # only an open file is dirty
    file = m.root / m.path
    try:
        changed = file.exists() and file.read_text("utf-8") != m.saved
    except (OSError, ValueError) as error:
        return m, fx.toast(str(error), "error")
    if not changed:
        return _write(m, then)
    return m, fx.confirm(
        f"{m.path} changed on disk since it was opened. Write over it?",
        yes="Write",
        danger=True,
        on_yes=partial(_write, then=then),
    )


def _write(m: Bench, then: Any) -> Result:
    text = m.editor.text
    try:
        (m.root / str(m.path)).write_text(text, "utf-8")
    except (OSError, ValueError) as error:
        return m, fx.toast(str(error), "error")
    m = m.set(saved=text)
    if m.path == Path("envs") / f"{m.env}.toml":
        return _with_env(m, m.env, then)
    return then(m)


@update.key("f4", help="vi", when="editing", keep=True)
def toggle_vi(m: Bench) -> Result:
    if isinstance(m.editor, ModalEditorState):
        m = m.set(editor=m.editor.buffer.set(anchor=None))
    else:
        m = m.set(editor=ModalEditorState(buffer=m.editor.set(anchor=None)))
    return m, fx.focus("editor") if m.path else fx.toast(
        f"vi {'on' if m.vi else 'off'}", "info"
    )


def typed(m: Bench, command: EditorCommand) -> Result:
    """``:w``, ``:q``, ``:q!`` and ``:wq`` of the vi mode."""
    if command.args or command.name not in ("w", "q", "wq"):
        return m, fx.toast("only :w, :q, :q! and :wq", "warning")
    if command.name == "w":
        return save(m)
    if command.name == "wq":
        return _save(m, then=_quit)
    if m.dirty and not command.bang:
        return m, fx.toast("not saved: :wq saves, :q! discards", "warning")
    return _quit(m)


def _quit(m: Bench) -> Result:
    raise Quit(m)  # `fx.quit` would ask about the changes again


class New(Model):
    """The dialog of a new file."""

    start: ListState = ListState()
    name: Field = Field()


@update.key("ctrl+n", help="new", when="editing", keep=True)
def new(m: Bench) -> Result:
    items: list[Any] = []
    try:
        mine = templates.of_project(m.root)
    except (OSError, ValueError) as error:
        return m, fx.toast(str(error), "error")
    for title, group in (
        ("Scenarios", [t for t in templates.BUILT_IN if t.suffix == ".py"]),
        ("Requests", [t for t in templates.BUILT_IN if t.suffix == ".sip"]),
        ("Settings", [t for t in templates.BUILT_IN if t.suffix == ".toml"]),
        ("templates/", mine),
    ):
        if group:
            items += [ListGroup(title), *group]
    dialog = New(ListState(tuple(items), index=1))
    return m, fx.push(dialog, _new_view, on_close=_new_named, modal=True)


def _new_view(d: New) -> Modal:
    picked = d.start.current
    return Modal(
        List(d.start, render=lambda t: t.title, on_pick=_to_name, height=14),
        Text(" "),
        Input(
            d.name,
            label="Name",
            look="box",
            placeholder=f"goes to {picked.folder}/, as {picked.suffix}",
            on_submit=_create,
        ),
        Text("enter: name it, then create · esc: cancel", style="$muted"),
        title="New file",
    )


def _to_name(d: New, _template: Template) -> tuple[New, Any]:
    return d, fx.focus("name")


def _create(d: New, name: str) -> tuple[New, Any]:
    if not name.strip():
        return d, fx.toast("it needs a name", "warning")
    return d, fx.pop((d.start.current, name))


def _new_named(m: Bench, answer: tuple[Template, str] | None) -> Result:
    if answer is None:
        return m
    template, name = answer
    return _created(m, template.folder, name, template.suffix, template.text)


def _created(m: Bench, folder: str, name: str, suffix: str, text: str) -> Result:
    try:
        path = project.create(m.root, folder, name, suffix, text)
    except FileExistsError:
        return m, fx.toast(f"{folder}/{name} is there already", "error")
    except (OSError, ValueError) as error:
        return m, fx.toast(str(error), "error")
    m = with_files(m)
    if folder == "envs" and not m.env:
        return _with_env(m, path.stem, partial(_leave, path=path))
    return _leave(m, path)


@update.key("ctrl+t", help="make it a scenario", when="request", keep=True)
def to_scenario(m: Bench) -> Result:
    assert m.path is not None  # noqa: S101 # nosec B101 # `request` needs one
    try:
        text = templates.scenario_of(m.editor.text)
    except ValueError as error:
        return m, fx.toast(str(error), "error")
    return _created(m, "scenarios", m.path.stem, ".py", text)


# -- the environment -----------------------------------------------------------

_NONE = "no environment"


@update.key("ctrl+e", help="environment", when="editing", keep=True)
def pick_env(m: Bench) -> Result:
    names = project.environments(m.root)
    if not names:
        return m, fx.toast("ctrl+n, Environment makes the first one", "info")
    return m, fx.find((*names, _NONE), on_pick=_env_picked, title="Environment")


def _env_picked(m: Bench, name: str) -> Result:
    return _with_env(m, "" if name == _NONE else name, lambda m: m)


def _with_env(m: Bench, name: str, then: Any) -> Result:
    try:
        values = project.environment(m.root, name)
    except (OSError, ValueError) as error:
        return m, fx.toast(str(error), "error")
    auth = m.auth and name == m.env  # each server is trusted on its own
    return then(m.set(env=name, values=tuple(values.items()), auth=auth))


@update.key("f6", help="auth", when="request", keep=True)
def toggle_auth(m: Bench) -> Result:
    if not m.auth and not project.has_password():
        return m, fx.toast("set SIPX_PASSWORD before sipx bench", "warning")
    return m.set(auth=not m.auth)


# -- running -------------------------------------------------------------------


@update.key("f5", help="run", unless="running", keep=True)
def run(m: Bench) -> Result:
    if m.browsing:
        return run_again(m)
    if m.path is None or m.path.suffix == ".toml" or m.path.parts[0] == "templates":
        return m, fx.toast("open a scenario or a request", "info")
    start = partial(_run, path=m.path)
    return _save(m, then=start) if m.dirty else start(m)


def _run(m: Bench, path: Path) -> Result:
    job = partial(runs.execute, m.root, path, m.env, auth=m.auth)
    work = fx.work(
        job,
        name="run",
        on_progress=received,
        on_done=_done,
        on_error=_broken,
        on_cancel=_done,
    )
    return with_results(m.set(running=True, start=None), ()), work


def _done(m: Bench, _result: None = None) -> Bench:
    return ended(m)


def _broken(m: Bench, error: str) -> Result:
    return ended(m), fx.toast(error, "error")


@update.key("f5", help="stop", when="running", keep=True)
def stop(m: Bench) -> Result:
    return m, [fx.cancel("run"), fx.toast("stopping", "info")]


# -- the runs page -------------------------------------------------------------


@update.key("f2", help="runs", when="editing", keep=True)
def show_runs(m: Bench) -> Result:
    return follow(m.set(page="runs")), fx.focus("history")


@update.key("f2", help="editor", when="browsing", keep=True)
def show_editor(m: Bench) -> Result:
    return follow(m.set(page="editor")), fx.focus("editor" if m.path else "tree")


@update.key("r", help="run again", when="browsing")
def run_again(m: Bench) -> Result:
    if m.running or m.shown is None:
        return m
    path = Path(m.shown.file)
    listed = project.files(m.root)  # a run that came with the folder may say anything
    if path not in (*listed.get("scenarios", ()), *listed.get("requests", ())):
        return m, fx.toast(f"{path} is gone", "error")
    if m.dirty and path == m.path:
        return m, fx.toast(f"{path} is not saved: f2, then f5", "warning")
    if m.shown.env != m.env:
        return _with_env(m, m.shown.env, partial(_run, path=path))
    return _run(m, path)


@update.key("d", help="compare", when="browsing")
def compare(m: Bench) -> Result:
    if m.shown is None:
        return m
    before = runs.last_passed(m.shown, m.past)
    if before is None:
        return m, fx.toast("no earlier run of it passed", "info")
    return m, fx.push((before, m.shown), diff_dialog, modal=True)


@update.key("x", help="export trace", when="browsing")
def export(m: Bench) -> Result:
    if m.shown is None or not m.shown.rows:
        return m, fx.toast("no messages", "info")
    try:
        path = runs.export(m.shown)
    except OSError as error:
        return m, fx.toast(str(error), "error")
    return m, fx.toast(str(path.relative_to(m.root)), "success", "Written")


@update.key("/", help="find", when="browsing")
def find(m: Bench) -> Result:
    words = {None: "stopped", True: "passed", False: "failed"}
    items = [
        (f"{run.name} {words[run.passed]} {run.env} {run.started[:16]}", at)
        for at, run in enumerate(m.past)
    ]
    return m, fx.find(items, on_pick=_found, title="Runs")


def _found(m: Bench, at: int) -> Bench:
    return follow(m.set(history=m.history.to(at)))


@update.key("f3", help="messages", keep=True)
def to_messages(m: Bench) -> Result:
    return m, fx.focus("messages")


@update.key("ctrl+c", help="copy", when="selected", keep=True)
def copy_selected(m: Bench) -> Result:
    return m, [fx.copy(m.selected), fx.toast("copied", "success")]


@update.key("c", help="copy message", when="reading")
def copy_message(m: Bench) -> Result:
    return m, [fx.copy(m.messages.current.message), fx.toast("copied", "success")]


def open_message(m: Bench, row: ladder.Row) -> Result:
    return m, fx.push(row, message_dialog, modal=True)
