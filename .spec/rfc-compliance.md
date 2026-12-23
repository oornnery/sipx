# RFC coverage (5.0.0)

What the library implements and where. Paths are under `src/sipx/`. A row is
the part named, not the whole RFC.

| RFC        | Implemented                                                         | Where                                          |
| ---------- | ------------------------------------------------------------------- | ---------------------------------------------- |
| 3261       | messages, URIs, framing, the four transactions, dialogs, UAC and UAS | `core/message/`, `core/transaction.py`, `core/dialog.py`, `agent.py`, `uas.py` |
| 3261 §22, 7616, 8760 | Digest, client and server, MD5 and SHA-256, `qop=auth`     | `core/auth.py`                                 |
| 6026       | INVITE Accepted state                                               | `core/transaction.py`                          |
| 3262       | reliable provisionals, PRACK                                        | `core/ext/prack.py`, `invite.py`, `uas.py`     |
| 3264, 6337 | SDP offer/answer, hold and resume                                   | `core/sdp/`, `call.py`                         |
| 8866       | SDP                                                                 | `core/sdp/`                                    |
| 3311       | UPDATE                                                              | `call.py`, `offers.py`                         |
| 3326       | Reason header in the call report                                    | `core/report.py`, `invite.py`                  |
| 3428       | MESSAGE                                                             | `agent.py`                                     |
| 3515       | REFER and its NOTIFYs                                               | `call.py`, `managed.py`, `uas.py`              |
| 3550, 3551 | RTP, RTCP, G.711 payload types                                      | `core/rtp/`, `core/codec/`, `rtp.py`           |
| 3581       | `rport`                                                             | `routing.py`, `helpers.py`                     |
| 3608       | Service-Route from a registration                                   | `agent.py`, `managed.py`                       |
| 3891       | Replaces, for confirmed dialogs                                     | `core/ext/replaces.py`, `uas.py`               |
| 3903       | PUBLISH                                                             | `core/ext/publication.py`, `managed.py`        |
| 3323, 3325, 7044, 5806 | identity, privacy, History-Info, Diversion              | `core/ext/identity.py`                         |
| 3863       | PIDF                                                                | `core/ext/presence.py`                         |
| 3966       | `tel:` URIs                                                         | `core/message/uri.py`, `routing.py`            |
| 4028       | session timers                                                      | `core/ext/timer.py`, `invite.py`, `uas.py`     |
| 4235       | dialog-info (BLF)                                                   | `core/ext/dialoginfo.py`                       |
| 4733       | telephone-event DTMF                                                | `core/dtmf.py`, `rtp.py`                       |
| 5626 §4.4.1 | CRLF keep-alive (no outbound or GRUU)                              | `managed.py`, `transport/stream.py`            |
| 5761       | RTCP multiplexed on the RTP port                                    | `rtp.py`                                       |
| 6086       | INFO, with info packages                                            | `call.py`, `uas.py`                            |
| 6665       | SUBSCRIBE and NOTIFY, both sides                                    | `core/ext/events.py`, `managed.py`, `agent.py` |

Not in this version: TLS and `sips:`, WebSocket (RFC 7118), ICE, STUN and TURN,
SRTP, DNS NAPTR/SRV (RFC 3263), MWI (RFC 3842), GRUU and outbound flows, Opus.
