"""The code in ``skills/sipx`` runs, and the names it teaches exist."""

import ast
import asyncio
import re
import shlex
import textwrap
from pathlib import Path

import pytest

import sipx
from sipx.cli.command import _parser
from sipx.rtp import RtpSession

SKILL = Path(__file__).parents[1] / "skills" / "sipx"
PAGE = (SKILL / "SKILL.md").read_text(encoding="utf-8")
API = (SKILL / "references" / "api.md").read_text(encoding="utf-8")
BLOCKS = re.findall(r"```python\n(.*?)```", PAGE, re.DOTALL)
CLASSES = {
    "ua": sipx.AsyncUserAgent,
    "AsyncUserAgent": sipx.AsyncUserAgent,
    "active": sipx.Call,
    "Call": sipx.Call,
    "IncomingCall": sipx.IncomingCall,
    "RtpSession": RtpSession,
    "Registration": sipx.Registration,
    "Subscription": sipx.Subscription,
    "Publication": sipx.Publication,
    "IncomingRefer": sipx.IncomingRefer,
    "CallReport": sipx.CallReport,
}
# Set in __init__, so the class alone does not have them.
ATTRIBUTES = set(
    re.findall(
        r"self\.(\w+)(?:: [^=\n]+)? = ",
        "".join(
            Path(sipx.__file__).with_name(name).read_text(encoding="utf-8")
            for name in ("agent.py", "call.py", "managed.py", "rtp.py")
        ),
    )
)


def has(owner: type, name: str) -> bool:
    return hasattr(owner, name) or name in ATTRIBUTES


def test_the_snippets_are_python_with_real_names() -> None:
    assert BLOCKS
    for block in BLOCKS:
        body = textwrap.indent(block, "    ")
        for node in ast.walk(ast.parse(f"async def snippet():\n{body}")):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                owner = CLASSES.get(node.value.id)
                assert owner is None or has(owner, node.attr), node.attr
            elif isinstance(node, ast.ImportFrom) and node.module == "sipx":
                assert all(hasattr(sipx, alias.name) for alias in node.names)


def test_the_test_of_the_page_passes() -> None:
    (block,) = [block for block in BLOCKS if "async def test_" in block]
    scope: dict = {}
    exec(compile(block, "SKILL.md", "exec"), scope)  # noqa: S102 - our own page
    asyncio.run(scope["test_call_reaches_the_peer"]())


@pytest.mark.parametrize(
    "title", ["AsyncUserAgent", "Call", "IncomingCall", "RtpSession"]
)
def test_the_members_of_the_reference_exist(title: str) -> None:
    section = API.split(f"\n## {title}\n")[1].split("\n## ")[0].split("\n### ")[0]
    rows = re.findall(r"^\| (`.*?) +\| ", section, re.MULTILINE)
    names = [name for row in rows for name in re.findall(r"`(\w+)", row)]
    assert len(names) > 5
    assert [name for name in names if not has(CLASSES[title], name)] == []


def test_the_options_of_the_reference_exist() -> None:
    options = API.split("### Options")[1].split("\n## ")[0]
    names = re.findall(r"^\| `(\w+)`", options, re.MULTILINE)
    assert names
    assert set(names) <= set(sipx.Settings.__dataclass_fields__)


def test_the_commands_parse() -> None:
    commands = re.findall(r"^sipx (.+)$", PAGE, re.MULTILINE)
    assert commands
    for command in commands:
        _parser().parse_args(shlex.split(command))


def test_the_errors_of_the_reference_exist() -> None:
    names = re.findall(r"^\| `(\w+)`", API.split("\n## Errors\n")[1], re.MULTILINE)
    assert names
    assert all(issubclass(getattr(sipx, name), sipx.SipError) for name in names)
