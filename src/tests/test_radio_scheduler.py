"""The radio's queue: against a simulated service with its own clock, and the real one without models."""

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import numpy as np

from radio import audio
from radio.schema import DONE, FAILED, PLANNED, READY, Prompt, Station
from radio.scheduler import Radio, start_margin
from radio.server import Desk
from radio.service import RATE, Service, ServiceError

ROOT = Path(__file__).resolve().parents[2]
BINARY = ROOT / "target/debug/acemusic"
FIXTURE = ROOT / "src/tests/cli/model_fixture.py"
START = {"caption": "Ambient electronica, warm pads, felt piano, calm", "bpm": 72, "keyscale": "D minor"}
END = {"caption": "Techno, driving kick, rumbling bass, energetic", "bpm": 110, "keyscale": "A minor"}


def station(**changes):
    values = {"start": START, "end": END, "segments": 12, "segment_seconds": [120, 180], "seed": 100}
    return Station.parse({**values, **changes})


class SimulatedService:
    """Writes one song at a time at `rtf` times real time, on a clock the test moves."""

    def __init__(self, rtf=2.5, latency=8.0, fail=(), short=(), silent=()):
        self.now, self.rtf, self.latency = 0.0, rtf, latency
        self.fail, self.short, self.silent = set(fail), set(short), set(silent)
        self.songs, self.order, self.stopped, self.down = {}, [], [], False

    def check(self):
        if self.down:
            raise ServiceError("Connection refused")

    def workspace(self, name):
        self.check()
        return "workspace"

    def create(self, request):
        self.check()
        identity = f"{len(self.order):032x}"
        before = max((song["ends"] for song in self.songs.values()), default=0.0)
        begins = max(self.now, before)
        seconds = request["duration"] * (0.2 if request["seed"] in self.short else 0.95)
        ends = begins + self.latency + seconds / self.rtf
        self.songs[identity] = dict(request=request, begins=begins, ends=ends, seconds=seconds)
        self.order.append(identity)
        return identity

    def update(self, session, **entry):
        self.check()
        self.songs[session].update(entry)

    def stop(self, session):
        self.stopped.append(session)

    def events(self, session, since):
        self.check()
        song = self.songs[session]
        if self.now < song["begins"]:
            raise ServiceError("No such file or directory (os error 2)")  # As the real one answers.
        events = [{"event": "status", "status": "running"}]
        asked = song["request"]
        plan = {"bpm": asked.get("bpm", 90), "keyscale": asked.get("keyscale", "E minor"), "timesignature": "4"}
        events.append({"event": "metadata", "metadata": plan})
        status = "running"
        if asked["seed"] in self.fail:
            status = "failed"
            events.append({"event": "error", "message": "Out of memory"})
        else:
            end = 0.0
            while end < song["seconds"]:
                end = min(song["seconds"], end + 20.48)
                elapsed = self.latency + end / self.rtf
                if song["begins"] + elapsed > self.now + 1e-6:
                    break
                events.append({"event": "audio", "end": round(end * RATE), "elapsed": elapsed})
            if self.now >= song["ends"] - 1e-6:
                status = "complete"
        numbered = [dict(event, seq=i + 1) for i, event in enumerate(events)]
        return {"status": status, "events": numbered[since:]}

    def pcm(self, session, start, end):
        value = 0.0 if self.songs[session]["request"]["seed"] in self.silent else 0.2
        return np.full((end - start, 2), value, dtype="<f4").tobytes()


class Listener:
    """Plays like the page does: overlaps songs, and counts the seconds without any."""

    def __init__(self, radio, service):
        self.radio, self.service = radio, service
        self.index, self.position, self.gap, self.longest_gap = -1, 0.0, 0.0, 0.0

    def following(self):
        for segment in self.radio.segments[self.index + 1 :]:
            if segment.status != FAILED:
                return segment if segment.status == READY else None

    def tick(self, seconds):
        self.service.now += seconds
        self.radio.step()
        if self.index >= 0:
            playing = self.radio.segments[self.index]
            self.position += seconds
            limit = playing.leave if playing.complete else playing.available
            if self.position >= limit:
                self.gap += 0 if self.ended() else self.position - limit
                self.position = limit
            self.radio.played(self.index, self.position)
            if not playing.complete or self.position < playing.leave - self.radio.station.crossfade_seconds:
                self.longest_gap = max(self.longest_gap, self.gap)
                return
        following = self.following()
        if following:
            self.longest_gap, self.gap = max(self.longest_gap, self.gap), 0.0
            self.index, self.position = following.index, following.enter
            self.radio.played(self.index, self.position)

    def ended(self):
        return self.radio.finished

    def listen(self, seconds):
        until = self.service.now + seconds
        while self.service.now < until:
            self.tick(0.5)


def on_air(changes=None, **service):
    simulated = SimulatedService(**service)
    radio = Radio(station(**(changes or {})), simulated)
    return radio, simulated, Listener(radio, simulated)


class Queue(unittest.TestCase):
    def setUp(self):
        import logging

        logging.getLogger("radio").setLevel(logging.CRITICAL)

    def test_the_whole_journey_plays_without_gaps(self):
        radio, service, listener = on_air()
        listener.listen(3000)
        self.assertTrue(radio.finished)
        self.assertEqual((listener.index, listener.longest_gap), (11, 0))
        self.assertEqual([service.songs[i]["request"]["seed"] for i in service.order], list(range(100, 112)))
        self.assertTrue(all(song["request"]["abc"] is False for song in service.songs.values()))
        self.assertTrue(all(segment.status == DONE for segment in radio.segments[:-1]))

    def test_the_lookahead_is_kept_and_not_exceeded(self):
        radio, service, listener = on_air({"lookahead_segments": 3})
        for _ in range(2000):
            service.now += 1
            radio.step()
        # Nobody pressed play: the first song and three more.
        self.assertEqual(len(service.order), 4)
        self.assertEqual([s.status for s in radio.segments[:5]], [READY] * 4 + [PLANNED])
        listener.listen(200)
        self.assertEqual(len(service.order), 5 + (listener.index > 1))

    def test_one_song_at_a_time_reaches_the_service(self):
        radio, service, listener = on_air()
        for _ in range(1500):
            listener.tick(0.5)
            waiting = [i for i in service.order if service.now < service.songs[i]["begins"]]
            self.assertEqual(waiting, [])

    def test_a_failed_song_is_made_again_with_another_seed(self):
        radio, service, listener = on_air(fail=[103])
        listener.listen(3000)
        self.assertEqual((listener.index, listener.longest_gap), (11, 0))
        self.assertEqual(radio.segments[3].seed, 103 + 1_000_003)

    def test_a_song_that_fails_twice_is_left_out(self):
        radio, service, listener = on_air(fail=[103, 103 + 1_000_003])
        listener.listen(3000)
        self.assertEqual(radio.segments[3].status, FAILED)
        self.assertEqual(radio.segments[3].error, "Out of memory")
        self.assertEqual((listener.index, listener.longest_gap), (11, 0))

    def test_short_and_silent_songs_are_made_again(self):
        for fault in ("short", "silent"):
            radio, service, listener = on_air(**{fault: [102]})
            listener.listen(1200)
            self.assertEqual(radio.segments[2].seed, 102 + 1_000_003, fault)
            self.assertEqual(listener.longest_gap, 0)

    def test_playback_starts_before_the_first_song_is_finished(self):
        radio, service, listener = on_air()
        while listener.index < 0:
            listener.tick(0.5)
        self.assertLess(service.now, service.songs[service.order[0]]["ends"] - 30)
        listener.listen(120)
        self.assertEqual(listener.longest_gap, 0)

    def test_a_slow_machine_is_told_and_gets_longer_songs(self):
        radio, service, listener = on_air({"segments": 8}, rtf=1.05)
        listener.listen(1500)
        self.assertIn("slow", [w["code"] for w in radio.snapshot()["warnings"]])
        self.assertEqual(radio.segments[-1].duration, 180)

    def test_a_new_destination_is_heard_within_the_lookahead(self):
        radio, service, listener = on_air()
        listener.listen(400)
        current = radio.current
        radio.redirect(Prompt("Bossa nova, nylon guitar, brushed drums", bpm=90, keyscale="G major"))
        first = next(s for s in radio.segments if s.leg == 1)
        self.assertLessEqual(first.index, current + radio.station.lookahead_segments + 1)
        listener.listen(3000)
        self.assertEqual((radio.segments[-1].bpm, radio.segments[-1].keyscale), (90, "G major"))
        self.assertEqual(listener.longest_gap, 0)

    def test_the_service_may_come_back(self):
        radio, service, listener = on_air()
        listener.listen(300)
        service.down = True
        listener.listen(20)
        self.assertIn("refused", radio.snapshot()["service_error"])
        service.down = False
        listener.listen(2600)
        self.assertIsNone(radio.snapshot()["service_error"])
        self.assertEqual((listener.index, listener.longest_gap), (11, 0))

    def test_closing_stops_the_song_being_written(self):
        radio, service, listener = on_air()
        listener.listen(15)
        radio.close()
        self.assertEqual(service.stopped, [service.order[0]])

    def test_the_margin_covers_the_next_window(self):
        self.assertAlmostEqual(start_margin(2.0, 180), 14.8)
        self.assertEqual(start_margin(0.1, 180), 180)
        self.assertEqual(start_margin(None, 10), 10)


class Measures(unittest.TestCase):
    def test_silence_around_a_song_is_found(self):
        pcm = np.zeros((10 * RATE, 2), np.float32)
        tone = np.sin(np.arange(6 * RATE) * 2 * np.pi * 440 / RATE) * 0.2
        pcm[2 * RATE : 8 * RATE] = tone[:, None]
        found = audio.measure(pcm)
        self.assertEqual((found.enter, found.leave), (2.0, 8.0))
        self.assertTrue(0.35 <= found.gain <= 2)

    def test_the_gain_never_clips_the_peaks(self):
        pcm = np.zeros((5 * RATE, 2), np.float32)
        pcm[::4800] = 0.9
        pcm += np.sin(np.arange(len(pcm)) / 20)[:, None].astype(np.float32) * 0.02
        self.assertLessEqual(audio.measure(pcm).gain * np.abs(pcm).max(), 0.981)

    def test_silence_has_no_length(self):
        found = audio.measure(np.zeros((RATE, 2), np.float32))
        self.assertEqual((found.enter, found.leave, found.gain), (0, 0, 1))


@unittest.skipUnless(BINARY.is_file() and os.name == "posix", "run cargo build --locked first")
class RealService(unittest.TestCase):
    """The Rust service and the Python executor, with computation alone replaced."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        wrapper = root / "python"
        wrapper.write_text(
            f"#!{sys.executable}\nimport runpy,sys\nsys.path.insert(0,{str(ROOT)!r})\n"
            f'runpy.run_path({str(FIXTURE)!r},run_name="__main__")\n'
        )
        wrapper.chmod(0o755)
        (root / "commands.json").write_text(json.dumps({}))
        environment = dict(
            os.environ,
            ACEMUSIC_PYTHON=str(wrapper),
            XDG_CONFIG_HOME=str(root / "config"),
            PYTHONPATH=str(ROOT),
        )
        command = [str(BINARY), "serve", "--out", str(root / "audio"), "--port", str(port)]
        command += ["--commands", str(root / "commands.json"), "--fixed-window"]
        self.log = (root / "service.log").open("wb")
        self.process = subprocess.Popen(command, env=environment, stdout=self.log, stderr=self.log)
        self.addCleanup(self.stop)
        self.service = Service(f"http://127.0.0.1:{port}")
        self.wait(self.ready)

    def ready(self):
        try:
            return self.service.info()["readiness"] == "ready"
        except ServiceError:
            return False

    def stop(self):
        self.process.send_signal(signal.SIGINT)
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.log.close()

    def wait(self, predicate, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.05)
        self.fail("Timed out")

    def test_songs_are_made_followed_and_read(self):
        radio = Radio(station(segments=4, segment_seconds=[20, 30], crossfade_seconds=2, seed=105), self.service)

        def work():
            radio.step()
            return sum(s.complete for s in radio.segments) == 3

        self.wait(work)
        self.assertEqual([s.status for s in radio.segments], [READY, READY, READY, PLANNED])
        radio.played(1, 1.0)  # One song further on, the last one is due.
        self.wait(lambda: (radio.step(), radio.finished)[1])
        first = radio.segments[0]
        self.assertAlmostEqual(first.leave, first.duration, delta=0.2)
        self.assertGreater(first.gain, 0)
        listing = self.service.call(f"/api/sessions?workspace={radio.workspace}")["sessions"]
        self.assertEqual(len(listing), 4)
        self.assertTrue(listing[-1]["title"].startswith("Radio 01 · "))
        radio.save(0)
        self.assertEqual(self.service.call(f"/api/sessions/{first.session_id}")["song"]["rating"], 1)

    def test_a_song_that_waits_behind_another_is_no_error(self):
        for number in range(3):  # Another station's songs, still in the queue.
            self.service.create({"caption": "Solo piano", "duration": 120, "seed": 105 + number, "abc": False})
        radio = Radio(station(segments=2, segment_seconds=[20, 30], crossfade_seconds=2, seed=105), self.service)
        errors = set()

        def work():
            radio.step()
            errors.add(radio.service_error)
            return radio.segments[0].complete

        self.wait(work)
        self.assertEqual(errors, {None})

    def test_the_service_ends_in_the_middle_of_a_song(self):
        desk = Desk(self.service)
        desk.start({"station": {"start": {"caption": "Ambient"}, "end": {"caption": "Techno"}, "segments": 4}})
        self.addCleanup(desk.stop)
        self.wait(lambda: desk.radio.segments[0].session_id)
        self.assertEqual(desk.post("stop-models", {})["on_air"], False)
        self.wait(lambda: desk.state()["readiness"] is None)
        self.assertEqual(self.process.wait(timeout=10), 0)


if __name__ == "__main__":
    unittest.main()
