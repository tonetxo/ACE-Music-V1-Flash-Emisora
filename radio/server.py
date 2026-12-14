"""The station's page and its small API, on this computer only."""

from __future__ import annotations

from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import logging
from pathlib import Path
import shutil
import threading
import time
from urllib.parse import parse_qs, urlsplit

from . import llm
from .descriptors import extract_fields
from .export import export, exportable
from .interpolate import CURVES, parse_keys
from .scheduler import Radio
from .schema import Prompt, Station, custom_curve, number
from .service import RATE, Service, ServiceError

log = logging.getLogger("radio")

LARGEST_BODY = 64_000
LONGEST_PCM = 32 * RATE
STOPPING_SECONDS = 60  # The service gives its model processes 30 seconds to end.
SETS = Path.home() / ".local/share/acemusic/radio"
SET_FILES = {"flac": "audio/flac", "cue": "text/plain; charset=utf-8", "json": "application/json; charset=utf-8"}
WEB = Path(__file__).resolve().parents[1] / "src/web"
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2",
}
PAGES = {
    "/radio": "radio/radio.html",
    "/radio.css": "radio/radio.css",
    "/radio.js": "radio/radio.js",
    "/radio-player.js": "radio/player.js",
    "/radio-text.js": "radio/text.js",
    "/radio-worklet.js": "radio/worklet.js",
    "/fonts/michroma.woff2": "radio/fonts/michroma.woff2",
    "/fonts/archivo-narrow-400.woff2": "radio/fonts/archivo-narrow-400.woff2",
    "/fonts/archivo-narrow-600.woff2": "radio/fonts/archivo-narrow-600.woff2",
}


def loopback(host: str) -> bool:
    """Whether a Host header names this computer, as src/crates/acemusic/src/daemon/guard.rs decides it."""
    name = host[: host.find("]") + 1] if host.startswith("[") else host.rpartition(":")[0] or host
    if name.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(name.strip("[]")).is_loopback
    except ValueError:
        return False


class Desk:
    """The one station this process has on the air, and the page that plays it."""

    def __init__(self, service: Service, language_model: str = "none", model_address: str = "", sets: Path = SETS):
        self.service = service
        self.language_model = language_model
        self.model_address = model_address
        self.radio: Radio | None = None
        self.rtf: float | None = None  # Measured by the last station, for a quicker start of the next.
        self.made: set[str] = set()  # Songs asked for by stations that are off the air.
        self.stopping: float | None = None  # When the service was asked to stop.
        self.sets = sets
        self.exported: dict | None = None  # The last set asked for and how far it is.
        self.player = ""  # Only the page where play was pressed last may move the station.
        self.lock = threading.Lock()

    def on_air(self) -> Radio:
        if self.radio is None:
            raise ValueError("No station is on the air")
        return self.radio

    def start(self, data: dict) -> dict:
        station = Station.parse(data.get("station") or {})
        if self.readiness() == "stopping":
            raise ValueError("models-stopping")
        choice = str(data.get("writer") or self.language_model)
        address = self.model_address if choice == self.language_model else ""
        source = llm.writer(choice, address)
        with self.lock:
            self.stop()
            self.radio = Radio(station, self.service, writer=llm.Scribe(source) if source else None, rtf=self.rtf)
            threading.Thread(target=self.radio.run, name="radio", daemon=True).start()
        return self.state()

    def stop(self) -> None:
        if self.radio:
            self.rtf = self.radio.rtf or self.rtf
            self.radio.close()
            self.made |= self.radio.sessions()
            self.radio = None

    def stop_models(self) -> None:
        """End the station and the ACE Music service, which frees the GPU."""
        with self.lock:
            if self.exported and self.exported["status"] == "working":
                raise ValueError("models-exporting")
            try:
                info = self.service.info()
            except ServiceError:
                self.stop()  # Nothing to stop but the station.
                return
            mine = self.made | (self.radio.sessions() if self.radio else set())
            if {*(info.get("running") or []), *(info.get("queued") or [])} - mine:
                raise ValueError("models-busy")
            self.stop()
            self.service.shutdown()
            self.stopping = time.monotonic()
            log.info("The ACE Music service was asked to stop")

    def readiness(self) -> str | None:
        """The service's own word, `stopping` while its models end, or None when it does not answer."""
        try:
            readiness = self.service.info()["readiness"]
        except ServiceError:
            self.stopping = None
            return None
        if self.stopping is not None and time.monotonic() - self.stopping < STOPPING_SECONDS:
            return "stopping"
        self.stopping = None
        return readiness

    def state(self) -> dict:
        radio = self.radio
        if radio:
            return {"on_air": True, "player": self.player, "export": self.exported, **radio.snapshot()}
        return {
            "on_air": False,
            "readiness": self.readiness(),
            "language_model": self.language_model,
            "export": self.exported,
        }

    def post(self, action: str, data: dict) -> dict:
        if action == "start":
            return self.start(data)
        if action == "stop":
            with self.lock:
                self.stop()
            return self.state()
        if action == "stop-models":
            self.stop_models()
            return self.state()
        if action == "fields":
            return vars(extract_fields(str(data.get("caption") or "")[:4096]))
        radio = self.on_air()
        if action == "position":
            player = str(data.get("player") or "")[:64]
            if data.get("claim"):
                self.player = player
            if player == self.player and "index" in data:
                radio.played(int(data["index"]), float(data["seconds"]))
        elif action == "destination":
            curve = data.get("curve")
            if curve is not None and curve not in CURVES:
                curve = custom_curve(curve)
            count = number(data.get("segments"), "segments", 2, 1000, integer=True)
            radio.redirect(Prompt.parse(data.get("end"), "end"), curve, count, parse_keys(data.get("keys")))
        elif action == "like":
            radio.like(self.index(radio, data))
        elif action == "freeze":
            radio.freeze(bool(data.get("frozen")))
        elif action == "edit":
            radio.edit(self.index(radio, data), bool(data.get("open")))
        elif action == "lyrics":
            radio.rewrite(self.index(radio, data), str(data.get("lyrics") or ""))
        elif action == "export":
            self.export(radio)
        elif action == "save":
            radio.save(self.index(radio, data))
        else:
            raise LookupError(action)
        return self.state()

    def export(self, radio: Radio) -> None:
        """Write the songs finished so far to a file, while the station goes on."""
        with self.lock:
            if self.exported and self.exported["status"] == "working":
                raise ValueError("A set is being exported already")
            with radio.lock:
                songs = [replace(segment) for segment in exportable(radio.segments)]
            if not songs:
                raise ValueError("There is no finished song to export yet")
            path = self.sets / time.strftime("radio-%Y%m%d-%H%M%S.flac")
            state = self.exported = {"status": "working", "done": 0, "total": len(songs), "path": str(path)}

        def work():
            try:
                export(radio.station, songs, self.service, path, lambda done: state.update(done=done))
                state["status"] = "done"
            except Exception as error:  # The page must learn of any failure of this thread.
                log.exception("Export")
                state.update(status="failed", error=str(error))

        threading.Thread(target=work, name="export", daemon=True).start()

    def set_file(self, kind: str) -> tuple[Path, str]:
        if kind not in SET_FILES or not self.exported or self.exported["status"] != "done":
            raise LookupError(kind)
        return Path(self.exported["path"]).with_suffix(f".{kind}"), SET_FILES[kind]

    @staticmethod
    def index(radio: Radio, data: dict) -> int:
        index = int(data.get("index", -1))
        if not 0 <= index < len(radio.segments):
            raise ValueError("No such song")
        return index

    def session(self, query: dict) -> tuple[Radio, str]:
        radio = self.on_air()
        session = radio.segments[self.index(radio, query)].session_id
        if session is None:
            raise ValueError("This song has not been made yet")
        return radio, session

    def pcm(self, query: dict) -> bytes:
        _, session = self.session(query)
        start, end = int(query["start"]), int(query["end"])
        if not 0 <= start < end <= start + LONGEST_PCM:
            raise ValueError("The range must have between 1 sample and 32 seconds")
        return self.service.pcm(session, start, end)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    desk: Desk

    def refused(self) -> str | None:
        """The same rules as the service: only loopback names, and changes only from this page."""
        host = (self.headers.get("Host") or "").strip()
        if not host or not loopback(host):
            return "Host not allowed"
        origin = self.headers.get("Origin")
        if self.command == "POST" and origin is not None:
            scheme, _, authority = origin.rstrip("/").partition("://")
            if scheme not in ("http", "https") or authority.lower() != host.lower():
                return "Cross-origin request refused"
        return None

    def answer(self, action) -> None:
        refused = self.refused()
        if refused:
            # The body is left unread, so the connection cannot be used again.
            self.close_connection = True
            self.reply({"error": refused}, 403)
            return
        try:
            action()
        except KeyError as error:
            self.reply({"error": f"{error.args[0]} is required"}, 400)
        except LookupError:
            self.reply({"error": "Not found"}, 404)
        except (ValueError, TypeError) as error:
            self.reply({"error": str(error)}, 400)
        except ServiceError as error:
            self.reply({"error": str(error)}, error.status or 502)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def do_GET(self) -> None:
        self.answer(self.get)

    def do_POST(self) -> None:
        self.answer(self.post)

    def get(self) -> None:
        url = urlsplit(self.path)
        query = {name: values[-1] for name, values in parse_qs(url.query).items()}
        if url.path == "/":
            self.send_response(302)
            self.send_header("Location", "/radio")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif url.path in PAGES:
            path = WEB / PAGES[url.path]
            self.reply(path.read_bytes(), media=TYPES[path.suffix])
        elif url.path == "/api/radio":
            self.reply(self.desk.state())
        elif url.path == "/api/radio/models":
            self.reply({"providers": llm.providers(), "chosen": self.desk.language_model})
        elif url.path == "/api/radio/pcm":
            self.reply(self.desk.pcm(query), media="application/octet-stream")
        elif url.path == "/api/radio/song":
            self.song(query)
        elif url.path == "/api/radio/set":
            path, media = self.desk.set_file(query.get("kind", "flac"))
            with path.open("rb") as source:
                self.send_response(200)
                self.send_header("Content-Type", media)
                self.send_header("Content-Length", str(path.stat().st_size))
                self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
                self.end_headers()
                shutil.copyfileobj(source, self.wfile, 1 << 20)
        else:
            raise LookupError(url.path)

    def song(self, query: dict) -> None:
        """The song's own file from the library, at the service's listening level."""
        _, session = self.desk.session(query)
        with self.desk.service.open(f"/api/sessions/{session}/flac") as source:
            self.send_response(200)
            for name in ("Content-Type", "Content-Length", "Content-Disposition"):
                if source.headers.get(name):
                    self.send_header(name, source.headers[name])
            self.end_headers()
            shutil.copyfileobj(source, self.wfile)

    def post(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 <= length <= LARGEST_BODY:
            self.close_connection = True
            raise ValueError("The request is too large")
        data = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(data, dict):
            raise ValueError("The request must be a JSON object")
        prefix, _, action = urlsplit(self.path).path.rpartition("/")
        if prefix != "/api/radio":
            raise LookupError(self.path)
        self.reply(self.desk.post(action, data))

    def reply(self, content, status: int = 200, media: str = "application/json; charset=utf-8") -> None:
        body = content if isinstance(content, bytes) else json.dumps(content, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, pattern, *values) -> None:
        log.debug(pattern, *values)


def build(desk: Desk, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), type("DeskHandler", (Handler,), {"desk": desk}))
    server.daemon_threads = True
    return server
