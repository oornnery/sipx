# From 4.0.0 to 5.0.0

5.0.0 is a rebuild: nothing from the 4.0.0 API carries over unchanged. It needs
Python 3.14 and has no runtime dependency.

- One package, `sipx`, async only. There is no blocking API.
- `AsyncClient` is now `AsyncUserAgent`, client and server on one socket.
- The user agent keeps the dialogs, transactions, retransmissions, SDP and ACKs.
- `sipx.sip`, `sipx.protocol`, `sipx.sdp`, `sipx.media` and `sipx.models` are
  gone. The protocol layer is `sipx.core`, sockets are `sipx.transport`, media
  is `sipx.rtp`.

## Names

| 4.0.0                                  | 5.0.0                                             |
| -------------------------------------- | ------------------------------------------------- |
| `AsyncClient`                          | `AsyncUserAgent`                                  |
| `ClientConfig`, `Settings(...)`        | keyword arguments of `AsyncUserAgent`             |
| `AuthDigest`, `AuthFlow`               | `auth=("user", password)` or `AuthDigest`         |
| `transport="udp"`, `"tcp"`, `"tls"`    | `transport="udp"` or `"tcp"`                      |
| `local_host`, `local_port`             | `local_address=(host, port)`                      |
| `RtpAudioSession`                      | `sipx.rtp.RtpSession`                             |
| `SipRequest`, `SipResponse`            | `Request`, `Response`                             |
| `SipUri`                               | `URI`                                             |
| `SipAuthError`, `SipDialogError`       | `AuthError`, `DialogError`                        |
| `SipParseError`, `SipTransactionError` | `ParseError`, `TransactionError`                  |

## Common operations

In 5.0.0, `ua` is an `AsyncUserAgent` inside its `async with` block.

| Operation       | 4.0.0                                   | 5.0.0                                              |
| --------------- | --------------------------------------- | -------------------------------------------------- |
| Create          | `AsyncClient(auth=AuthDigest(...))`     | `AsyncUserAgent("sip:a@host", auth=(user, pw))`    |
| Register        | `client.register(registrar)`            | `async with ua.register() as registration:`        |
| Unregister      | `register()` with `Expires: 0`          | leave the block, or `await registration.close()`   |
| Call            | `client.invite(uri, body=sdp)`          | `async with ua.call(uri, rtp) as call:`            |
| Hang up         | `client.bye(...)`                       | `await call.bye()`, or leave the block             |
| Incoming call   | `@client.on_invite`, `handle_request()` | `@ua.on_call`, then `call.answer(rtp)`             |
| Other requests  | `@client.on_message` and the like       | `@ua.on("MESSAGE")`                                |
| OPTIONS         | `client.options(uri)`                   | `await ua.options(uri)`                            |
| MESSAGE         | `client.message(uri, text)`             | `await ua.message(uri, text)`                      |
| SUBSCRIBE       | `client.subscribe(uri, event=...)`      | `async with ua.subscribe(uri, "presence") as sub:` |
| DTMF            | INFO built by hand                      | `rtp.send_dtmf(d)`, or `call.send_dtmf(d)`         |
| Hooks           | `event_hooks={"request": [...]}`        | the same; see `HookEvent` for the events           |
| Default headers | `Settings(headers={"X-A": "b"})`        | `AsyncUserAgent(headers=(("X-A", "b"),))`          |
| Failed request  | check `response.status_code`            | the same; a failed `call()` raises `StatusError`   |

## Removed

- TLS and `sips:` (a `TransportError`), DNS SRV.
- The bundled apps (CLI workspace package, FastAPI, harness, Asterisk, LLM,
  softphone, STT, TTS). The `sipx` command is now part of the package; see the
  [README](../README.md#command-line).
- `sipx.examples`; the examples are scripts in `examples/`.
- PyAudio helpers and barge-in types; `examples/soundcard.py` shows a
  microphone and speaker.
- The `*Summary` helpers and the message builder functions
  (`create_invite_request` and friends).
