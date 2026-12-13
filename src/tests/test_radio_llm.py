"""The radio's optional language model: accepted answers, fallbacks, and music that never waits for words."""

import json
import logging
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from radio import llm
from radio.director import is_sung
from radio.scheduler import Radio
from radio.schema import Prompt, Station

from tests.test_radio_scheduler import SimulatedService

CAPTION = "Ambient electronica with a faint techno pulse. Warm pads, felt piano and a rumbling bass. Calm, with a hint of drive."
SONG = {"caption": CAPTION, "lyrics": "[Verse 1 - Soft Voice]\nthe river turns to light\n\n[Outro - Fades]"}


def radio(source, **changes):
    values = {
        "start": {"caption": "Ambient, warm pads, felt piano, calm", "bpm": 72, "keyscale": "D minor"},
        "end": {"caption": "Techno, driving kick, rumbling bass, energetic", "bpm": 100, "keyscale": "A minor"},
        "segments": 8,
        "segment_seconds": [120, 180],
    }
    service = SimulatedService()
    clock = lambda: service.now  # noqa: E731
    return Radio(Station.parse({**values, **changes}), service, writer=llm.Scribe(source, clock), clock=clock), service


class Source:
    name = "test:model"

    def __init__(self, *answers, gate=None):
        self.answers, self.calls, self.gate = list(answers), [], gate

    def write(self, *arguments):
        self.calls.append(arguments)
        if self.gate:
            self.gate.wait(10)
        answer = self.answers[min(len(self.calls), len(self.answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer


class Answers(unittest.TestCase):
    def segment(self):
        director = radio(Source(SONG))[0].director
        return director.segments[1]

    def test_text_around_the_json_is_ignored(self):
        self.assertEqual(llm.parsed('<think>{"no": 1}</think>Sure:\n```json\n{"caption": "a"}\n```'), {"caption": "a"})
        for text in ("", "no json", "{broken", "[1]"):
            with self.assertRaises(ValueError):
                llm.parsed(text)

    def test_edges_for_the_crossfade_are_added(self):
        caption, lyrics = llm.checked(SONG, self.segment(), True)
        self.assertIn("slowly fades to silence", caption)
        self.assertTrue(lyrics.startswith("[Intro"))
        self.assertEqual(lyrics.count("[Outro"), 1)

    def test_an_instrumental_gets_no_words(self):
        caption, lyrics = llm.checked(SONG, self.segment(), False)
        self.assertTrue(caption.startswith("Instrumental"))
        self.assertFalse(is_sung(lyrics))
        with self.assertRaises(ValueError):
            llm.checked({**SONG, "caption": f"{CAPTION} A soft female vocal enters."}, self.segment(), False)

    def test_unusable_answers_are_refused(self):
        for answer in (
            {}, {"caption": CAPTION}, {"caption": "short", "lyrics": ""}, {"caption": CAPTION, "lyrics": "[Verse]"},
            {"caption": "x" * 900, "lyrics": "la"}, {"caption": CAPTION, "lyrics": "[Verse]\n" + "la la\n" * 900},
        ):  # fmt: skip
            with self.assertRaises(ValueError, msg=str(answer)[:60]):
                llm.checked(answer, self.segment(), True)


class Writing(unittest.TestCase):
    def setUp(self):
        logging.getLogger("radio").setLevel(logging.CRITICAL)

    def run_for(self, station, service, seconds, wait=True):
        for _ in range(seconds * 2):
            service.now += 0.5
            station.step()
            if wait and station.writer.thread:
                station.writer.thread.join(5)

    def test_texts_are_written_for_the_segments_between_the_ends(self):
        source = Source(SONG)
        station, service = radio(source)
        self.run_for(station, service, 300)
        self.assertEqual([s.writer for s in station.segments[:3]], ["descriptors", "test:model", "test:model"])
        self.assertIn(CAPTION[:60], service.songs[service.order[1]]["request"]["caption"])
        # The music's own values come from the director.
        params = source.calls[0][4]
        self.assertEqual((params["bpm"], params["key"]), (station.segments[1].bpm, station.segments[1].keyscale))

    def test_bad_answers_fall_back_after_two_attempts(self):
        source = Source(ValueError("garbage"))
        station, service = radio(source)
        self.run_for(station, service, 100)
        self.assertEqual(len(source.calls), 2 * len({c[3] for c in source.calls}))
        self.assertGreaterEqual(len(service.order), 2)
        self.assertEqual(station.segments[1].writer, "descriptors")
        self.assertIn("writer-failed", [w["code"] for w in station.snapshot()["warnings"]])

    def test_a_slow_model_does_not_stop_the_music(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        station, service = radio(Source(SONG, gate=gate))
        self.run_for(station, service, 60, wait=False)
        self.assertEqual(len(service.order), 1)  # Only the first song needs no text.
        self.run_for(station, service, 120, wait=False)
        self.assertGreaterEqual(len(service.order), 2)

    def test_a_late_text_is_dropped_when_little_music_is_left(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        station, service = radio(Source(SONG, gate=gate))
        self.run_for(station, service, 75, wait=False)
        first = station.segments[0]
        self.assertEqual((first.complete, len(service.order)), (True, 1))
        station.played(0, first.leave - 20)
        self.run_for(station, service, 2, wait=False)
        self.assertEqual(len(service.order), 2)

    def test_a_sung_station_without_lyrics_has_them_written(self):
        source = Source(SONG)
        station, service = radio(source, vocals="always", language="gl")
        self.assertNotIn("lyrics-needed", [w["code"] for w in station.snapshot()["warnings"]])
        self.run_for(station, service, 60)
        request = service.songs[service.order[0]]["request"]
        self.assertTrue(request["caption"].startswith("Ambient, warm pads"))
        self.assertIn("the river turns to light", request["lyrics"])
        self.assertEqual(source.calls[0][4]["language"], "Galician")

    def test_a_text_for_a_replaced_segment_is_not_used(self):
        gate = threading.Event()
        station, service = radio(Source(SONG, gate=gate))
        self.run_for(station, service, 10, wait=False)
        replaced = station.segments[1]
        station.redirect(Prompt("Bossa nova, nylon guitar, brushed drums, relaxed", bpm=80))
        gate.set()
        deadline = time.monotonic() + 5
        while station.writer.thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(replaced.writer, "descriptors")
        self.run_for(station, service, 100)
        self.assertEqual(station.segments[1].writer, "test:model")


class Servers(unittest.TestCase):
    def setUp(self):
        seen = self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path, body, self.headers.get("Authorization")))
                message = {"content": json.dumps(SONG)}
                reply = json.dumps({"message": message, "choices": [{"message": message}]}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(reply)))
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.address = f"http://127.0.0.1:{server.server_address[1]}"

    def test_both_servers_are_asked_for_json(self):
        start, end = Prompt("Ambient"), Prompt("Techno")
        for choice, path in (("ollama:qwen3:8b", "/api/chat"), ("llama.cpp:big", "/v1/chat/completions")):
            source = llm.writer(choice, self.address)
            self.assertEqual(source.write("", start, end, 0.5, {"bpm": 90}), SONG)
            self.assertEqual(self.seen[-1][0], path)
            self.assertEqual(self.seen[-1][1]["model"], choice.partition(":")[2])
            self.assertIsNone(self.seen[-1][2])
        self.assertEqual(self.seen[0][1]["options"]["num_gpu"], 0)

    def test_choices(self):
        self.assertIsNone(llm.writer("none"))
        for choice in ("ollama", "ollama:", "other:model"):
            with self.assertRaises(ValueError):
                llm.writer(choice)


if __name__ == "__main__":
    unittest.main()
