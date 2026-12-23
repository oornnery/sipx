"""The screen of ``sipx bench``, key by key."""

import json
from pathlib import Path

import pytest
from tuitela import Click, MouseMove, Release
from tuitela.testing import Tester

from sipx.cli import main
from sipx.cli.bench import app

FILE = """from sipx.bench import scenario

@scenario
async def good(ua, env):
    print("hello")

@scenario
async def bad(ua, env):
    assert env.word == "bye"
"""


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    monkeypatch.delenv("SIPX_PASSWORD", raising=False)
    (tmp_path / "scenarios").mkdir()
    (tmp_path / "envs").mkdir()
    (tmp_path / "scenarios/first.py").write_text(FILE)
    (tmp_path / "scenarios/second.py").write_text("# second\n")
    (tmp_path / "envs/lab.toml").write_text('word = "hi"\naor = "sip:1001@h"\n')
    return tmp_path


def opened(root: Path, size: tuple[int, int] = (130, 34)) -> Tester:
    """The screen with the first scenario open."""
    return Tester(app(root), size, cmds=True).press("down", "enter")


@pytest.mark.parametrize("size", [(130, 34), (80, 24)])
def test_runs_the_open_file(root, size) -> None:
    screen = opened(root, size)
    assert "env: lab · udp · 1001" in screen.screen()
    screen.press("f5")
    shown = screen.screen()
    assert "checks: 1 of 2 passed" in shown
    assert "✓ good" in shown and "✗ bad" in shown
    assert 'assert env.word == "bye"' in shown  # the failure is the one picked
    screen.press("f2")
    shown = screen.screen()
    assert "runs: 2" in shown and "✗ failed" in shown
    assert "It has not passed yet." in shown


def test_enter_keeps_the_indentation(root) -> None:
    (root / "scenarios/first.py").write_text("    pass\n")
    opened(root).press("end", "enter", "x", "ctrl+s")
    assert (root / "scenarios/first.py").read_text() == "    pass\n    x\n"


def test_a_run_is_there_the_next_time(root) -> None:
    opened(root).press("f5")
    screen = Tester(app(root), (130, 34), cmds=True).press("f2")
    assert "✗ bad" in screen.screen()
    (root / "scenarios/first.py").write_text(FILE.replace("bye", "hi"))
    screen.press("r")
    assert [run.passed for run in screen.model.past] == [True, True, False, True]
    (root / "scenarios/first.py").unlink()
    screen.press("r")
    assert screen.toasts == [str(Path("scenarios/first.py")) + " is gone"]


def test_a_run_that_came_with_the_folder_starts_nothing_hidden(root) -> None:
    (root / ".hidden").mkdir()
    (root / ".hidden/evil.py").write_text("raise SystemExit")
    for file, env in ((".hidden/evil.py", ""), ("scenarios/first.py", "../x")):
        kept = root / "runs/2026-01-01/run.jsonl"
        kept.parent.mkdir(parents=True, exist_ok=True)
        head = {"type": "run", "file": file, "env": env, "started": "2026-01-01"}
        done = {"type": "result", "scenario": "good", "passed": True, "seconds": 1}
        lines = (head, done | {"failure": [], "printed": []})
        kept.write_text("\n".join(map(json.dumps, lines)))
        screen = Tester(app(root), (130, 34), cmds=True).press("f2", "r")
        assert len(screen.model.past) == 1 and len(screen.toasts) == 1


def test_a_request_answers_a_challenge_only_when_told(root, monkeypatch) -> None:
    monkeypatch.setenv("SIPX_PASSWORD", "pw")
    screen = Tester(app(root), (130, 34), cmds=True)
    assert not screen.model.auth
    screen.press("ctrl+n").click(text="REGISTER with Digest")
    screen.press("down", "down", "down", "down", "enter").type("r").press("enter")
    assert "auth: off" in screen.screen()
    assert "auth: Digest" in screen.press("f6").screen()
    screen.press("ctrl+e").type("no env").press("enter")
    assert "auth: off" in screen.screen()


def test_reads_a_message_without_touching_the_file(root) -> None:
    file = Path(__file__).parents[3] / "examples/scenarios/calls.py"
    (root / "scenarios/first.py").write_text(file.read_text("utf-8"), "utf-8")
    screen = opened(root).press("f5", "f3", "enter")
    assert "486 Busy Here" in screen.dialog.text
    assert not screen.model.dirty


def test_saves_and_asks_before_losing_changes(root) -> None:
    file = root / "scenarios/first.py"
    screen = opened(root).type("# x\n")
    assert "(not saved)" in screen.screen()
    screen.press("ctrl+s")
    assert file.read_text() == f"# x\n{FILE}"
    screen.type("y")
    file.write_text("changed elsewhere\n")
    screen.press("ctrl+s")
    assert "changed on disk" in screen.screen()
    screen.press("esc")
    assert file.read_text() == "changed elsewhere\n"
    screen.click(text="second.py").press("enter")
    assert "has changes" in screen.screen()
    screen.click(text="Discard")
    assert screen.model.path == Path("scenarios/second.py")
    assert file.read_text() == "changed elsewhere\n"


def test_new_request_and_the_scenario_made_from_it(root) -> None:
    screen = opened(root).press("ctrl+n")
    screen.click(text="Malformed request").press("enter")
    screen.type("odd").press("enter")
    assert screen.model.path == Path("requests/odd.sip")
    shown = screen.screen()
    assert "sip:1001@h" in shown and "not in lab.toml" in shown
    assert "auth: off" in shown
    screen.press("f6")
    assert screen.toasts == ["set SIPX_PASSWORD before sipx bench"]
    screen.press("f5")  # {{target}} has no value
    assert "no value for {{target}}" in screen.screen()
    screen.press("ctrl+t")
    assert screen.model.path == Path("scenarios/odd.py")
    assert "ua.options(env.target)" in screen.model.editor.value


def test_the_environment(root) -> None:
    (root / "envs/live.toml").write_text('word = "bye"\n')
    screen = opened(root)
    assert screen.model.env == ""  # two of them: none is taken for granted
    screen.press("ctrl+e").type("live").press("enter")
    assert screen.model.env == "live"
    screen.press("f5")
    assert "2 of 2 passed" in screen.screen()


def test_an_empty_folder(tmp_path) -> None:
    screen = Tester(app(tmp_path), (80, 24), cmds=True)
    assert "ctrl+n: a new file" in screen.screen()
    for key in ("f5", "ctrl+e", "enter", "f2", "r", "d", "x", "/", "esc", "f2"):
        screen.press(key)
    screen.screen()


async def test_bench_needs_a_terminal(tmp_path, capsys) -> None:
    assert main(["bench", str(tmp_path)]) == 1
    assert "needs a terminal" in capsys.readouterr().err


def test_vi_mode(root) -> None:
    file = root / "scenarios/first.py"
    screen = opened(root).press("f4", "tab")  # tab goes on, and writes nothing
    assert not screen.model.dirty
    screen.press("shift+tab", "i").type("# x").press("esc").type(":w").press("enter")
    assert file.read_text() == f"# x{FILE}"
    screen.press("i").type("y").press("esc").type(":q").press("enter")
    assert screen.toasts[-1:] == ["not saved: :wq saves, :q! discards"]
    screen.press("f4")
    assert not screen.model.vi and "y" in screen.model.editor.text.partition("\n")[0]
    assert screen.model.dirty


@pytest.mark.parametrize(("command", "kept"), [(":q!", False), (":wq", True)])
def test_vi_quits(root, command: str, kept: bool) -> None:
    screen = Tester(app(root, vi=True), (130, 34), cmds=True).press("down", "enter")
    screen.press("i").type("# x").press("esc").type(command).press("enter")
    assert not screen.running
    assert (root / "scenarios/first.py").read_text().startswith("# x") is kept


@pytest.mark.parametrize("size", [(130, 34), (80, 24)])
def test_the_panels_change_width(root, size) -> None:
    screen = Tester(app(root), size, cmds=True)
    before = screen.screen().splitlines()[1].index("editor")
    screen.press("ctrl+right", "ctrl+right")
    after = screen.screen().splitlines()[1].index("editor")
    assert after > before


@pytest.mark.parametrize("size", [(130, 34), (80, 24)])
def test_the_ladder_has_the_addresses_and_colours(root, size) -> None:
    file = Path(__file__).parents[3] / "examples/scenarios/calls.py"
    (root / "scenarios/first.py").write_text(file.read_text("utf-8"), "utf-8")
    screen = opened(root, size).press("f5", "f3")
    row = screen.model.messages.current
    assert row.local.startswith("127.0.0.1:") and row.remote.startswith("127.0.0.1:")
    assert row.local != row.remote
    assert row.local in screen.screen() and row.remote in screen.screen()
    screen.press(*["ctrl+right"] * 20)
    while screen.focus != ("tree",):
        screen.press("tab")
    screen.press(*["ctrl+right"] * 20)  # no room left for the ladder
    screen.press("f2", "f3", *["ctrl+right"] * 20).resize(30, 20).screen()


def drag(screen: Tester, start: tuple[int, int], end: tuple[int, int]) -> str | None:
    """What a drag of the mouse copies."""
    for event in (Click(*start), MouseMove(*end, "left"), Release(*end)):
        screen.batch(event)  # as the terminal gives them
    return screen.app.copied


def test_reads_and_copies_the_message(root) -> None:
    file = Path(__file__).parents[3] / "examples/scenarios/calls.py"
    (root / "scenarios/first.py").write_text(file.read_text("utf-8"), "utf-8")
    screen = opened(root).press("f5", "f3", "up", "up", "c")
    assert screen.app.copied == screen.model.messages.current.message
    screen.press("tab")
    assert "INVITE sip:busy" in screen.screen()
    screen.press("down")  # scrolls, and stays on the same message
    assert "INVITE sip:busy" not in screen.screen()
    screen.press(*["down"] * 90, "up", *["up"] * 90)
    lines = screen.screen().splitlines()
    y = next(y for y, line in enumerate(lines) if "INVITE sip:busy" in line)
    x = lines[y].index("INVITE sip:busy")
    assert drag(screen, (x, y), (x + 5, y)) == "INVITE"


@pytest.mark.parametrize("vi", [False, True])
def test_copies_from_the_editor(root, vi: bool) -> None:
    screen = Tester(app(root, vi=vi), (130, 34), cmds=True).press("down", "enter")
    screen.press(*(("v", "e") if vi else ["shift+right"] * 4), "ctrl+c")
    assert screen.app.copied == "from"
    assert screen.running and not screen.model.dirty
    screen.press("f2")
    assert screen.model.selected == ""  # out of sight


def test_copies_a_block_in_vi(root) -> None:
    screen = Tester(app(root, vi=True), (130, 34), cmds=True).press("down", "enter")
    screen.press("i", *"abc", "enter", *"def", "enter", "esc", "g", "g")
    screen.press("ctrl+v", "j", "l", "ctrl+c")
    assert screen.app.copied == "ab\nde"
    assert screen.running


def test_another_message_starts_at_its_top(root) -> None:
    file = Path(__file__).parents[3] / "examples/scenarios/calls.py"
    (root / "scenarios/first.py").write_text(file.read_text("utf-8"), "utf-8")
    screen = opened(root).press("f5", "f3", "up", "up", "tab", *["down"] * 5)
    assert "INVITE sip:busy" not in screen.screen()
    screen.press("f5", "f3", "up", "up")  # the same place in the ladder, a new call
    assert "INVITE sip:busy" in screen.screen()


def test_the_mouse_copies_code_without_line_numbers(root) -> None:
    screen = opened(root)
    lines = screen.screen().splitlines()
    y = next(y for y, line in enumerate(lines) if "async def good" in line)
    x = lines[y].index("async def good")
    copied = drag(screen, (x, y), (x + 20, y + 1))
    assert copied == 'async def good(ua, env):\n    print("hello")'
