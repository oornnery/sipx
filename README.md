# sipx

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
SDP offer/answer; RTP with G.711, RTCP, DTMF (RFC 4733 and INFO); UDP and TCP;
OPTIONS, MESSAGE, INFO; hold and resume; PRACK; session timers;
SUBSCRIBE/NOTIFY, presence, BLF, PUBLISH; REFER and Replaces; identity headers;
`rport` and keep-alive; a redacted SIP trace and a call report.

Not in this version: TLS, WebSocket, ICE/STUN/TURN, SRTP, DNS NAPTR/SRV, MWI,
GRUU and outbound, Opus, a blocking API.

The RFC by RFC list is in [`.spec/rfc-compliance.md`](.spec/rfc-compliance.md).

## Use

The snippets run inside `async with AsyncUserAgent(...) as ua:`.

```python
AsyncUserAgent("sip:1001@pbx.example", auth=("1001", password))
```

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
sipx call uri [--dtmf DIGITS] [--duration 10]
```

All take `--aor`, `--user`, `--proxy`, `--transport udp|tcp` and `--trace`. The
password comes from `SIPX_PASSWORD`; `register` and `--user` ask for it when
that is unset.

More in [`examples/`](examples/): each script says how to run it.

## Layout

| Path                  | What                                                 |
| --------------------- | ---------------------------------------------------- |
| `src/sipx/`           | the user agent: registrations, calls, subscriptions  |
| `src/sipx/core/`      | sans-I/O protocol: messages, SDP, dialogs, auth, RTP |
| `src/sipx/transport/` | UDP and TCP                                          |
| `src/sipx/rtp.py`     | `RtpSession`                                         |
| `src/sipx/cli.py`     | the `sipx` command                                   |

`import sipx` gives the public API.

## Development

```bash
uv sync --all-groups
uv run task check
```

- [Interop lab](docs/interop.md): Asterisk and SIPp.
- [Migrating from 4.0.0](docs/migration.md)
- [Changelog](CHANGELOG.md)
