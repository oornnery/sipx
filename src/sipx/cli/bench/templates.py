"""What a new file of the workbench starts from."""

from __future__ import annotations

import keyword
import re
from dataclasses import dataclass
from pathlib import Path

from sipx.cli.bench.project import inside
from sipx.cli.send import VARIABLE

_TARGET = "env.target"  # in the scenarios below, what to call
_PLAIN_URI = re.compile(r"[\w.:@;=+-]*")


@dataclass(frozen=True)
class Template:
    """A start for a file, and the folder its kind goes in."""

    title: str
    folder: str
    suffix: str
    text: str


def _scenario(title: str, imports: str, body: str) -> Template:
    lines = ["", *imports.splitlines(), "from sipx.bench import scenario"]
    head = "\n".join(sorted(lines, key=_import_order)).strip()
    return Template(title, "scenarios", ".py", f"{head}\n\n\n{body}")


def _import_order(line: str) -> tuple[int, str]:
    """The standard library, a blank line, then sipx."""
    if not line:
        return 1, ""
    return (2 if "sipx" in line else 0), line


_RTP = "from sipx.rtp import RtpSession"

_CALL = _scenario(
    "INVITE with SDP",
    _RTP,
    '''@scenario
async def call(ua, env):
    """The other side answers and hears a digit."""
    async with RtpSession() as rtp, ua.call(env.target, rtp) as call:
        await rtp.send_dtmf("4")
    assert call.report.status_code == 200
    assert call.report.setup_seconds < 5
''',
)
_REGISTER = _scenario(
    "REGISTER with Digest",
    "",
    '''@scenario
async def register(ua, env):
    """The server accepts aor and SIPX_PASSWORD."""
    async with ua.register(expires=60) as registration:
        assert registration.active
''',
)
_OPTIONS = _scenario(
    "OPTIONS",
    "",
    '''@scenario
async def options(ua, env):
    """The other side is there."""
    response = await ua.options(env.target)
    assert response.status_code == 200
''',
)
_CANCEL = _scenario(
    "CANCEL while ringing",
    f"import asyncio\n{_RTP}",
    '''@scenario
async def cancel(ua, env):
    """Gives up after 2 seconds of ringing."""
    async with RtpSession() as rtp:
        try:
            async with asyncio.timeout(2):
                async with ua.call(env.target, rtp):
                    raise AssertionError("answered before the CANCEL")
        except TimeoutError:
            pass
''',
)
_TRANSFER = _scenario(
    "Blind transfer",
    _RTP,
    '''@scenario
async def transfer(ua, env):
    """Calls one side and sends it to another."""
    async with RtpSession() as rtp, ua.call(env.target, rtp) as call:
        transfer = await call.refer(env.transfer_to)
        assert await transfer.wait(timeout=30) == 200
''',
)


def _request(method: str, uri: str, *, extra: str = "", body: str = "") -> str:
    return (
        f"{method} {uri} SIP/2.0\n"
        "Via: SIP/2.0/{{transport}} {{local}};branch={{branch}};rport\n"
        "Max-Forwards: 70\n"
        "From: <{{aor}}>;tag={{tag}}\n"
        f"To: <{'{{aor}}' if method == 'REGISTER' else uri}>\n"
        "Call-ID: {{call_id}}\n"
        f"CSeq: 1 {method}\n"
        "Contact: <sip:sipx@{{local}}>\n"
        f"{extra}"
        "Content-Length: {{length}}\n"
        f"\n{body}"
    )


_SDP = """v=0
o=- 1 1 IN IP4 {{local_ip}}
s=-
c=IN IP4 {{local_ip}}
t=0 0
m=audio 40000 RTP/AVP 0 8 101
a=rtpmap:101 telephone-event/8000
"""
_MALFORMED = (
    _request("OPTIONS", "{{target}}")
    .replace("CSeq: 1 OPTIONS", "CSeq: one INVITE")
    .replace("Max-Forwards: 70", "Max-Forwards: many")
)
_ENVIRONMENT = """# The password never goes here: it comes from SIPX_PASSWORD.
aor = "sip:1001@127.0.0.1"
transport = "udp"

# the variables of the scenarios and requests
target = "sip:1002@127.0.0.1"
transfer_to = "sip:1003@127.0.0.1"
registrar = "sip:127.0.0.1"
"""

BUILT_IN = (
    _CALL,
    _REGISTER,
    _OPTIONS,
    _CANCEL,
    _TRANSFER,
    Template(
        "INVITE with SDP",
        "requests",
        ".sip",
        _request(
            "INVITE",
            "{{target}}",
            extra="Content-Type: application/sdp\n",
            body=_SDP,
        ),
    ),
    Template(
        "REGISTER",
        "requests",
        ".sip",
        _request("REGISTER", "{{registrar}}", extra="Expires: 60\n"),
    ),
    Template("OPTIONS", "requests", ".sip", _request("OPTIONS", "{{target}}")),
    Template("Malformed request", "requests", ".sip", _MALFORMED),
    Template("Environment", "envs", ".toml", _ENVIRONMENT),
)


def of_project(root: Path) -> tuple[Template, ...]:
    """The files of ``templates/``, for the kinds the workbench edits."""
    folders = {".py": "scenarios", ".sip": "requests", ".toml": "envs"}
    return tuple(
        Template(path.name, folders[path.suffix], path.suffix, path.read_text("utf-8"))
        for path in sorted((root / "templates").glob("*"))
        if path.suffix in folders and inside(root, path)
    )


_OTHER = '''@scenario
async def request(ua, env):
    """The other side accepts the request."""
    response = await ua.request("METHOD", env.target)
    assert response.status_code == 200
'''


def scenario_of(request: str) -> str:
    """A scenario that does what the request of a ``.sip`` file does."""
    method, _, rest = request.partition(" ")
    known = {"INVITE": _CALL, "REGISTER": _REGISTER, "OPTIONS": _OPTIONS}
    if method in known:
        text = known[method].text
    elif re.fullmatch(r"[A-Z]+", method):
        text = _scenario("", "", _OTHER.replace("METHOD", method)).text
    else:
        raise ValueError("the first line is not a request")
    return text.replace(_TARGET, _expression(rest.split(" ")[0]))


def _expression(uri: str) -> str:
    """``uri`` with its ``{{variables}}``, as Python."""
    names = VARIABLE.findall(uri)
    plain = VARIABLE.sub("", uri)
    if not all(name.isidentifier() and not keyword.iskeyword(name) for name in names):
        return _TARGET
    if not plain and len(names) == 1:
        return f"env.{names[0]}"
    if not _PLAIN_URI.fullmatch(plain) or not plain:
        return _TARGET
    filled = VARIABLE.sub(lambda match: f"{{env.{match[1]}}}", uri)
    return f'f"{filled}"' if names else f'"{uri}"'
