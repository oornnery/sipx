from array import array

from sipx.core.media import mix, peak, tone


def test_tone_and_peak() -> None:
    pcm = tone(1000, 0.01, 8000, amplitude=5000)
    assert len(pcm) == 160  # 80 samples, 2 bytes each
    assert 4900 < peak(pcm) <= 5000
    assert peak(bytes(160)) == 0
    assert peak(b"") == 0


def test_mix_sums_and_clips() -> None:
    a = array("h", [1000, 30000, -30000]).tobytes()
    b = array("h", [500, 10000, -10000, 7]).tobytes()
    assert array("h", mix(a, b)).tolist() == [1500, 32767, -32768, 7]
    assert mix(a) is a
    assert mix() == b""
