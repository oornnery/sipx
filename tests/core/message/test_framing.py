import time

import pytest

from sipx.core.errors import LimitError, ParseError
from sipx.core.limits import Limits
from sipx.core.message import framing, parse_message
from sipx.core.message.framing import PING, StreamFramer

MESSAGE = (
    b"OPTIONS sip:bob@example.com SIP/2.0\r\n"
    b"Via: SIP/2.0/TCP 192.0.2.1;branch=z9hG4bK-1\r\n"
    b"Max-Forwards: 70\r\n"
    b"From: <sip:alice@example.com>;tag=a\r\n"
    b"To: <sip:bob@example.com>\r\n"
    b"Call-ID: c\r\n"
    b"CSeq: 1 OPTIONS\r\n"
    b"l: 5\r\n"
    b"\r\n"
    b"hello"
)


def test_frames_split_across_reads_and_back_to_back() -> None:
    framer = StreamFramer()
    stream = MESSAGE + MESSAGE
    frames = []
    for index in range(0, len(stream), 7):
        frames += framer.feed(stream[index : index + 7])
    assert frames == [MESSAGE, MESSAGE]
    assert framer.pending == 0
    assert parse_message(frames[0], transport="tcp").body == b"hello"


def test_keepalive_ping_and_pong() -> None:
    framer = StreamFramer()
    assert framer.feed(b"\r\n") == []  # could still be a ping
    assert framer.feed(b"\r\n") == [PING]
    assert framer.feed(b"\r\n" + MESSAGE) == [MESSAGE]  # pong dropped


def test_a_lone_pong_is_not_an_unfinished_message() -> None:
    framer = StreamFramer()
    assert framer.feed(b"\r\n") == []
    assert framer.pending == 0
    assert framer.feed(MESSAGE) == [MESSAGE]


def test_missing_content_length() -> None:
    message = MESSAGE.replace(b"l: 5\r\n", b"")
    with pytest.raises(ParseError) as caught:
        StreamFramer().feed(message)
    assert caught.value.category == "content-length"


def test_conflicting_content_length() -> None:
    message = MESSAGE.replace(b"l: 5\r\n", b"l: 5\r\nContent-Length: 6\r\n")
    with pytest.raises(ParseError):
        StreamFramer().feed(message)


def test_limits() -> None:
    small = Limits(max_start_line_bytes=16, max_header_block_bytes=32)
    with pytest.raises(LimitError):
        StreamFramer(limits=small).feed(b"x" * 100)
    with pytest.raises(LimitError):
        StreamFramer(limits=Limits(max_stream_message_bytes=100)).feed(MESSAGE)
    huge = MESSAGE.replace(b"l: 5", b"l: 99999999")
    with pytest.raises(ParseError):
        StreamFramer().feed(huge)


def test_small_reads_scan_each_byte_once(monkeypatch) -> None:

    parsed = 0
    content_length = framing._content_length

    def counting(header: bytes, limits: Limits) -> int:
        nonlocal parsed
        parsed += 1
        return content_length(header, limits)

    monkeypatch.setattr(framing, "_content_length", counting)
    body = b"b" * 150_000
    message = MESSAGE.split(b"l: 5")[0] + b"X-Pad: %s\r\n" % (b"p" * 7000) * 8
    message += b"Content-Length: %d\r\n\r\n" % len(body) + body
    framer = StreamFramer()
    frames = []
    started = time.perf_counter()
    for index in range(0, len(message), 10):
        frames += framer.feed(message[index : index + 10])
    elapsed = time.perf_counter() - started
    assert frames == [message] and framer.pending == 0
    assert parsed == 1  # Content-Length read once, not on every read
    assert elapsed < 1.0  # quadratic rescanning took seconds
