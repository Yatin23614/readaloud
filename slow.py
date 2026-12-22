"""Slow speech down without lowering its pitch (WSOLA time-stretching).

Microsoft's voices stop at half speed, so slower speeds are made here from their half-speed
audio. Short overlapping slices are laid out further apart; each slice is shifted by a few
milliseconds to where its waveform lines up best with the one before it.
"""
import io
import wave

import numpy as np


def stretch(x: "np.ndarray", factor: float, rate: int) -> "np.ndarray":
    """x: mono samples. Returns about factor times as many."""
    x = np.asarray(x, dtype=np.float32)
    hop = int(rate * 0.02)
    size, reach = hop * 2, int(rate * 0.01)  # 40 ms slices, moved by up to 10 ms
    if factor <= 1.001 or len(x) < size * 2:
        return x
    total = int(len(x) * factor)
    padded = np.concatenate([np.zeros(reach, np.float32), x, np.zeros(size * 2 + reach * 2, np.float32)])
    window = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(size) / size)).astype(np.float32)
    out = np.zeros(total + size * 2, np.float32)
    follow = padded[reach:reach + size]  # what would naturally come next
    for start in range(0, total, hop):
        # line up the middles of the slices, so that the sound stays level with the word timings
        at = max(0, min(int((start + hop) / factor) - hop, len(x)))
        area = padded[at:at + size + 2 * reach]
        score = np.correlate(area, follow, "valid")
        power = np.cumsum(np.concatenate([[0.0], area.astype(np.float64) ** 2]))
        score = score / np.sqrt(power[size:] - power[:-size] + 1.0)
        best = at + int(np.argmax(score))
        out[start:start + size] += padded[best:best + size] * window
        follow = padded[best + hop:best + hop + size]
        if len(follow) < size:
            follow = np.pad(follow, (0, size - len(follow)))
    return out[:total]


def slow_wav(raw: bytes, rate: int, channels: int, factor: float) -> bytes:
    """Interleaved 16-bit audio in, a slowed-down mono WAV file out."""
    x = np.frombuffer(raw, dtype="<i2")
    x = x[:len(x) // channels * channels].reshape(-1, channels).mean(axis=1)
    if rate >= 44100:  # the voices have nothing above 12 kHz: half the samples are enough
        x = x[:len(x) // 2 * 2].reshape(-1, 2).mean(axis=1)
        rate //= 2
    y = np.clip(stretch(x, factor, rate), -32768, 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(y.tobytes())
    return buf.getvalue()
