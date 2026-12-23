# sipx API

The names an application uses. Everything here comes from `import sipx` unless a path is given. The full text is in
the docstrings: `help(sipx.Call.reinvite)`.

## AsyncUserAgent

`AsyncUserAgent(aor=None, *, auth=None, event_hooks=None, **options)`; `auth` is `(username, password)`.

| Member                                                                     | What it does                                             |
| -------------------------------------------------------------------------- | -------------------------------------------------------- |
| `call(uri, sdp=b"", *, headers, timeout, on_offer)`                        | place a call; `sdp` is an `RtpSession` or SDP; `Call`    |
| `on_call(handler)`                                                         | decorator for new calls; gets an `IncomingCall`          |
| `on(method)`                                                               | decorator for other requests; gets a `Request`           |
| `register(uri=None, *, expires=3600, keepalive=None, headers)`             | register and refresh; `Registration`                     |
| `options(uri, *, headers, timeout)`                                        | OPTIONS; `Response`                                      |
| `message(uri, body, *, content_type, headers, timeout)`                    | MESSAGE; `Response`                                      |
| `subscribe(uri, event, *, expires=3600, accept, headers)`                  | SUBSCRIBE and refresh; `Subscription`                    |
| `publish(uri, body, *, event="presence", content_type, expires, headers)`  | PUBLISH and refresh; `Publication`                       |
| `notify(subscribe, body=b"", *, state, content_type, headers)`             | NOTIFY for a SUBSCRIBE that a handler accepted           |
| `request(method, uri, *, headers, body, timeout)`                          | any other request; `Response`                            |
| `build_request(method, uri, *, headers, body)`                             | the `Request`, to change before `send(request)`          |
| `send(request, *, timeout)`                                                | send it, with authentication; `Response`                 |
| `spawn(coroutine)`                                                         | a background task that ends with the agent               |
| `transport.local_address`                                                  | the `(host, port)` it is bound to                        |

`headers` is a dict or a list of `(name, value)`, which can repeat a name.

### Options

| Option             | Default          | What it does                                                        |
| ------------------ | ---------------- | ------------------------------------------------------------------- |
| `transport`        | `"udp"`          | `"udp"`, `"tcp"` or `"tls"` (5.0.3)                                 |
| `local_address`    | `("0.0.0.0", 0)` | where to bind; for TCP, `None` does not listen                      |
| `public_address`   | `None`           | the address to announce, when it is not the local one               |
| `outbound_proxy`   | `None`           | URI every request is sent to                                        |
| `timeout`          | `32.0`           | seconds for a request that is not an INVITE                         |
| `invite_timeout`   | `180.0`          | seconds an INVITE may ring                                          |
| `connect_timeout`  |                  | seconds to open a TCP or TLS connection                             |
| `tls_ca`           | `None`           | PEM of the authorities to trust, in place of the system's           |
| `tls_cert`         | `None`           | PEM of this side's certificate, needed to accept TLS connections    |
| `tls_key`          | `None`           | PEM of its key                                                      |
| `max_redirects`    | `0`              | 3xx answers to follow                                               |
| `session_expires`  | `None`           | session timer to propose, in seconds                                |
| `headers`          | `()`             | `(name, value)` pairs added to every request                        |
| `contact_uri`      | `None`           | the Contact, when the automatic one is wrong                        |
| `user_agent`       | `sipx/<version>` | `None` leaves the header out                                        |
| `info_packages`    | `frozenset()`    | INFO packages to accept                                             |

## Call

| Member                                       | What it does                                                    |
| -------------------------------------------- | --------------------------------------------------------------- |
| `wait()`                                     | wait for the end; `CallReport`                                  |
| `bye(*, headers, body)`                      | hang up; leaving `async with` does it too                       |
| `hold()`, `resume()`                         | hold and take back                                              |
| `refer(target, *, replaces=None, headers)`   | transfer; `Transfer`, whose `wait(timeout)` gives the status    |
| `send_dtmf(digit, duration=160)`             | one digit as INFO                                               |
| `receive_dtmf(timeout=None)`                 | next digit, from the audio or INFO; `DialogError` at the end    |
| `info(body, *, package, content_type)`       | any INFO                                                        |
| `reinvite(sdp)`, `update(sdp)`               | a new offer, by hand                                            |
| `on_refer(handler)`                          | decorator; the peer transfers this call; gets `IncomingRefer`   |
| `on_offer(handler)`                          | decorator; answer the peer's new offers by hand                 |
| `ended`, `report`                            | whether it ended, and its `CallReport`                          |
| `request`, `response`, `dialog`              | the INVITE, its 2xx and the dialog                              |
| `local_sdp`, `remote_sdp`, `media`           | the SDP of each side and the session given to `call`            |

`IncomingRefer`: `target`; `follow(sdp)` calls it, reports the result and returns the new `Call`, to use with
`async with`; `notify(status)` reports by hand.

`CallReport`: `status_code`, `reason`, `setup_seconds`, `duration`, `answered_at`, `ended_at`, `ended_by`
(`"local"`, `"remote"`, `"timeout"`, `"error"`), `end_reason`.

## IncomingCall

| Member                                            | What it does                                                |
| ------------------------------------------------- | ----------------------------------------------------------- |
| `caller`, `callee`                                | From and To, as `NameAddress`: `.uri.user`, `.display_name` |
| `ring()`                                          | 180                                                         |
| `progress(sdp, *, reliable=False)`                | 183 with early media                                        |
| `answer(sdp, *, codecs=None, headers, on_offer)`  | 200; `Call`                                                 |
| `reject(status_code=486, reason=None, *, headers)`| refuse, or redirect with a 3xx and a Contact                |
| `cancelled`, `wait_cancelled()`                   | whether the caller gave up                                  |
| `offer`, `request`, `replaces`                    | the SDP, the INVITE and the call it takes over              |

## RtpSession

From `sipx.rtp`: `RtpSession(local=("0.0.0.0", 0), remote=None, *, codec="PCMU", ptime=20, jitter_depth=3, ...)`.

| Member                                     | What it does                                                        |
| ------------------------------------------ | ------------------------------------------------------------------- |
| `play(pcm)`                                | send PCM at real-time pace                                          |
| `audio(seconds=None)`                      | `async for` over `AudioFrame`: `.pcm`, `.sample_rate`, `.concealed` |
| `receive_audio(timeout=None)`              | one `AudioFrame`                                                    |
| `send_dtmf(digit, duration=160)`           | one digit, RFC 4733                                                 |
| `receive_dtmf(timeout=None)`               | one digit; in a call prefer `call.receive_dtmf`                     |
| `echo(*, raw=False)`                       | send back what arrives, until the session closes                    |
| `send_audio(pcm)`, `send_packet(pt, data)` | one packet now                                                      |
| `on_packet`                                | set it to a function that gets every packet received                |
| `sent_packets`, `stats`                    | counters: `stats.received`, `stats.lost`, `stats.jitter_ms`         |
| `peer_report`, `round_trip`                | what the peer reported by RTCP                                      |

## Registration, Subscription, Publication

| Member                                                                                  | What it does                                          |
| --------------------------------------------------------------------------------------- | ----------------------------------------------------- |
| `Registration`: `expires`, `active`, `error`, `on_change`, `close()`                    | `on_change` is a decorator, called after each refresh |
| `Subscription`: `async for`, `receive(timeout)`, `state`, `terminated`, `unsubscribe()` | each item is the NOTIFY `Request`                     |
| `Publication`: `expires`, `etag`, `error`, `update(body)`, `close()`                    | `update` publishes a new state                        |

Bodies: `parse_pidf`, `Presence` and `PresenceTuple` in `sipx.core.ext.presence`; `parse_dialog_info` in
`sipx.core.ext.dialoginfo`.

## Messages

`Request`: `method`, `uri`, `headers`, `body`, `text()`, `from_address`, `to_address`, `via`, `cseq`, `call_id`.

`Response`: `status_code`, `reason`, `headers`, `body`, `is_success`, `raise_for_status()`, `request`, `history`
(provisional answers, challenges and redirects before it).

`headers["Contact"]` ignores case and knows the compact names; `headers.get_all("Via")` gives every value.
`Response.for_request(request, 200, headers=[...])` builds an answer for a handler.

`sipx.core` has the parsers and state machines without any I/O, for a proxy or a tool that has its own sockets.

## Errors

| Error              | When                                                                  |
| ------------------ | --------------------------------------------------------------------- |
| `SipError`         | base of all; `error.report` when a call could not be set up           |
| `StatusError`      | refused: `error.response`                                             |
| `SipTimeoutError`  | no answer in time; also a `TimeoutError`                              |
| `ConnectTimeout`   | TCP or TLS did not connect in time                                    |
| `TransportError`   | network failure, certificate refused, or the wrong transport          |
| `ParseError`       | malformed message, SDP or URI; also a `ValueError`                    |
| `DialogError`      | the call or dialog has ended                                          |
| `TransactionError` | answered twice, or the caller cancelled                               |
| `AuthError`        | a challenge this side cannot answer                                   |
