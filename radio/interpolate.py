"""Curves, tempo and key along the journey. Everything here is deterministic."""

from __future__ import annotations

import math
import re
import unicodedata

CURVES = ("linear", "ease-in-out", "steps", "pingpong")
STEP_PLATEAUS = 4
MAX_TEMPO_JUMP = 0.08

# Keys by their position on the circle of fifths (the number of sharps of the signature), in
# the spelling the model's plan uses.
MAJOR = ("C", "G", "D", "A", "E", "B", "F#", "D♭", "A♭", "E♭", "B♭", "F")
MINOR = ("A", "E", "B", "F#", "C#", "G#", "E♭", "B♭", "F", "C", "G", "D")
SEMITONES = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
SOLFEGE = {"do": "C", "re": "D", "mi": "E", "fa": "F", "sol": "G", "la": "A", "si": "B"}
MODES = {
    "major": ("", "maj", "major", "maior", "mayor", "dur"),
    "minor": ("m", "min", "minor", "menor", "moll"),
}


def curve_value(curve, x: float) -> float:
    """The journey's position, 0 to 1, at the fraction `x` of its segments."""
    x = min(1.0, max(0.0, x))
    if not isinstance(curve, str):
        for (time, value), (later, target) in zip(curve, curve[1:]):
            if x <= later:
                return value + (target - value) * (x - time) / (later - time)
        return curve[-1][1]
    if curve == "linear":
        return x
    if curve == "ease-in-out":
        return x * x * (3 - 2 * x)
    if curve == "steps":
        return min(STEP_PLATEAUS - 1, math.floor(x * STEP_PLATEAUS)) / (STEP_PLATEAUS - 1)
    if curve == "pingpong":
        return 1 - abs(2 * x - 1)
    raise ValueError(f"Unknown curve {curve}")


def curve_points(curve, count: int) -> list[float]:
    """One position per segment. A ping-pong always has a segment at the destination."""
    if count < 2:
        return [curve_value(curve, 1.0)] * count
    points = [curve_value(curve, index / (count - 1)) for index in range(count)]
    if curve == "pingpong":
        top = max(points)
        points = [point / top for point in points] if top else points
    return points


def normalize_key(text: str) -> str:
    """Any usual spelling of a key ("Bbm", "sol menor") in the one the model's plan uses."""
    plain = text.strip().replace("♭", "b").replace("♯", "#")
    plain = unicodedata.normalize("NFKD", plain).encode("ascii", "ignore").decode().lower()
    plain = re.sub(r"\b(sharp|sostenido|sostido|diese)\b", "#", plain)
    plain = re.sub(r"\b(flat|bemol)\b", "b", plain)
    match = re.fullmatch(r"(do|re|mi|fa|sol|la|si|[a-g])\s*(#|b)?\s*([a-z]*)", plain)
    mode = match and next((name for name, spellings in MODES.items() if match[3] in spellings), None)
    if not mode:
        raise ValueError(f"Unknown key: {text}. Write it like B♭ major or F# minor")
    note = SEMITONES[SOLFEGE.get(match[1]) or match[1].upper()]
    note = (note + {"#": 1, "b": -1, None: 0}[match[2]]) % 12
    # A fifth is seven semitones, and 7 is its own inverse modulo 12.
    position = (note - (9 if mode == "minor" else 0)) * 7 % 12
    return key_name(position, mode)


def parse_keys(value) -> list[str]:
    """The keys of a sequence, from a list or from text: "Am, F, C", "Am → F → C" or "la menor fa maior"."""
    if isinstance(value, (list, tuple)):
        return [normalize_key(str(key)) for key in value]
    if value is not None and not isinstance(value, str):
        raise ValueError("keys must be a text or a list")
    # A hyphen inside a name ("B-flat") does not separate two keys.
    text = re.sub(r"-(?=(?:flat|sharp|maj|min|mai|may|men)[a-z]*\b)", " ", value or "", flags=re.I)
    keys = []
    for part in re.split(r"[,;|/\n→>–—-]+", text):
        words = part.split()
        while words:
            # "si bemol menor" is one key, but in "A B" the second letter is another one.
            sizes = [
                size for size in (3, 2, 1) if size <= len(words) and not re.search(r" [A-G]\b", " ".join(words[:size]))
            ]
            for size in sizes:
                try:
                    keys.append(normalize_key(" ".join(words[:size])))
                    break
                except ValueError:
                    if size == 1:
                        raise
            words = words[size:]
    return keys


def spread(keys: list[str], count: int) -> list[str]:
    """A key for each of `count` songs: each one of the sequence holds for an equal share of them."""
    return keys[:count] if len(keys) >= count else [keys[index * len(keys) // count] for index in range(count)]


def key_name(position: int, mode: str) -> str:
    return f"{(MAJOR if mode == 'major' else MINOR)[position % 12]} {mode}"


def key_position(key: str) -> tuple[int, str]:
    note, mode = key.split()
    return (MAJOR if mode == "major" else MINOR).index(note), mode


def key_path(start: str, end: str) -> list[str]:
    """Every key from start to end, each one a fifth or a relative key away from the last."""
    (first, mode), (last, final_mode) = key_position(start), key_position(end)
    distance = (last - first + 5) % 12 - 5  # -5..6, the short way round
    step = 1 if distance > 0 else -1
    path = [(first, mode)]
    for taken in range(abs(distance) + 1):
        if taken == abs(distance) // 2 and mode != final_mode:
            mode = final_mode
            path.append((path[-1][0], mode))
        if taken < abs(distance):
            path.append((path[-1][0] + step, mode))
    return [key_name(position, mode) for position, mode in path]


def limited(points: list[float], limit: float) -> list[float]:
    """Follow `points` with steps of at most `limit`, still reaching each of their extremes.

    When the extremes are too far apart for that, the limit grows to what they need.
    """
    if len(points) < 2:
        return list(points)
    inner = [i for i in range(1, len(points) - 1) if (points[i] - points[i - 1]) * (points[i + 1] - points[i]) < 0]
    anchors = [0, *inner, len(points) - 1]
    limit = max([limit, *(abs(points[b] - points[a]) / (b - a) for a, b in zip(anchors, anchors[1:]))])
    out = [points[0]]
    for index in range(1, len(points)):
        anchor = next(a for a in anchors if a >= index)
        reach = limit * (anchor - index)
        low = max(out[-1] - limit, points[anchor] - reach)
        high = min(out[-1] + limit, points[anchor] + reach)
        out.append(min(max(points[index], low), high))
    return out


def tempo_points(start: int, end: int, positions: list[float], limit: float = MAX_TEMPO_JUMP) -> list[int]:
    """A whole BPM per segment, interpolated on a logarithmic scale with limited jumps."""
    low, high = math.log(start), math.log(end)
    logs = limited([low + (high - low) * t for t in positions], math.log(1 + limit))
    return [round(math.exp(value)) for value in logs]


def largest_jump(tempos: list[int]) -> float:
    return max((max(a, b) / min(a, b) - 1 for a, b in zip(tempos, tempos[1:])), default=0.0)


def key_points(start: str, end: str, positions: list[float]) -> list[str]:
    """A key per segment, one neighbouring key at a time where there are enough segments."""
    path = key_path(start, end)
    steps = limited([t * (len(path) - 1) for t in positions], 1.0)
    return [path[min(len(path) - 1, math.floor(step + 0.5))] for step in steps]
