# TODO

The v5 rebuild. Each item is an issue in the `v5` milestone; the board is
<https://github.com/users/oornnery/projects/12>. Work lands on `dev`.

## Pending

- [ ] #8 core: SIP text (URI, headers, message, framing)
- [ ] #24 bug: an oversized number in a header stops the receive loop
- [ ] #10 core: Digest auth
- [ ] #27 bug: Digest fields outside ASCII raise TypeError
- [ ] #9 core: SDP offer/answer
- [ ] #11 core: transactions and dialog
- [ ] #12 transport: UDP and TCP
- [ ] #13 agent: settings, send, receive, REGISTER
- [ ] #25 bug: CSeq out of step after a Digest retry inside a dialog
- [ ] #28 bug: smaller protocol gaps in the agent
- [ ] #16 media: RTP, RTCP, G.711, DTMF
- [ ] #14 agent: calls
- [ ] #23 bug: an answer to a re-INVITE ignores the offer
- [ ] #26 bug: a timed-out call keeps retransmitting the INVITE
- [ ] #15 agent: OPTIONS, MESSAGE, INFO and SIP trace
- [ ] #17 extensions: PRACK and session timers
- [ ] #18 extensions: SUBSCRIBE/NOTIFY, presence, BLF, PUBLISH
- [ ] #19 extensions: REFER and Replaces
- [ ] #20 extensions: identity headers
- [ ] #21 examples, CLI and interop lab
- [ ] #22 release 5.0.0

## Done

- [x] #8 core: SIP text (5.0.0.dev2); the header side of #24
- [x] #7 single package layout (5.0.0.dev1)

## Out for now

TLS, WebSocket, ICE/STUN/TURN, SRTP, DNS NAPTR/SRV, MWI, GRUU/outbound, Opus,
a blocking API, bundled apps. The 4.0.0 task history is in git (`v4.0.0`).
