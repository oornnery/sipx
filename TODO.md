# TODO

The v5 rebuild. Each item is an issue in the `v5` milestone; the board is
<https://github.com/users/oornnery/projects/12>. Work lands on `dev`.

## Pending

Nothing.

## Done

- [x] a comma waits in `sipx call --dtmf` (5.0.13)
- [x] copy text and scroll the message in `sipx bench` (5.0.12)
- [x] vi keys, panel widths, colours and addresses in `sipx bench` (5.0.11)
- [x] enter keeps the indentation in `sipx bench` (5.0.10)
- [x] `sipx bench`: requests, scenarios and templates in a full-screen editor
  (5.0.8)
- [x] `sipx run`: SIP tests in Python, from the terminal or CI (5.0.6)
- [x] read the messages in the ladder of `sipx call` (5.0.5)
- [x] a skill that teaches the library, `skills/sipx` (5.0.4)
- [x] TLS: `transport="tls"`, `sips:`, certificate check, own CA (5.0.3)
- [x] the command line: live call, ladder, `answer`, `watch`, `send`, `--json`
  (5.0.2)
- [x] a `tel:` target with a `sips:` address in `aor` is refused (5.0.1)
- [x] #22 release 5.0.0: PR `dev` to `master`, tag `v5.0.0`, PyPI
- [x] CANCEL and BYE while a hook runs, RTP and DTMF restarts slightly behind,
  `tel:` targets
- [x] #43 a TCP peer that does not read freezes or blocks the agent
- [x] #33 `call()` raises but the INVITE stays alive
- [x] #30 a re-INVITE that overtakes the ACK ends a healthy call
- [x] #34 a 200 that was not sent still creates a call
- [x] #38 wrong answers to a CANCEL
- [x] #31 an `on_change` handler can break the registration
- [x] #46 hold is ignored at session level and undone by the peer
- [x] #48 audio in the second agreed codec is dropped
- [x] #47 `send_dtmf` repeats or loses digits
- [x] #45 a host name that resolves to IPv6 first cannot be reached
- [x] #32 over TCP the Contact advertises the outgoing port
- [x] #40 a single CRLF closes the TCP connection after 32 s
- [x] #44 TCP send raises `KeyError` when the peer closes at once
- [x] #39 valid From and To values are refused with 400
- [x] #35 a BYE during a pending re-INVITE brings the dialog back
- [x] #36 subscription refresh floods or gives up too early
- [x] #37 CSeq reused after a PRACK and after a timed-out REGISTER
- [x] #41 Digest retries a rejected password; the ACK has no credentials
- [x] #42 smaller call, timer and DTMF bugs
- [x] #49 smaller RTP and RTCP bugs
- [x] #22 v5 documentation and workflows (5.0.0.dev24)
- [x] #21 examples, CLI and interop lab (5.0.0.dev23)
- [x] #20 identity headers (5.0.0.dev22)
- [x] #19 REFER and Replaces (5.0.0.dev21)
- [x] #18 SUBSCRIBE/NOTIFY, presence, BLF, PUBLISH (5.0.0.dev20)
- [x] #15 OPTIONS, MESSAGE, INFO and SIP trace (5.0.0.dev19)
- [x] #14 calls and the final report (5.0.0.dev18)
- [x] #13 settings, send, receive, REGISTER, several accounts (5.0.0.dev17)
- [x] #17 PRACK and session timers, off unless asked (5.0.0.dev16)
- [x] protocol corrections found in review (5.0.0.dev15)
- [x] #28 smaller protocol gaps in the agent (5.0.0.dev14)
- [x] #23 the media follows a re-INVITE (5.0.0.dev13)
- [x] #26 a timed-out call keeps retransmitting the INVITE (5.0.0.dev12)
- [x] #25 CSeq after a Digest retry inside a dialog (5.0.0.dev11)
- [x] #24 an oversized number stops the receive loop (5.0.0.dev10)
- [x] #16 media: RTP, RTCP, G.711, DTMF (5.0.0.dev7)
- [x] #12 transport: UDP and TCP (5.0.0.dev6)
- [x] #10 core: Digest auth, #27 (5.0.0.dev4)
- [x] #11 core: transactions and dialog (5.0.0.dev3)
- [x] #8 core: SIP text (5.0.0.dev2); the header side of #24
- [x] #7 single package layout (5.0.0.dev1)

## Out for now

TLS, WebSocket, ICE/STUN/TURN, SRTP, DNS NAPTR/SRV, MWI, GRUU/outbound, Opus,
a blocking API, bundled apps. The 4.0.0 task history is in git (`v4.0.0`).
