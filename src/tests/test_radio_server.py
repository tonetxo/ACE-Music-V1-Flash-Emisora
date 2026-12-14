"""The station page's server: files, who may ask, and the listener's requests."""

import http.client
import json
import logging
from pathlib import Path
import tempfile
import threading
import time
import unittest

from radio.server import PAGES, Desk, build
from radio.service import RATE, ServiceError

from tests.test_radio_scheduler import SimulatedService

STATION = {
    "start": {"caption": "Ambient, warm pads, felt piano, calm", "bpm": 72, "keyscale": "D minor"},
    "end": {"caption": "Techno, driving kick, rumbling bass, energetic", "bpm": 100, "keyscale": "sol menor"},
    "segments": 8,
}


class Server(unittest.TestCase):
    def setUp(self):
        logging.getLogger("radio").setLevel(logging.CRITICAL)
        self.service = SimulatedService()
        self.info = {"readiness": "ready", "running": [], "queued": []}
        self.shutdowns = 0
        self.service.info = self.answer
        self.service.shutdown = self.shutdown
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.desk = Desk(self.service, sets=Path(temporary.name))
        server = build(self.desk, 0)
        self.port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.desk.stop)

    def answer(self):
        if self.info is None:
            raise ServiceError("Connection refused")
        return self.info

    def shutdown(self):
        self.shutdowns += 1

    def ask(self, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        data = None if body is None else json.dumps(body)
        connection.request("GET" if body is None else "POST", path, data, headers)
        reply = connection.getresponse()
        content = reply.read()
        if "json" in (reply.headers.get("Content-Type") or ""):
            content = json.loads(content)
        return reply.status, content

    def wait(self, predicate):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if predicate():
                return
            self.desk.radio.woken.set()
            time.sleep(0.02)
        self.fail("Timed out")

    def test_the_page_and_its_files(self):
        for path in PAGES:
            status, content = self.ask(path)
            self.assertEqual((status, bool(content)), (200, True), path)
        self.assertEqual(self.ask("/")[0], 302)
        for path in ("/app.js", "/../README.md", "/fonts/", "/api/other"):
            self.assertEqual(self.ask(path)[0], 404, path)

    def test_only_this_computer_and_this_page_may_ask(self):
        own = f"127.0.0.1:{self.port}"
        self.assertEqual(self.ask("/api/radio", Host="evil.example")[0], 403)
        self.assertEqual(self.ask("/api/radio", Host="127.0.0.1.evil.example")[0], 403)
        self.assertEqual(self.ask("/api/radio", Host="localhost")[0], 200)
        for origin in ("https://evil.example", "http://127.0.0.1:1", "null"):
            self.assertEqual(self.ask("/api/radio/start", {"station": STATION}, Host=own, Origin=origin)[0], 403)
        self.assertIsNone(self.desk.radio)
        self.assertEqual(self.ask("/api/radio/stop", {}, Host=own, Origin=f"http://{own}")[0], 200)

    def test_a_station_from_start_to_stop(self):
        self.assertEqual(self.ask("/api/radio")[1]["readiness"], "ready")
        status, state = self.ask("/api/radio/start", {"station": STATION})
        self.assertEqual((status, state["on_air"], state["station"]["end"]["keyscale"]), (200, True, "G minor"))
        self.assertEqual(len(state["legs"][0]["bpm"]), 8)
        self.wait(lambda: self.service.order)
        self.service.now = 400
        self.wait(lambda: self.desk.radio.segments[0].complete)
        status, pcm = self.ask(f"/api/radio/pcm?index=0&start=0&end={RATE}")
        self.assertEqual((status, len(pcm)), (200, RATE * 8))

        # The page where play was pressed moves the station; another one does not.
        self.ask("/api/radio/position", {"player": "one", "claim": True})
        self.ask("/api/radio/position", {"player": "one", "index": 0, "seconds": 12.5})
        self.ask("/api/radio/position", {"player": "two", "index": 0, "seconds": 99})
        state = self.ask("/api/radio")[1]
        self.assertEqual((state["current"], state["position"], state["player"]), (0, 12.5, "one"))

        self.assertTrue(self.ask("/api/radio/save", {"index": 0})[1]["segments"][0]["saved"])
        self.assertTrue(self.ask("/api/radio/freeze", {"frozen": True})[1]["frozen"])
        state = self.ask("/api/radio/destination", {"end": {"caption": "Bossa nova, nylon guitar", "bpm": 90}})[1]
        self.assertEqual((state["frozen"], state["legs"][-1]["bpm"][-1]), (False, 90))
        going = {"end": {"caption": "Bossa nova"}, "keys": "Em, G"}
        self.assertEqual(self.ask("/api/radio/destination", going)[1]["legs"][-1]["keyscale"][-1], "G major")
        self.assertEqual(self.ask("/api/radio/destination", {**going, "keys": "Em, H"})[0], 400)
        self.assertEqual(self.ask("/api/radio/like", {"index": 0})[1]["legs"][-1]["bpm"][-1], 72)
        self.assertFalse(self.ask("/api/radio/stop", {})[1]["on_air"])

    def test_the_set_so_far_is_exported_while_the_station_plays(self):
        self.assertEqual(self.ask("/api/radio/set?kind=flac")[0], 404)
        self.ask("/api/radio/start", {"station": STATION})
        self.assertEqual(self.ask("/api/radio/export", {})[0], 400)
        self.wait(lambda: self.service.order)
        self.service.now = 400
        self.wait(lambda: self.desk.radio.segments[0].complete)
        self.assertEqual(self.ask("/api/radio/export", {})[0], 200)
        self.wait(lambda: self.ask("/api/radio")[1]["export"]["status"] == "done")
        self.assertEqual(self.ask("/api/radio/set?kind=flac")[1][:4], b"fLaC")
        self.assertGreaterEqual(len(self.ask("/api/radio/set?kind=json")[1]["songs"]), 1)
        self.assertEqual(self.ask("/api/radio/set?kind=../x")[0], 404)

    def test_the_models_are_stopped_with_the_station(self):
        self.ask("/api/radio/start", {"station": STATION})
        self.wait(lambda: self.service.order)
        self.info["running"] = [self.desk.radio.segments[0].session_id]
        status, state = self.ask("/api/radio/stop-models", {})
        self.assertEqual((status, state["on_air"], state["readiness"], self.shutdowns), (200, False, "stopping", 1))
        self.assertEqual(self.ask("/api/radio/start", {"station": STATION})[1]["error"], "models-stopping")
        self.info = None  # The models have ended.
        self.assertIsNone(self.ask("/api/radio")[1]["readiness"])
        self.assertEqual(self.ask("/api/radio/stop-models", {})[0], 200)
        self.info = {"readiness": "warming"}  # Started again by hand.
        self.assertEqual(self.ask("/api/radio")[1]["readiness"], "warming")
        self.assertEqual(self.shutdowns, 1)

    def test_the_models_go_on_while_others_need_them(self):
        self.ask("/api/radio/start", {"station": STATION})
        self.info["queued"] = ["f" * 32]
        self.assertEqual(self.ask("/api/radio/stop-models", {})[1]["error"], "models-busy")
        self.info["queued"] = []
        self.desk.exported = {"status": "working"}
        self.assertEqual(self.ask("/api/radio/stop-models", {})[1]["error"], "models-exporting")
        self.assertEqual((self.shutdowns, self.ask("/api/radio")[1]["on_air"]), (0, True))

    def test_lyrics_are_edited(self):
        self.ask("/api/radio/start", {"station": {**STATION, "vocals": "always"}})
        self.assertEqual(self.ask("/api/radio/edit", {"index": 2, "open": True})[0], 200)
        state = self.ask("/api/radio/lyrics", {"index": 2, "lyrics": "[Verse]\nover the hill"})[1]
        self.assertEqual((state["segments"][2]["sung"], state["segments"][2]["writer"]), (True, "listener"))
        self.assertEqual(self.ask("/api/radio/lyrics", {"index": 2, "lyrics": "[Verse]"})[1]["error"], "lyrics-empty")
        self.assertEqual(self.ask("/api/radio/edit", {"index": 99, "open": True})[0], 400)

    def test_wrong_requests_are_explained(self):
        self.assertIn("No station", self.ask("/api/radio/like", {"index": 0})[1]["error"])
        status, reply = self.ask("/api/radio/start", {"station": {**STATION, "curve": "zigzag"}})
        self.assertEqual((status, "curve" in reply["error"]), (400, True))
        self.assertEqual(self.ask("/api/radio/start", {"station": STATION, "writer": "ollama"})[0], 400)
        self.ask("/api/radio/start", {"station": STATION})
        for path in ("pcm?index=0&start=0", "pcm?index=50&start=0&end=9", "pcm?index=3&start=0&end=9"):
            self.assertEqual(self.ask(f"/api/radio/{path}")[0], 400, path)
        self.assertEqual(self.ask("/api/radio/nothing", {})[0], 404)
        self.assertEqual(self.ask("/api/radio/start", {"station": "x" * 70_000})[0], 400)

    def test_parts_of_a_caption(self):
        fields = self.ask("/api/radio/fields", {"caption": "Lo-fi hip hop, dusty drums, Rhodes piano, mellow"})[1]
        self.assertEqual((fields["genre"], fields["mood"]), ("Lo-fi hip hop", ["mellow"]))


if __name__ == "__main__":
    unittest.main()
