---
name: sipx
description: Write Python code or shell commands that speak SIP with the sipx library (AsyncUserAgent, RtpSession, the `sipx` command). Use it when code imports sipx or a project depends on it, and when the task is to register at a PBX, place, answer, transfer or refuse calls, send or collect DTMF, play or receive call audio, send OPTIONS or MESSAGE, watch presence or BLF, send a raw SIP message, look at a SIP trace, or test a PBX or SIP app in Python, even when the user only says "SIP", "VoIP", "softphone", "ramal", "ligação" or "tronco".
---

# sipx

SIP for Python 3.14 and later, asyncio only, with no runtime dependency. One class, `AsyncUserAgent`, is client
and server on the same socket.

The library is experimental and its API changes between versions. Never guess a name or an option: read
[references/api.md](references/api.md), or ask the installed version.

```bash
python -c "import sipx; print(sipx.__version__); help(sipx.AsyncUserAgent.call)"
```

This page is for 5.0.13. `sipx run` came in 5.0.6 and `sipx bench` in 5.0.8. Before 5.0.2 the command has no `answer`, `watch`, `send`, `--ladder` or `--json`, and
before 5.0.3 there is no TLS.

Pick by the job:

- **One check** (does it register, does the route answer): the `sipx` command, at the end of this page.
- **Anything with logic** (an IVR, several calls, assertions): the Python API.

## Call, with audio and DTMF

```python
import asyncio
import os

from sipx import AsyncUserAgent, SipError, StatusError
from sipx.rtp import RtpSession


async def main() -> None:
    auth = ("1001", os.environ["SIPX_PASSWORD"])
    async with AsyncUserAgent("sip:1001@pbx.example", auth=auth) as ua:
        try:
            async with (
                asyncio.timeout(30),  # no answer by then: CANCEL
                RtpSession() as rtp,
                ua.call("sip:600@pbx.example", rtp) as call,
            ):
                await rtp.play(bytes(16000))  # one second of silence
                for digit in "12#":
                    await rtp.send_dtmf(digit)
        except StatusError as error:
            print("refused:", error.response.status_code, error.response.reason)
        except (SipError, TimeoutError) as error:
            print("failed:", error)
        else:
            print(call.report.duration, call.report.ended_by)


asyncio.run(main())
```

`asyncio.timeout` around the whole block also limits the call itself. To limit only the ringing, put it around
`call = await ua.call(...)` and then use `async with call:`.

## Answer

Audio and digits run as tasks while the call lasts.

```python
from sipx import IncomingCall
from sipx.rtp import RtpSession


@ua.on_call
async def incoming(call: IncomingCall) -> None:
    if call.caller.uri.user == "1002":
        await call.reject()  # 486
        return
    await call.ring()
    async with RtpSession() as rtp, call.answer(rtp) as active:
        echo = ua.spawn(rtp.echo())
        await active.wait()  # until the caller hangs up
        echo.cancel()


async with ua.register(keepalive=25):
    await asyncio.Event().wait()
```

An IVR reads one digit at a time. `DialogError` means the caller hung up:

```python
from sipx import DialogError, SipTimeoutError

async with RtpSession() as rtp, call.answer(rtp) as active:
    await rtp.play(menu)
    try:
        choice = await active.receive_dtmf(timeout=5)
    except SipTimeoutError:
        choice = "0"
    except DialogError:
        return
```

## Test without a server

Two agents on `127.0.0.1` call each other. Port 0 picks a free port, and the URI to call carries it. Start here for
any test or to reproduce a problem. With pytest it needs `pytest-asyncio` and `asyncio_mode = "auto"`.

```python
import asyncio

from sipx import AsyncUserAgent, IncomingCall
from sipx.rtp import RtpSession

LOCAL = ("127.0.0.1", 0)


async def test_call_reaches_the_peer() -> None:
    async with (
        AsyncUserAgent("sip:alice@127.0.0.1", local_address=LOCAL) as alice,
        AsyncUserAgent("sip:bob@127.0.0.1", local_address=LOCAL) as bob,
    ):
        digits: list[str] = []

        @bob.on_call
        async def incoming(call: IncomingCall) -> None:
            async with RtpSession(LOCAL) as rtp, call.answer(rtp) as active:
                digits.append(await active.receive_dtmf(timeout=5))
                await active.wait()

        host, port = bob.transport.local_address
        async with (
            asyncio.timeout(10),
            RtpSession(LOCAL) as rtp,
            alice.call(f"sip:bob@{host}:{port}", rtp) as call,
        ):
            await rtp.send_dtmf("5")
            await asyncio.sleep(0.2)

        assert digits == ["5"]
        assert call.report.ended_by == "local"
```

## Rules

### Lifetime

- Open everything with `async with`: the agent, `RtpSession`, `call`, `register`, `subscribe`, `publish`. Leaving
  the block hangs up, unregisters or unsubscribes.
- `RtpSession` opens before the call and closes after it: it makes the SDP offer, so it needs its port first.
- Run background work with `ua.spawn(...)`. The agent keeps the task and cancels it on close.
- One agent per account. It places and answers any number of calls; each call needs its own `RtpSession`.

### Results

- `call`, `register`, `subscribe`, `publish` and `refer` raise `StatusError` when refused. `options`, `message` and
  `request` return the response whatever its status: check `response.is_success`, or call
  `response.raise_for_status()`.
- `SipError` is the base of every error. `SipTimeoutError` is also a `TimeoutError`.
- After a call, `call.report` has `status_code`, `setup_seconds`, `duration`, `ended_by` and `end_reason`. When the
  call failed, the same report is in `error.report`.
- An `on_call` handler that returns without answering gives the caller `480`; one that raises gives `500`.
- An `ua.on("MESSAGE")` handler returns a status, `(status, reason)`, a `Response`, or `None` for `200`.

### Media

- PCM is 8 kHz, 16-bit, mono, as `bytes`: 16000 bytes are one second. Convert any other WAV first.
- The codecs are PCMU and PCMA. There is no Opus and no SRTP.
- `rtp.send_dtmf` sends one digit in the audio stream, which is what most servers expect. `call.send_dtmf` sends
  it as INFO; use it only when the server asks for that. `call.receive_dtmf` reads both.
- Read audio with `async for frame in rtp.audio(seconds)`. `frame.concealed` marks a lost packet.

### Network

- `aor` is the address of the account. `register()` with no argument uses its domain.
- `transport="tls"` uses port 5061 and always checks the certificate against the host in the URI. For a private
  authority pass `tls_ca="ca.crt"`; there is no option to skip the check. It covers SIP, not the audio.
- Behind NAT, use `register(keepalive=25)`. With a fixed public address, also set `public_address=(host, port)`.
- A server that needs a fixed next hop: `outbound_proxy="sip:proxy.example;lr"`.

### Secrets

- Read the password from the environment, never from the source.
- Print messages with `redact(message)`, which masks the credentials.

## Other jobs

```python
from sipx.core.ext.dialoginfo import parse_dialog_info

await call.hold()
await call.resume()

transfer = await call.refer("sip:700@pbx.example")  # blind transfer
status = await transfer.wait(timeout=30)
await call.refer("sip:700@pbx.example", replaces=consultation)  # attended

response = await ua.message("sip:1002@pbx.example", "hello")

async with ua.subscribe("sip:1002@pbx.example", "dialog") as subscription:
    async for notify in subscription:  # BLF; "presence" for presence
        print(parse_dialog_info(notify.body).dialogs)
```

When the peer transfers this side, `follow` calls the new target and returns a second `Call`, which has to be closed
too. Without this handler the transfer is refused.

```python
from sipx import IncomingRefer


@call.on_refer  # on the Call, so inside `async with ua.call(...) as call`
async def transferred(refer: IncomingRefer) -> None:
    async with RtpSession() as rtp, refer.follow(rtp) as new:
        await new.wait()
```

To see the messages of an agent:

```python
from sipx import Request, Response, redact


def trace(message: Request | Response) -> None:
    print(redact(message))


hooks = {
    "request": [trace],
    "provisional": [trace],
    "response": [trace],
    "incoming_request": [trace],
    "outgoing_response": [trace],
}
ua = AsyncUserAgent("sip:1001@pbx.example", event_hooks=hooks)
```

## The command

`pip install "sipx[tui]"` adds live screens to `call`, `answer`, `watch` and `run`. In a script or an agent session the
output is plain text.

```bash
export SIPX_PASSWORD=...   # never on the command line
sipx register --aor sip:1001@pbx.example
sipx options sip:pbx.example --aor sip:1001@pbx.example
sipx message sip:1002@pbx.example "hello" --aor sip:1001@pbx.example
sipx call sip:600@pbx.example --aor sip:1001@pbx.example --dtmf 12 --duration 5 --ladder
sipx call sip:600@pbx.example --aor sip:1001@pbx.example --json
sipx answer --aor sip:1002@pbx.example
sipx watch 1001 1002 --aor sip:1003@pbx.example
sipx send broken.sip --to sip:127.0.0.1:5060
sipx run scenarios/ --env lab
sipx run scenarios/ --env lab --json
```

- The exit code is 0 on success, 1 when the call or request failed and 2 for wrong arguments.
- `--dtmf` sends the digits as soon as the call is answered. A comma waits 2 seconds (since 5.0.13), for a menu that
  speaks before it listens: `--dtmf ",42#"`.
- `--ladder` shows who sent what and when, and `--trace` the messages. A person at a terminal reads them in the
  ladder with the arrow keys. Start there when a call fails.
- `send` sends a file exactly as written, for malformed or unusual messages. It fills in `{{branch}}`, `{{tag}}`,
  `{{call_id}}`, `{{local}}`, `{{local_ip}}`, `{{transport}}`, `{{length}}` and each `--var name=value`. `--auth`
  answers one 401 or 407.
- `run --json` and `send --json` print a line of JSON for each message and each result. A message has `at`, `sent`,
  `local`, `remote` and `text`; the addresses came in 5.0.11.
- `sipx bench` is a full-screen editor for a person at a terminal, with the folders `scenarios/`, `requests/`,
  `templates/` and `envs/`. In a script or an agent session, use `sipx run` and `sipx send`.
- With `SIPX_PASSWORD` set, every command needs `--aor` or `--user`. Without it, `register` and `answer --aor` ask
  for the password.
- `answer --aor` registers first. To be called directly, with no server, leave `--aor` out:
  `sipx answer --port 5070`, then `sipx call sip:test@127.0.0.1:5070` from another terminal.
- In plain output `call` hangs up after 10 seconds, or after `--duration`. `answer` and `watch` run until Ctrl-C: in
  a script, wrap them in `timeout`.

### Scenarios

For tests against a real server, write scenarios and run them with `sipx run`. With pytest and no server, use the
test above.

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

- `env.ivr` comes from `ivr = "sip:700@pbx.example"` in `envs/lab.toml` (`--env lab`) or from `--var`. Values are
  text. `aor`, `user`, `proxy`, `transport`, `tls_ca`, `tls_cert` and `tls_key` in that file set up `ua`. Never put
  the password there: it comes from `SIPX_PASSWORD`.
- `ua` is new for each scenario and is not registered: use `async with ua.register():` when the test needs it.
- A failure shows the line, the values it compared and the path of its messages in `runs/`. Exit code 1 when any
  fails.

## When it fails

| What you see                     | Look at                                                               |
| -------------------------------- | --------------------------------------------------------------------- |
| `401` or `407` in the end        | password, or an auth username other than the user of `aor`            |
| `403` or `404`                   | the account or the dialled number at the server                       |
| `488`                            | no codec in common: the server must allow PCMU or PCMA                |
| `SipTimeoutError`                | address, port, transport or firewall; try `sipx options`              |
| `certificate of X refused`       | the host in the URI is not in the certificate, or `tls_ca` is missing |
| connected, no audio              | `rtp.sent_packets`, `rtp.stats.received`, NAT and the server's media  |
| `sips:` needs the tls transport  | `transport="tls"`                                                     |

## Before you finish

- Does every call have a time limit, and a path for refused and not answered?
- Is there a test with two agents on `127.0.0.1`?
- Is the password out of the source, the command line and the logs?
- Calls to a real number or trunk can cost money and ring someone: did the user ask for that call?
