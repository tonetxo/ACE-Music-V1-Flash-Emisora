"""Where a song's sound begins and ends, and how loud the radio plays it."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from acemusic.audio_output import track_gain

RATE = 48_000
BLOCK = RATE // 10
# -46 dBFS: below it a closing fade is no longer heard over the next song.
AUDIBLE = 0.005
# The models write close to the target level already; a wider change would be a wrong measurement.
QUIETEST_GAIN, LOUDEST_GAIN = 0.35, 2.0
PEAK = 0.98


@dataclass(frozen=True)
class Measure:
    enter: float  # Seconds at which the sound begins.
    leave: float  # Seconds at which it ends; equal to `enter` for silence.
    gain: float


def decode(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype="<f4").reshape(-1, 2)


def measure(pcm: np.ndarray) -> Measure:
    count = len(pcm) // BLOCK
    if not count:
        return Measure(0.0, 0.0, 1.0)
    blocks = pcm[: count * BLOCK].reshape(count, -1)
    loud = np.flatnonzero(np.sqrt(np.square(blocks, dtype=np.float64).mean(axis=1)) >= AUDIBLE)
    if not loud.size:
        return Measure(0.0, 0.0, 1.0)
    peak = float(np.abs(pcm).max())
    gain = min(LOUDEST_GAIN, max(QUIETEST_GAIN, track_gain(pcm)), PEAK / peak)
    return Measure(loud[0] * BLOCK / RATE, (loud[-1] + 1) * BLOCK / RATE, round(gain, 4))
