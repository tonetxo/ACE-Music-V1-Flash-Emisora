"""What the user asks for (Station) and what the director writes (Segment)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import math

from .interpolate import CURVES, normalize_key, parse_keys

MAX_PROMPT_CHARS = 4096
VOCALS = ("auto", "instrumental", "always")
LOOPS = ("none", "restart", "new-destination", "drift")
# Segment states. `planned` is the only one the director may still rewrite.
PLANNED, QUEUED, GENERATING, READY, PLAYING, DONE, FAILED = (
    "planned",
    "queued",
    "generating",
    "ready",
    "playing",
    "done",
    "failed",
)
# Who wrote a segment's text, when it is not a language model: the director or the listener.
DIRECTOR, LISTENER = "descriptors", "listener"
LONGEST_THEME = 300


def number(value, name, low, high, *, integer=False):
    """A number in range, or None when the field is empty."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number")
    try:
        value = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number") from None
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}")
    return round(value) if integer else value


def words(value) -> list[str]:
    """A list of descriptors, from a list or from comma-separated text."""
    parts = value.split(",") if isinstance(value, str) else value or []
    return [text for text in (str(part).strip() for part in parts) if text]


@dataclass
class Fields:
    """A caption split the way docs/PROMPTING.md describes one."""

    genre: str = ""
    voice: str = ""
    instruments: list[str] = field(default_factory=list)
    mood: list[str] = field(default_factory=list)
    production: list[str] = field(default_factory=list)

    @classmethod
    def parse(cls, data: dict) -> "Fields":
        return cls(
            genre=str(data.get("genre") or "").strip(),
            voice=str(data.get("voice") or "").strip(),
            instruments=words(data.get("instruments")),
            mood=words(data.get("mood")),
            production=words(data.get("production")),
        )


@dataclass
class Prompt:
    caption: str
    lyrics: str = ""
    bpm: int | None = None
    keyscale: str | None = None
    timesignature: int | None = None
    fields: Fields | None = None
    theme: str = ""  # What the lyrics are about, for a language model to write them.

    @classmethod
    def parse(cls, data: dict, name: str) -> "Prompt":
        if not isinstance(data, dict):
            raise ValueError(f"{name} must be an object")
        caption = str(data.get("caption") or "").strip()
        lyrics = str(data.get("lyrics") or "").strip()
        if not caption:
            raise ValueError(f"{name}: caption is required")
        if len(caption) + len(lyrics) > MAX_PROMPT_CHARS:
            raise ValueError(f"{name}: caption and lyrics must fit {MAX_PROMPT_CHARS} characters")
        key = str(data.get("keyscale") or "").strip()
        given = data.get("fields")
        return cls(
            caption=caption,
            lyrics=lyrics,
            bpm=number(data.get("bpm"), f"{name}: bpm", 30, 300, integer=True),
            keyscale=normalize_key(key) if key else None,
            timesignature=number(data.get("timesignature"), f"{name}: timesignature", 2, 12, integer=True),
            fields=Fields.parse(given) if isinstance(given, dict) and any(given.values()) else None,
            theme=" ".join(str(data.get("theme") or "").split())[:LONGEST_THEME],
        )


@dataclass
class Station:
    start: Prompt
    end: Prompt | None = None
    total_minutes: float | None = None
    segments: int | None = None
    segment_seconds: tuple[float, float] = (120.0, 240.0)
    curve: str | list = "ease-in-out"
    vocals: str = "auto"
    language: str = "en"
    transition: str = "crossfade"
    crossfade_seconds: float = 6.0
    lookahead_segments: int = 2
    loop: str = "none"
    seed: int = 0
    # The listener's own keys, in order. They replace the way from the start's key to the destination's.
    keys: list[str] = field(default_factory=list)

    @classmethod
    def parse(cls, data: dict) -> "Station":
        loop = data.get("loop") or "none"
        vocals = data.get("vocals") or "auto"
        curve = data.get("curve") or "ease-in-out"
        if loop not in LOOPS:
            raise ValueError(f"loop must be one of {', '.join(LOOPS)}")
        if vocals not in VOCALS:
            raise ValueError(f"vocals must be one of {', '.join(VOCALS)}")
        if isinstance(curve, str):
            if curve not in CURVES:
                raise ValueError(f"curve must be one of {', '.join(CURVES)} or a list of points")
        else:
            curve = custom_curve(curve)
        if (data.get("transition") or "crossfade") != "crossfade":
            raise ValueError("Only the crossfade transition is available")
        start = Prompt.parse(data.get("start"), "start")
        end = Prompt.parse(data["end"], "end") if data.get("end") else None
        if end is None and loop != "drift":
            raise ValueError("end is required, except in drift mode")
        length = data.get("segment_seconds") or (120, 240)
        if not isinstance(length, (list, tuple)) or len(length) != 2:
            raise ValueError("segment_seconds must be a range of two numbers")
        low, high = (number(value, "segment_seconds", 20, 600) for value in length)
        if low is None or high is None or low > high:
            raise ValueError("segment_seconds must be a range of two numbers")
        fade = number(data.get("crossfade_seconds"), "crossfade_seconds", 0, 20)
        fade = 6.0 if fade is None else fade
        if fade * 3 > low:
            raise ValueError("crossfade_seconds must be at most a third of the shortest segment")
        minutes = number(data.get("total_minutes"), "total_minutes", 1, 24 * 60)
        count = number(data.get("segments"), "segments", 2, 1000, integer=True)
        if minutes is None and count is None:
            minutes = 60.0
        seed = number(data.get("seed"), "seed", 0, 2**31, integer=True)
        return cls(
            start=start,
            end=end,
            total_minutes=None if count else minutes,
            segments=count,
            segment_seconds=(low, high),
            curve=curve,
            vocals=vocals,
            language=str(data.get("language") or "en").strip()[:16],
            crossfade_seconds=fade,
            lookahead_segments=number(data.get("lookahead_segments"), "lookahead_segments", 1, 5, integer=True) or 2,
            loop=loop,
            seed=0 if seed is None else seed,
            keys=parse_keys(data.get("keys")),
        )

    def to_dict(self) -> dict:
        return asdict(self)


def custom_curve(points) -> list[list[float]]:
    """Points [time, value] in 0..1, with increasing times from 0 to 1."""
    try:
        curve = [[float(time), float(value)] for time, value in points]
    except (TypeError, ValueError):
        raise ValueError("A custom curve is a list of [time, value] points") from None
    times = [time for time, _ in curve]
    if len(curve) < 2 or times[0] != 0 or times[-1] != 1 or any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError("A custom curve needs increasing times from 0 to 1")
    if any(not 0 <= value <= 1 for _, value in curve):
        raise ValueError("The values of a custom curve must be between 0 and 1")
    return curve


@dataclass
class Segment:
    index: int
    t: float
    caption: str
    lyrics: str
    duration: float
    seed: int
    bpm: int | None = None
    keyscale: str | None = None
    timesignature: int | None = None
    fields: Fields = field(default_factory=Fields)
    leg: int = 0
    frozen: bool = False
    theme: str = ""
    writer: str = DIRECTOR
    status: str = PLANNED
    session_id: str | None = None
    # Filled while the song is written: seconds available, and the audible range once complete.
    available: float = 0.0
    complete: bool = False
    enter: float = 0.0
    leave: float | None = None
    gain: float | None = None
    # Seconds of a bar and of the first downbeat, for a finished song with a clear beat.
    bar: float | None = None
    downbeat: float | None = None
    error: str | None = None
    saved: bool = False

    def prompt(self) -> Prompt:
        """This segment's style, as the start or the destination of another journey."""
        return Prompt(self.caption, self.lyrics, self.bpm, self.keyscale, self.timesignature, self.fields, self.theme)

    def to_dict(self) -> dict:
        return asdict(self)
