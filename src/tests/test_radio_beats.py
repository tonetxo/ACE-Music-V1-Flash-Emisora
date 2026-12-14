"""Bars found in made-up songs, and crossfades where the bars of both songs meet."""

import unittest

import numpy as np

from radio import export
from radio.beats import Bars, find_bars, joint
from radio.schema import DONE, Fields, Segment
from radio.service import RATE


def drums(bpm, first, seconds=60.0, metre=4, chords=True):
    """A kick on the first beat, a lighter one on the others, hats between and a chord a bar."""
    rng = np.random.default_rng(7)
    out = rng.normal(0, 0.002, int(seconds * RATE))
    beat = 60 / bpm

    def add(at, sound):
        i = round(at * RATE)
        if 0 <= i < len(out):
            out[i : i + len(sound)] += sound[: len(out) - i]

    t = np.arange(int(0.15 * RATE)) / RATE
    kick, hat = np.sin(2 * np.pi * 55 * t) * np.exp(-t * 25), rng.normal(0, 0.2, 2000) * np.exp(-np.arange(2000) / 400)
    for i in range(int((seconds - first) / beat) + 1):
        add(first + i * beat, kick * (0.8 if i % metre == 0 else 0.4))
        add(first + (i + 0.5) * beat, hat)
        if chords and i % metre == 0:
            long = np.arange(int(metre * beat * RATE)) / RATE
            root = (220, 262, 330, 294)[i // metre % 4]
            add(first + i * beat, 0.05 * sum(np.sin(2 * np.pi * root * k * long) for k in (1, 1.5, 2)))
    return np.repeat(out[:, None], 2, axis=1).astype(np.float32)


def song(index, bpm=None, downbeat=0.0, seconds=60.0, metre=4, **changes):
    values = dict(
        index=index, t=0.0, caption="Drums", lyrics="", duration=seconds, seed=1, complete=True, status=DONE,
        leave=seconds, gain=1.0, session_id=f"{index:032x}", fields=Fields(genre="Drums"), timesignature=metre,
        bar=bpm and 60 / bpm * metre, downbeat=downbeat,
    )  # fmt: skip
    return Segment(**{**values, **changes})


class Finding(unittest.TestCase):
    def assert_bars(self, found, bpm, first, metre=4):
        self.assertIsNotNone(found)
        self.assertAlmostEqual(60 / found.length * metre, bpm, delta=bpm * 0.0005)
        # At the end of the song too.
        for at in (0, 14):
            expected = first + at * 60 / bpm * metre
            off = (found.downbeat + at * found.length - expected + found.length / 2) % found.length
            self.assertAlmostEqual(off, found.length / 2, delta=0.02)

    def test_the_tempo_is_corrected_and_the_first_beat_found(self):
        self.assert_bars(find_bars(drums(118.7, 0.31), 120, 4), 118.7, 0.31)
        self.assert_bars(find_bars(drums(73.4, 1.2), 72, 4), 73.4, 1.2)

    def test_three_beats(self):
        self.assert_bars(find_bars(drums(96, 0.5, metre=3), 96, 3), 96, 0.5, metre=3)

    def test_sound_without_a_beat_has_no_bars(self):
        noise = np.random.default_rng(1).normal(0, 0.1, (40 * RATE, 2)).astype(np.float32)
        self.assertIsNone(find_bars(noise, 100, 4))
        self.assertIsNone(find_bars(np.zeros((40 * RATE, 2), np.float32), 100, 4))
        self.assertIsNone(find_bars(drums(100, 0)[: 5 * RATE], 100, 4))
        self.assertIsNone(find_bars(drums(100, 0), None, 4))


class Joining(unittest.TestCase):
    def assert_meet(self, a, b, found):
        centre = found.seconds / 2
        for segment, at in ((a, found.leave + centre), (b, found.enter + centre)):
            bars = (at - segment.downbeat) / segment.bar
            self.assertAlmostEqual(bars, round(bars), places=4)

    def test_downbeats_meet_at_the_centre_of_whole_bars(self):
        a, b = song(0, 120, 0.3, leave=58.8), song(1, 121, 1.1, enter=0.4)
        found = joint(a, b, 6)
        self.assertTrue(found.aligned)
        self.assertAlmostEqual(found.seconds, 6)
        self.assert_meet(a, b, found)
        self.assertLessEqual(found.leave + found.seconds, a.leave)
        self.assertGreater(found.leave + found.seconds, a.leave - a.bar)
        self.assertTrue(b.enter <= found.enter < b.enter + b.bar)

    def test_the_further_apart_the_tempos_the_shorter_the_fade(self):
        lengths = [joint(song(0, 100), song(1, bpm), 8).seconds for bpm in (101, 104, 108)]
        self.assertEqual([round(x, 2) for x in lengths], [7.2, 4.8, 2.4])

    def test_a_cut_is_over_on_the_downbeat(self):
        a, b = song(0, 120, 0.3), song(1, 120, 0.5)
        found = joint(a, b, 0)
        self.assertEqual(found.seconds, 0.05)
        self.assertAlmostEqual((found.leave + 0.05 - 0.3) / 2 % 1, 0, places=4)
        self.assertAlmostEqual(found.enter + 0.05, 0.5)

    def test_without_a_clear_beat_the_fade_is_the_plain_one(self):
        for a, b in ((song(0, 120), song(1)), (song(0), song(1, 120)), (song(0, 60, seconds=20), song(1, 60))):
            found = joint(a, b, 6)
            self.assertEqual((found.aligned, found.seconds, found.leave, found.enter), (False, 6, a.leave - 6, 0))

    def test_exported_beats_fall_together(self):
        sounds = [drums(120, 0.31), drums(122, 0.87)]
        songs = []
        for index, sound in enumerate(sounds):
            bars = find_bars(sound, (120, 122)[index], 4)
            songs.append(song(index, bar=bars.length, downbeat=bars.downbeat))
        placed = export.place(songs, 4)
        middle = placed[1].start + placed[1].fade_in // 2
        # Both songs have the attack of a downbeat at the centre of the fade.
        for item in placed:
            at = item.enter + middle - item.start
            level = np.abs(sounds[item.segment.index][at - RATE // 5 : at + RATE // 5, 0])
            attack = np.argmax(level > 0.4 * level.max()) - RATE // 5
            self.assertLess(abs(attack) / RATE, 0.02)

    def test_bars_are_plain_numbers(self):
        found = find_bars(drums(100, 0.2), 100, 4)
        self.assertEqual({type(found.length), type(found.downbeat)}, {float})
        self.assertIsInstance(found, Bars)


if __name__ == "__main__":
    unittest.main()
