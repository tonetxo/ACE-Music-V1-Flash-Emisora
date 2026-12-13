"""`python -m radio`: plan a station, play it on a page, or export it as one recording."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .director import Director
from .interpolate import CURVES
from .schema import LOOPS, VOCALS, Station


def text_file(path: str | None) -> str:
    return Path(path).read_text(encoding="utf-8") if path else ""


def parser() -> argparse.ArgumentParser:
    out = argparse.ArgumentParser(prog="python -m radio", description=__doc__)
    out.add_argument(
        "--station", metavar="FILE", help="read the station from a JSON file; other options replace its values"
    )
    for name, label in (("start", "first"), ("end", "last")):
        group = out.add_argument_group(f"{label} prompt")
        group.add_argument(f"--{name}", metavar="TEXT", help="description of the sound")
        group.add_argument(f"--{name}-lyrics", metavar="FILE")
        group.add_argument(f"--{name}-bpm", type=int, metavar="BPM")
        group.add_argument(f"--{name}-key", metavar="KEY", help='for example "B♭ major", "F# minor" or "sol menor"')
        group.add_argument(f"--{name}-metre", type=int, metavar="BEATS", help="beats per bar")
    trip = out.add_argument_group("journey")
    trip.add_argument("--minutes", type=float)
    trip.add_argument("--segments", type=int, help="number of songs, instead of --minutes")
    trip.add_argument("--segment-seconds", type=float, nargs=2, metavar=("MIN", "MAX"))
    trip.add_argument("--curve", choices=CURVES)
    trip.add_argument("--loop", choices=LOOPS)
    trip.add_argument("--vocals", choices=VOCALS)
    trip.add_argument("--instrumental", action="store_true", help="same as --vocals instrumental")
    trip.add_argument("--language", help="language of the lyrics a language model writes, such as es or gl")
    trip.add_argument("--crossfade", type=float, metavar="SECONDS")
    trip.add_argument("--lookahead", type=int, metavar="SEGMENTS")
    trip.add_argument("--seed", type=int)
    out.add_argument("--plan-only", action="store_true", help="print the planned segments as JSON and end")
    return out


def station_data(options: argparse.Namespace) -> dict:
    """The station's JSON form, from the file and the options."""
    data = json.loads(text_file(options.station)) if options.station else {}
    for name in ("start", "end"):
        values = {
            "caption": getattr(options, name),
            "lyrics": text_file(getattr(options, f"{name}_lyrics")) or None,
            "bpm": getattr(options, f"{name}_bpm"),
            "keyscale": getattr(options, f"{name}_key"),
            "timesignature": getattr(options, f"{name}_metre"),
        }
        values = {key: value for key, value in values.items() if value is not None}
        if values:
            data[name] = {**(data.get(name) or {}), **values}
    given = {
        "total_minutes": options.minutes,
        "segments": options.segments,
        "segment_seconds": options.segment_seconds,
        "curve": options.curve,
        "loop": options.loop,
        "vocals": "instrumental" if options.instrumental else options.vocals,
        "language": options.language,
        "crossfade_seconds": options.crossfade,
        "lookahead_segments": options.lookahead,
        "seed": options.seed,
    }
    return {**data, **{key: value for key, value in given.items() if value is not None}}


def main(arguments: list[str] | None = None) -> int:
    options = parser().parse_args(arguments)
    try:
        director = Director(Station.parse(station_data(options)))
    except (ValueError, OSError) as error:
        print(f"radio: {error}", file=sys.stderr)
        return 2
    segments = [segment.to_dict() for segment in director.plan()]
    print(json.dumps({"segments": segments, "warnings": director.warnings}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
