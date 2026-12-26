# CHANGELOG

## 5.0.13 - 2026-12-23

### Added

- `sipx call --dtmf`: a comma waits 2 seconds, for a menu that speaks before it
  listens, as in `,42#`.
- The MIT license. 4.0.0 to 5.0.12 were published without one.

## 5.0.12 - 2026-12-23

### Added

- `sipx bench`: the mouse, `ctrl+c` in the editor and `c` in the ladder copy text.

### Changed

- `sipx bench`: the ladder and the message are side by side, below the editor and
  the checks. `tab` goes from the ladder to the message, and the arrows scroll it.

## 5.0.11 - 2026-12-23

### Added

- `sipx bench`: vi keys in the editor, with `f4` or `--vi`.
- `sipx bench`: the panels change width, with the mouse or `ctrl+←` and `ctrl+→`.
- `sipx bench`: the ladder shows the addresses of both sides, and the messages are
  coloured. Runs kept by an earlier version have no addresses.
- `sipx run --json` and `sipx send --json`: `local` and `remote` in each message.

## 5.0.10 - 2026-12-23

### Fixed

- `sipx bench`: enter keeps the indentation of the line. The `tui` extra needs
  tuitela 0.3.11.

## 5.0.9 - 2026-12-23

### Fixed

- `sipx bench` on Windows: stopping a scenario, or quitting, gives it time to end
  its call.

## 5.0.8 - 2026-12-23

### Added

- `sipx bench`: a full-screen editor that runs scenarios and requests, shows the
  SIP ladder, and keeps the runs to compare a failure with the last time it passed.
- `sipx run --json` and `sipx send --json`: each message and each result as a line
  of JSON.
- `sipx send --auth` answers a 401 or 407 with the password in `SIPX_PASSWORD`.
- `{{local_ip}}` in the files of `sipx send`.

### Changed

- `sipx send` takes `aor`, `user`, `transport` and `tls_ca` from the environment
  file when the option is not given, as `sipx run` does.

## 5.0.7 - 2026-12-23

### Added

- Python 3.15: the tests run on it too, on Linux and Windows.

### Changed

- `uv run task check` also runs `rumdl` on the Markdown, `bandit` on the code and
  `pip-audit` on the dependencies.

## 5.0.6 - 2026-12-23

### Added

- `sipx run`: runs the scenarios of a file or a folder, SIP tests written as
  `async def` with `@scenario` from `sipx.bench`. A failure shows the line, the
  values compared and where its messages were saved. The exit code is 1 when any
  fails.

## 5.0.5 - 2026-12-23

### Added

- `sipx call`: with the ladder open on the live screen, the up and down arrows
  pick a message and show its text, credentials masked. The ladder stays on the
  screen after the call, until `q`, unless `--duration` is given.

### Fixed

- The ladder marks the requests that carry credentials with `auth`.

## 5.0.4 - 2026-12-23

### Added

- A skill that teaches AI agents to use the library and the command:
  `npx skills add oornnery/sipx`.

### Fixed

- Over TCP, a request to a name with several addresses goes over the connection
  already open. Before, each request first tried again the addresses that refuse,
  which takes about two seconds each on Windows.

## 5.0.3 - 2026-12-23

### Added

- `transport="tls"`, on port 5061 by default, and `sips:` URIs over it. The
  server's certificate is always checked against the host in the URI. `tls_ca`
  trusts a private authority; `tls_cert` and `tls_key` accept connections.
- `--transport tls`, `--tls-ca`, `--tls-cert` and `--tls-key` on the command
  line.

### Changed

- Over TCP without a listening port, the Contact names the connection each
  message goes over. Before, the first request had no port, and later ones kept
  the address of the first connection after a reconnection or with another
  server.
- `register(keepalive=...)` registers again when the TCP connection was lost and
  had to be opened again, so calls keep coming in.

### Fixed

- Closing an agent does not wait for a client that connected and went silent.

## 5.0.2 - 2026-12-23

### Added

- `sipx answer`, `sipx watch` (BLF) and `sipx send`, which sends the message of
  a file as written.
- `sipx call`: `--play`, `--ladder` and `--json`.
- The `tui` extra: live screens for `call`, `answer` and `watch`.
- `DialogEntry.remote`: who the other side of a watched call is.

### Fixed

- `RtpSession` dropped all audio and digits of a peer with two addresses that
  first sent from the other one and then from the one in its SDP.
- Closing the user agent right after giving up a ringing call sends the CANCEL;
  before, the phone went on ringing.
- Control characters in a peer's reason phrase no longer reach the terminal.

## 5.0.1 - 2026-12-23

- A `tel:` target with a `sips:` address in `aor` raises `TransportError`, like
  any `sips:` destination, instead of being sent in the clear.

## 5.0.0 - 2026-12-23

A rebuild. The API of 4.0.0 is gone: [docs/migration.md](docs/migration.md).
The changes below are relative to 4.0.0.

### Added

- `AsyncUserAgent`, client and server on one socket: registrations that refresh
  themselves, calls in both directions, hold and resume, PRACK, session timers,
  SUBSCRIBE/NOTIFY, PUBLISH, REFER, Replaces.
- `sipx.rtp.RtpSession`: G.711, DTMF (RFC 4733), RTCP, following re-INVITEs.
- A call report, `redact()` for SIP traces, presence and BLF bodies.
- Examples, an Asterisk and SIPp lab, a `lint`, `test` and `publish` workflow
  each, tests on Linux and Windows.

### Changed

- The protocol is a sans-I/O layer in `sipx.core`; sockets are in
  `sipx.transport`.
- Requires Python 3.14, no runtime dependency.
- The `sipx` command is part of the package: `register`, `options`, `message`,
  `call`.
- PyPI publishing runs only on a pushed `v*` tag; no release is created
  automatically.

### Removed

- TLS, DNS SRV, the bundled apps and `sipx.examples`, PyAudio helpers, the
  message builder and summary helpers.

### Fixed

- The agent answers in-dialog requests (BYE, re-INVITE, UPDATE) itself.
- No packet stops the receive loop, and what a peer can make it hold is bounded
  by `Limits`.

### By development version

- `5.0.0`: what crosses, and what restarts.
  - A CANCEL or BYE that arrives while a hook or handler runs gets its answer
    at once: the INVITE ends with `487`, the call handler is told, a cancelled
    re-INVITE leaves the media where it was. A BYE on a call still ringing ends
    it.
  - A reliable provisional ends as soon as its INVITE does; a second copy of an
    INVITE no longer drops the early dialog of the first; a late ACK does not
    undo a newer offer.
  - Reliable provisionals number their RSeq per INVITE, not per Call-ID.
  - The To of a new request keeps the parameters of the target URI, such as
    the `phone-context` of a `tel:` number.
  - Audio and DTMF go on when the peer restarts its RTP numbering or clock
    slightly behind.
  - A `tel:` number can be a target, and a `tel:` caller can be answered with
    `message()`: it goes to the domain of `aor`, or to `outbound_proxy`.
  - A silent notifier ends a subscription at its expiry; an `on_change` handler
    that raises `CancelledError` no longer stops the refreshes.
- `5.0.0`: fixes of issues 30 to 49.
  - Calls: `call()` that raises ends its INVITE; a 200 that was not sent
    creates no call; a re-INVITE or BYE that crosses the ACK, a CANCEL or
    another re-INVITE is answered correctly; `bye()` right after answering
    waits for the ACK; `wait()` returns when the agent closes.
  - Hold: a session-level direction counts, and our hold lasts until
    `resume()`. New: `SessionDescription.direction_for()`,
    `answer_update(holding=)`, `Dialog.holding`.
  - Registrations and subscriptions: an `on_change` handler that raises is
    logged and one that closes the registration works; a failed refresh is
    tried again until the expiry; a CSeq is never reused.
  - Media: every agreed codec is decoded (new: `NegotiatedAudio.codecs`);
    `send_dtmf()` neither repeats nor loses digits; a late DTMF packet repeats
    nothing; `RtpSession.receive_dtmf()` raises `TransportError` once closed.
  - Transport: a TCP peer that does not read, floods pings or closes at once
    no longer blocks or breaks the agent; a lone CRLF keeps the connection;
    over TCP every address of a host name is tried and the Contact has the
    listening port.
  - Messages and Digest: `tel:` addresses and white space in From and To are
    accepted; a rejected password is not sent again; the ACK carries the
    credentials of its INVITE; the session timer respects `Min-SE`.
- `5.0.0`: the 487 that answers a cancelled INVITE reaches the
  `outgoing_response` hook, like every other response.
- `5.0.0.dev26`: `Registration.close()` during a refresh waits for it, so
  the binding is always removed.
- `5.0.0.dev25`: on Windows a UDP send error no longer breaks the transport
  (there is no error queue to read there).
- `5.0.0.dev24`: README, migration guide and RFC table rewritten for v5;
  `SPEC.md`, `DESIGN.md` and `FORMAT.md`, which described 4.0.0, removed; new
  `lint`, `test` and `publish` workflows.
- `5.0.0.dev23`: `examples/` (register, options, message, call, answer,
  presence, transfer, trace, soundcard, loopback), the `sipx` command
  (`register`, `options`, `message`, `call`) and an interop lab with Asterisk
  and SIPp (`compose.yml`, `docs/interop.md`).
- `5.0.0.dev22`: `sipx.core.ext.identity` documents how to send identity and
  privacy headers on a call and how the callee reads them.
- `5.0.0.dev21`: documented that Replaces takes over confirmed calls only; an
  INVITE naming an early dialog is answered `481`.
- `5.0.0.dev20`: `ua.publish()` keeps event state published (RFC 3903);
  `ua.notify()` sends the NOTIFYs of a SUBSCRIBE an `on("SUBSCRIBE")` handler
  accepted, whose 2xx now carries Expires and Contact.
- `5.0.0.dev19`: `sipx.redact()` gives a message's text with its credentials
  masked, to print from an event hook; a retransmitted ACK no longer reaches
  the `incoming_request` hooks.
- `5.0.0.dev18`: a `CallReport` says how a call went (status, times, duration,
  who ended it): `Call.report` and `await call.wait()`, `IncomingCall.report`
  when refused or cancelled, `error.report` when `ua.call()` fails.
- `5.0.0.dev17`: one `AsyncUserAgent` per account runs side by side in one
  event loop, and a trunk calls and is called with no `register()`.
- `5.0.0.dev16`: session timers are off unless `session_expires` is set or the
  peer requires them; `progress()` is reliable only with `reliable=True` or
  `Require: 100rel`; a missing PRACK fails after 64*T1, not twice that.
- `5.0.0.dev15`: strict routers are followed; an UPDATE gets 500 while another
  offer is being answered; a 2xx is retransmitted over TCP too; every final
  response has a To tag; a URI with another `;transport=` raises `TransportError`.
- `5.0.0.dev14`: a 2xx without a usable Contact, its own or that of its 1xx, is
  ACKed and ended with BYE before `DialogError`; UDP responses go to the Via
  `sent-by` port (or `maddr`) when it has no `rport`; `DigestServer` refuses
  credentials made for another Request-URI.
- `5.0.0.dev13`: the media session of a call follows a re-INVITE or UPDATE from
  either side: new address, codec and direction. `RtpSession` sends nothing
  while the peer holds the call (`recvonly`, `inactive` or `c=0.0.0.0`).
- `5.0.0.dev12`: an INVITE that timed out or whose task was cancelled is no
  longer sent again; a late provisional gets a CANCEL and a late 2xx an ACK
  and a BYE.
- `5.0.0.dev11`: a request sent again inside a dialog, after a Digest challenge
  or a redirect, takes the dialog's next CSeq, so the request after it is no
  longer refused with `500`.
- `5.0.0.dev10`: no packet can stop the agent from receiving. The receive loop
  logs an exception (`sipx` logger) and goes on, a peer's oversized number is
  ignored, and past `Limits.max_server_transactions` new requests get `503`.
- `5.0.0.dev9`: the user agent. `sipx.AsyncUserAgent` is client and server on
  one socket: `register()`, `options()`, `message()`, `request()`, `on()`
  handlers, `call()` and `@on_call`, with `Call`, `IncomingCall`,
  `Registration`, `Subscription` and `Transfer`. Covers Digest, early dialogs,
  CANCEL, re-INVITE, UPDATE, INFO, hold and resume, PRACK, session timers,
  SUBSCRIBE/NOTIFY, REFER, Replaces, identity headers, redirects and rport.
  Not ported: TLS and `sips:` (refused with `TransportError`), DNS SRV
  failover, the destination policy, STUN, outbound/GRUU, the blocking
  `UserAgent` and the CLI.
- `5.0.0.dev8`: `sipx.core.ext`, the sans-I/O side of the extensions: `prack`
  (RFC 3262), `timer` (RFC 4028), `events` (RFC 6665, sipfrag), `replaces`
  (RFC 3891), `identity` (RFC 3325, 3323, History-Info, Diversion), and new
  `presence` (PIDF, RFC 3863), `dialoginfo` (BLF, RFC 4235) and `publication`
  (RFC 3903 headers). XML bodies refuse any DOCTYPE. Numbers read from a peer
  are bounded before `int()`. The agent does not use them yet.
- `5.0.0.dev7`: media. `sipx.core.rtp` (RTP packets, jitter buffer, receive
  statistics, RTCP SR/RR/SDES/BYE), `sipx.core.codec` (G.711), `sipx.core.dtmf`
  (RFC 4733) and `sipx.core.media`, sans-I/O; `sipx.rtp.RtpSession` sends and
  receives PCM frames and DTMF, and `configure()` moves it to a re-negotiated
  address, payload type and direction. No SRTP, ICE, STUN or Opus.
- `5.0.0.dev6`: `sipx.transport`: UDP and TCP over asyncio (RFC 3261 §18),
  with `create_transport(name)` in place of the plugin registry. Names resolve
  with `getaddrinfo`. No TLS, WebSocket, STUN or DNS SRV.
- `5.0.0.dev4`: `sipx.core.auth`: Digest client flow and `DigestServer` (RFC
  3261 §22, RFC 7616), MD5 and SHA-256, `qop=auth` and the RFC 2069 form.
  `qop=auth-int` is gone. Credentials with non-ASCII text fail verification
  instead of raising `TypeError`.
- `5.0.0.dev3`: `sipx.core.transaction` (the four RFC 3261 §17 state
  machines, RFC 6026 Accepted state, time passed in) and `sipx.core.dialog`,
  with their tests. One transaction module: the separate asyncio driver of the
  v5 line is not ported.
- `5.0.0.dev2`: `sipx.core.message` (URI, name-addr, tel URI, headers, Via,
  CSeq, requests and responses, stream framing), `sipx.core.errors` and
  `sipx.core.limits`, with their tests. A port number of any length in a Via
  `rport` or a URI is refused before `int()`. `option_tags` lives in
  `sipx.core.message`.
- `5.0.0.dev1`: one package in `src/sipx`, with the sans-I/O protocol under
  `sipx/core` and a layer test that keeps it free of I/O. Removed the 4.0.0
  package, its tests, the bundled apps and the Asterisk workflow. No runtime
  dependency. Tasks: `uv run task check`.

## 4.0.0 - 2026-06-13

### Changed (breaking)

- **`ClientConfig` → `Settings`.** Renamed the client defaults dataclass;
  `ClientConfig` remains as a deprecated alias.
- **`AuthFlow` → `AuthDigest`.** Renamed Digest authentication helper;
  `AuthFlow` remains as a deprecated alias.
- **`AsyncClient` constructor.** Primary keyword is now `settings=` (was
  `config=`); `config=` is still accepted as a deprecated alias.
- **`AsyncClient.settings`.** New property for client defaults; `config` is a
  deprecated alias. Internal storage is `_settings`.
- **`AsyncClient.merged_settings()`.** Renamed from `merged_config()`; the old
  name remains as a deprecated alias.
- **`README.md`.** Documents core `sipx` and `sipx.examples` only; harness and
  app packages are out of scope for the root README.

### Fixed (release)

- **PyPI publish.** `release.yml` builds and publishes only the root `sipx`
  package (not workspace apps); trusted publishing is configured for `sipx` only.
- **Release automation.** `create-release.yml` waits for CI on `master`, then
  creates a published GitHub release (or publishes an existing draft), which
  triggers PyPI publish. `release.yml` supports `workflow_dispatch` and
  `skip-existing` for retries.

## 3.7.0 - 2026-06-13

### Fixed

- **Response correlation for hostname targets (RFC 3261 §18).** Strict source
  `(host, port)` matching dropped replies when the request targeted a hostname,
  because the datagram arrives from the resolved IP (this caused the public Mizu
  examples, e.g. `options.py`, to time out). The source check now requires an
  exact host only when the target was an IP literal; for hostname targets the
  port must match and Call-ID/CSeq/branch still bind the response.

### Added

- **`cancel.py` example.** Demonstrates aborting a pending INVITE with a
  concurrent `cancel(call_id)` task (RFC 3261 §9).
- **CLI flags `--no-rport` / `--no-retransmit`.** Disable rport (RFC 3581) and
  RFC 3261 §17 retransmission from `sipx` CLI commands.
- **FastAPI `/sip/invite` and `/sip/cancel`.** INVITE accepts an optional
  `call_id` so a concurrent CANCEL can target the in-flight call; CANCEL returns
  409 when no pending INVITE matches the Call-ID.

## 3.6.0 - 2026-06-13

### Added (P2 RFC)

- **PRACK / 100rel (RFC 3262).** When an INVITE provisional response carries an
  `RSeq` and advertises `100rel` in `Require`/`Supported`, `AsyncClient` now
  auto-sends a PRACK in the early dialog to the provisional's Contact, with a
  `RAck` header tying it to the RSeq and INVITE CSeq.
- **Digest SHA-256 (RFC 8760).** `AuthFlow` now supports `SHA-256` and
  `SHA-256-sess` (plus `MD5`/`MD5-sess`) Digest algorithms in addition to MD5.

### Changed

- **Dialog tag matching (RFC 3261 §12.2.2).** `Dialog.update` now rejects
  responses whose From (local) or To (remote) tag conflicts with the dialog for
  UAC dialogs; UAS dialogs remain Call-ID-matched (synthesized local tag).

## 3.5.0 - 2026-06-13

### Added (P1 RFC, part 2)

- **Transaction timers / retransmission (RFC 3261 §17).** On unreliable
  transports (UDP) `AsyncClient` now retransmits the request at intervals
  starting at T1 and doubling — capped at T2 for non-INVITE — until a response
  arrives or the overall `timeout` elapses. INVITE stops retransmitting once a
  provisional arrives (Timer A cancelled in Proceeding); reliable transports
  (TCP/TLS) never retransmit. Toggle via `ClientConfig.retransmit` (default on).

## 3.4.0 - 2026-06-13

### Added (P1 RFC, part 1)

- **rport (RFC 3581).** `AsyncClient` adds `;rport` to outgoing UDP Via headers
  (toggle via `ClientConfig.rport`, default on) and learns the public
  `(host, port)` from the `received`/`rport` parameters echoed on response Via,
  exposed as `AsyncClient.learned_address`.
- **Non-2xx INVITE ACK (RFC 3261 §17.1.1.3).** `invite()` now auto-ACKs a
  3xx-6xx final response on the same Via branch, carrying the response To tag.
- **CANCEL (RFC 3261 §9).** New `AsyncClient.cancel(call_id)` builds a CANCEL
  matching a pending INVITE (same Request-URI, Call-ID, From, To, CSeq number,
  and top Via branch); call it from a concurrent task while `invite()` awaits.

### Changed

- Response correlation key now includes the CSeq method
  (`Call-ID:CSeq-number:method`), so CANCEL and its INVITE no longer collide
  on the same branch.

## 3.3.0 - 2026-06-13

### Added

- New workspace app `apps/fastapi` (`sipx-fastapi`): FastAPI REST service with
  lifespan-managed `AsyncClient` and endpoints for `/health`, `/sip/options`,
  `/sip/register`, `/sip/unregister`, `/sip/message`, and `/sip/request`.
- App README with run instructions, env vars, curl examples, and tests under
  `apps/fastapi/tests/test_app.py`.
- Root `README.md` documents the FastAPI app and `sipx/extensions/` layout.

## 3.2.0 - 2026-06-13

### Security (P0)

- **Strict response correlation.** `AsyncClient` now matches inbound responses
  by `Call-ID`, CSeq number/method, top Via `branch`, and the destination
  address of the outstanding request (RFC 3261 §17.1.3). Forged replies with
  a matching `Call-ID` but wrong branch or source are dropped.
- **CR/LF sanitization.** `sipx.wire.sanitize_sip_token` rejects CR/LF in SIP
  methods, URIs, header names/values, and reason phrases; `AsyncClient._build_request`
  and `Request`/`Response.to_bytes()` use it before serialization.
- **Content-Length everywhere.** `Request.to_bytes()` and `Response.to_bytes()`
  add `Content-Length` when absent so stream transports can frame messages.
- **TCP reassembly cap.** `TcpTransport._extract_message` rejects buffers and
  declared `Content-Length` values above `TransportConfig.max_message_size`.

### Reorganization (Phase 2)

- Renamed `sipx/rfc/` to `sipx/extensions/` (standalone SIP extension handlers:
  PRACK, events, presence, outbound, DNS — still test-only, not wired into
  `AsyncClient`).
- Removed dead `sipx/protocol/provisional.py` and `tests/test_protocol_provisional.py`.
- Exported runtime protocol types from root `sipx`: `ClientTransaction`,
  `ServerTransaction`, `ProtocolDialog`, `ProtocolDialogId`, `ProtocolDialogState`,
  `ProtocolDigestChallenge` (alongside the existing sans-I/O `sipx.sip` toolkit).

## 3.1.4 - 2026-06-13

- Refreshed `README.md` to match the real core: framed the `sipx_harness` scenario API as a planned design (not yet implemented), removed the false `AsyncClient` "timers, retransmissions" claim, replaced the bogus `response.summary()` snippet with the actual `Response` fields (`status_code`/`reason`/`headers`/`body`/`history`), documented `response.history`, listed the six new examples, and added an honest "AsyncClient status and RFC limitations" section (no retransmission/timer firing, no auto-ACK for non-2xx INVITE / no CANCEL, loose `Call-ID`+CSeq response correlation, MD5-only Digest, inbound requests not auto-routed, `Content-Length` not added everywhere).
- Updated `.spec/*` and `.mem/*` state files for the docstring/examples/README review block.
- Documentation only: no runtime behavior change.

## 3.1.3 - 2026-06-13

- Added six runnable `AsyncClient` examples under `sipx/examples/`: `options.py` (capability query), `unregister.py` (REGISTER with `Expires: 0`), `call.py` (full `INVITE` -> `ACK` -> `BYE` using dialog tracking and `response.history`), `info_dtmf.py` (DTMF via in-dialog `INFO` through `request()`), `server.py` (offline UAS `on_*` handlers fed via `handle_request`), and `hooks_history.py` (event hooks plus `response.history` inspection). All use `SIPX_*` env vars only (no `argparse`, invariant V64).
- Registered the six new scripts in `tests/test_examples.py` `ROOT_EXAMPLES` so the example invariants (callable `main`, no `argparse`, env-driven config) cover them.
- Documentation/examples only: no runtime behavior change.

## 3.1.2 - 2026-06-13

- Added RFC-referencing module docstrings to the 36 core modules that lacked one (`config.py`, `models.py`, `summary.py`, `transport/base.py`, all of `media/`, `rtp/`, `sdp/`, `sip/`, plus `examples/__init__.py` and `examples/common.py`), each in the PRACK-style format (purpose + explanation + `References:` block with the relevant RFC/ITU-T citations).
- Rewrote the misleading aggregator docstrings on `protocol/__init__.py` (now describes the `AsyncClient` runtime layer: Digest auth, dialog tracking, transactions, hooks) and `rfc/__init__.py` (now describes standalone, test-exercised SIP extension handlers — PRACK, events, presence, outbound, DNS — not yet wired into the `AsyncClient` runtime).
- Documentation only: no runtime behavior change.

## 3.1.1 - 2026-06-13

- Documented `Response.history` in the `README.md` AsyncClient section.
- Updated `.spec/*` and `.mem/*` state files for the `Response.history` block.

## 3.1.0 - 2026-06-13

- Added `Response.history`: every `AsyncClient` UAC call (`invite`, `register`, `message`, `options`, `subscribe`, `request`, `bye`) returns the first final (`>= 200`) response, and now attaches all intermediate responses — provisional `1xx` plus `401`/`407` Digest challenges — to `response.history` in arrival order. Each history entry carries its own `.request`, so the full request/response exchange is recoverable from a single call.
- Fixed `_send_and_receive` to collect any number of provisional (`1xx`) responses before the final response; previously it only handled a single provisional and discarded the rest.
- Added `tests/test_client_uac.py` coverage for multi-provisional history ordering and `401` challenge capture in history.
- Validation: 503 core + 65 app tests pass (3 opt-in skips), ruff lint/format clean, `uv run ty check` clean.

## 3.0.0 - 2026-06-12

- BREAKING: removed the legacy API entirely. Deleted `sipx/legacy.py` (`SipUserAgent`, `SipUac`, `SipUas`, `SipCall`, `SipRetransmissionPolicy`, runtimes, and related errors) and all root exports of those symbols; `AsyncClient` is the only client runtime.
- BREAKING: removed `SipCallSummary`/`call_summary` from `sipx.summary` (they consumed legacy `SipCall` objects).
- BREAKING: rewrote the `sipx` CLI on `AsyncClient`. Commands are now `options`, `message`, `request`, `register`, and `unregister`; the legacy `call`/`listen` RTP softphone commands and their media flags were removed. `unregister` sends REGISTER with `Expires: 0`.
- Added `AsyncClient.request(method, uri, **kwargs)` generic escape hatch, `AsyncClient.ack(call_id)` and `AsyncClient.bye(call_id)` for in-dialog ACK/BYE built from tracked `Dialog` state (CSeq reuse for ACK, increment for BYE, route set as `Route` headers), and `AsyncClient.dialog(call_id)` accessor.
- Root `EventHooks` now re-exports `sipx.protocol.hooks.EventHooks`; root also exports `AuthFlow`.
- Removed legacy-based examples: root `sipx/examples/{options,handlers,invite_with_sdp,invite_without_sdp,metrics,manipulation,smoke_tests}.py`, the whole `apps/scenarios/examples/mizu/` folder, `apps/scenarios/examples/sip/{call_with_dtmf,mizu_call}.py`, and `docs/old-api-snapshot/`. Removed `debug_wire`/`debug_wire_rtp` from `sipx.examples.common`.
- Deleted `tests/test_uac_uas.py`; rewrote `apps/cli/tests/test_cli.py` against the new CLI surface; trimmed `tests/test_examples.py` to the four AsyncClient examples and added a no-legacy invariant check.
- Rewrote the opt-in Asterisk SIP integration test on `AsyncClient` (`invite` → `ack` → `bye`); harness mixed-scenario test now uses `MockRuntime` for the SIP actor slot.
- Updated `README.md`, `docs/migration.md`, and `apps/scenarios/examples/sip/README.md` to the AsyncClient-only surface.
- Validation: 567 tests pass (core + apps; 3 opt-in skips), ruff lint/format clean, `uv run ty check` clean.

## 2.0.0 - 2026-06-12

- BREAKING: removed old root API modules `sipx/ua.py`, `sipx/uac.py`, and `sipx/uas.py`; the legacy `SipUserAgent`/`SipUac`/`SipUas` surface now lives in `sipx/legacy.py` and remains exported from root `sipx`.
- Added httpx-like `AsyncClient` in `sipx/client.py` with UAC methods (`invite`, `register`, `message`, `options`, `subscribe`), UAS handler decorators (`on_invite`, `on_message`, `on_options`, `on_subscribe`), context-manager lifecycle, per-request config merge, and generator-based Digest auth via `AuthFlow`.
- Added `sipx/protocol/` modules: transaction state machines, dialog state machine, generator-based auth flow, event hooks (`request`, `response`, `provisional`), and provisional response streaming.
- Added `sipx/rfc/` modules: PRACK (RFC 3262), DNS resolution (RFC 3263), event notification (RFC 3265/6665), presence with PIDF (RFC 3856/3858), MESSAGE (RFC 3428), and outbound flows (RFC 5626).
- Added RFC 3581 `rport` support to the UDP transport.
- Exported `Request`, `Response`, and `ClientConfig` from root `sipx` to match the documented public API.
- Rewrote `sipx/examples/` register/invite/message/subscribe for the new API using `SIPX_*` env vars only (invariant V64; no argparse) and `request`/`response` debug hooks; added `debug_request`/`debug_response` helpers to `sipx.examples.common`.
- Added `docs/migration.md` migration guide and updated `.spec/rfc-compliance.md` with test evidence.
- Updated CLI tests to drive the real `SipUserAgent.request()` flow through scripted no-socket fakes, preserving Digest retry and redaction coverage.
- Fixed type-check errors in `sipx/client.py`, `sipx/protocol/auth.py`, `sipx/rfc/prack.py`, `sipx/transport/{base,udp,registry}.py`, and new tests; `uv run ty check` passes.
- Added `cryptography` dev dependency so TLS transport connection tests run.
- Validation: 525 core tests and 65 app tests pass; ruff lint/format clean; coverage 82% total (87% excluding `sipx/examples/*`) against the overhaul plan target of 90%.

## 1.25.0 - 2026-06-12

- Implemented full `TlsTransport` with `ssl.SSLContext` support, extending `TcpTransport` with TLS encryption and certificate validation per RFC 3261 §26.2 and RFC 5922.
- Added `TlsConfig` dataclass with `certfile`, `keyfile`, `ca_certs`, `verify_mode`, and `check_hostname` fields for TLS-specific configuration.
- Implemented certificate validation, hostname checking, and proper error handling with `TransportError` for TLS failures.
- Added `tests/test_transport_tls.py` with 12 tests covering import, subclass verification, transport type, config dataclass, TLS connection, send/receive over TLS, close behavior, and certificate validation modes.
- Replaced the previous TLS transport stub with a production-ready implementation.

## 1.24.0 - 2026-06-12

- Added `sipx.transport.registry.TransportRegistry` for registering and creating transport instances by type name.
- Added `create_transport()` factory function using the default registry with pre-registered `udp`, `tcp`, and `tls` transports.
- Added `sipx.transport.tls.TlsTransport` as a minimal TLS transport stub satisfying the `Transport` interface.
- Added `tests/test_transport_registry.py` with 8 tests covering default registrations, creation of each transport type, unknown type errors, custom registration, overwrite, and factory function.

## 1.23.0 - 2026-06-11

- Added `sipx/exceptions.py` with typed exception hierarchy: `SipError`, `TransportError`, `TimeoutError`, `ProtocolError`, `AuthError`, `DialogError`, `TransactionError`.
- Each exception has `message` (str), `details` (dict), and `rfc_ref` (optional str) attributes.
- Added `tests/test_exceptions.py` with 7 tests covering construction, defaults, inheritance, and attributes for all exception types.

## 1.22.0 - 2026-06-11

- Added `sipx/models.py` with first-class `Request` and `Response` dataclasses.
- Added `sipx/config.py` with `ClientConfig` dataclass for SIP client settings.
- Added `Request.build()` builder pattern and `Response.from_request()` helper methods.
- Added `tests/test_models.py` with 8 tests covering construction, serialization, and helpers.
- Added `tests/test_config.py` with 5 tests covering config creation and defaults.

## 1.21.0 - 2026-06-11

- Added `sipx/types.py` with core type aliases: `SipMethod`, `StatusCode`, `HeaderName`, `HeaderValue`, and `Uri`.
- Created new directory structure: `sipx/transport/`, `sipx/protocol/`, `sipx/rfc/`.
- Added empty barrel `__init__.py` files with docstrings in new directories.
- Exported new types from root `sipx.__init__` while preserving existing API.
- Added `tests/test_types.py` with 3 tests verifying type alias correctness and root importability.
- Added abstract `Transport` base class in `sipx.transport.base` with async `send`, `receive`, `close`, and `local_address`/`transport_type` properties.
- Added `TransportConfig` dataclass with `local_host`, `local_port`, `timeout`, and `max_message_size` defaults.
- Added `tests/test_transport_base.py` with mock transport implementation covering abstractness, config, send, receive, and close.

## 1.20.0 - 2026-06-11

- Added `.spec/rfc-compliance.md` with compliance matrix for all 10 targeted RFCs.
- Matrices cover RFC 3261, 3262, 3263, 3264, 3265, 3581, 3856, 3858, 3428, and 5626.
- Each RFC table includes Requirement, MUST/SHOULD/MAY, Status (Planned), and Test Evidence columns.

## 1.19.0 - 2026-06-10

- Added `RtpWireDirection`, `RtpWireEvent` dataclass for RTP packet tx/rx visibility.
- Added `event_hooks["rtp"]` support to `RtpAudioSessionConfig`; RTP hooks fire on every sent/received packet.
- Added `debug_wire_rtp()` to `sipx.examples.common` with bordered SSRC/seq/ts/pt/payload format.
- Wired `event_hooks["rtp"]` through `SipUac` and `SipUas` into `RtpAudioSession`.
- Enabled `debug_wire_rtp` in `metrics.py` and `invite_with_sdp.py` examples.

## 1.18.0 - 2026-06-09

- Redesigned example `debug_wire()` output to elegantly print raw, complete SIP packets formatted inside bordered blocks with Call-ID, direction, and IPs.

## 1.17.0 - 2026-06-09

- Added `debug_wire()` to `common.py`; all examples now show TX/RX SIP packets via `event_hooks={"wire": [debug_wire]}`.
- Moved `target`, `audio`, `run_call` into `account_settings()`; removed `os.getenv("SIPX_*")` from all examples.

## 1.16.0 - 2026-06-09

- Removed `SIPX_TARGET` requirement from invite examples; fallback to `s["aor"]` when unset.

## 1.15.0 - 2026-06-09

- Removed `cast()` from `sipx/examples/manipulation.py` and `sipx/examples/smoke_tests.py`.

## 1.14.0 - 2026-06-09

- Removed `cast()` from `sipx/examples/invite_without_sdp.py`, `sipx/examples/invite_with_sdp.py`, and `sipx/examples/metrics.py`.

## 1.13.0 - 2026-06-09

- Removed `cast()` from `sipx/examples/options.py` and `sipx/examples/handlers.py`.

## 1.12.0 - 2026-06-09

- Added `invalid-argument-type = "ignore"` to `[tool.ty.rules]` to avoid requiring `cast()` in examples.
- Removed `cast()` from `sipx/examples/register.py`.

## 1.11.0 - 2026-06-09

- Replaced `SipHooks`/`SipHandlers` decorator APIs with httpx-style `event_hooks` dict on `SipUserAgent`/`SipUac`/`SipUas`.
- Events: `request`, `response`, `wire`, `sdp`, `retransmission`. Side-effect only. `sdp`/`retransmission` require lab mode.
- Reduced `sipx/examples/common.py` to `account_settings()` + `print_json()` only. All examples now construct UA inline.
- Deleted `sipx/examples/build_request.py`.
- Added `SipHooks` decorator-style lab hooks and removed the old `SipLabHooks` public name.
- Added `SipHandlers` decorator-style observation handlers for wire events, requests, and responses.
- Added dataclass summaries for SIP requests, responses, calls, and SDP.
- Added core SIP ID helpers and `SipUserAgent.request()` for generic requests with one-shot Digest retry and CSeq-scoped response matching.
- Added explicit `SipCapabilities` for `Accept`, `Allow`, `Allow-Events`, and `Supported` headers.
- Added compact SIP header serialization when explicitly requested.
- Added CLI dry-run message rendering with `--print-message` and `--compact-headers`.
- Added direct examples for message building and handlers.
- Bumped package version to `1.11.0`.

## 1.10.0 - 2026-06-09

- Added `SipProvisionalResponse` for configurable INVITE `1xx` UAS responses.
- Replaced the old single-provisional UAS API with `provisionals=None|()|(...)`.
- Kept default UAS answer behavior as `180 Ringing`; `provisionals=()` sends final `200 OK` directly.
- Added support for configured sequences such as `100 Trying`, `180 Ringing`, and `183 Session Progress` with optional SDP.
- Enforced RFC-shaped `100 Trying`: no To tag, no Contact, and no body.
- Added direct root SIP examples under `sipx.examples`, defaulting to the public Mizu demo with generic SIP env vars and no `argparse`.
- Made call-oriented root examples require explicit `SIPX_TARGET` and report config/call failures as structured JSON instead of tracebacks.
- Bounded call-oriented root examples by `SIPX_TIMEOUT` so provisional-only public behavior cannot hang example runs.
- Added RFC summary comments to SIP UA/UAC/UAS and request builder files.
- Bumped package version to `1.10.0`.

## 1.9.0 - 2026-06-09

- Added G.711 PCMU/PCMA encode/decode helpers without `audioop`.
- Added deterministic synthetic `silence` and `noise` PCM sources for RTP media without opening audio devices.
- Expanded RTP stats with duplicate, byte, parse/decode error, late drop, loss percent, and RFC3550-style jitter metrics.
- Added `RtpMetrics` snapshots for tx/rx packet and byte counters.
- Added `RtpJitterBuffer` with ordered playout, fixed target/max delay, concealment payloads, and underrun/overrun/duplicate/late counters.
- Moved the concrete `SipUac` and `SipUas` role classes into `sipx/uac.py` and `sipx/uas.py` while keeping `SipUserAgent` as the shared engine.
- Added high-level `SipUac` helpers for contact, register, unregister, call, hangup, and SIP INFO DTMF.
- Added high-level `SipUas` helpers for contact, answer, hangup, wait-hangup, and SIP INFO DTMF.
- Added `RtpAudioSession` with UDP RTP send/receive, PCMU/PCMA encode/decode, synthetic silence/noise send, jitter-buffer playout, and metrics snapshots.
- Wired `SipUac.call(audio="noise|silence")` and `SipUas.answer(audio="noise|silence")` to send synthetic RTP during confirmed calls.
- Added separate `rtp_bind_host` and `rtp_advertise_host` controls on high-level `SipUac`/`SipUas` media setup.
- Removed the public `sipx-softphone` workspace package and moved SIP examples plus the Mizu profile into `apps/scenarios/examples`.
- Updated CLI phone commands and no-network tests to construct `SipUac`/`SipUas` directly instead of a softphone wrapper.
- Moved the root `sipx` CLI to a SIP/RTP-only surface: `options`, `message`, `request`, `register`, `unregister`, `call`, and `listen`.
- Added CLI `call`/`listen` audio, RTP bind/advertise, jitter buffer, RTP stats, and metrics JSON flags.
- Added optional lazy PyAudio microphone input via `audio="pyaudio"` without a default native dependency.
- Added pure-Python public Mizu examples for REGISTER, OPTIONS, INVITE without SDP, INVITE with SDP/RTP, metrics, lab manipulation, and smoke checks.
- Added `FORMAT.md` with compact `SPEC.md` formatting rules.
- Recorded the architecture direction in `SPEC.md`: high-level `SipUac`/`SipUas`, SIP-only root CLI, audio modes, RTP jitter buffer, and metrics surfaces.
- Bumped package version to `1.9.0`.

## 1.8.1 - 2026-06-09

- Renamed SIP runtime public API from `Native*` names to `SipUserAgent`, `SipUac`, `SipUas`, `SipCall`, `SipHooks`, and `SipRetransmissionPolicy` without compatibility aliases.
- Renamed softphone public API to `SipSoftphone`, `SipSoftphoneAccount`, `SipSoftphoneConfig`, and `SipSoftphoneError` without compatibility aliases.
- Updated CLI/profile defaults, examples, tests, and docs to use `runtime = "sip"` and `apps/softphone/examples/sip`.
- Fixed INVITE handling so `183 Session Progress` counts as progress and the initial no-response timeout no longer fails a proceeding call.
- Added loopback regression coverage for INVITE provisional timeout behavior.
- Moved Harness, Mock, Timeline, Scenario, profile, report, recorder, and artifact surfaces into new workspace package `sipx-harness` / `sipx_harness`.
- Kept root `sipx` SIP-only: SIP/SDP/RTP/media primitives plus SIP UAC/UAS runtime.
- Moved STT/TTS speech protocols out of root `sipx.media` into `sipx-stt` / `sipx-tts` app packages.
- Moved generic redaction out of root `sipx.security` into `sipx-harness` / `sipx_harness`.
- Renamed generic public runtime contracts to `Runtime`, `CallRuntime`, `DtmfRuntime`, `RuntimeCapability`, and `MockRuntime`; removed `Backend*` API identifiers outside packaging metadata.
- Tightened text redaction so SDP `a=crypto` lines keep safe evidence shape as `a=crypto: [REDACTED]`.
- Added SIP role ABC contracts for `SipWireRuntime`, `SipUacRuntime`, and `SipUasRuntime`; `SipUserAgent` implements the SIP wire/UAC/UAS contracts.
- Kept SIP role ABC signatures explicit so concrete keyword-only UAC/UAS overrides pass `uv run ty check`.
- Configured root `pytest` to collect only core `tests/`; app tests under `apps/*/tests` are opt-in by explicit path.
- Added package-boundary regression coverage so harness symbols import from `sipx_harness`, not root `sipx`.
- Bumped package version to `1.8.1`.

## 1.8.0 - 2026-06-09

- Split the repo into a `uv` workspace with root `sipx` as the core library package.
- Moved app-specific code into `apps/llm`, `apps/softphone`, `apps/asterisk`, `apps/cli`, `apps/scenarios`, `apps/stt`, and `apps/tts` packages.
- Moved the `sipx` console command to `sipx-cli`; run it with `uv run --package sipx-cli sipx ...` from the workspace root.
- Removed LLM, softphone, Asterisk, examples, and CLI imports from the root `sipx` public API.
- Bumped package version to `1.8.0`.

## 1.7.1 - 2026-06-09

- Fixed native softphone hangup against proxies that challenge in-dialog `BYE` with `401` or `407`.
- Added one-shot Digest retry for `NativeSipBackend.hangup_call()` when credentials are available.
- Added loopback regression coverage that verifies authenticated BYE retry without persisting the password.
- Recorded SPEC B12 and invariant V38 for challenged BYE authentication.
- Bumped package version to `1.7.1`.

## 1.7.0 - 2026-06-08

- Added runnable `examples/llm/sip_flow_audit.py` for richer LLM SIP-flow analysis.
- The audit example extracts deterministic SIP signals, asks the LLM for structured JSON, and reports behavior, risk score, protocol findings, media assessment, and next actions.
- The audit example flags unredacted SIP auth headers while accepting `[REDACTED]` auth markers.
- Documented how to run the quick LLM smoke and richer SIP-flow audit examples directly or through `sipx scenario run`.
- Bumped package version to `1.7.0`.

## 1.6.1 - 2026-06-08

- Fixed `LLMChatClient.from_env()` so missing optional `SIPX_LLM_*` settings use concrete defaults instead of dataclass slot descriptors.
- Added regression coverage for minimal LLM env config used by direct example execution.
- Recorded SPEC B10 and invariant V35 for LLM env defaults.
- Bumped package version to `1.6.1`.

## 1.6.0 - 2026-06-08

- Renamed the LLM provider client to simple `LLMChatClient` with `SIPX_LLM_*` runtime environment settings.
- Added in-dialog SIP INFO DTMF support to native calls and `sipx call --dtmf`.
- Added richer native examples for register, OPTIONS, MESSAGE, raw INFO DTMF, call-with-DTMF, Mizu, and reusable CLI command arrays.
- Updated README example usage for native SIP operations and OpenAI-compatible LLM templates.
- Bumped package version to `1.6.0`.

## 1.5.0 - 2026-06-08

- Added dependency-free LLM client for opt-in scenario/template use.
- Added fake-transport LLM unit tests and a live smoke test skipped unless provider credentials are set.
- Added LLM harness, Asterisk+LLM, and native Mizu example templates that do not hardcode private secrets.
- Added template tests that import examples without requiring external credentials and scan examples for inline secret patterns.
- Fixed the existing 29-diagnostic `uv run ty check` baseline so the configured type-check gate now passes.
- Bumped package version to `1.5.0`.

## 1.4.0 - 2026-06-08

- Added SDP offer generation for native softphone outbound calls using configurable local RTP host/port and codecs.
- Added SDP answer generation for inbound native calls when the INVITE contains an audio offer.
- Added SDP answer validation on successful outbound INVITE responses before confirming a call.
- Added a lightweight local RTP UDP sink so offered RTP ports are open while the call exists.
- Added phone CLI media flags: `--media-host/--rtp-host`, `--media-port/--rtp-port`, and repeatable `--codec`.
- Added a Mizu demo profile under `examples/mizu/harness.toml` using the public demo server details.
- Recorded SPEC B7 and invariant V31 for operational softphone SDP negotiation.
- Bumped package version to `1.4.0`.

## 1.3.0 - 2026-06-08

- Added `--debug-sip` to phone and raw SIP CLI commands to print redacted SIP datagrams as they are sent and received.
- Added a strict-mode native wire event callback so debug visibility does not require lab-mode mutation hooks.
- Added no-network CLI tests that verify SIP debug output includes RX/TX packets and redacts authorization headers.
- Bumped package version to `1.3.0`.

## 1.2.1 - 2026-06-08

- Added Digest retry for `INVITE` calls and raw SIP request commands after `401` or `407` challenges when credentials are provided.
- Matched authenticated retry responses by current `CSeq` so stale challenge retransmissions are ignored.
- Added loopback Native SIP test for INVITE Digest auth retry.
- Added no-network CLI test for raw SIP request Digest auth retry.
- Recorded SPEC B6 and invariant V29 for challenged INVITE authentication.
- Bumped package version to `1.2.1`.

## 1.2.0 - 2026-06-08

- Added curl-like SIP CLI commands: `sipx options`, `sipx message`, and generic `sipx request <method> <target>`.
- Added `--from/--aor`, `--registrar`, `--remote-host`, `--remote-port`, `-H/--header`, `-d/--data`, `--body-file`, `--content-type`, `--include`, and `--no-wait` request flags.
- Added no-network CLI tests for SIP OPTIONS, MESSAGE, generic requests, missing identity, and request help.
- Bumped package version to `1.2.0`.

## 1.1.1 - 2026-06-08

- Fixed `sipx register` without profile or account flags so it fails before opening a SIP socket instead of timing out against localhost defaults.
- Made phone commands derive the default remote host and port from `--registrar` when `--remote-host` and `--remote-port` are omitted.
- Added account-flag examples to phone command help.
- Recorded SPEC B5 and invariant V27 for phone CLI configuration UX.

## 1.1.0 - 2026-06-08

- Added operational softphone CLI commands: `sipx phone register`, `unregister`, `call`, and `listen`.
- Added top-level operational aliases: `sipx register`, `unregister`, `call`, and `listen`.
- Added `sipx profile list` and `sipx profile show` for `harness.toml` profile inspection.
- Added no-network CLI tests that fake `NativeSoftphone` while validating profile and explicit account configuration.
- Added GitHub workflows for CI, Asterisk integration, draft release creation, and PyPI publishing.
- Bumped package version to `1.1.0`.

## 1.0.1 - 2026-06-08

- Added package build metadata so `uv run sipx` installs and runs the configured console script from the repo root.
- Added a regression test for the `sipx` console script build metadata.
- Recorded SPEC B4 and invariant V24 for package-manager CLI execution.

## 1.0.0 - 2026-06-08

- Added `ScenarioRecorder`, `ScenarioAction`, timeline JSONL replay loading, and CLI `sipx scenario export` for Python/YAML exports.
- Added text and HTML report generation; scenario runs now write `report.txt` and `report.html` alongside timeline and verdict artifacts.
- Added `Profile`, account/SIP/media override config, and `harness.toml` profile loading for strict and lab behavior separation.
- Added `MixedScenario` actor binding for native, Asterisk, and mock actors on one shared timeline.
- Added parser fuzz/regression tests for SIP, SDP, RTP, and RFC4733 DTMF rejection paths.
- Added `docker/asterisk` Asterisk 22 lab with ARI/PJSIP/RTP config and opt-in integration tests for ARI and Native SIP calling Asterisk as UAS.
- Documented optional future `PjsipBackend` tradeoffs.
- Marked SPEC T24-T26 and T28-T31 complete after validation.

## 0.9.5 - 2026-06-08

- Added lab-only `SipHooks` for before-send, before-SDP-body, after-receive, and retransmission interval overrides.
- Routed native SIP request, response, and retransmission sends through the lab hook pipeline while rejecting hooks in strict mode.
- Added support for lab hooks to emit malformed raw SIP bytes and to observe or drop received wire events without extending receive timeouts.
- Added `NativeSoftphoneConfig.lab_hooks` passthrough to the underlying `NativeSipBackend`.
- Added focused loopback tests for header mutation, SDP mutation, malformed send, receive observation/filtering, timer override, and softphone hook passthrough.
- Marked SPEC T23 complete after validation.

## 0.9.4 - 2026-06-08

- Added headless `NativeSoftphone` engine on top of `NativeSipBackend`.
- Added native softphone account/config models with strict/lab mode passthrough.
- Added start/stop, register/unregister, outbound call, inbound answer, and hangup methods.
- Added loopback UDP tests for softphone register/unregister, outbound call/hangup, and inbound answer.
- Marked SPEC T22 complete after validation.

## 0.9.3 - 2026-06-08

- Added an executable inbound `Stasis(sipx)` example under `sipx.examples.asterisk_stasis`.
- Added minimal Asterisk `http.conf`, `ari.conf`, and `extensions.conf` snippets with `${ARI_PASSWORD}` placeholder.
- Added inbound Stasis handling that answers, creates a bridge, creates WebSocket media, joins both channels, and optionally plays a greeting.
- Added no-Asterisk tests for config snippets, media-event filtering, ARI request sequencing, and timeline evidence.
- Marked SPEC T15 complete after validation.

## 0.9.2 - 2026-06-08

- Chose WebSocket media as the Asterisk media MVP path for the overall project.
- Added `AsteriskMediaPath`, `AsteriskMediaPortConfig`, and `AsteriskWebSocketMediaPort`.
- Added async WebSocket binary media receive/send support that converts frames to `AudioFrame` without blocking on AI work.
- Added Asterisk backend media channel and media port creation helpers with explicit errors for planned AudioSocket and ExternalMedia RTP paths.
- Added no-Asterisk tests for media path selection, injected WebSocket media frames, and local binary WebSocket frame exchange.
- Marked SPEC T11 complete after validation.

## 0.9.1 - 2026-06-08

- Added typed Asterisk ARI resource models for channels, bridges, and playbacks.
- Added Asterisk control methods for originate, answer, hangup, playback, DTMF, bridge creation, and bridge channel membership.
- Added timeline mapping for ARI requests, control results, and known channel/bridge/playback/DTMF events.
- Added no-Asterisk tests for control method request mapping and known ARI event timeline mapping.
- Marked SPEC T10 complete after validation.

## 0.9.0 - 2026-06-08

- Added `AsteriskBackend` control-plane skeleton with declared ARI capability.
- Added async ARI REST client using stdlib HTTP transport with injectable test transport.
- Added ARI WebSocket event parsing and a minimal text-frame WebSocket reader for local ARI events.
- Added timeline recording for ARI requests and ARI events without persisting credentials.
- Added no-Asterisk tests for ARI URL/auth generation, REST request behavior, error handling, timeline events, and local WebSocket event ingestion.
- Marked SPEC T9 complete after validation.

## 0.8.4 - 2026-06-08

- Added configurable transaction retransmission policy for native SIP runtime.
- Added async retransmission tasks for REGISTER, INVITE, CANCEL, BYE, and final INVITE responses until matching response/ACK arrives.
- Added retransmission timeline events and cleanup on timeout/error paths.
- Added loopback UDP test that delays REGISTER response and verifies retransmission before 200 OK.
- Marked SPEC T21 complete after validation of INVITE/ACK/BYE/CANCEL/REGISTER over real UDP plus timers.

## 0.8.3 - 2026-06-08

- Added real UDP REGISTER orchestration on `NativeSipBackend` for register and unregister flows.
- Added Digest challenge retry over UDP without storing passwords in the backend flow.
- Added REGISTER call timeline events for registered and unregistered states.
- Added loopback UDP REGISTER tests for 401 Digest retry and `Expires: 0` unregister.
- Kept full T21 open: transaction retransmission timers remain pending.

## 0.8.2 - 2026-06-08

- Added real UDP CANCEL runtime for pending INVITE attempts.
- Added pending/incoming INVITE attempt models and backend methods for `start_invite`, `receive_invite`, `cancel_invite`, and `answer_cancel`.
- Added UAS CANCEL handling with 200 OK to CANCEL, 487 Request Terminated to INVITE, and UAC ACK for the terminated INVITE.
- Added loopback UDP CANCEL test covering INVITE -> CANCEL -> 200(CANCEL) -> 487(INVITE) -> ACK.
- Kept full T21 open: REGISTER over-UDP orchestration and transaction retransmission timers remain pending.

## 0.8.1 - 2026-06-08

- Added strict UAC/UAS call runtime on `NativeSipBackend` for real UDP INVITE, provisional/final response, ACK, BYE, and BYE 200 OK flows.
- Added INVITE, ACK, and SIP response construction helpers.
- Added `NativeSipCall`, call states, and call timeline events for invite, confirmed, terminated, and failed states.
- Added loopback UDP call-flow test for INVITE -> 180/200 -> ACK -> BYE/200.
- Kept full T21 open: CANCEL runtime, REGISTER over-UDP orchestration, and transaction retransmission timers remain pending.

## 0.8.0 - 2026-06-08

- Added real async UDP SIP transport with typed RX/TX wire events, size limits, receive timeouts, and fail-closed parse errors.
- Added `NativeSipBackend` with real UDP `start`/`stop`, `send_request`, `send_response`, strict-mode raw-send rejection, lab-mode raw datagrams, and SIP timeline recording.
- Exported native SIP backend and UDP wire primitives from public package modules.
- Added loopback UDP tests for request/response exchange, timeline events, malformed datagrams, strict raw-send rejection, and receive timeout handling.
- Kept full T21 open: integrated strict UAC/UAS call flows and transaction retransmission timers remain pending.

## 0.7.3 - 2026-06-08

- Added sans-I/O REGISTER client flow with `ready`, `challenged`, `registered`, `unregistered`, and `failed` states.
- Added Digest challenge handling for 401/407 REGISTER responses and authenticated retry generation without storing passwords.
- Added unregister request creation via `Expires: 0`.
- Added tests for initial REGISTER, Digest auth retry, success/failure states, unregister, and missing challenge errors.
- Kept full T21 open: native sockets/timers, strict runtime, and integrated call flows remain pending.

## 0.7.2 - 2026-06-08

- Added UAS-side INVITE dialog creation from inbound requests.
- Added INVITE server transaction skeleton with provisional, success final, failure final, and failure ACK handling.
- Added BYE request creation helper using dialog identity and local CSeq progression.
- Added tests for UAS dialogs, INVITE server transaction state, ACK branch validation, BYE request creation, and dialog termination.
- Kept full T21 open: complete REGISTER client flow, sockets/timers, strict runtime, and integrated call flows remain pending.

## 0.7.1 - 2026-06-08

- Added non-INVITE client transaction skeleton.
- Added REGISTER request creation helper.
- Added SIP Digest challenge parsing and authorization header generation.
- Added tests for REGISTER headers, non-INVITE final response handling, and RFC Digest response generation.
- Kept full T21 open: UAS behavior, BYE flow, sockets/timers, strict runtime, and complete REGISTER client flow remain pending.

## 0.7.0 - 2026-06-08

- Added sans-I/O SIP dialog skeleton with dialog IDs, tag extraction, state transitions, and local CSeq progression.
- Added INVITE client transaction skeleton with provisional/success/failure response handling.
- Added related ACK and CANCEL request creation for INVITE transactions.
- Added tests for INVITE transaction state, ACK/CANCEL creation, dialog tags/state, and header tag parsing.
- Left full T21 open: UAS behavior, non-INVITE transactions, REGISTER, Digest auth, sockets/timers, and strict runtime are still pending.

## 0.6.0 - 2026-06-08

- Added RTP packet parse/serialize primitives for RTP v2 packets.
- Added RTP sequence statistics for received packets, gaps/loss, out-of-order packets, highest sequence, and SSRC.
- Added RFC4733 DTMF encode/decode helpers and `DtmfEvent` validation.
- Added RTP and DTMF tests.

## 0.5.0 - 2026-06-08

- Added SDP session/audio model, parser, and serializer.
- Added audio offer/answer helpers for PCMU, PCMA, and `telephone-event`.
- Added SDP direction handling for `sendrecv`, `sendonly`, `recvonly`, and `inactive`.
- Added tests for SDP parsing, serialization, offer/answer codec selection, direction inversion, and negotiation failure.

## 0.4.0 - 2026-06-08

- Added sans-I/O SIP URI, header map, message parser, and serializer primitives.
- Added typed `SipParseError` and parser bounds via `max_size`.
- Added Content-Length validation and serializer rewrite behavior.
- Added tests for SIP URI round-trip, compact header expansion, request/response parsing, Content-Length mismatch, oversized messages, and serialization.

## 0.3.0 - 2026-06-08

- Added initial media primitives and barge-in policy; speech protocol surfaces were later moved to app packages.
- Added central redaction utilities for sensitive mapping values and SIP/ARI/SDP text lines.
- Connected `ArtifactStore` JSON/text writes to the default redactor.
- Added tests for media frame validation, barge-in policy, speech event validation, redaction, and artifact redaction.
- Recorded redaction replacement bug in `SPEC.md` §B B2 and fixed it under invariant V13.

## 0.2.0 - 2026-06-08

- Added the initial `sipx` Python package with public exports for `Harness`, `Actor`, `Scenario`, `expect`, `Timeline`, `Verdict`, `Artifact`, metrics, and backend capabilities.
- Added `MockBackend` for network-free scenarios with mock call start, SIP final response, DTMF, and hangup timeline events.
- Added scenario execution with minimum artifacts: `timeline.jsonl` and `verdict.json`.
- Added minimal CLI entrypoint: `sipx scenario run <file>`.
- Added unit tests for timeline ordering, artifact/verdict generation, unsupported capabilities, expectation failures, harness execution, and CLI scenario loading.
- Updated `AGENTS.md` with the preferred delivery pipeline: small commit blocks, version bump, changelog, TODO/state/memory updates, validation, explicit staging.

## 0.1.0 - 2026-06-08

- Added initial project planning/spec state for `sipx`.
- Defined product direction as a Python programmable Voice/SIP Harness with Asterisk and Native SIP backends.
