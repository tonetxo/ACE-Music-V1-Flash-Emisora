"""Where a song's bars fall, and the moment at which one song gives way to the next."""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from .schema import Segment

RATE = 48_000
HOP = RATE // 100  # The onset curve has a hundred values a second.
PER_SECOND = RATE / HOP
WINDOW = 2048
SMALLEST, LARGEST = 20.0, 660.0  # Seconds of a song worth analysing.
TEMPO_RANGE = 0.06  # The models keep the tempo they are asked for within a few percent.
# The height of the beat over the average of the onset curve. Noise and pads stay near one.
CLEAR_BEAT = 2.5
SPECTRUM = 1 << 21
SHORTEST_FADE = 0.05  # Hides the click of a cut.
# How far the beats of both songs may drift apart by the moments the quieter one is 8 dB down.
DRIFT = 0.04


@dataclass(frozen=True)
class Bars:
    length: float  # Seconds of a bar.
    downbeat: float  # Seconds at which the first one begins.


@dataclass(frozen=True)
class Joint:
    """A crossfade: where it begins in the song that leaves and in the one that enters."""

    to: int
    leave: float
    enter: float
    seconds: float
    aligned: bool


def onsets(pcm: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Level of 30-odd bands over time, and how much each one rises."""
    sound = np.pad(pcm.mean(axis=1, dtype=np.float32), WINDOW // 2)
    frames = np.lib.stride_tricks.sliding_window_view(sound, WINDOW)[::HOP]
    shape = np.hanning(WINDOW).astype(np.float32)
    edges = np.unique(np.round(np.geomspace(2, 700, 37)).astype(int))
    levels = np.concatenate(
        [
            np.add.reduceat(np.abs(np.fft.rfft(frames[i : i + 2000] * shape, axis=1)), edges, axis=1)[:, :-1]
            for i in range(0, len(frames), 2000)
        ]
    )
    levels = np.log1p(levels)
    rises = np.zeros_like(levels)
    rises[1:-1] = np.maximum(0, levels[2:] - levels[:-2])
    return levels, rises


def even(curve: np.ndarray) -> np.ndarray:
    """The peaks of a curve, with loud and quiet passages at the same height."""
    peaks = np.maximum(0, curve - np.convolve(curve, np.ones(101) / 101, "same"))
    return peaks / (np.sqrt(np.convolve(np.square(peaks), np.ones(801) / 801, "same")) + 1e-3)


def find_bars(pcm: np.ndarray, bpm: float | None, metre: int | None) -> Bars | None:
    """The song's bars, or None when it has no clear beat. The tempo asked for is the guide."""
    if not bpm or not SMALLEST <= len(pcm) / RATE <= LARGEST:
        return None
    metre = metre or 4
    levels, rises = onsets(pcm)
    curve = even(rises.sum(axis=1))

    # Exact tempo: an error of 0.1 % would be a fifth of a second at the end of the song.
    spectrum = np.abs(np.fft.rfft(curve, SPECTRUM))
    per_bin = PER_SECOND / SPECTRUM
    bins = np.arange(int(bpm / 60 * (1 - TEMPO_RANGE) / per_bin), int(bpm / 60 * (1 + TEMPO_RANGE) / per_bin))
    beat = 1 / (per_bin * bins[np.argmax(sum(spectrum[bins * h] / math.sqrt(h) for h in (1, 2, 4)))])

    # Where in the beat the onsets fall.
    places = (np.arange(len(curve)) / PER_SECOND / beat % 1 * 100).astype(int)
    folded = np.bincount(places, curve, 100)
    folded = np.convolve(np.tile(folded, 3), np.hanning(9), "same")[100:200]
    if folded.max() <= CLEAR_BEAT * folded.mean():
        return None
    first = (folded.argmax() + 0.5) / 100 * beat

    # Which half beat begins the bar: there the bass enters and the harmony changes.
    half = beat / 2
    times = first + np.arange(int((len(curve) / PER_SECOND - first) / half)) * half
    at = np.clip(np.round(times * PER_SECOND).astype(int), 2, len(curve) - 3)
    low = even(rises[:, :5].sum(axis=1))
    bass = np.max([low[at + shift] for shift in range(-2, 3)], axis=0)
    tone = levels - levels.mean(axis=1, keepdims=True)
    total = np.vstack([np.zeros(tone.shape[1]), np.cumsum(tone, axis=0, dtype=np.float64)])
    reach = round(beat * PER_SECOND)
    before, after = np.maximum(0, at - reach), np.minimum(len(tone), at + reach)
    change = (total[after] - total[at]) / (after - at)[:, None] - (total[at] - total[before]) / (at - before)[:, None]
    change = np.abs(change).mean(axis=1)
    place = np.arange(len(at)) % (2 * metre)
    score = [bass[place == i].mean() * change[place == i].mean() ** 2 for i in range(2 * metre)]
    length = beat * metre
    return Bars(round(float(length), 6), round(float((first + int(np.argmax(score)) * half) % length), 4))


def joint(leaving: Segment, entering: Segment, fade: float) -> Joint:
    """The crossfade between two finished songs, with a downbeat of both at its centre.

    It lasts whole bars, about as long as asked. Songs of different tempo only agree around the
    centre, so the further apart their tempos, the shorter it is.
    """
    sounding = [song.leave - song.enter for song in (leaving, entering)]
    longest = min(sounding) / 2
    fade = min(max(SHORTEST_FADE, fade), longest)
    plain = Joint(entering.index, leaving.leave - fade, entering.enter, fade, False)
    if not leaving.bar or not entering.bar or min(sounding) < 8 * max(leaving.bar, entering.bar):
        return plain
    # Compared by beat: the songs may have bars of three and four.
    beats = [song.bar / (song.timesignature or 4) for song in (leaving, entering)]
    apart = abs(beats[0] / beats[1] - 1)
    limit = min(fade, 4 * DRIFT / apart) if apart else fade
    seconds = min(round(limit / leaving.bar) * leaving.bar or limit, longest)
    # A cut is over when the downbeat sounds.
    before = seconds / 2 if seconds > 1 else seconds
    after = seconds - before
    last = math.floor((leaving.leave - after - leaving.downbeat) / leaving.bar + 1e-6)
    first = math.ceil((entering.enter + before - entering.downbeat) / entering.bar - 1e-6)
    return Joint(
        entering.index,
        leaving.downbeat + last * leaving.bar - before,
        entering.downbeat + first * entering.bar - before,
        seconds,
        True,
    )
