"""Keeps the next songs of the station written before the current one ends."""

from __future__ import annotations

from collections import deque
from dataclasses import asdict
import logging
import threading
import time

from . import audio, beats
from .director import RETRY_SEED, Director, is_sung
from .interpolate import normalize_key
from .schema import DONE, FAILED, GENERATING, LISTENER, PLANNED, PLAYING, QUEUED, READY, Prompt, Segment, Station
from .service import RATE, Service, ServiceError

log = logging.getLogger("radio")

WORKSPACE = "Radio"
POLL_SECONDS = 1.0
# The service publishes audio a window of 512 frames (20.48 s) at a time.
WINDOW_SECONDS = 20.48
SLOW_RTF = 1.1
SHORTEST_SHARE = 0.5  # A song shorter than this share of what was asked for is made again.
TERMINAL = ("complete", "stopped", "failed", "paused")
BEING_MADE = (QUEUED, GENERATING)


def start_margin(rtf: float | None, duration: float) -> float:
    """Seconds of audio that must exist before a song still being written may start.

    The next window must arrive before the playback reaches the end of this one, with a quarter
    more time for variation. Below real time, what the writing will fall behind is needed too.
    """
    speed = max(0.1, rtf or 1.0)
    return min(duration, WINDOW_SECONDS / speed * 1.25 + 2 + max(0.0, 1 - speed) * duration)


# While the listener edits a song it is not sent, until this little music is left or for this long.
EDITING_BUFFER, EDITING_SECONDS = 60, 600


class Radio:
    """One station on the air. `step` does one round of work; `run` repeats it in a thread.

    Songs go to the service one at a time, because a song waiting in its queue can neither be
    changed nor withdrawn. Everything else stays a plan that the listener can still change.
    """

    def __init__(
        self, station: Station, service: Service, *, writer=None, rtf: float | None = None, clock=time.monotonic
    ):
        self.station = station
        self.service = service
        self.writer = writer
        self.clock = clock
        self.lock = threading.RLock()
        self.director = Director(station)
        self.current = -1  # The segment being played; -1 before the first one starts.
        self.position = 0.0
        self.active: Segment | None = None
        self.sending: Segment | None = None  # Its request is on the way to the service.
        self.editing: tuple[Segment, float] | None = None  # What the listener is editing, and since when.
        self.seen = 0
        self.heard = (0.0, 0.0)  # Seconds elapsed and seconds of audio at the last audio event.
        self.expected_rtf = rtf
        self.speeds: deque[float] = deque(maxlen=4)
        self.attempts: dict[int, int] = {}
        self.abandoned: list[str] = []
        self.workspace: str | None = None
        self.service_error: str | None = None
        self.closed = False
        self.woken = threading.Event()
        self.director.extend(station.lookahead_segments + 2)

    # What the listener sees

    @property
    def segments(self) -> list[Segment]:
        return self.director.segments

    @property
    def rtf(self) -> float | None:
        return sum(self.speeds) / len(self.speeds) if self.speeds else self.expected_rtf

    @property
    def finished(self) -> bool:
        """Whether the last song of the journey has been made."""
        return not self.active and all(s.complete or s.status == FAILED for s in self.segments)

    def playable(self, segment: Segment) -> bool:
        return segment.complete or segment.available >= start_margin(self.rtf, segment.duration)

    def buffered(self) -> float:
        """Seconds of music left to play in the songs that are made."""
        left = -self.position if self.current >= 0 else 0.0
        for segment in self.segments[max(0, self.current) :]:
            if segment.status in (READY, PLAYING):
                left += (segment.leave if segment.complete else segment.available) - segment.enter
        return left

    def joint(self, segment: Segment) -> dict | None:
        """How this song gives way to the next one, once both are finished."""
        following = next((s for s in self.segments[segment.index + 1 :] if s.status != FAILED), None)
        if not segment.complete or segment.status == FAILED or not following or not following.complete:
            return None
        return asdict(beats.joint(segment, following, self.station.crossfade_seconds))

    def snapshot(self) -> dict:
        with self.lock:
            warnings = list(self.director.warnings)
            if self.rtf and self.rtf < SLOW_RTF:
                warnings.append({"code": "slow", "rtf": round(self.rtf, 2)})
            if self.writer:
                warnings = [w for w in warnings if w["code"] != "lyrics-needed"]
                if self.writer.error:
                    warnings.append({"code": "writer-failed", "message": self.writer.error})
            return {
                "station": self.station.to_dict(),
                "segments": [
                    {
                        **segment.to_dict(),
                        "playable": segment.status != FAILED and self.playable(segment),
                        "joint": self.joint(segment),
                        "sung": is_sung(segment.lyrics),
                        "editable": self.editable(segment),
                    }
                    for segment in self.segments
                ],
                "legs": [
                    {"first": leg.first, "count": leg.count, **self.director.outlook(leg)} for leg in self.director.legs
                ],
                "current": self.current,
                "position": self.position,
                "frozen": self.director.frozen,
                "finished": self.finished,
                "rtf": self.rtf and round(self.rtf, 2),
                "warnings": warnings,
                "service_error": self.service_error,
                "writer": self.writer and self.writer.source.name,
                "writing": bool(self.writer and self.writer.busy),
            }

    # What the listener does

    def played(self, index: int, seconds: float) -> None:
        """The player reports where it is."""
        with self.lock:
            if not 0 <= index < len(self.segments) or self.segments[index].status not in (READY, PLAYING, DONE):
                return
            if index != self.current:
                for segment in self.segments[:index]:
                    if segment.status in (READY, PLAYING):
                        segment.status = DONE
                self.current = index
                self.woken.set()
            segment = self.segments[index]
            if segment.status in (READY, DONE):
                segment.status = PLAYING
            self.position = max(0.0, float(seconds))

    def redirect(self, end: Prompt, curve=None, segments: int | None = None, keys=()) -> None:
        with self.lock:
            self.director.redirect(end, curve, segments, keys)
            self.refill()

    def like(self, index: int) -> None:
        """Make a song's style the destination."""
        with self.lock:
            self.redirect(self.segments[index].prompt())

    def freeze(self, value: bool) -> None:
        with self.lock:
            self.director.freeze(value)
            self.refill()

    def editable(self, segment: Segment) -> bool:
        """Whether the listener can still change the words, and they are there to be changed."""
        return (
            self.station.vocals != "instrumental"
            and segment.status == PLANNED
            and segment is not self.sending
            and (not self.writer or self.writer.written(self.director, segment))
        )

    def edit(self, index: int, open_: bool) -> None:
        """The listener begins or stops editing a song's words; meanwhile it is not sent."""
        with self.lock:
            segment = self.segments[index]
            if open_ and not self.editable(segment):
                raise ValueError("song-started")
            self.editing = (segment, self.clock()) if open_ else None
        self.woken.set()

    def rewrite(self, index: int, lyrics: str) -> None:
        """Sing the listener's words."""
        with self.lock:
            segment = self.segments[index]
            if not self.editable(segment):
                raise ValueError("song-started")
            self.director.rewrite(segment, lyrics)
            self.editing = None
        self.woken.set()

    def waits_for_listener(self, segment: Segment) -> bool:
        if not self.editing or self.editing[0] is not segment:
            return False
        return self.buffered() > EDITING_BUFFER and self.clock() - self.editing[1] < EDITING_SECONDS

    def save(self, index: int) -> None:
        """Mark a song as liked in the library, where every song of the radio already is."""
        with self.lock:
            segment = self.segments[index]
            session = segment.session_id
        if session is None:
            raise ValueError("This song has not been made yet")
        self.service.update(session, rating=1)
        segment.saved = True

    def refill(self) -> None:
        """Keep the plan one segment longer than what is made ahead, for the listener to see."""
        self.director.extend(max(0, self.current) + self.station.lookahead_segments + 2)
        self.woken.set()

    # The work

    def run(self) -> None:
        while not self.closed:
            self.step()
            self.woken.wait(POLL_SECONDS)
            self.woken.clear()

    def close(self) -> None:
        """Leave the air: what is being written is ended and kept in the library."""
        with self.lock:
            self.closed = True
            if self.active and self.active.session_id:
                self.abandoned.append(self.active.session_id)
                self.active = None
        self.woken.set()
        try:
            self.drop_abandoned()
        except ServiceError as error:
            log.warning("Could not stop the song being written: %s", error)

    def step(self) -> None:
        """One round. The listener's requests wait only for the changes, not for the service."""
        try:
            self.drop_abandoned()
            if self.active:
                self.follow(self.active)
            if not self.active and not self.closed:
                self.submit()
            self.write_ahead()
            self.service_error = None
        except ServiceError as error:
            if self.service_error != str(error):
                log.warning("ACE Music service: %s", error)
            self.service_error = str(error)

    def sessions(self) -> set[str]:
        """The service's IDs of every song this station asked for."""
        with self.lock:
            return {*self.abandoned, *(s.session_id for s in self.segments if s.session_id)}

    def drop_abandoned(self) -> None:
        for session in list(self.abandoned):
            status = self.service.events(session, 0)["status"]
            if status in ("running", "dispatching"):
                self.service.stop(session)
            if status not in ("queued", "created"):  # A waiting song can only be stopped once it runs.
                self.abandoned.remove(session)

    def write_ahead(self) -> None:
        """Have the next song's words written while the current one is made."""
        with self.lock:
            segment = next((s for s in self.segments if s.status == PLANNED), None)
            if self.writer and segment and not self.closed:
                self.writer.begin(self, segment)

    def submit(self) -> None:
        with self.lock:
            ahead = sum(1 for s in self.segments[max(0, self.current) + 1 :] if s.status in (*BEING_MADE, READY))
            if ahead >= self.station.lookahead_segments:
                return
            self.refill()
            segment = next((s for s in self.segments if s.status == PLANNED), None)
            if segment is None or self.waits_for_listener(segment):
                return
            if self.writer and not self.writer.prepare(self, segment):
                return
            request = self.request(segment)
            self.sending = segment
        try:
            if self.workspace is None:
                self.workspace = self.service.workspace(WORKSPACE)
            request["workspace"] = self.workspace
            session = self.service.create(request)
        except BaseException:
            self.sending = None
            raise
        with self.lock:
            self.sending = None
            if self.closed or not any(known is segment for known in self.segments):
                # The listener changed the plan during the request.
                self.abandoned.append(session)
                return
            segment.session_id, segment.status, segment.error = session, QUEUED, None
            self.active, self.seen, self.heard = segment, 0, (0.0, 0.0)
        name = segment.fields.genre or segment.caption[:40]
        self.service.update(session, title=f"Radio {segment.index + 1:02d} · {name}"[:120])
        log.info("Segment %d: %s, %s BPM, %s", segment.index, name, segment.bpm, segment.keyscale)

    @staticmethod
    def request(segment: Segment) -> dict:
        values = {
            "caption": segment.caption,
            "lyrics": segment.lyrics,
            "duration": segment.duration,
            "seed": segment.seed,
            "bpm": segment.bpm,
            "keyscale": segment.keyscale,
            "timesignature": segment.timesignature,
            # A score would delay the first audio by half a minute.
            "abc": False,
            "streaming": True,
        }
        return {name: value for name, value in values.items() if value is not None}

    def follow(self, segment: Segment) -> None:
        """Read what the service reports about the song being written."""
        while True:
            try:
                page = self.service.events(segment.session_id, self.seen)
            except ServiceError as error:
                # A song that waits behind another has no file of events yet, and the service says so.
                if self.seen == 0 and "(os error 2)" in str(error):
                    return
                raise
            with self.lock:
                for event in page["events"]:
                    self.seen = event["seq"]
                    self.note(segment, event)
            if len(page["events"]) < 256:
                break
        if page["status"] == "complete":
            self.complete(segment)
        elif page["status"] in TERMINAL:
            self.fail(segment, segment.error or f"The song was {page['status']}")
        elif segment.status in BEING_MADE and self.playable(segment):
            self.prepare(segment)

    def note(self, segment: Segment, event: dict) -> None:
        kind = event["event"]
        if kind == "status" and event.get("status") == "running" and segment.status == QUEUED:
            segment.status = GENERATING
        elif kind == "audio":
            segment.available = event["end"] / RATE
            self.heard = (event.get("elapsed") or 0.0, segment.available)
        elif kind == "metadata":
            self.adopt(segment, event["metadata"])
        elif kind == "error":
            segment.error = event.get("message")

    def adopt(self, segment: Segment, metadata: dict) -> None:
        """Take the tempo, key and metre the model chose where the station gives none."""
        missing = [name for name in ("bpm", "keyscale", "timesignature") if getattr(segment, name) is None]
        self.director.learn({name: metadata.get(name) for name in missing})
        for name in missing:
            try:
                value = metadata[name]
                setattr(segment, name, normalize_key(value) if name == "keyscale" else round(float(value)))
            except (KeyError, TypeError, ValueError):
                continue
        self.refill()

    def prepare(self, segment: Segment) -> None:
        """Let a song start while the rest of it is still being written."""
        pcm = self.service.pcm(segment.session_id, 0, int(segment.available * RATE))
        found = audio.measure(audio.decode(pcm))
        with self.lock:
            segment.enter, segment.gain = found.enter, found.gain
            segment.status = READY

    def complete(self, segment: Segment) -> None:
        samples = round(segment.available * RATE)
        pcm = audio.decode(self.service.pcm(segment.session_id, 0, samples))
        found = audio.measure(pcm)
        bars = beats.find_bars(pcm, segment.bpm, segment.timesignature)
        elapsed, seconds = self.heard
        with self.lock:
            heard = found.leave - found.enter
            # What is already being played stays, whatever it is like.
            if segment.status != PLAYING and heard < segment.duration * SHORTEST_SHARE:
                self.fail(segment, f"Only {heard:.0f} of {segment.duration:.0f} seconds have sound")
                return
            if elapsed > 0:
                self.speeds.append(seconds / elapsed)
                self.director.longer = self.rtf < SLOW_RTF
            if segment.gain is None or segment.status != PLAYING:
                segment.enter, segment.gain = found.enter, found.gain
            segment.leave = max(found.leave, segment.enter)
            if bars:
                segment.bar, segment.downbeat = bars.length, bars.downbeat
            segment.complete = True
            if segment.status != PLAYING:
                segment.status = READY
            self.active = None
            # Later songs make up for the length this one did not reach.
            self.director.adjust()
            self.refill()

    def fail(self, segment: Segment, reason: str) -> None:
        """Make the song again once with another seed, then leave it out."""
        log.warning("Segment %d: %s", segment.index, reason)
        with self.lock:
            self.active = None
            segment.error = reason
            if segment.status == PLAYING:
                # The listener heard the beginning; the next song follows where the audio ends.
                segment.complete, segment.leave = True, segment.available
                return
            segment.available, segment.enter, segment.gain = 0.0, 0.0, None
            tries = self.attempts[segment.index] = self.attempts.get(segment.index, 0) + 1
            if tries == 1:
                segment.seed = (segment.seed + RETRY_SEED) % 2**32
                segment.session_id = None
                segment.status = PLANNED
                return
            segment.status = FAILED
            edited = {s.index: s.lyrics for s in self.segments if s.status == PLANNED and s.writer == LISTENER}
            self.director.replan()
            self.refill()
            for planned in self.segments:
                if planned.index in edited and planned.status == PLANNED:
                    self.director.rewrite(planned, edited[planned.index])
