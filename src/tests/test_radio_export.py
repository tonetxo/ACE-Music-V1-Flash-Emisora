"""The exported set: fades, length, limiter, cue sheet and the recipe inside the file."""

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import numpy as np
import soundfile

from acemusic.audio_output import soft_clip
from radio import export
from radio.schema import DONE, FAILED, Fields, Segment, Station
from radio.service import RATE

STATION = Station.parse(
    {"start": {"caption": "Ambient"}, "end": {"caption": "Techno ñ ♭"}, "segments": 4, "crossfade_seconds": 2}
)


def song(index, seconds=10.0, **changes):
    values = dict(
        index=index, t=index / 3, caption="Ambient pads", lyrics="", duration=seconds, seed=index, complete=True,
        status=DONE, leave=seconds, gain=1.0, session_id=f"{index:032x}", fields=Fields(genre=f'Style "{index}"'),
    )  # fmt: skip
    return Segment(**{**values, **changes})


class Tones:
    """Every song is its own sine, so that a mix can be taken apart."""

    def __init__(self, level=0.3):
        self.level = level

    def pcm(self, session, start, end):
        tone = np.sin(np.arange(start, end) * 2 * np.pi * (300 + 170 * int(session, 16)) / RATE) * self.level
        return np.repeat(tone[:, None], 2, axis=1).astype("<f4").tobytes()


class Set(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "sets/night.flac"

    def test_songs_overlap_at_constant_power(self):
        songs = [song(0), song(1, enter=1.0), song(2)]
        export.export(STATION, songs, Tones(), self.path)
        data, rate = soundfile.read(self.path)
        self.assertEqual((rate, len(data)), (RATE, round((10 + 9 + 10 - 4) * RATE)))
        power = [np.sqrt(np.square(data[i : i + 4800]).mean()) for i in range(0, len(data) - 4800, 4800)]
        self.assertLess(max(power) - min(power), 0.02)
        self.assertLess(np.abs(np.diff(data[:, 0])).max(), 0.05)  # No clicks.

    def test_loud_songs_do_not_clip_where_they_overlap(self):
        export.export(STATION, [song(0), song(1)], Tones(level=0.95), self.path)
        self.assertLess(np.abs(soundfile.read(self.path)[0]).max(), 1)

    def test_the_limiter_gives_the_same_in_blocks(self):
        sound = np.random.default_rng(1).normal(0, 0.5, (50_000, 2)).astype(np.float32)
        blocks = np.split(sound, [10, 50, 130, 131, 20_000, 49_990])
        np.testing.assert_allclose(np.concatenate(list(export.limited(blocks))), soft_clip(sound), atol=1e-5)

    def test_the_file_carries_its_recipe_and_cue_sheet(self):
        songs = [song(0), song(1, lyrics="[Verse]\n" + "la la la\n" * 400), song(2)]
        export.export(STATION, songs, Tones(), self.path)
        recipe = json.loads(self.path.with_suffix(".json").read_text(encoding="utf-8"))
        self.assertEqual([s["starts_at"] for s in recipe["songs"]], [0, 8, 16])
        self.assertEqual(recipe["station"]["end"]["caption"], "Techno ñ ♭")
        cue = self.path.with_suffix(".cue").read_text(encoding="utf-8")
        self.assertIn("INDEX 01 00:08:00", cue)
        self.assertIn("TITLE \"Style '1'\"", cue)
        if shutil.which("ffprobe"):
            command = ["ffprobe", "-v", "error", "-show_format", "-of", "json", str(self.path)]
            tags = json.loads(subprocess.run(command, capture_output=True, check=True).stdout)["format"]["tags"]
            tags = {name.upper(): value for name, value in tags.items()}
            self.assertEqual(json.loads(tags["WORKFLOW"]), recipe)
            self.assertEqual(tags["CUESHEET"].strip(), cue.strip())
        self.assertEqual(sorted(p.suffix for p in self.path.parent.iterdir()), [".cue", ".flac", ".json"])

    def test_only_finished_songs_in_order_are_exported(self):
        songs = [song(0), song(1, status=FAILED, complete=False), song(2), song(3, complete=False, leave=None), song(4)]
        self.assertEqual([s.index for s in export.exportable(songs)], [0, 2])
        with self.assertRaises(ValueError):
            export.export(STATION, [], Tones(), self.path)
        self.assertFalse(self.path.parent.exists())

    def test_a_fade_never_takes_more_than_half_a_song(self):
        placed = export.place([song(0, 3.0), song(1, 3.0), song(2, 3.0)], 6)
        self.assertEqual([item.fade_in / RATE for item in placed], [0, 1.5, 1.5])


if __name__ == "__main__":
    unittest.main()
