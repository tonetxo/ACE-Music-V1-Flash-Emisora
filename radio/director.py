"""Decides what each segment of the station sounds like, a few segments ahead of the music."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import random
import re

from . import descriptors
from .interpolate import (
    MAX_TEMPO_JUMP,
    curve_points,
    key_name,
    key_points,
    key_position,
    largest_jump,
    normalize_key,
    spread,
    tempo_points,
)
from .schema import DIRECTOR, LISTENER, MAX_PROMPT_CHARS, PLANNED, Fields, Prompt, Segment, Station

RETRY_SEED = 1_000_003
# A changed destination is reached over at least this many segments, however late it comes.
SHORTEST_LEG = 4
SECONDS_PER_LINE = 4.0

# Destinations for the modes that choose their own.
DESTINATIONS = [
    Prompt("", "", 70, None, 4, Fields("ambient electronica", "", ["warm analog pads", "felt piano", "sub bass"],
           ["calm", "nocturnal"], ["spacious reverb"])),
    Prompt("", "", 84, None, 4, Fields("lo-fi hip hop", "", ["Rhodes piano", "dusty drums", "upright bass"],
           ["mellow", "nostalgic"], ["vinyl crackle"])),
    Prompt("", "", 96, None, 4, Fields("dub reggae", "", ["deep bass", "offbeat guitar", "organ", "rimshot drums"],
           ["hypnotic", "warm"], ["tape echo"])),
    Prompt("", "", 104, None, 4, Fields("modern funk", "", ["slap bass", "clavinet", "horn section", "tight drums"],
           ["playful", "bouncy"], ["punchy mix"])),
    Prompt("", "", 112, None, 4, Fields("synthwave", "", ["analog synth lead", "pulsing synth bass", "gated drums"],
           ["nostalgic", "driving"], ["wide stereo mix"])),
    Prompt("", "", 122, None, 4, Fields("deep house", "", ["electric piano", "round bassline", "four-on-the-floor kick",
           "shakers"], ["groovy", "warm"], ["clean modern production"])),
    Prompt("", "", 128, None, 4, Fields("melodic techno", "", ["arpeggiated synth", "rumbling bass", "driving kick",
           "metallic percussion"], ["hypnotic", "intense"], ["polished club mix"])),
    Prompt("", "", 90, None, 4, Fields("cinematic post-rock", "", ["clean electric guitars", "cello", "live drums",
           "bass guitar"], ["wistful", "hopeful"], ["wide, spacious mix"])),
    Prompt("", "", 100, None, 4, Fields("modal jazz", "", ["tenor saxophone", "upright bass", "brushed drums", "piano"],
           ["smooth", "reflective"], ["warm live recording"])),
]  # fmt: skip


@dataclass
class Leg:
    """One journey between two prompts: `count` segments, the first of them number `first`."""

    number: int
    first: int
    count: int
    start: Prompt
    end: Prompt
    positions: list[float]
    keys: list[str] = field(default_factory=list)  # The listener's sequence for this journey, if any.

    @property
    def free(self) -> int:
        """Segments whose key is still open: a later journey begins at a song that already has one."""
        return self.count - (1 if self.number else 0)


def lyric_sections(lyrics: str) -> list[str]:
    return [part.strip() for part in re.split(r"\n(?=\s*\[)", lyrics.strip()) if part.strip()]


def is_sung(lyrics: str) -> bool:
    """Whether any line is sung, as acemusic.lm.contract.is_instrumental_lyric decides it."""
    return any(line.strip() and not re.fullmatch(r"(?:\[[^]]+\]\s*)+", line.strip()) for line in lyrics.splitlines())


def with_edges(lyrics: str) -> str:
    """Lyrics that begin and end without words, where the songs fade over each other."""
    sections = re.findall(r"^\s*\[([^]]+)\]", lyrics, re.M)
    if not sections or not sections[0].lower().startswith("intro"):
        lyrics = f"[Intro - Instrumental]\n\n{lyrics}"
    if not sections or not sections[-1].lower().startswith("outro"):
        lyrics = f"{lyrics}\n\n[Outro - Instrumental, Fades Out]"
    return lyrics


class Director:
    """Writes segments lazily, so the destination can change while the music plays."""

    def __init__(self, station: Station):
        self.station = station
        self.segments: list[Segment] = []
        self.warnings: list[dict] = []
        self.frozen = False
        self.longer = False  # Set when the machine is slow: longer songs pay the start-up less often.
        self.held_count = 0  # Segments of the journey left when it was frozen.
        self.learned: dict = {}  # Tempo, key and metre the model chose when the user gave none.
        end = station.end or self.destination(station.start, 0)
        self.legs = [self.leg(0, 0, self.total_segments(), station.start, end, keys=station.keys)]
        if any(self.wants_vocals(leg) and not self.sings(leg) for leg in (self.legs[0].start, self.legs[0].end)):
            self.warnings.append({"code": "lyrics-needed"})

    # Length

    def total_segments(self) -> int:
        if self.station.segments:
            return self.station.segments
        low, high = self.station.segment_seconds
        fade = self.station.crossfade_seconds
        total = self.station.total_minutes * 60
        return max(2, round((total - fade) / ((low + high) / 2 - fade)))

    def duration(self, index: int, leg: Leg) -> float:
        """Seconds for this segment, sharing what is left of the journey among what is left to play."""
        low, high = self.station.segment_seconds
        if self.longer:
            return high
        base = (low + high) / 2
        fade = self.station.crossfade_seconds
        if self.station.total_minutes and len(self.legs) == 1 and not self.frozen:
            played = sum(self.length(segment) - fade for segment in self.segments[:index])
            base = (self.station.total_minutes * 60 - fade - played) / max(1, leg.first + leg.count - index) + fade
        # The variation of one segment is made up by the following ones.
        last = index == leg.first + leg.count - 1
        spread = 0 if last else min(base - low, high - base, (high - low) * 0.25)
        varied = base + max(0.0, spread) * random.Random(f"{self.station.seed}:duration:{index}").uniform(-1, 1)
        return float(round(min(high, max(low, varied))))

    def length(self, segment: Segment) -> float:
        return segment.leave - segment.enter if segment.leave is not None else segment.duration

    # Journeys

    def leg(self, number: int, first: int, count: int, start: Prompt, end: Prompt, curve=None, keys=()) -> Leg:
        curve = curve or self.station.curve
        positions = curve_points(curve, count)
        leg = Leg(number, first, count, self.completed(start), self.completed(end), positions, list(keys))
        # What was said of an earlier journey no longer holds.
        self.warnings = [warning for warning in self.warnings if warning["code"] not in ("tempo-jump", "keys-left")]
        self.check_tempo(leg)
        if len(leg.keys) > leg.free:
            self.warnings.append({"code": "keys-left", "keys": len(leg.keys), "songs": leg.free})
        return leg

    def check_tempo(self, leg: Leg) -> None:
        """Warn when the destination's tempo is too far for the number of segments."""
        start = leg.start.bpm or self.learned.get("bpm")
        if not start or not leg.end.bpm:
            return
        jump = largest_jump(tempo_points(start, leg.end.bpm, leg.positions))
        # A whole BPM of rounding does not count as a wider jump.
        if jump > MAX_TEMPO_JUMP + 1 / min(start, leg.end.bpm):
            self.warnings.append({"code": "tempo-jump", "percent": round(jump * 100)})

    @staticmethod
    def completed(prompt: Prompt) -> Prompt:
        """The prompt with its descriptors split, and a tempo written in words as a value."""
        bpm = prompt.bpm
        written = re.search(r"\b(\d{2,3})\s*bpm\b", prompt.caption, re.I)
        if bpm is None and written and 30 <= int(written[1]) <= 300:
            bpm = int(written[1])
        return replace(prompt, bpm=bpm, fields=prompt.fields or descriptors.extract_fields(prompt.caption))

    def destination(self, start: Prompt, number: int) -> Prompt:
        """A style other than the current one, with a tempo within reach."""
        rng = random.Random(f"{self.station.seed}:destination:{number}")
        tempo = start.bpm or self.learned.get("bpm") or 100
        genre = (start.fields.genre if start.fields else start.caption).lower()
        choices = [p for p in DESTINATIONS if p.fields.genre not in genre]
        if self.station.loop == "drift":
            choices = sorted(choices, key=lambda p: abs(p.bpm / tempo - 1))[:4]
        chosen = rng.choice(choices)
        key = start.keyscale or self.learned.get("keyscale")
        if key:
            position, mode = key_position(key)
            key = key_name(position + rng.choice((-2, -1, 1, 2)), rng.choice((mode, "major", "minor")))
        prompt = replace(chosen, keyscale=key, fields=replace(chosen.fields))
        return replace(prompt, caption=descriptors.compose(prompt.fields, not self.sings(prompt)))

    def next_leg(self) -> Leg | None:
        """What follows the last journey: nothing, the way back, or a new destination."""
        last, style = self.legs[-1], self.segments[-1].prompt()
        loop = self.station.loop
        if loop == "none":
            return None
        if loop == "restart":
            # Going back is a journey too: jumping to the start would break the station's rule.
            forward = self.station.curve != "pingpong"
            end = replace(last.start) if forward else last.end
            start = replace(last.end) if forward else last.start
            count, keys = last.count, last.keys
            if keys:
                *before, now = self.course(last)[1]
                start = replace(start, keyscale=now)
                # The same keys backwards, after the one that sounds now; a ping-pong plays them again.
                keys, count = (before[::-1], count) if forward else (keys, last.free + 1)
            return self.leg(last.number + 1, len(self.segments) - 1, count, start, end, keys=keys)
        end = self.destination(style, last.number + 1)
        count = max(SHORTEST_LEG, min(last.count, 8) if loop == "drift" else last.count)
        return self.leg(last.number + 1, len(self.segments) - 1, count, style, end)

    # Segments

    def extend(self, count: int) -> None:
        """Have segments planned up to number `count` - 1, unless the journey ends before."""
        while len(self.segments) < count:
            index = len(self.segments)
            if self.frozen and self.segments:
                self.segments.append(self.held(index))
                continue
            leg = self.legs[-1]
            if index >= leg.first + leg.count:
                leg = self.next_leg()
                if leg is None:
                    return
                self.legs.append(leg)
            self.segments.append(self.write(index, leg))

    def seed(self, index: int) -> int:
        return (self.station.seed + index) % 2**32

    def write(self, index: int, leg: Leg) -> Segment:
        step = index - leg.first
        t = leg.positions[step]
        start, end = leg.start, leg.end
        bpm, key, metre = self.musical(leg, step)
        fields = descriptors.blend(start.fields, end.fields, t, self.station.seed + leg.number)
        duration = self.duration(index, leg)
        lyrics = self.lyrics(start, end, t, duration, fields, index)
        instrumental = not is_sung(lyrics)
        if t in (0.0, 1.0):
            caption = self.own_caption(end if t else start, instrumental)
        else:
            caption = descriptors.compose(fields, instrumental)
        return Segment(
            index=index,
            t=round(t, 4),
            caption=caption,
            lyrics=lyrics[: max(0, MAX_PROMPT_CHARS - len(caption))],
            duration=duration,
            seed=self.seed(index),
            bpm=bpm,
            keyscale=key,
            timesignature=metre,
            fields=fields,
            leg=leg.number,
            theme=(end if t >= 0.5 else start).theme,
        )

    def rewrite(self, segment: Segment, lyrics: str) -> None:
        """Sing the listener's own words in a song that is still a plan."""
        lyrics = with_edges(lyrics.replace("\r\n", "\n").strip())
        if not is_sung(lyrics):
            raise ValueError("lyrics-empty")
        caption = segment.caption
        if not is_sung(segment.lyrics):  # It was going to be an instrumental.
            leg = next(leg for leg in self.legs if leg.number == segment.leg)
            own = segment.t in (0.0, 1.0) and not segment.frozen
            side = leg.end if segment.t else leg.start
            caption = self.own_caption(side, False) if own else descriptors.compose(segment.fields, False)
        if len(caption) + len(lyrics) > MAX_PROMPT_CHARS:
            raise ValueError("lyrics-long")
        segment.caption, segment.lyrics, segment.writer = caption, lyrics, LISTENER

    @staticmethod
    def own_caption(prompt: Prompt, instrumental: bool) -> str:
        """The user's own words at an end of the journey, with an edge the next song can fade over."""
        edge = descriptors.boundary_sentence(instrumental)
        own = prompt.caption.strip()
        if edge in own:
            return own
        if instrumental and prompt.fields.voice:
            # "No vocals" next to the voice the user describes would be a contradiction.
            return descriptors.compose(prompt.fields, True)
        opening = "Instrumental, no vocals. " if instrumental and "instrumental" not in own.lower() else ""
        return f"{opening}{own}{'' if own[-1] in '.!?…' else '.'} {edge}"

    def held(self, index: int) -> Segment:
        """Another song in the style of the last one, while the journey is frozen."""
        last = self.segments[-1]
        return replace(
            last,
            index=index,
            seed=self.seed(index),
            duration=self.duration(index, self.legs[-1]),
            frozen=True,
            writer=DIRECTOR,
            status=PLANNED,
            session_id=None,
            available=0.0,
            complete=False,
            enter=0.0,
            leave=None,
            gain=None,
            error=None,
            saved=False,
        )

    def musical(self, leg: Leg, step: int) -> tuple[int | None, str | None, int | None]:
        return tuple(values[step] for values in self.course(leg, opening=leg.number == 0 and step == 0))

    def course(self, leg: Leg, opening: bool = False) -> tuple[list, list, list]:
        """Tempo, key and metre of every segment of a journey.

        Where the start gives none, the model chooses for the first segment and the journey goes
        on from its choice. Without a value for the destination, the start's holds.
        """
        first, last, learned, positions = leg.start, leg.end, self.learned, leg.positions
        low = first.bpm or learned.get("bpm") or (None if opening else last.bpm)
        key = first.keyscale or learned.get("keyscale") or (None if opening else last.keyscale)
        metre = first.timesignature or learned.get("timesignature")
        keys = key_points(key, last.keyscale or key, positions) if key else [None] * leg.count
        if leg.keys:
            keys = keys[: leg.count - leg.free] + spread(leg.keys, leg.free)
        return (
            tempo_points(low, last.bpm or low, positions) if low else [None] * leg.count,
            keys,
            [(last.timesignature or metre) if t >= 0.5 else metre for t in positions],
        )

    def outlook(self, leg: Leg) -> dict:
        """Names of both ends, and the tempo and key of every segment, for the page's dial."""
        tempos, keys, _ = self.course(leg)
        return {
            "start": leg.start.fields.genre,
            "end": leg.end.fields.genre,
            "positions": leg.positions,
            "bpm": tempos,
            "keyscale": keys,
        }

    # Lyrics

    def sings(self, prompt: Prompt) -> bool:
        return self.station.vocals != "instrumental" and is_sung(prompt.lyrics)

    def wants_vocals(self, prompt: Prompt) -> bool:
        """Whether this prompt is for a song with a voice, even if its lyrics are still to be written."""
        if self.station.vocals == "auto":
            return is_sung(prompt.lyrics) or bool(prompt.fields and prompt.fields.voice)
        return self.station.vocals == "always"

    def lyrics(self, start: Prompt, end: Prompt, t: float, duration: float, fields: Fields, index: int) -> str:
        names = fields.instruments or ["Full Arrangement"]
        lead = names[index % len(names)].title()
        intro, outro = f"[Intro - Instrumental, {lead}]", f"[Outro - Instrumental, {lead} Fades Out]"
        before, after = (
            [s for s in lyric_sections(p.lyrics) if is_sung(s) and not re.match(r"\[(intro|outro)", s, re.I)]
            if self.sings(p)
            else []
            for p in (start, end)
        )
        # Sections of the start give way one by one to sections of the destination.
        count = max(len(before), len(after))
        order = list(range(count))
        random.Random(f"{self.station.seed}:lyrics").shuffle(order)
        body, lines = [], 0
        most = max(4, int((duration - 2 * self.station.crossfade_seconds) / SECONDS_PER_LINE))
        for place in range(count):
            source = after if t > 0 and (order[place] + 0.5) / count <= t else before
            if place >= len(source):
                continue
            size = len(source[place].splitlines()) - 1
            if body and lines + size > most:
                break
            body.append(source[place])
            lines += size
        if not body:
            full = ", ".join(name.title() for name in names[:3])
            body = [f"[Groove A - {lead}]", f"[Groove B - {full}]", "[Breakdown - Sparse]", f"[Climax - {full}]"]
        return "\n\n".join([intro, *body, outro])

    # Changes while the music plays

    def replan(self) -> None:
        """Forget every segment that is still only a plan; `extend` writes them again."""
        while self.segments and self.segments[-1].status == PLANNED:
            self.segments.pop()
        while len(self.legs) > 1 and self.legs[-1].first >= len(self.segments):
            self.legs.pop()

    def adjust(self) -> None:
        """Share the time that is left among the segments that are still only a plan."""
        legs = {leg.number: leg for leg in self.legs}
        for segment in self.segments:
            if segment.status == PLANNED:
                segment.duration = self.duration(segment.index, legs.get(segment.leg, self.legs[-1]))

    def remaining(self) -> int:
        leg = self.legs[-1]
        return max(0, leg.first + leg.count - len(self.segments))

    def redirect(self, end: Prompt, curve=None, segments: int | None = None, keys=()) -> None:
        """Head for another destination from the last segment that is already being made."""
        self.replan()
        self.frozen = False
        if curve is not None:
            self.station.curve = curve
        self.station.end, self.station.keys = end, list(keys)
        count = segments or max(SHORTEST_LEG, self.remaining())
        if not self.segments:
            self.legs = [self.leg(0, 0, self.total_segments(), self.station.start, end, keys=keys)]
            return
        last = self.segments[-1]
        number = self.legs[-1].number + 1
        self.legs.append(self.leg(number, last.index, count + 1, last.prompt(), end, keys=keys))

    def freeze(self, value: bool) -> None:
        """Hold the current style, or go on with the journey from it."""
        if value == self.frozen:
            return
        self.replan()
        if value:
            self.held_count = self.remaining()
            self.frozen = True
            return
        self.frozen = False
        if self.segments:
            last, leg = self.segments[-1], self.legs[-1]
            if self.held_count:
                keys = self.course(leg)[1][-self.held_count :] if leg.keys else ()
                count = self.held_count + 1
                self.legs.append(self.leg(leg.number + 1, last.index, count, last.prompt(), leg.end, keys=keys))
            else:
                leg.count = len(self.segments) - leg.first

    def learn(self, metadata: dict) -> None:
        """Keep what the model chose for the first segment where the user gave no value."""
        changed = False
        for name in ("bpm", "keyscale", "timesignature"):
            value = metadata.get(name)
            if name in self.learned or value in (None, "", "N/A"):
                continue
            try:
                self.learned[name] = normalize_key(str(value)) if name == "keyscale" else round(float(value))
                changed = True
            except ValueError:
                continue
        if not changed:
            return
        legs = {leg.number: leg for leg in self.legs}
        for segment in self.segments:
            leg = legs.get(segment.leg)
            if segment.status == PLANNED and leg and not segment.frozen:
                segment.bpm, segment.keyscale, segment.timesignature = self.musical(leg, segment.index - leg.first)
        self.check_tempo(self.legs[-1])

    def plan(self, limit: int = 1000) -> list[Segment]:
        """Every segment of the first journey, for `--plan-only`."""
        self.extend(min(limit, self.legs[0].count))
        return self.segments
