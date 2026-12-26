# sipx

[![lint](https://img.shields.io/github/actions/workflow/status/oornnery/sipx/lint.yml?branch=master&label=lint)](https://github.com/oornnery/sipx/actions/workflows/lint.yml)
[![test](https://img.shields.io/github/actions/workflow/status/oornnery/sipx/test.yml?branch=master&label=test)](https://github.com/oornnery/sipx/actions/workflows/test.yml)
[![release](https://img.shields.io/github/v/release/oornnery/sipx)](https://github.com/oornnery/sipx/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/sipx)](https://pypi.org/project/sipx/)
[![Python](https://img.shields.io/pypi/pyversions/sipx)](https://pypi.org/project/sipx/)
[![PyPI downloads](https://img.shields.io/pypi/dm/sipx)](https://pypistats.org/packages/sipx)
[![license](https://img.shields.io/github/license/oornnery/sipx)](https://github.com/oornnery/sipx/blob/master/LICENSE)

SIP for Python: a sans-I/O protocol core and an asyncio user agent. One class,
`AsyncUserAgent`, is both client and server on one socket. It needs Python 3.14
and has no runtime dependency.

It is an experimental library: the API can still change.

## Install

```bash
pip install sipx    # or: uv add sipx
```

## Quick start

Two agents on the loopback address, one calling the other. No server needed.

```python
import asyncio

from sipx import AsyncUserAgent, IncomingCall

LOCAL = ("127.0.0.1", 0)


async def main() -> None:
    async with (
        AsyncUserAgent("sip:alice@127.0.0.1", local_address=LOCAL) as alice,
        AsyncUserAgent("sip:bob@127.0.0.1", local_address=LOCAL) as bob,
    ):

        @bob.on("MESSAGE")
        async def received(request) -> int:
            print(request.text())
            return 200

        host, port = bob.transport.local_address
        response = await alice.message(f"sip:bob@{host}:{port}", "hello")
        print(response.status_code, response.reason)


asyncio.run(main())
```

[`examples/loopback.py`](examples/loopback.py) does the same with a call, RTP
audio and DTMF.

## What is in this version

In: REGISTER with Digest; INVITE, ACK, BYE, CANCEL; dialogs and transactions;
SDP offer/answer; RTP with G.711, RTCP, DTMF (RFC 4733 and INFO); UDP, TCP and
TLS; OPTIONS, MESSAGE, INFO; hold and resume; PRACK; session timers;
SUBSCRIBE/NOTIFY, presence, BLF, PUBLISH; REFER and Replaces; identity headers;
`rport` and keep-alive; a redacted SIP trace and a call report.

Not in this version: WebSocket, ICE/STUN/TURN, SRTP, DNS NAPTR/SRV, MWI,
GRUU and outbound, Opus, a blocking API.

The RFC by RFC list is in [`.spec/rfc-compliance.md`](.spec/rfc-compliance.md).

## Use

The snippets run inside `async with AsyncUserAgent(...) as ua:`.

```python
AsyncUserAgent("sip:1001@pbx.example", auth=("1001", password))
```

### TLS

```python
AsyncUserAgent("sip:1001@pbx.example", auth=("1001", password), transport="tls")
```

The port is 5061 unless the URI has one, and `sips:` URIs work too. The server's
certificate must be valid for the host in the URI and come from an authority
the system trusts. For a private one, name its PEM file:
`tls_ca="ca.crt"`. The check cannot be turned off.

Calls come in over the connection to the registrar:
`register(keepalive=25)` keeps it open and registers again if it is lost. To
accept connections as well, give a certificate and an address:
`tls_cert="host.crt", tls_key="host.key", local_address=("0.0.0.0", 5061)`.

TLS covers the signalling. Audio is still plain RTP.

### Register

Refreshed until the block ends, then removed.

```python
async with ua.register(keepalive=25) as registration:
    print(registration.expires)
```

### Call with media

The block ends the call with a BYE. `call` also offers `hold()`, `resume()` and
`send_dtmf()` (INFO); `RtpSession.send_dtmf()` sends it in the media.

```python
from sipx.rtp import RtpSession

async with RtpSession() as rtp, ua.call("sip:600@pbx.example", rtp) as call:
    await rtp.play(pcm)  # 8 kHz, 16-bit mono
    await rtp.send_dtmf("1")
```

### Incoming call

```python
@ua.on_call
async def incoming(call: IncomingCall) -> None:
    await call.ring()
    async with RtpSession() as rtp, call.answer(rtp) as active:
        echo = ua.spawn(rtp.echo())
        await active.wait()  # until the caller hangs up
        echo.cancel()
```

`await call.reject()` refuses it with `486`.

### Message

```python
response = await ua.message("sip:bob@pbx.example", "hello")


@ua.on("MESSAGE")
async def received(request: Request) -> int:
    print(request.text())
    return 200
```

### Presence, BLF and publish

The event is `presence`, or `dialog` for a busy lamp field.
`sipx.core.ext.presence` and `sipx.core.ext.dialoginfo` parse the bodies.

```python
async with ua.subscribe("sip:1002@pbx.example", "presence") as subscription:
    async for notify in subscription:
        print(notify.body)
```

```python
from sipx.core.ext.presence import Presence, PresenceTuple

aor = "sip:1001@pbx.example"
body = Presence(aor, (PresenceTuple("t1", "open"),)).to_xml()
async with ua.publish(aor, body) as publication:
    print(publication.expires)
```

### Transfer

```python
transfer = await call.refer("sip:700@pbx.example")
print(await transfer.wait(timeout=30))  # the final status code
```

For an attended transfer: `call.refer(uri, replaces=other_call)`.

### Trace

`redact()` gives a message as text with its credentials masked.

```python
from sipx import AsyncUserAgent, redact


def trace(message) -> None:
    print(redact(message))


AsyncUserAgent(aor, event_hooks={"request": [trace], "response": [trace]})
```

The other events are `provisional`, `incoming_request` and `outgoing_response`.

### Call report

`call.report` (or `await call.wait()`) holds the status, setup time, duration
and who ended the call. A refused call raises `StatusError` with `.response` and
`.report`.

### Command line

```text
sipx register [uri] [--expires 3600]
sipx options uri
sipx message uri text
sipx call uri [--dtmf DIGITS] [--duration 10] [--play WAV] [--ladder | --json]
sipx answer [--port PORT] [--ring 1] [--play WAV]
sipx watch 1001 1002 ...
sipx send file.sip [--to uri] [--env NAME] [--var name=value] [--auth] [--json]
sipx run scenarios/ [--env NAME] [--var name=value] [--timeout 30] [--json]
sipx bench [folder] [--env NAME] [--vi]
```

All but `bench` take `--aor`, `--user` and `--transport udp|tcp|tls`, and all but
`send` and `bench` take `--proxy` and `--trace`. [TLS](#tls) adds `--tls-ca`, and
`--tls-cert` and `--tls-key`, to the commands that send SIP, except that `send` has only
`--tls-ca`. The password comes from `SIPX_PASSWORD`; `register`, `--user` and
`answer --aor` ask for it when that is unset. `send` uses it only with `--auth`, and
`send` and `run` do not ask with `--json`.

`pip install "sipx[tui]"` adds a live screen to `call`, `answer`, `watch` and `run`,
drawn below the prompt: call state, audio levels, digits, and keys to dial,
hold, show the SIP ladder and hang up. With the ladder open, the up and down
arrows pick a message and show its text, credentials masked, and page up and
page down scroll it; after the call the ladder stays until `q`, unless
`--duration` is given. In a pipe, with `--json` or `--trace`, or
without the extra, the output is plain text.

- `call` hangs up after 10 seconds, or when you press `q` on the live screen.
  `--ladder` prints who sent what and when, `--json` the result for a script.
- `--dtmf` sends the digits as soon as the call is answered. A comma waits 2 seconds, for
  a menu that speaks before it listens: `--dtmf ",42#"`, or `--dtmf "1,,2"`.
- `answer` registers when `--aor` is given and otherwise only listens.
- `watch` shows who is in a call (BLF, the `dialog` event). A bare name is at
  the domain of `--aor`.
- `send` sends a file exactly as written, right or wrong, and prints the
  answers. It sends nothing else: no ACK, no CANCEL. `--auth` answers one 401 or 407 as
  `--user`, or the user of `--aor`.

A file for `send` can use `{{local}}`, `{{local_ip}}`, `{{transport}}`,
`{{branch}}`, `{{tag}}`, `{{call_id}}` and `{{length}}`, filled in for each run, and
any name given by `--var` or by the TOML file of `--env` (`--env lab` reads
`envs/lab.toml`):

```text
OPTIONS sip:{{user}}@127.0.0.1 SIP/2.0
Via: SIP/2.0/{{transport}} {{local}};branch={{branch}};rport
Max-Forwards: 70
From: <sip:me@{{local}}>;tag={{tag}}
To: <sip:{{user}}@127.0.0.1>
Call-ID: {{call_id}}
CSeq: 1 OPTIONS
Content-Length: {{length}}
```

The exit code is 0 on success, 1 when the call or request failed, 2 for wrong
arguments and 130 after Ctrl-C in plain text.

### Scenarios

`sipx run` runs SIP tests written in Python. A scenario is an `async def` that
gets an open agent and the variables of `--env` and `--var`. It passes when it
returns and fails when it raises:

```python
from sipx.bench import scenario
from sipx.rtp import RtpSession


@scenario
async def call_ivr(ua, env):
    """The IVR answers and hears the digits."""
    async with RtpSession() as rtp, ua.call(env.ivr, rtp) as call:
        await rtp.send_dtmf("4")
        await rtp.send_dtmf("2")
    assert call.report.status_code == 200
    assert call.report.setup_seconds < 2
```

```toml
# envs/lab.toml
aor = "sip:1001@pbx.example"
ivr = "sip:700@pbx.example"
```

```text
$ sipx run scenarios/ --env lab
✓ call_ivr                       2.4 s
✗ transfer                       5.0 s
    scenarios/transfer.py:14
    assert result.status_code == 200
      result.status_code = 603
    trace: runs/2026-12-23-140211/transfer.sip

1 passed  1 failed
```

- `sipx run` takes a file or a folder. Files whose name starts with `_` are not
  run: the others import them.
- `aor`, `user`, `proxy`, `transport`, `tls_ca`, `tls_cert` and `tls_key` in the
  env file set up the agent, unless the option is given. The password comes from
  `SIPX_PASSWORD`.
- Scenarios run one after the other, each with a new agent. One that takes
  longer than `--timeout` seconds fails.
- An `assert` that fails in a handler or in `ua.spawn()` also fails the scenario,
  and so does one in a file they import.
- A failure leaves its messages in `runs/`, credentials masked.
- The exit code is 0 when all pass and 1 when any fails.
- `--json` prints one line of JSON for each message, with the addresses of both
  sides, and for each result. It leaves nothing in `runs/`.

[`examples/scenarios/`](examples/scenarios/) runs without a server.

### Workbench

`sipx bench`, with `pip install "sipx[tui]"`, opens a folder in a full-screen
editor to write and run SIP tests:

```text
scenarios/   .py files with @scenario, as for sipx run
requests/    .sip files, as for sipx send
templates/   your own starts for new files
envs/        lab.toml, live.toml: the variables of each server
runs/        what each run sent and received
```

| Key                | Does                                                              |
| ------------------ | ----------------------------------------------------------------- |
| `f5`               | saves and runs the open file; stops it when it is running         |
| `ctrl+n`           | new file from a template: calls, REGISTER, CANCEL, transfer       |
| `ctrl+s`           | saves                                                             |
| `ctrl+e`           | changes the environment                                           |
| `f6`               | in a request, answers a 401 or 407 or leaves it unanswered        |
| `ctrl+t`           | makes a scenario from the open request                            |
| `f2`               | goes to the earlier runs and back                                 |
| `r`, `d`, `x`, `/` | in the runs: run again, compare, export the messages, find        |
| `f3`, then `tab`   | goes to the ladder, then to the message, which `↑` and `↓` scroll |
| `c`                | in the ladder or the message, copies the whole message            |
| `ctrl+c`           | copies the text selected in the editor                            |
| `f4`               | turns the vi keys of the editor on and off; `--vi` starts on      |
| `ctrl+←`, `ctrl+→` | moves the divider beside the panel; the mouse drags it            |
| `ctrl+q`           | quits                                                             |

- With the vi keys, `tab` goes to the next panel unless you are inserting text.
  `:w` saves, `:q` quits and `:wq` does both; `:q!` quits without saving.
- While you type in the editor, `ctrl+←` and `ctrl+→` move by a word: use them from
  another panel, or from the normal mode of vi, to move the divider.
- Text dragged over with the mouse is copied on release, in the editor without its
  line numbers. Not in the vi editor: select with `v`, then `ctrl+c`. The terminal
  must accept the copy (OSC 52).
- Below 110 columns the message has no panel: `enter` in the ladder opens it.
- With one file in `envs/`, that is the environment; with more, `--env` or
  `ctrl+e` picks it.
- A failed run shows what changed since the last time the same scenario passed.
- Stopping a scenario, or quitting, first gives it 5 seconds to end its call.
- The password comes from `SIPX_PASSWORD`, is never written, and is used in a
  request only after `f6`, until the environment changes.
- `runs/` masks the credentials of the messages and keeps the rest, such as
  addresses, numbers and variables in other headers. It has a `.gitignore` of its
  own, so Git leaves it out.

More in [`examples/`](examples/): each script says how to run it.

## Skill for AI agents

[`skills/sipx/`](skills/sipx/SKILL.md) is an [Agent Skill](https://agentskills.io):
it teaches an agent such as Claude Code to use the library and the command, with
the API, how to test without a server and what to look at when a call fails.

```bash
npx skills add oornnery/sipx        # this project
npx skills add oornnery/sipx -g     # every project of your user
```

Without Node, copy `skills/sipx/` to `~/.claude/skills/`, or to
`.claude/skills/` in one project.

## Layout

| Path                  | What                                                 |
| --------------------- | ---------------------------------------------------- |
| `src/sipx/`           | the user agent: registrations, calls, subscriptions  |
| `src/sipx/core/`      | sans-I/O protocol: messages, SDP, dialogs, auth, RTP |
| `src/sipx/transport/` | UDP, TCP and TLS                                     |
| `src/sipx/rtp.py`     | `RtpSession`                                         |
| `src/sipx/cli/`       | the `sipx` command                                   |
| `skills/sipx/`        | the skill for AI agents                              |

`import sipx` gives the public API.

## Development

```bash
uv sync --all-groups
uv run task check
```

- [Interop lab](docs/interop.md): Asterisk and SIPp.
- [Migrating from 4.0.0](docs/migration.md)
- [Changelog](CHANGELOG.md)
- License: [MIT](LICENSE)
