"""The radio's director: tempo and key along the journey, captions, totals and live changes."""

import json
import io
import unittest
from contextlib import redirect_stdout

from radio import descriptors
from radio.__main__ import main
from radio.director import Director, is_sung
from radio.interpolate import (
    curve_points,
    key_path,
    key_points,
    largest_jump,
    normalize_key,
    parse_keys,
    spread,
    tempo_points,
)
from radio.schema import DONE, PLAYING, Prompt, Station

START = {
    "caption": "Ambient electronica, warm analog pads, felt piano and soft sub bass. Calm, nocturnal, wide and spacious mix.",
    "bpm": 72,
    "keyscale": "D minor",
}
END = {
    "caption": "Melodic techno with arpeggiated synths, driving kick, rumbling bass and metallic percussion. Energetic, hypnotic, polished club mix.",
    "bpm": 128,
    "keyscale": "A major",
}


def station(**changes):
    return Station.parse({"start": START, "end": END, "total_minutes": 60, "seed": 1234, **changes})


class Music(unittest.TestCase):
    def test_every_curve_goes_from_start_to_end(self):
        for curve in ("linear", "ease-in-out", "steps", [[0, 0], [0.3, 0.8], [1, 1]]):
            points = curve_points(curve, 20)
            self.assertEqual((points[0], points[-1]), (0, 1), curve)
            self.assertEqual(points, sorted(points), curve)

    def test_ping_pong_reaches_the_destination_and_returns(self):
        for count in (8, 9):
            points = curve_points("pingpong", count)
            self.assertEqual((points[0], max(points), points[-1]), (0, 1, 0))

    def test_tempo_jumps_stay_within_the_limit_when_the_journey_is_long_enough(self):
        for curve in ("linear", "ease-in-out", "steps", "pingpong"):
            tempos = tempo_points(72, 128, curve_points(curve, 24))
            self.assertEqual((tempos[0], max(tempos)), (72, 128), curve)
            # One BPM of rounding on top of the 8 % limit.
            self.assertTrue(all(abs(b - a) <= max(a, b) * 0.08 + 1 for a, b in zip(tempos, tempos[1:])), tempos)

    def test_a_short_journey_still_reaches_its_tempo(self):
        tempos = tempo_points(70, 140, curve_points("linear", 4))
        self.assertEqual((tempos[0], tempos[-1]), (70, 140))
        self.assertGreater(largest_jump(tempos), 0.08)
        warnings = Director(station(segments=4)).warnings
        self.assertEqual([w["code"] for w in warnings], ["tempo-jump"])

    def test_key_spellings(self):
        for text, key in {
            "Bb": "B♭ major", "B♭ major": "B♭ major", "F# minor": "F# minor", "Am": "A minor", "sol menor": "G minor",
            "Mi menor": "E minor", "si bemol maior": "B♭ major", "fa sostenido menor": "F# minor", "Re mayor": "D major",
            "D# minor": "E♭ minor", "C♯ minor": "C# minor", "do": "C major",
        }.items():  # fmt: skip
            self.assertEqual(normalize_key(text), key, text)
        for text in ("sol menot", "H minor", "", "loud"):
            with self.assertRaises(ValueError):
                normalize_key(text)

    def test_keys_take_the_short_way_round_the_circle(self):
        self.assertEqual(key_path("C major", "D major"), ["C major", "G major", "D major"])
        self.assertEqual(key_path("F major", "B♭ major"), ["F major", "B♭ major"])
        self.assertEqual(key_path("C major", "A minor"), ["C major", "A minor"])
        self.assertEqual(key_path("C major", "C major"), ["C major"])
        self.assertEqual(len(key_path("C major", "F# major")), 7)
        path = key_path("D minor", "A major")
        self.assertEqual((path[0], path[-1], len(path)), ("D minor", "A major", 6))

    def test_keys_change_one_neighbour_at_a_time(self):
        path = key_path("D minor", "A major")
        keys = key_points("D minor", "A major", curve_points("steps", 20))
        self.assertEqual((keys[0], keys[-1]), ("D minor", "A major"))
        self.assertTrue(all(abs(path.index(b) - path.index(a)) <= 1 for a, b in zip(keys, keys[1:])), keys)


class Sequence(unittest.TestCase):
    """The listener's own keys."""

    def keys(self, director):
        return [segment.keyscale for segment in director.segments]

    def test_sequences_are_read_however_they_are_written(self):
        wanted = ["A minor", "F major", "C major", "G major"]
        for text in (
            "Am, F, C, G",
            "Am F C G",
            "Am-F-C-G",
            "Am → F → C → G",
            "la menor, fa maior, do, sol",
            "A minor F major C G\n",
        ):
            self.assertEqual(parse_keys(text), wanted, text)
        self.assertEqual(parse_keys("si bemol menor fa# maior"), ["B♭ minor", "F# major"])
        self.assertEqual(parse_keys("B-flat minor, A B"), ["B♭ minor", "A major", "B major"])
        self.assertEqual((parse_keys(None), parse_keys(" "), parse_keys(["Bbm"])), ([], [], ["B♭ minor"]))
        for wrong in ("Am, H", "Am F X", 5, [None]):
            with self.assertRaises(ValueError, msg=wrong):
                parse_keys(wrong)

    def test_each_key_holds_for_an_equal_share(self):
        self.assertEqual(spread(["a", "b", "c"], 7), ["a", "a", "a", "b", "b", "c", "c"])
        self.assertEqual(spread(["a", "b", "c"], 2), ["a", "b"])
        director = Director(station(segments=8, keys="Am, F, C, G"))
        self.assertEqual(
            [s.keyscale for s in director.plan()],
            [k for k in ("A minor", "F major", "C major", "G major") for _ in "12"],
        )
        self.assertNotIn("keys-left", [w["code"] for w in director.warnings])

    def test_too_many_keys_are_told_and_the_warning_goes_with_its_journey(self):
        director = Director(station(segments=2, keys="Am, F, C"))
        self.assertIn({"code": "keys-left", "keys": 3, "songs": 2}, director.warnings)
        director.redirect(Prompt.parse(END, "end"), segments=5, keys=["D minor"])
        self.assertNotIn("keys-left", [w["code"] for w in director.warnings])

    def test_the_way_back_takes_the_keys_backwards(self):
        director = Director(station(segments=4, loop="restart", keys="Am, F, C, G"))
        director.extend(10)
        self.assertEqual([k[0] for k in self.keys(director)], list("AFCGCFAFCG"))
        again = Director(station(segments=4, loop="restart", curve="pingpong", keys="Am, F, C, G"))
        again.extend(12)
        self.assertEqual([k[0] for k in self.keys(again)], list("AFCG" * 3))
        self.assertNotIn("keys-left", [w["code"] for w in director.warnings + again.warnings])

    def test_a_new_destination_begins_its_own_sequence(self):
        director = Director(station(segments=8, keys="Am, F"))
        director.extend(3)
        for segment in director.segments:
            segment.status = DONE
        director.redirect(Prompt.parse(END, "end"), segments=4, keys=["E minor", "D major"])
        director.extend(50)
        self.assertEqual([k[0] for k in self.keys(director)], list("AAAEEDD"))
        self.assertEqual(director.station.to_dict()["keys"], ["E minor", "D major"])

    def test_the_sequence_goes_on_after_freezing(self):
        director = Director(station(segments=8, keys="Am, F, C, G"))
        director.extend(3)
        for segment in director.segments:
            segment.status = DONE
        director.freeze(True)
        director.extend(5)
        for segment in director.segments:
            segment.status = DONE
        director.freeze(False)
        director.extend(50)
        self.assertEqual([k[0] for k in self.keys(director)], list("AAFFFFCCGG"))


class Captions(unittest.TestCase):
    def test_fields_of_a_caption(self):
        fields = descriptors.extract_fields(START["caption"])
        self.assertEqual(fields.genre, "Ambient electronica")
        self.assertEqual(fields.instruments, ["warm analog pads", "felt piano", "soft sub bass"])
        self.assertEqual(fields.mood, ["Calm", "nocturnal"])

    def test_a_caption_in_the_users_language_becomes_english_descriptors(self):
        fields = descriptors.extract_fields("Rock con guitarra eléctrica y batería, enérgico, 140 bpm")
        self.assertEqual(
            (fields.genre, fields.instruments, fields.mood), ("Rock", ["electric guitar", "drums"], ["energetic"])
        )

    def test_instruments_change_one_by_one(self):
        plan = Director(station(curve="linear")).plan()
        for before, after in zip(plan, plan[1:]):
            changed = set(before.fields.instruments) ^ set(after.fields.instruments)
            self.assertLessEqual(len(changed), 3, (before.fields, after.fields))
        for segment in plan:
            self.assertTrue(2 <= len(segment.fields.instruments) <= 7)

    def test_captions_have_a_sensible_length_and_no_contradictions(self):
        for segment in Director(station()).plan():
            self.assertTrue(150 <= len(segment.caption) <= 450, segment.caption)
            # The closing sentence asks for a sparse intro whatever the mood is.
            found = set(descriptors.tokens(segment.caption.split("Opens with")[0]))
            self.assertFalse(
                0 < segment.t < 1 and found & descriptors.CALM and found & descriptors.LIVELY, segment.caption
            )

    def test_the_ends_are_the_users_own_words(self):
        plan = Director(station()).plan()
        self.assertIn(START["caption"], plan[0].caption)
        self.assertIn(END["caption"], plan[-1].caption)

    def test_the_text_limit_holds_with_long_lyrics(self):
        line = "[Verse {}]\n" + "\n".join(["a fairly long line to sing tonight"] * 8)
        lyrics = "\n\n".join(line.format(i) for i in range(12))
        plan = Director(station(start={**START, "lyrics": lyrics}, end={**END, "lyrics": lyrics})).plan()
        self.assertTrue(all(len(s.caption) + len(s.lyrics) <= 4096 for s in plan))
        with self.assertRaises(ValueError):
            station(start={**START, "lyrics": "x" * 4096})


class Journey(unittest.TestCase):
    def test_the_same_seed_gives_the_same_plan(self):
        self.assertEqual(Director(station()).plan(), Director(station()).plan())
        self.assertNotEqual(Director(station()).plan(), Director(station(seed=5)).plan())

    def test_durations_add_up_to_the_requested_total(self):
        plan = Director(station()).plan()
        total = sum(s.duration for s in plan) - 6 * (len(plan) - 1)
        self.assertAlmostEqual(total, 3600, delta=15)
        self.assertTrue(all(120 <= s.duration <= 240 for s in plan))

    def test_shorter_songs_are_made_up_for_later(self):
        director = Director(station())
        director.extend(5)
        for segment in director.segments:
            segment.status, segment.enter, segment.leave = DONE, 0, 130
        director.plan()
        total = sum(director.length(s) for s in director.segments) - 6 * (len(director.segments) - 1)
        self.assertAlmostEqual(total, 3600, delta=30)

    def test_lyrics_move_from_one_prompt_to_the_other(self):
        before = "\n\n".join(f"[Verse {i}]\nrain number {i}" for i in range(4))
        after = "\n\n".join(f"[Verse {i}]\nneon number {i}" for i in range(4))
        plan = Director(station(start={**START, "lyrics": before}, end={**END, "lyrics": after})).plan()
        self.assertNotIn("neon", plan[0].lyrics)
        self.assertNotIn("rain", plan[-1].lyrics)
        middle = plan[len(plan) // 2].lyrics
        self.assertTrue("rain" in middle and "neon" in middle, middle)
        for segment in plan:
            self.assertTrue(segment.lyrics.startswith("[Intro - Instrumental"))
            self.assertIn("Fades Out]", segment.lyrics.splitlines()[-1])

    def test_an_instrumental_start_stays_instrumental(self):
        plan = Director(station(end={**END, "lyrics": "[Chorus]\nneon"})).plan()
        self.assertFalse(is_sung(plan[0].lyrics))
        self.assertTrue(is_sung(plan[-1].lyrics))

    def test_the_instrumental_mode_has_no_voice_and_no_words(self):
        sung = "[Verse 1 - Soft Voice]\nrain on the river"
        start = {"caption": "Dream pop, soft female vocal, chorus guitars, warm pads, calm", "lyrics": sung}
        end = {"caption": "Synthwave with male vocals, analog synths, gated drums, energetic", "lyrics": sung}
        for segment in Director(station(start=start, end=end, vocals="instrumental", segments=8)).plan():
            self.assertFalse(is_sung(segment.lyrics))
            self.assertIn("Instrumental, no vocals", segment.caption)
            self.assertNotRegex(segment.caption, "female|male")

    def test_a_new_destination_keeps_what_is_already_being_made(self):
        director = Director(station())
        director.extend(6)
        for segment in director.segments[:3]:
            segment.status = PLAYING
        kept = director.segments[:3]
        director.redirect(Prompt("Bossa nova, nylon guitar, soft brushed drums, relaxed", bpm=80, keyscale="G major"))
        director.extend(40)
        self.assertEqual(director.segments[:3], kept)
        self.assertEqual([s.index for s in director.segments], list(range(len(director.segments))))
        last = director.segments[-1]
        self.assertEqual((last.bpm, last.keyscale, last.t), (80, "G major", 1))
        self.assertLessEqual(abs(director.segments[3].bpm - kept[-1].bpm), 7)

    def test_freezing_holds_the_style_and_then_the_journey_goes_on(self):
        director = Director(station(segments=10, curve="linear"))
        director.extend(4)
        for segment in director.segments:
            segment.status = DONE
        director.freeze(True)
        director.extend(7)
        held = director.segments[3:]
        self.assertEqual(len({(s.caption, s.bpm, s.keyscale) for s in held}), 1)
        self.assertEqual(len({s.seed for s in held}), 4)
        for segment in director.segments:
            segment.status = DONE
        director.freeze(False)
        director.extend(100)
        self.assertEqual(len(director.segments), 13)
        self.assertEqual(director.segments[-1].bpm, 128)

    def test_tempo_and_key_the_user_left_out_come_from_the_first_song(self):
        director = Director(station(start={"caption": START["caption"]}, end={"caption": END["caption"], "bpm": 110}))
        director.extend(3)
        self.assertIsNone(director.segments[0].bpm)
        director.segments[0].status = PLAYING
        director.learn({"bpm": 90, "keyscale": "G# minor", "timesignature": "4"})
        director.extend(60)
        self.assertLessEqual(director.segments[1].bpm, 98)
        self.assertEqual((director.segments[-1].bpm, director.segments[-1].keyscale), (110, "G# minor"))

    def test_loops(self):
        ended = Director(station(segments=4))
        ended.extend(50)
        self.assertEqual(len(ended.segments), 4)
        back = Director(station(segments=12, loop="restart"))
        back.extend(24)
        self.assertEqual([back.segments[i].bpm for i in (0, 11, 22)], [72, 128, 72])
        for mode in ("new-destination", "drift"):
            director = Director(station(segments=6, loop=mode, **({"end": None} if mode == "drift" else {})))
            director.extend(30)
            self.assertEqual(len(director.segments), 30)
            self.assertGreater(len({leg.end.fields.genre for leg in director.legs}), 2)

    def test_wrong_stations_are_refused(self):
        for changes in (
            {"curve": "zigzag"}, {"curve": [[0, 0], [0.5, 2], [1, 1]]}, {"end": None}, {"segment_seconds": [200, 100]},
            {"start": {"caption": " "}}, {"crossfade_seconds": 60}, {"start": {**START, "keyscale": "sol menot"}},
            {"transition": "continue"}, {"total_minutes": "long"}, {"loop": "forever"},
        ):  # fmt: skip
            with self.assertRaises(ValueError, msg=changes):
                station(**changes)

    def test_plan_only_prints_the_segments(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = main(["--plan-only", "--start", "Solo piano, calm", "--end", "Big band jazz", "--segments", "5"])
        self.assertEqual((code, len(json.loads(out.getvalue())["segments"])), (0, 5))


if __name__ == "__main__":
    unittest.main()
