"""Themes for the language model, and words the listener changes while the station plays."""

import json
import logging
import threading
import unittest

from radio import llm
from radio.scheduler import EDITING_BUFFER, EDITING_SECONDS, Radio
from radio.schema import LISTENER, PLANNED, Prompt, Station

from tests.test_radio_llm import SONG, Source
from tests.test_radio_scheduler import SimulatedService

WORDS = "[Verse 1]\nthe harbour lights are mine\nI wrote this line"


class Lyrics(unittest.TestCase):
    def setUp(self):
        logging.getLogger("radio").setLevel(logging.CRITICAL)
        self.service = SimulatedService()

    def radio(self, source=None, **changes):
        values = {
            "start": {"caption": "Folk, acoustic guitar, calm", "lyrics": "[Verse]\nover the hill", "bpm": 80},
            "end": {"caption": "Techno, driving kick, energetic", "lyrics": "[Verse]\ninto the night", "bpm": 100},
            "segments": 8,
            "segment_seconds": [120, 180],
            "vocals": "always",
        }
        clock = lambda: self.service.now  # noqa: E731
        scribe = llm.Scribe(source, clock) if source else None
        return Radio(Station.parse({**values, **changes}), self.service, writer=scribe, clock=clock)

    def play(self, radio, seconds, each=lambda: None):
        """A listener who never stops, and the music left at the worst moment."""
        least = 1e9
        for _ in range(int(seconds)):
            self.service.now += 1
            radio.step()
            if radio.current < 0 and radio.playable(radio.segments[0]):
                radio.played(0, 0)
            elif radio.current >= 0:
                song, at = radio.segments[radio.current], radio.position + 1
                if song.complete and at >= song.leave - 6 and radio.playable(radio.segments[radio.current + 1]):
                    radio.played(radio.current + 1, 6)
                else:
                    radio.played(radio.current, at)
                least = min(least, radio.buffered())
            each()
        return least

    def planned(self, radio):
        return next(s for s in radio.segments if s.status == PLANNED)

    def sent(self, segment):
        return self.service.songs[segment.session_id]["request"]

    def test_the_listeners_words_are_sung(self):
        radio = self.radio()
        self.play(radio, 150)
        segment = self.planned(radio)
        radio.rewrite(segment.index, WORDS)
        self.play(radio, 400)
        self.assertIn("I wrote this line", self.sent(segment)["lyrics"])
        self.assertTrue(self.sent(segment)["lyrics"].startswith("[Intro"))
        self.assertIn("[Outro", self.sent(segment)["lyrics"])

    def test_the_song_waits_while_its_words_are_edited_and_the_music_goes_on(self):
        radio = self.radio()
        self.play(radio, 150)
        segment = self.planned(radio)
        radio.edit(segment.index, True)
        waited = []
        least = self.play(radio, 590, lambda: waited.append((segment.status == PLANNED, radio.buffered())))
        self.assertNotEqual(segment.status, PLANNED)  # The listener never finished.
        last = [left for planned, left in waited if planned][-1]
        self.assertAlmostEqual(last, EDITING_BUFFER, delta=5)
        self.assertGreater(least, 20)

    def test_a_forgotten_editor_does_not_hold_the_song_for_ever(self):
        radio = self.radio()
        self.play(radio, 150)
        segment = self.planned(radio)
        radio.edit(segment.index, True)
        self.assertTrue(radio.waits_for_listener(segment))
        self.service.now += EDITING_SECONDS
        self.assertFalse(radio.waits_for_listener(segment))
        radio.edit(segment.index, True)
        radio.edit(segment.index, False)
        self.assertFalse(radio.waits_for_listener(segment))

    def test_a_song_that_was_started_is_refused(self):
        radio = self.radio()
        self.play(radio, 30)
        for change in (lambda: radio.rewrite(0, WORDS), lambda: radio.edit(0, True)):
            with self.assertRaisesRegex(ValueError, "song-started"):
                change()

    def test_words_that_cannot_be_sung_are_refused(self):
        radio = self.radio()
        for text, reason in (
            ("[Verse]\n\n[Chorus]", "lyrics-empty"),
            ("", "lyrics-empty"),
            ("la " * 1400, "lyrics-long"),
        ):
            with self.assertRaisesRegex(ValueError, reason):
                radio.rewrite(1, text)
        self.assertEqual(radio.segments[1].writer, "descriptors")

    def test_an_instrumental_that_gets_words_is_no_longer_described_as_one(self):
        ends = {"start": {"caption": "Folk, acoustic guitar, calm"}, "end": {"caption": "Techno, driving kick, loud"}}
        radio = self.radio(**ends)
        for index in (0, 1):
            self.assertIn("no vocals", radio.segments[index].caption)
            radio.rewrite(index, WORDS)
            self.assertNotIn("no vocals", radio.segments[index].caption.lower())
        self.assertFalse(self.radio(vocals="instrumental").snapshot()["segments"][1]["editable"])

    def test_the_language_model_does_not_replace_them(self):
        gate = threading.Event()
        radio = self.radio(Source(SONG, gate=gate))
        radio.step()  # The first song has its own words; the model begins with the second.
        segment = radio.segments[1]
        self.assertTrue(radio.writer.segment is segment)
        self.assertFalse(radio.editable(segment))  # Its words are still being written.
        radio.director.rewrite(segment, WORDS)
        thread = radio.writer.thread
        gate.set()
        thread.join(10)
        self.assertEqual((segment.writer, "I wrote" in segment.lyrics), (LISTENER, True))
        self.assertTrue(radio.writer.prepare(radio, segment))

    def test_they_survive_a_song_that_fails_before_them(self):
        radio = self.radio(seed=0)
        self.service.fail = {1, 1 + 1_000_003}
        radio.rewrite(2, WORDS)
        self.play(radio, 200)
        self.assertEqual(radio.segments[1].status, "failed")
        self.assertIn("I wrote this line", radio.segments[2].lyrics)

    def test_the_theme_reaches_the_language_model(self):
        start = Prompt.parse({"caption": "Folk", "theme": "  leaving\nhome "}, "start")
        self.assertEqual(start.theme, "leaving home")
        end = Prompt.parse({"caption": "Techno"}, "end")
        sung = json.loads(llm.user_message("", start, end, 0.5, {"sung": True}))
        self.assertEqual((sung["first_style"]["theme"], "theme" in sung["last_style"]), ("leaving home", False))
        self.assertNotIn("leaving", llm.user_message("", start, end, 0.5, {"sung": False}))

    def test_the_theme_stays_when_the_destination_changes(self):
        ends = {"start": {"caption": "Folk, guitar", "theme": "the sea"}, "end": {"caption": "Techno, kick"}}
        radio = self.radio(**ends)
        self.play(radio, 60)
        radio.redirect(Prompt.parse({"caption": "Jazz, piano"}, "end"))
        self.assertEqual(radio.director.legs[-1].start.theme, "the sea")


if __name__ == "__main__":
    unittest.main()
