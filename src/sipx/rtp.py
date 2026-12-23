"""Audio over RTP with asyncio.

:class:`RtpSession` owns one UDP socket and moves audio and DTMF between PCM
and the network, using the sans-I/O pieces of :mod:`sipx.core.rtp`::

    async with RtpSession(("192.0.2.10", 0)) as rtp:
        call = await ua.call(uri, rtp.offer())  # SDP offer for this port
        rtp.accept(call.remote_sdp)             # negotiate and configure
        await rtp.play(pcm)
        frame = await rtp.receive_audio()
        digit = await rtp.receive_dtmf()

The answering side calls ``rtp.answer(incoming.offer)`` and sends what it
returns. :meth:`RtpSession.offer`, :meth:`~RtpSession.accept` and
:meth:`~RtpSession.answer` wrap :func:`~sipx.core.sdp.create_audio_offer`,
:func:`~sipx.core.sdp.negotiate_audio` and :meth:`configure`; call those
directly for anything they do not cover. :meth:`RtpSession.echo` sends
everything received straight back, an echo test line in one call.

Audio is 16-bit little-endian mono PCM in :class:`AudioFrame`, at the
codec's sample rate, 8 kHz: the codecs are G.711 (:mod:`sipx.core.codec`).
Received packets go through :class:`sipx.core.rtp.packet.JitterBuffer` and
:class:`sipx.core.rtp.packet.ReceiveStats`; telephone-event packets become digits.

With ``latch=True`` (the default) the session sends to the source of the
first valid packet it receives, which is where a peer behind NAT actually
listens (symmetric RTP, RFC 4961). It latches once, so a later stranger
cannot redirect the stream.

RTCP runs beside the stream (RFC 3550 §6): by default on its own socket at
the RTP port plus one, or on the RTP socket with ``rtcp_mux=True`` (RFC
5761). Every ``rtcp_interval`` seconds, randomized by half either way, the
session sends a sender report while it is sending audio and a receiver
report otherwise, with a reception report about the peer and a random
CNAME (RFC 7022). Reports from the peer fill :attr:`RtpSession.peer_report`
and :attr:`RtpSession.round_trip`. :meth:`RtpSession.close` sends a BYE.

Anything else on the stream is the application's: :attr:`RtpSession.on_packet`
sees every packet from the peer before the session handles it (to record,
relay to another leg without decoding, or read comfort noise and other
payload types), and :meth:`RtpSession.send_packet` sends any payload with
the session's SSRC and sequence numbers. Packets of a payload type
the session does not play (comfort noise, RFC 3389, among them) still
count as received, so they do not show up as loss.

``async with RtpSession(...)`` binds UDP sockets.

RFCs observed:

 * RFC 3389: RTP Payload for Comfort Noise (counted, left to on_packet)
 * RFC 3550: RTP: A Transport Protocol for Real-Time Applications
 * RFC 3551: RTP Profile for Audio and Video Conferences
 * RFC 4733: RTP Payload for DTMF Digits, Telephony Tones and Signals
 * RFC 4961: Symmetric RTP / RTP Control Protocol (RTCP)
 * RFC 5761: Multiplexing RTP Data and Control Packets on a Single Port
 * RFC 7022: Guidelines for Choosing RTCP Canonical Names (CNAMEs)
"""

from __future__ import annotations

import asyncio
import contextlib
import random
import secrets
import socket
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any, Self

from sipx.core.codec import create_codec
from sipx.core.dtmf import DtmfReceiver, TelephoneEvent
from sipx.core.errors import ParseError, SipTimeoutError, TransportError
from sipx.core.rtp.packet import JitterBuffer, ReceiveStats, RtpPacket
from sipx.core.rtp.rtcp import (
    Bye,
    ReceiverReport,
    ReportBlock,
    RtcpPacket,
    SenderReport,
    SourceDescription,
    build_rtcp,
    compact_ntp,
    ntp_timestamp,
    parse_rtcp,
)
from sipx.core.sdp import (
    Codec,
    Direction,
    NegotiatedAudio,
    SessionDescription,
    create_audio_answer,
    create_audio_offer,
    negotiate_audio,
    parse_sdp,
)

__all__ = ["AudioFrame", "RtpSession"]

type Address = tuple[str, int]

SAMPLE_RATE = 8000


@dataclass(frozen=True, slots=True)
class AudioFrame:
    """A chunk of 16-bit little-endian PCM.

    Attributes:
        concealed: the frame stands in for a lost packet (silence).
    """

    pcm: bytes
    sample_rate: int = SAMPLE_RATE
    channels: int = 1
    concealed: bool = False

    @property
    def duration(self) -> float:
        """Length in seconds."""
        return len(self.pcm) / (2 * self.channels * self.sample_rate)


class RtpSession:
    """One audio RTP stream, with RFC 4733 DTMF in both directions.

    ``async with RtpSession(local) as rtp:`` binds the sockets and closes
    them at the end. Call :meth:`configure` (or :meth:`accept` /
    :meth:`answer`) once the SDP is known, or pass ``remote`` directly.
    """

    def __init__(
        self,
        local: Address = ("0.0.0.0", 0),
        remote: Address | None = None,
        *,
        codec: Codec | str = "PCMU",
        telephone_event: int | None = 101,
        ptime: int = 20,
        jitter_depth: int = 3,
        latch: bool = True,
        rtcp: bool = True,
        rtcp_mux: bool = False,
        rtcp_interval: float = 5.0,
    ) -> None:
        """Describe the session; ``async with`` (or :meth:`open`) binds it.

        With ``rtcp`` and no ``rtcp_mux``, a second socket is bound at the
        RTP port plus one; with port 0 an even RTP port with a free odd
        neighbour is picked.

        Args:
            local: where to bind the RTP socket.
            remote: the peer's RTP address, when known before the SDP.
            codec: ``"PCMU"``, ``"PCMA"`` or a
                :class:`sipx.core.sdp.Codec` with one of those names.
            telephone_event: payload type for RFC 4733 DTMF, or ``None``.
            ptime: packet duration in milliseconds.
            jitter_depth: packets buffered before playout starts.
            latch: send to the first peer heard from (ignored when
                ``remote`` is given).
            rtcp: send and read RTCP; ``False`` turns it off.
            rtcp_mux: carry RTCP on the RTP port (the peer must agree,
                ``a=rtcp-mux`` in SDP).
            rtcp_interval: mean seconds between reports (RFC 3550 §6.2).

        Raises:
            ValueError: unsupported codec or bad numbers.
        """
        self._local = local
        self._transport: asyncio.DatagramTransport | None = None
        self._rtcp: asyncio.DatagramTransport | None = None
        self._rtcp_on = rtcp
        self.rtcp_mux = rtcp and rtcp_mux
        self.rtcp_interval = rtcp_interval
        self.cname = secrets.token_hex(8)
        self.peer_report: ReportBlock | None = None
        """The peer's last reception report about this stream."""
        self.round_trip: float | None = None
        """Round-trip time in seconds from the peer's last report."""
        self._rtcp_remote: Address | None = None
        self._last_sr: tuple[int, float] | None = None  # (LSR, arrival)
        self._reported_packets = 0
        self._reporter: asyncio.Task[None] | None = None
        self.remote = remote
        self.latch = latch and remote is None
        self._relatch = self.latch  # restored by configure() for a new address
        self._sdp_remote = remote
        self.direction: Direction = "sendrecv"
        """Local direction of the last :meth:`configure`. With ``recvonly`` or
        ``inactive`` (the peer holds the call) what is sent goes nowhere."""
        self.codecs: tuple[Codec | str, ...] = tuple(_STATIC)
        """The codecs of the last :meth:`offer` or :meth:`answer`."""
        self._previous: Address | None = None  # where the peer moved away from
        self.ssrc = secrets.randbits(32)
        self.stats = ReceiveStats(clock_rate=SAMPLE_RATE)
        self.sent_packets = 0
        self.sent_octets = 0
        self.parse_errors = 0
        self._sequence = secrets.randbits(16)
        self._timestamp = secrets.randbits(32)
        self._audio_end: float | None = None  # when the media sent so far ends
        self._buffer = JitterBuffer(jitter_depth)
        self._dtmf = DtmfReceiver()
        self._digits: asyncio.Queue[str] = asyncio.Queue(maxsize=64)
        self._arrived = asyncio.Event()
        self.on_packet: Callable[[RtpPacket], object] | None = None
        """Called with every packet from the peer, before playout."""
        self._offer: SessionDescription | None = None
        # The constructor's choice; negotiation may change telephone_event.
        self._dtmf_event = telephone_event
        self._set_codec(codec, telephone_event, ptime)
        # Until an SDP says otherwise, either G.711 codec is understood.
        for name, payload_type in _STATIC.items():
            self._decoders.setdefault(payload_type, create_codec(name))

    async def open(self) -> Self:
        """Bind the sockets and start RTCP; ``async with`` calls it.

        Raises:
            RuntimeError: already open.
            OSError: the ports could not be bound.
        """
        if self._transport is not None:
            raise RuntimeError("RtpSession is already open")
        loop = asyncio.get_running_loop()
        rtp_socket, rtcp_socket = _bind_pair(
            self._local, pair=self._rtcp_on and not self.rtcp_mux
        )
        transport, protocol = await loop.create_datagram_endpoint(
            _Protocol, sock=rtp_socket
        )
        try:
            if rtcp_socket is not None:
                control, control_protocol = await loop.create_datagram_endpoint(
                    _Protocol, sock=rtcp_socket
                )
                control_protocol.rtcp = True
                control_protocol.session = self
                self._rtcp = control
        except BaseException:
            transport.close()
            raise
        self._transport = transport
        protocol.session = self
        if self._rtcp_on:
            self._reporter = loop.create_task(self._report_loop())
        return self

    @property
    def _socket(self) -> asyncio.DatagramTransport:
        if self._transport is None or self._transport.is_closing():
            raise RuntimeError("RtpSession is not open; use async with")
        return self._transport

    def configure(self, negotiated: NegotiatedAudio) -> None:
        """Apply the result of :func:`sipx.core.sdp.negotiate_audio`.

        Sets the remote address, codec, DTMF payload type, ptime and
        :attr:`direction`; call it again after a re-negotiation, the sockets
        stay. A new SDP address (the peer moved, or a transfer) is latched
        afresh, because it is often a private one; the same address again (a
        hold, a codec change) keeps the source already latched.
        """
        remote = (negotiated.remote_address, negotiated.remote_port)
        if remote != self._sdp_remote:
            self._previous = self.remote if self._relatch else None
            self.remote = self._sdp_remote = remote
            self.latch = self._relatch
            self._rtcp_remote = None
        self.direction = negotiated.direction
        self._set_codec(negotiated.codec, negotiated.telephone_event, negotiated.ptime)
        for codec in negotiated.codecs:
            if codec.name.upper() in _STATIC and codec.clock_rate == SAMPLE_RATE:
                self._decoders[codec.payload_type] = create_codec(codec.name)

    # -- SDP -------------------------------------------------------------------

    def offer(self, address: str | None = None, **options: Any) -> bytes:
        """An SDP offer for this session's port; :meth:`accept` reads the answer.

        ``address`` is where the peer sends RTP, by default the address the
        session is bound to. ``options`` go to
        :func:`~sipx.core.sdp.create_audio_offer` (``codecs``, ``direction``, ...).

        Raises:
            ValueError: bound to a wildcard address and no ``address`` given.
        """
        port = self.local_address[1]
        options.setdefault("telephone_event", self._dtmf_event)
        self.codecs = options["codecs"] = tuple(options.get("codecs", _STATIC))
        self._offer = create_audio_offer(self._media_address(address), port, **options)
        return self._offer.to_bytes()

    def accept(self, answer: bytes) -> NegotiatedAudio:
        """Configure the session from the answer to :meth:`offer`.

        Raises:
            ValueError: :meth:`offer` was not called.
            ParseError: the answer is not SDP, does not match the offer, or
                refused audio (``category == "sdp-negotiation"``).
        """
        if self._offer is None:
            raise ValueError("accept() reads the answer to offer(); call offer() first")
        agreed = negotiate_audio(self._offer, parse_sdp(answer), local_is_offerer=True)
        if agreed is None:
            raise ParseError("the answer refused audio", category="sdp-negotiation")
        self.configure(agreed)
        return agreed

    def answer(self, offer: bytes, address: str | None = None, **options: Any) -> bytes:
        """Answer an SDP ``offer`` for this session's port and configure it.

        ``options`` go to :func:`~sipx.core.sdp.create_audio_answer`
        (``codecs``, ``direction``, ...).

        Raises:
            ValueError: bound to a wildcard address and no ``address`` given.
            ParseError: not SDP, or no audio codec in common
                (``category == "sdp-negotiation"``): answer the call 488.
        """
        offered = parse_sdp(offer)
        port = self.local_address[1]
        options.setdefault("telephone_event", self._dtmf_event is not None)
        self.codecs = options["codecs"] = tuple(options.get("codecs", _STATIC))
        answer = create_audio_answer(
            offered, self._media_address(address), port, **options
        )
        agreed = negotiate_audio(offered, answer, local_is_offerer=False)
        if agreed is None:  # pragma: no cover - the answer accepted audio
            raise ParseError("no audio in common", category="sdp-negotiation")
        self.configure(agreed)
        return answer.to_bytes()

    def _media_address(self, address: str | None) -> str:
        if address is not None:
            return address
        host = self.local_address[0]
        if host in ("0.0.0.0", "::"):
            raise ValueError(
                "bound to a wildcard address: pass the address peers reach"
            )
        return host

    def _set_codec(
        self, codec: Codec | str, telephone_event: int | None, ptime: int
    ) -> None:
        name = codec if isinstance(codec, str) else codec.name
        if ptime <= 0:
            raise ValueError("ptime must be positive")
        self._codec = create_codec(name)
        self.codec = self._codec.name
        if isinstance(codec, Codec):
            self.payload_type = codec.payload_type
        else:
            self.payload_type = _STATIC[self.codec]
        self._decoders = {self.payload_type: self._codec}
        self.telephone_event = telephone_event
        self.ptime = ptime
        self.sample_rate = self._codec.sample_rate

    @property
    def local_address(self) -> Address:
        """The local RTP address (host, port)."""
        host, port = self._socket.get_extra_info("sockname")[:2]
        return host, port

    @property
    def samples_per_packet(self) -> int:
        """PCM samples in one packet, at :attr:`sample_rate`."""
        return self.sample_rate * self.ptime // 1000

    @property
    def is_closed(self) -> bool:
        """``True`` before :meth:`open` and once :meth:`close` was called."""
        return self._transport is None or self._transport.is_closing()

    async def close(self) -> None:
        """Send an RTCP BYE (when RTCP is on) and close the sockets."""
        if self._transport is None or self._transport.is_closing():
            return
        self._arrived.set()  # wake receive_audio() so it sees the close
        self._digits.shutdown()  # and receive_dtmf(), after the digits queued
        if self._reporter is not None:
            self._reporter.cancel()
            self._send_rtcp(Bye((self.ssrc,)))
        self._transport.close()
        if self._rtcp is not None:
            self._rtcp.close()
        await asyncio.sleep(0)

    async def __aenter__(self) -> Self:
        if self._transport is None:
            await self.open()
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    # -- sending -------------------------------------------------------------

    def send_audio(self, pcm: bytes) -> RtpPacket:
        """Encode ``pcm`` into one packet and send it now.

        The RTP timestamp advances by the number of samples, so send
        ``ptime`` worth of audio per call (see :meth:`play` for pacing).
        """
        return self.send_packet(
            self.payload_type, self._codec.encode(pcm), advance=len(pcm) // 2
        )

    def send_packet(
        self,
        payload_type: int,
        payload: bytes,
        *,
        marker: bool = False,
        advance: int = 0,
    ) -> RtpPacket:
        """Send any ``payload`` now, as this session's stream.

        The packet gets the session's SSRC, the next sequence number, the
        current timestamp; afterwards the
        timestamp moves ``advance`` clock units ahead. Use it for payloads
        sipx does not encode itself, such as comfort noise (RFC 3389) or
        frames an external encoder made.

        Raises:
            ValueError: the remote address is not known yet.
            RuntimeError: the session is not open, or was closed.
        """
        packet = self._packet(payload_type, payload, marker=marker)
        if advance:
            self._advance(advance)
        return packet

    def _advance(self, units: int) -> None:
        """Move the timestamp past ``units`` of media that start now."""
        self._timestamp = (self._timestamp + units) & 0xFFFFFFFF
        self._audio_end = time.monotonic() + units / self.sample_rate

    async def play(self, pcm: bytes) -> None:
        """Send ``pcm`` in ``ptime`` packets at real-time pace.

        A short last chunk is padded with silence.
        """
        size = self.samples_per_packet * 2
        loop = asyncio.get_running_loop()
        # The clock ran on while nothing was sent (RFC 3550 §5.1). Less than a
        # packet of lateness is scheduling, not silence.
        silence = 0.0 if self._audio_end is None else time.monotonic() - self._audio_end
        if silence >= self.ptime / 1000:
            skipped = int(silence * self.sample_rate)
            self._timestamp = (self._timestamp + skipped) & 0xFFFFFFFF
            self._audio_end = time.monotonic()  # counted, even if nothing is sent
        deadline = loop.time()
        for start in range(0, len(pcm), size):
            chunk = pcm[start : start + size]
            self.send_audio(chunk + bytes(size - len(chunk)))
            deadline += self.ptime / 1000
            await asyncio.sleep(max(0.0, deadline - loop.time()))

    async def send_dtmf(self, digit: str, duration: int = 160) -> None:
        """Send one RFC 4733 key press lasting ``duration`` milliseconds.

        Packets go out every ``ptime`` with growing duration, then the end
        packet three times (§2.5.1.4). All of them carry the timestamp of the
        start of the event, and the audio timestamp moves past it right away.

        Raises:
            ValueError: no ``telephone_event`` payload type, not a digit, or a
                duration over the 65535 timestamp units (8191 ms at 8 kHz) an
                event can say.
        """
        if self.telephone_event is None:
            raise ValueError("peer did not negotiate telephone-event")
        step = self.samples_per_packet
        total = max(duration * self.sample_rate // 1000, step)
        # Built first: it refuses a bad digit or duration before anything is sent.
        end = TelephoneEvent.for_digit(digit, end=True, duration=total)
        # Audio sent while the key is down must not share or move this (§2.5.1.2).
        timestamp = self._timestamp
        self._advance(total)
        elapsed, first = 0, True
        while elapsed < total:
            elapsed = min(elapsed + step, total)
            event = TelephoneEvent.for_digit(digit, duration=elapsed)
            self._packet(
                self.telephone_event,
                event.to_bytes(),
                marker=first,
                timestamp=timestamp,
            )
            first = False
            await asyncio.sleep(self.ptime / 1000)
        for _ in range(3):
            self._packet(self.telephone_event, end.to_bytes(), timestamp=timestamp)

    @property
    def _held(self) -> bool:
        """The peer wants no media: by direction, or by the older ``c=0.0.0.0``
        (RFC 3264 §8.4)."""
        host = self._sdp_remote[0] if self._sdp_remote else None
        return self.direction in ("recvonly", "inactive") or host == "0.0.0.0"

    def _packet(
        self,
        payload_type: int,
        payload: bytes,
        *,
        marker: bool = False,
        timestamp: int | None = None,
    ) -> RtpPacket:
        if self.remote is None:
            raise ValueError("remote RTP address is not known yet")
        if timestamp is None:
            timestamp = self._timestamp
        packet = RtpPacket(
            payload_type, self._sequence, timestamp, self.ssrc, payload, marker
        )
        data = packet.to_bytes()
        socket = self._socket
        if self._held:
            return packet
        socket.sendto(data, self.remote)
        self._sequence = (self._sequence + 1) & 0xFFFF
        self.sent_packets += 1
        self.sent_octets += len(payload)
        return packet

    # -- receiving -----------------------------------------------------------

    async def receive_audio(self, timeout: float | None = None) -> AudioFrame:
        """Next frame from the jitter buffer, in sequence order.

        A frame missing from the sequence comes back as silence with
        ``concealed=True``. When no packet arrives for as long as the
        jitter buffer would hold, the packets already buffered are played
        even if there are fewer than ``jitter_depth``.

        Raises:
            SipTimeoutError: no frame within ``timeout`` seconds.
            TransportError: the session is closed.
        """
        async with _deadline(timeout, "no RTP audio received"):
            hold = max(self._buffer.depth, 1) * self.ptime / 1000
            while (frame := self._buffer.pop()) is None:
                if self.is_closed:
                    raise TransportError("the RTP session is closed")
                self._arrived.clear()
                try:
                    await asyncio.wait_for(self._arrived.wait(), hold)
                except TimeoutError:
                    if (frame := self._buffer.pop(flush=True)) is not None:
                        break
        if frame.packet is None:
            return AudioFrame(
                bytes(self.samples_per_packet * 2), self.sample_rate, concealed=True
            )
        # A packet buffered before a re-negotiation may have a number now gone.
        codec = self._decoders.get(frame.packet.payload_type, self._codec)
        return AudioFrame(codec.decode(frame.packet.payload), self.sample_rate)

    async def audio(self, seconds: float | None = None) -> AsyncIterator[AudioFrame]:
        """Frames from :meth:`receive_audio` until the session closes.

        ``async for frame in rtp.audio(1):`` reads one second of audio;
        with ``seconds=None`` it runs until the session closes, so a call
        that hangs up ends the loop.
        """
        loop = asyncio.get_running_loop()
        end = None if seconds is None else loop.time() + seconds
        while True:
            left = None if end is None else end - loop.time()
            if left is not None and left <= 0:
                return
            try:
                frame = await self.receive_audio(timeout=left)
            except SipTimeoutError, TransportError:  # time is up, or closed
                return
            yield frame

    async def echo(self, *, raw: bool = False) -> None:
        """Send what is received back to the peer until the session closes.

        An echo test line, the first thing to try on a new trunk: run it as
        a task for the length of the call.

        By default each frame is decoded, goes through the jitter buffer
        and is encoded again, which tests the codec and the buffer too.
        With ``raw=True`` every packet is reflected as it arrives, payload
        type, payload and marker untouched, with this session's SSRC and
        sequence numbers and the peer's timestamp spacing: that tests the
        network path alone, DTMF and comfort noise included, and works
        for codecs sipx cannot decode.
        """
        previous = self.on_packet
        if raw:
            first: list[int] = []  # the peer's first timestamp

            def reflect(packet: RtpPacket) -> None:
                if previous is not None:
                    previous(packet)
                if not first:
                    first.append(packet.timestamp - self._timestamp)
                self._timestamp = (packet.timestamp - first[0]) & 0xFFFFFFFF
                self.send_packet(
                    packet.payload_type, packet.payload, marker=packet.marker
                )

            self.on_packet = reflect
        try:
            with contextlib.suppress(TransportError):
                while True:
                    frame = await self.receive_audio()  # drains the buffer
                    if not raw:
                        self.send_audio(frame.pcm)
        finally:
            self.on_packet = previous

    async def receive_dtmf(self, timeout: float | None = None) -> str:
        """Next DTMF digit received as RFC 4733 events.

        Raises:
            SipTimeoutError: no digit within ``timeout`` seconds.
            TransportError: the session is closed.
        """
        async with _deadline(timeout, "no DTMF received"):
            try:
                return await self._digits.get()
            except asyncio.QueueShutDown:
                raise TransportError("the RTP session is closed") from None

    def _datagram(self, data: bytes, source: Address) -> None:
        if len(data) > 1 and 192 <= data[1] <= 223:  # RTCP type (RFC 5761 §4)
            self._rtcp_datagram(data, source)
            return
        try:
            packet = RtpPacket.parse(data)
        except ParseError:
            self.parse_errors += 1
            return
        # Packets still on their way from the old address must not win it back.
        if self.latch and source != self._previous:
            self.remote, self.latch, self._previous = source, False, None
        # A host with two addresses may go on from the one its SDP announced.
        elif source not in (self.remote, self._previous, self._sdp_remote):
            return  # shortcut: strict source match, relax if peers send from other ports
        if self.on_packet is not None:
            self.on_packet(packet)
        arrival = asyncio.get_running_loop().time()
        if packet.payload_type in self._decoders:
            self.stats.update(packet, arrival)
            self._buffer.push(packet)
            self._arrived.set()
            return
        # Events, comfort noise and the rest take sequence numbers too;
        # uncounted they look lost. Their timestamps say nothing of jitter.
        self.stats.update(packet, arrival, timing=False)
        if packet.payload_type == self.telephone_event:
            digit = self._dtmf.feed(packet)
            if digit is not None and not self._digits.full():
                self._digits.put_nowait(digit)

    # -- RTCP ----------------------------------------------------------------

    async def _report_loop(self) -> None:
        while True:
            # RFC 3550 §6.3.1: randomize to avoid synchronized reports.
            await asyncio.sleep(self.rtcp_interval * random.uniform(0.5, 1.5))
            self._send_rtcp()

    def _send_rtcp(self, *extra: RtcpPacket) -> None:
        destination = self._rtcp_destination()
        if destination is None:
            return
        reports: tuple[ReportBlock, ...] = ()
        if self.stats.ssrc is not None:
            lsr, dlsr = 0, 0.0
            if self._last_sr is not None:
                lsr, arrived = self._last_sr
                dlsr = time.monotonic() - arrived
            reports = (ReportBlock.from_stats(self.stats, lsr=lsr, dlsr=dlsr),)
        report: RtcpPacket
        if self.sent_packets > self._reported_packets:
            report = SenderReport(
                self.ssrc,
                ntp_timestamp(time.time()),
                self._timestamp,
                self.sent_packets & 0xFFFFFFFF,
                self.sent_octets & 0xFFFFFFFF,
                reports,
            )
        else:
            report = ReceiverReport(self.ssrc, reports)
        self._reported_packets = self.sent_packets
        packet = build_rtcp((report, SourceDescription(self.ssrc, self.cname), *extra))
        transport = self._transport if self.rtcp_mux else self._rtcp
        if transport is not None and not transport.is_closing():
            transport.sendto(packet, destination)

    def _rtcp_destination(self) -> Address | None:
        if self.rtcp_mux:
            return self.remote
        if self._rtcp_remote is not None:
            return self._rtcp_remote
        if self.remote is None:
            return None
        return self.remote[0], self.remote[1] + 1

    def _rtcp_datagram(self, data: bytes, source: Address) -> None:
        try:
            packets = parse_rtcp(data)
        except ParseError:
            self.parse_errors += 1
            return
        if not self.rtcp_mux and self._rtcp_remote is None:
            self._rtcp_remote = source  # latch, as for RTP
        arrival = compact_ntp(ntp_timestamp(time.time()))
        for packet in packets:
            if isinstance(packet, SenderReport):
                self._last_sr = (compact_ntp(packet.ntp_timestamp), time.monotonic())
            if isinstance(packet, SenderReport | ReceiverReport):
                for block in packet.reports:
                    if block.ssrc == self.ssrc:
                        self.peer_report = block
                        if block.lsr:
                            # RFC 3550 §6.4.1: A - LSR - DLSR, in 1/65536 s.
                            delay = (arrival - block.lsr - block.dlsr) & 0xFFFFFFFF
                            # A peer may overstate its delay: below zero is zero.
                            self.round_trip = (delay if delay < 2**31 else 0) / 65536


def _bind_pair(
    local: Address, *, pair: bool
) -> tuple[socket.socket, socket.socket | None]:
    """Bind the RTP socket and, with ``pair``, the RTCP one at port + 1."""
    host, port = local
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    for _ in range(64 if port == 0 else 1):
        rtp = socket.socket(family, socket.SOCK_DGRAM)
        try:
            rtp.bind((host, port))
            chosen = rtp.getsockname()[1]
            if not pair:
                return rtp, None
            if port == 0 and chosen % 2:
                raise OSError("odd RTP port")  # RTP even, RTCP odd (RFC 3550 §11)
            rtcp = socket.socket(family, socket.SOCK_DGRAM)
            try:
                rtcp.bind((host, chosen + 1))
            except OSError:
                rtcp.close()
                raise
            return rtp, rtcp
        except OSError:
            rtp.close()
            if port != 0:
                raise
    raise OSError("no free RTP/RTCP port pair")


_STATIC = {"PCMU": 0, "PCMA": 8}


@contextlib.asynccontextmanager
async def _deadline(seconds: float | None, message: str) -> AsyncIterator[None]:
    """``asyncio.timeout`` that raises :class:`SipTimeoutError`."""
    try:
        async with asyncio.timeout(seconds):
            yield
    except TimeoutError as exc:
        raise SipTimeoutError(message) from exc


class _Protocol(asyncio.DatagramProtocol):
    session: RtpSession | None = None
    rtcp = False

    def datagram_received(self, data: bytes, addr: tuple) -> None:
        if self.session is None:
            return
        if self.rtcp:
            self.session._rtcp_datagram(data, (addr[0], addr[1]))
        else:
            self.session._datagram(data, (addr[0], addr[1]))
