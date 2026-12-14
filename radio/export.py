"""The whole set as one FLAC with its crossfades, a cue sheet and everything needed to make it again."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import struct

import numpy as np
import soundfile

from acemusic.audio_output import CONTEXT, soft_clip

from . import audio
from .beats import joint
from .schema import FAILED, Segment, Station
from .service import RATE, Service

VENDOR = b"ACE Radio"
LARGEST_BLOCK = 2**24 - 1  # A FLAC metadata block has a 24-bit length.


@dataclass(frozen=True)
class Placed:
    """A song on the set's timeline, in samples."""

    segment: Segment
    start: int
    enter: int  # The first sample played of the song itself.
    length: int
    fade_in: int

    @property
    def title(self) -> str:
        return self.segment.fields.genre or self.segment.caption[:60]


def exportable(segments: list[Segment]) -> list[Segment]:
    """The songs from the first one on, up to the first that is not finished yet."""
    out = []
    for segment in segments:
        if segment.status == FAILED:
            continue
        if not segment.complete:
            break
        out.append(segment)
    return out


def place(segments: list[Segment], fade_seconds: float) -> list[Placed]:
    """The same joints the page plays, one after another."""
    segments = [segment for segment in segments if segment.leave > segment.enter]
    joints = [joint(*pair, fade_seconds) for pair in zip(segments, segments[1:])]
    out: list[Placed] = []
    start = 0
    for segment, before, after in zip(segments, [None, *joints], [*joints, None]):
        enter = round((before.enter if before else segment.enter) * RATE)
        fade_in = round(before.seconds * RATE) if before else 0
        fade_out = round(after.seconds * RATE) if after else 0
        leave = round(after.leave * RATE) + fade_out if after else round(segment.leave * RATE)
        out.append(Placed(segment, start, enter, leave - enter, fade_in))
        start += leave - enter - fade_out
    return out


def mixed(placed: list[Placed], read, progress=lambda done: None):
    """Blocks of the mix before the limiter: constant-power fades, as the page plays them."""
    tail = np.empty((0, 2), np.float32)
    for number, item in enumerate(placed):
        following = placed[number + 1].fade_in if number + 1 < len(placed) else 0
        song = read(item) * np.float32(item.segment.gain or 1.0)
        if item.fade_in:
            angle = np.linspace(0, np.pi / 2, item.fade_in, dtype=np.float32)[:, None]
            song[: item.fade_in] = song[: item.fade_in] * np.sin(angle) + tail * np.cos(angle)
        end = len(song) - following
        yield song[:end]
        tail = song[end:]
        progress(number + 1)


def limited(blocks):
    """soft_clip over a stream, with the context its filters need on both sides."""
    held = np.empty((0, 2), np.float32)
    before = 0  # Samples of `held` that were already given out.
    for block in blocks:
        held = np.concatenate((held, block))
        ready = len(held) - CONTEXT
        if ready <= before:
            continue
        yield soft_clip(held)[before:ready]
        keep = max(0, ready - CONTEXT)
        held, before = held[keep:], ready - keep
    if len(held) > before:
        yield soft_clip(held)[before:]


def recipe(station: Station, placed: list[Placed]) -> dict:
    """Everything asked of the models, with the place of every song in the set."""
    return {
        "generator": "ACE Radio",
        "model": "ACE Music V1 Flash",
        "station": station.to_dict(),
        "songs": [
            {
                "starts_at": round(item.start / RATE, 3),
                "crossfade": round(item.fade_in / RATE, 3),
                **item.segment.to_dict(),
            }
            for item in placed
        ],
    }


def cue_sheet(placed: list[Placed], title: str, filename: str) -> str:
    def quoted(text: str) -> str:
        return '"' + " ".join(text.split()).replace('"', "'") + '"'

    lines = ['PERFORMER "ACE Radio"', f"TITLE {quoted(title)}", f"FILE {quoted(filename)} WAVE"]
    for number, item in enumerate(placed, 1):
        frames = item.start * 75 // RATE
        lines += [
            f"  TRACK {number:02d} AUDIO",
            f"    TITLE {quoted(item.title)}",
            f"    INDEX 01 {frames // 4500:02d}:{frames // 75 % 60:02d}:{frames % 75:02d}",
        ]
    return "\n".join(lines) + "\n"


def tag_flac(path: Path, tags: dict[str, str]) -> None:
    """Replace the file's comments. libsndfile only writes a few fixed tags."""
    comments = [f"{name}={value}".encode() for name, value in tags.items()]
    body = struct.pack("<I", len(VENDOR)) + VENDOR + struct.pack("<I", len(comments))
    body += b"".join(struct.pack("<I", len(comment)) + comment for comment in comments)
    if len(body) > LARGEST_BLOCK:
        raise ValueError("The set's description is too long for a FLAC file")
    temporary = path.with_suffix(".tagged")
    try:
        with path.open("rb") as source, temporary.open("wb") as output:
            if source.read(4) != b"fLaC":
                raise ValueError("Not a FLAC file")
            blocks, last = [], False
            while not last:
                header = source.read(4)
                last, kind = bool(header[0] & 0x80), header[0] & 0x7F
                content = source.read(int.from_bytes(header[1:], "big"))
                if kind not in (1, 4):  # Padding and the old comments.
                    blocks.append((kind, content))
            # The stream description stays first, as the format asks.
            blocks.insert(1, (4, body))
            output.write(b"fLaC")
            for number, (kind, content) in enumerate(blocks):
                flag = 0x80 if number == len(blocks) - 1 else 0
                output.write(bytes([flag | kind]) + len(content).to_bytes(3, "big") + content)
            shutil.copyfileobj(source, output, 1 << 20)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def export(station: Station, segments: list[Segment], service: Service, path: Path, progress=lambda done: None) -> dict:
    """Write PATH.flac, PATH.cue and PATH.json, and return the recipe."""
    placed = place(segments, station.crossfade_seconds)
    if not placed:
        raise ValueError("There is no finished song to export yet")

    def read(item: Placed) -> np.ndarray:
        return audio.decode(service.pcm(item.segment.session_id, item.enter, item.enter + item.length)).copy()

    path = path.with_suffix(".flac")
    path.parent.mkdir(parents=True, exist_ok=True)
    title = f"{placed[0].title} – {placed[-1].title}"
    content = recipe(station, placed)
    cue = cue_sheet(placed, title, path.name)
    partial = path.with_suffix(".partial")
    try:
        with soundfile.SoundFile(
            str(partial), "w", samplerate=RATE, channels=2, format="FLAC", subtype="PCM_24"
        ) as output:
            for block in limited(mixed(placed, read, progress)):
                output.write(block)
        text = json.dumps(content, ensure_ascii=False)
        tag_flac(partial, {"TITLE": title, "ARTIST": "ACE Radio", "CUESHEET": cue, "WORKFLOW": text})
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)
    path.with_suffix(".cue").write_text(cue, encoding="utf-8")
    path.with_suffix(".json").write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
    return content
