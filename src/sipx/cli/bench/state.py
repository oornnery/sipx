"""What the workbench knows, and what does not need the screen to change it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tuitela import (
    Field,
    ListState,
    ModalEditorState,
    Model,
    SplitPaneState,
    Text,
    TreeNode,
    TreeState,
)

from sipx.cli.bench import project, runs
from sipx.cli.bench.runs import Run

LANGUAGES = {".py": "python", ".toml": "toml", ".sip": "http"}


class Bench(Model):
    """The whole screen."""

    root: Path = Path()
    tree: TreeState = TreeState()
    path: Path | None = None
    """The open file, relative to :attr:`root`."""
    editor: Field | ModalEditorState = Field(multiline=True)
    saved: str = ""
    """The open file as it is on disk."""
    env: str = ""
    values: tuple[tuple[str, str], ...] = ()
    """The variables of :attr:`env`."""
    auth: bool = False
    """Whether a request answers a challenge."""
    running: bool = False
    start: Run | None = None
    """What the last run began as."""
    results: tuple[Run, ...] = ()
    """The scenarios of the last run."""
    checks: TreeState = TreeState()
    """:attr:`results`, as rows."""
    past: tuple[Run, ...] = ()
    """The runs of ``runs/``, newest first."""
    history: TreeState = TreeState()
    """:attr:`past`, as rows."""
    page: str = "editor"
    """``editor`` or ``runs``."""
    messages: ListState = ListState()
    """The messages of :attr:`shown`."""
    tree_split: SplitPaneState = SplitPaneState(0.26)
    runs_split: SplitPaneState = SplitPaneState(0.34)
    checks_split: SplitPaneState = SplitPaneState(0.62)
    ladder_split: SplitPaneState = SplitPaneState(0.5)
    width: int = 100
    height: int = 30

    @property
    def dirty(self) -> bool:
        return self.path is not None and self.editor.text != self.saved

    @property
    def vi(self) -> bool:
        return isinstance(self.editor, ModalEditorState)

    @property
    def request(self) -> bool:
        """The open file is a request, and its page is on the screen."""
        return self.editing and self.path is not None and self.path.suffix == ".sip"

    @property
    def editing(self) -> bool:
        return self.page == "editor"

    @property
    def browsing(self) -> bool:
        return self.page == "runs"

    @property
    def reading(self) -> bool:
        """A message is picked."""
        return self.messages.current is not None

    @property
    def selected(self) -> str:
        """The text selected in the editor."""
        if not self.editing:
            return ""
        if isinstance(self.editor, ModalEditorState):
            if block := self.editor.block():
                first, last, left, right = block
                lines = self.editor.text.split("\n")[first : last + 1]
                return "\n".join(line[left:right] for line in lines)
            start, end = self.editor.visual_span() or (0, 0)
            return self.editor.text[start:end]
        return self.editor.copy()

    @property
    def shown(self) -> Run | None:
        """The run the ladder is of."""
        node = (self.checks if self.editing else self.history).current
        return node.data if node else None


def opened(root: Path, env: str | None, *, vi: bool = False) -> Bench:
    """The workbench of the folder ``root``.

    Raises:
        ValueError: ``env`` is not flat TOML.
        OSError: no such folder or environment.
    """
    if not root.is_dir():
        raise NotADirectoryError(f"{root}: not a folder")
    names = project.environments(root)
    if env is None and len(names) == 1:
        env = names[0]
    env = Path(env or "").stem  # NAME, or envs/NAME.toml
    bench = Bench(root=root, env=env)
    if vi:
        bench = bench.set(editor=ModalEditorState())
    bench = bench.set(values=tuple(project.environment(root, env).items()))
    return with_past(with_files(bench), runs.history(root))


def with_files(m: Bench) -> Bench:
    """The tree as the folder is now."""
    found = project.files(m.root)
    roots = tuple(
        TreeNode(
            f"{folder}/",
            tuple(
                TreeNode(path.relative_to(folder).as_posix(), key=str(path), data=path)
                for path in paths
            ),
            key=folder,
        )
        for folder, paths in found.items()
    )
    tree = m.tree.with_roots(roots)
    return m.set(tree=tree.set(expanded=tree.expanded | set(found)))


def with_past(m: Bench, past: tuple[Run, ...]) -> Bench:
    nodes = tuple(TreeNode(_past_row(run), key=run.key, data=run) for run in past)
    return follow(m.set(past=past, history=m.history.with_roots(nodes)))


def with_results(m: Bench, results: tuple[Run, ...]) -> Bench:
    """The last run, with its newest scenario picked."""
    nodes = tuple(TreeNode(_check_row(run), key=run.name, data=run) for run in results)
    checks = TreeState(nodes, index=max(len(nodes) - 1, 0))
    m = m.set(results=results, checks=checks)
    return follow(m) if m.editing else m


def follow(m: Bench) -> Bench:
    """The ladder of the picked run, on its last message or the one picked."""
    rows = m.shown.rows if m.shown else ()
    old = m.messages
    last = len(old.items) - 1
    if old.index < last and rows[: last + 1] == old.items:
        return m.set(messages=ListState(rows, index=old.index))
    return m.set(messages=ListState(rows, index=max(len(rows) - 1, 0)))


def received(m: Bench, value: Run | dict[str, Any]) -> Bench:
    """The model after one more thing the running process said."""
    if isinstance(value, Run):
        return with_results(m.set(start=value), ())
    if m.start is None:
        return m
    return with_results(m, runs.add(m.results, m.start, value))


def ended(m: Bench) -> Bench:
    """The run is over: it goes to the history, and a failure is picked."""
    done = m.set(running=False)
    failed = [at for at, run in enumerate(m.results) if run.passed is False]
    if failed:
        done = done.set(checks=m.checks.to(failed[0]))
    done = with_past(done, (*reversed(m.results), *m.past))
    return follow(done.set(history=done.history.to(0)))


def mark(run: Run) -> tuple[str, str]:
    """``✓``, ``✗`` or ``·``, and its colour."""
    if run.passed is None:
        return "·", "$muted"
    return ("✓", "$success") if run.passed else ("✗", "$error")


def _check_row(run: Run) -> Text:
    return Text(mark(run), f" {run.name} ", (f"{run.seconds:.1f} s", "$muted"))


def _past_row(run: Run) -> Text:
    when = (f"{run.started[5:10]} {run.clock} ", "$muted")
    seconds = (f"{run.seconds:.1f} s {run.env}", "$muted")
    return Text(when, mark(run), f" {run.name} ", seconds)
