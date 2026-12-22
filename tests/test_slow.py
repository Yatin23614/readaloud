import io
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import slow  # noqa: E402

RATE = 22050


@pytest.mark.parametrize("factor", [1.25, 2.5, 5.0])
def test_longer_but_same_pitch_and_loudness(factor):
    x = 8000 * np.sin(2 * np.pi * 200 * np.arange(RATE) / RATE)
    y = slow.stretch(x, factor, RATE)
    assert len(y) == pytest.approx(len(x) * factor, rel=0.01)
    peak = np.argmax(np.abs(np.fft.rfft(y))) * RATE / len(y)
    assert peak == pytest.approx(200, abs=3)
    middle = y[len(y) // 4:len(y) // 2]
    assert np.sqrt(np.mean(middle ** 2)) == pytest.approx(8000 / 2 ** 0.5, rel=0.1)


def test_events_stay_in_proportion():
    """A burst 60% of the way in must still be 60% of the way in, or highlighting drifts."""
    x = np.zeros(RATE * 2)
    x[int(RATE * 1.2):int(RATE * 1.3)] = 9000 * np.sin(np.arange(int(RATE * 1.3) - int(RATE * 1.2)) / 9)
    y = slow.stretch(x, 5, RATE)
    assert np.argmax(np.abs(y) > 2000) / len(y) == pytest.approx(0.6, abs=0.015)  # slices blur an edge a little


def test_wav_from_stereo():
    raw = np.zeros(44100 * 2, "<i2").tobytes()  # one second
    with wave.open(io.BytesIO(slow.slow_wav(raw, 44100, 2, 5))) as w:
        assert (w.getnchannels(), w.getframerate()) == (1, 22050)
        assert w.getnframes() / w.getframerate() == pytest.approx(5, abs=0.05)
