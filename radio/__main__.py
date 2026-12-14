"""`python -m radio`: plan a station, play it on a page, or export it as one recording."""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
import sys
import time

from .director import Director
from .interpolate import CURVES
from .schema import LOOPS, VOCALS, Station
from .service import ADDRESS, Service

PORT = 23790  # After the range the ACE Music service searches for a free port, 23765 to 23784.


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
        group.add_argument(f"--{name}-theme", metavar="TEXT", help="what the lyrics a language model writes are about")
        group.add_argument(f"--{name}-bpm", type=int, metavar="BPM")
        group.add_argument(f"--{name}-key", metavar="KEY", help='for example "B♭ major", "F# minor" or "sol menor"')
        group.add_argument(f"--{name}-metre", type=int, metavar="BEATS", help="beats per bar")
    trip = out.add_argument_group("journey")
    trip.add_argument("--minutes", type=float)
    trip.add_argument("--segments", type=int, help="number of songs, instead of --minutes")
    trip.add_argument("--segment-seconds", type=float, nargs=2, metavar=("MIN", "MAX"))
    trip.add_argument("--curve", choices=CURVES)
    trip.add_argument("--keys", metavar="SEQUENCE", help='your own keys in order, such as "Am, F, C, G"')
    trip.add_argument("--loop", choices=LOOPS)
    trip.add_argument("--vocals", choices=VOCALS)
    trip.add_argument("--instrumental", action="store_true", help="same as --vocals instrumental")
    trip.add_argument("--language", help="language of the lyrics a language model writes, such as es or gl")
    trip.add_argument("--crossfade", type=float, metavar="SECONDS")
    trip.add_argument("--lookahead", type=int, metavar="SEGMENTS")
    trip.add_argument("--seed", type=int)
    words = out.add_argument_group("words")
    words.add_argument(
        "--llm", default="none", metavar="CHOICE", help="none, ollama:MODEL, llama.cpp:MODEL or openai:MODEL"
    )
    words.add_argument("--llm-address", default="", metavar="URL", help="another address of that server")
    server = out.add_argument_group("server")
    server.add_argument("--service", default=ADDRESS, metavar="URL", help="address of the ACE Music service")
    server.add_argument("--port", type=int, default=PORT, help=f"port of the page (default {PORT})")
    server.add_argument("--verbose", action="store_true")
    out.add_argument(
        "--export", metavar="FILE", help="make the whole journey and write it as FLAC, with .cue and .json"
    )
    out.add_argument("--plan-only", action="store_true", help="print the planned segments as JSON and end")
    return out


def station_data(options: argparse.Namespace) -> dict:
    """The station's JSON form, from the file and the options."""
    data = json.loads(text_file(options.station)) if options.station else {}
    for name in ("start", "end"):
        values = {
            "caption": getattr(options, name),
            "lyrics": text_file(getattr(options, f"{name}_lyrics")) or None,
            "theme": getattr(options, f"{name}_theme"),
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
        "keys": options.keys,
        "loop": options.loop,
        "vocals": "instrumental" if options.instrumental else options.vocals,
        "language": options.language,
        "crossfade_seconds": options.crossfade,
        "lookahead_segments": options.lookahead,
        "seed": options.seed,
    }
    return {**data, **{key: value for key, value in given.items() if value is not None}}


def serve(options: argparse.Namespace, data: dict) -> int:
    """The page, with a station on the air already when the command line describes one."""
    # Planning needs only the standard library; measuring audio needs the project's environment.
    from .server import Desk, build

    desk = Desk(Service(options.service), options.llm, options.llm_address)
    server = build(desk, options.port)
    try:
        if data.get("start"):
            desk.start({"station": data})
        print(f"ACE Radio: http://127.0.0.1:{server.server_address[1]}/radio", flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        desk.stop()
        server.server_close()
    return 0


def record(options: argparse.Namespace, data: dict) -> int:
    """Make every song of one journey, as fast as the machine allows, and mix them into a file."""
    from .export import export, exportable
    from .llm import Scribe, writer
    from .scheduler import POLL_SECONDS, Radio

    station = Station.parse({**data, "loop": "drift" if not data.get("end") else "none"})
    source = writer(options.llm, options.llm_address)
    service = Service(options.service)
    radio = Radio(station, service, writer=Scribe(source) if source else None)
    count = radio.director.legs[0].count
    try:
        while True:
            radio.step()
            if radio.service_error:
                raise OSError(radio.service_error)
            made = [segment for segment in radio.segments[:count] if segment.complete]
            if made and made[-1].index > radio.current:
                radio.played(made[-1].index, 0)  # Nobody listens: the next songs are due at once.
                print(f"{len(made)} of {count} songs", file=sys.stderr, flush=True)
            if len(radio.segments) >= count and all(s.complete or s.status == "failed" for s in radio.segments[:count]):
                break
            time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        print("Stopped; exporting what is finished", file=sys.stderr)
    finally:
        radio.close()
    export(station, exportable(radio.segments[:count]), service, Path(options.export))
    print(Path(options.export).with_suffix(".flac"))
    return 0


def main(arguments: list[str] | None = None) -> int:
    options = parser().parse_args(arguments)
    logging.basicConfig(level=logging.DEBUG if options.verbose else logging.INFO, format="%(asctime)s %(message)s")
    try:
        data = station_data(options)
        if options.export and not options.plan_only:
            return record(options, data)
        if not options.plan_only:
            return serve(options, data)
        director = Director(Station.parse(data))
    except (ValueError, OSError) as error:
        print(f"radio: {error}", file=sys.stderr)
        return 2
    segments = [segment.to_dict() for segment in director.plan()]
    print(json.dumps({"segments": segments, "warnings": director.warnings}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
