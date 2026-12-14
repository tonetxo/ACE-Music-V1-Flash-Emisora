"""Optional captions and lyrics by a language model: Ollama, llama.cpp or any OpenAI-compatible server.

The director still decides tempo, key, metre and length; the language model only writes the words.
When it is slow or answers with something unusable, the director's own text is used.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from typing import Protocol
import urllib.error
import urllib.request

from .descriptors import VOICES, boundary_sentence
from .director import Director, is_sung, with_edges
from .schema import DIRECTOR, LISTENER, MAX_PROMPT_CHARS, PLANNED, Prompt, Segment

log = logging.getLogger("radio")

OLLAMA, LLAMACPP, OPENAI = "ollama", "llama.cpp", "openai"
ADDRESSES = {OLLAMA: "http://127.0.0.1:11434", LLAMACPP: "http://127.0.0.1:8080", OPENAI: "https://api.openai.com"}
API_KEY = "ACE_RADIO_LLM_KEY"
ATTEMPTS = 2
PATIENCE = 120  # Seconds to wait for the text of one song.
LOW_BUFFER = 45  # Seconds of music left at which the radio stops waiting for a text.
SHORTEST, LONGEST = 80, 800
# A code such as "gl" is taken for Spanish by small models; the name is not.
LANGUAGES = {
    "gl": "Galician", "es": "Spanish", "pt": "Portuguese", "ca": "Catalan", "eu": "Basque", "en": "English",
    "fr": "French", "it": "Italian", "de": "German", "ja": "Japanese", "ko": "Korean", "zh": "Chinese",
}  # fmt: skip

VOICE = rf"\b(?:{'|'.join(VOICES)}|choir|lyrics|sung)\b"

SCHEMA = {
    "type": "object",
    "properties": {"caption": {"type": "string"}, "lyrics": {"type": "string"}},
    "required": ["caption", "lyrics"],
}
INSTRUCTIONS = """\
You write prompts for a music model that plays a radio station whose songs change gradually from a first
style to a last one. You write the next song: its caption and its lyrics. Answer with JSON only:
{"caption": "...", "lyrics": "..."}

Caption, in English, one paragraph of 150 to 450 characters:
- Say what a listener hears: genre, voice, 2 to 7 named instruments, mood and energy, production.
- Never name an artist, a band or a song. Never contradict yourself ("slow" and "high-energy").
- Do not mention tempo in BPM, key or length: they are already fixed. Let the mood suit the given tempo.
- Position 0 is the first style and 1 the last one. Near 0 keep the first style with a hint of the last; around
  0.5 blend both; near 1 write the last style with a trace of the first.
- Change only a little from the previous caption: keep most of its instruments, swap one or two.

Lyrics:
- Group them in sections that start with a tag in square brackets with a short arrangement note in English,
  such as [Verse 1 - Soft Female Vocal, Piano Only] or [Chorus - Full Band]. The tags match the caption.
- The first section is [Intro - Instrumental, ...] and the last [Outro - Instrumental, ... Fades Out], without words.
- When "sung" is false the song is instrumental: the caption mentions no voice, singer, choir or lyrics, and you write only tags, one per section, and no other line.
- For a sung song write the words in the requested language, one singable phrase per line, lines of similar length,
  about as many lines as asked. Write the chorus out in full each time it returns. No stage directions, no emoji.
- A style may come with a "theme": the words are about it, in images of your own, without quoting it. The subject
  moves like the music: near position 0 the first style's theme or lyrics, near 1 the last one's, around 0.5 a story
  that leads from one to the other. Do not repeat the lyrics you are given.
"""


class CaptionWriter(Protocol):
    name: str

    def write(self, prev_caption: str, start: Prompt, end: Prompt, t: float, params: dict) -> dict:
        """The raw {"caption", "lyrics"} of one song. Raises ValueError or OSError."""


def user_message(prev_caption: str, start: Prompt, end: Prompt, t: float, params: dict) -> str:
    def described(prompt: Prompt) -> dict:
        words = {"theme": prompt.theme, "lyrics": prompt.lyrics[:1200]} if params.get("sung") else {}
        return {"caption": prompt.caption, **{name: text for name, text in words.items() if text}}

    return json.dumps(
        {
            "first_style": described(start),
            "last_style": described(end),
            "position": round(t, 3),
            "previous_caption": prev_caption,
            **params,
        },
        ensure_ascii=False,
    )


def ask(address: str, path: str, body: dict | None = None, key: str = "", timeout: float = PATIENCE) -> dict:
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(address.rstrip("/") + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as error:
        raise OSError(f"{error.code}: {error.read(300).decode(errors='replace')}") from error


def parsed(text: str) -> dict:
    """The JSON object of an answer, also when it is wrapped in a code fence or in reasoning."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)
    first, last = text.find("{"), text.rfind("}")
    if first < 0 or last < first:
        raise ValueError("The answer has no JSON object")
    value = json.loads(text[first : last + 1], strict=False)
    if not isinstance(value, dict):
        raise ValueError("The answer is not a JSON object")
    return value


class OllamaWriter:
    def __init__(self, model: str, address: str = ""):
        self.name, self.model = f"{OLLAMA}:{model}", model
        self.address = address or ADDRESSES[OLLAMA]

    def write(self, prev_caption, start, end, t, params):
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": INSTRUCTIONS},
                {"role": "user", "content": user_message(prev_caption, start, end, t, params)},
            ],
            "format": SCHEMA,
            "stream": False,
            "think": False,
            # The music models fill the GPU, so a local model runs on the processor.
            "options": {"num_gpu": 0, "num_ctx": 8192, "temperature": 0.8},
        }
        return parsed(ask(self.address, "/api/chat", body)["message"]["content"])


class OpenAIWriter:
    """llama.cpp, LM Studio and remote services. Where the model runs is set on that server."""

    def __init__(self, provider: str, model: str, address: str = ""):
        self.name, self.model = f"{provider}:{model}", model
        self.address = address or ADDRESSES[provider]
        # The key is for the remote service only; a local server gets none.
        self.key = os.environ.get(API_KEY, "") if provider == OPENAI else ""

    def write(self, prev_caption, start, end, t, params):
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": INSTRUCTIONS},
                {"role": "user", "content": user_message(prev_caption, start, end, t, params)},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "song", "strict": True, "schema": {**SCHEMA, "additionalProperties": False}},
            },
            "temperature": 0.8,
        }
        return parsed(ask(self.address, "/v1/chat/completions", body, self.key)["choices"][0]["message"]["content"])


def writer(choice: str, address: str = "") -> CaptionWriter | None:
    """The writer of "ollama:MODEL", "llama.cpp:MODEL" or "openai:MODEL"; None for "none"."""
    if not choice or choice == "none":
        return None
    provider, _, model = choice.partition(":")
    if provider not in ADDRESSES or not model:
        raise ValueError("The language model must be none, ollama:MODEL, llama.cpp:MODEL or openai:MODEL")
    return OllamaWriter(model, address) if provider == OLLAMA else OpenAIWriter(provider, model, address)


def providers() -> list[dict]:
    """The models each local server offers, and where each one would run."""

    def ollama():
        return [
            {"name": model["name"], "place": "cloud" if model.get("remote_host") else "cpu"}
            for model in ask(ADDRESSES[OLLAMA], "/api/tags", timeout=3)["models"]
            if "completion" in model.get("capabilities", ["completion"])
        ]

    def llamacpp():
        found = []
        for model in ask(ADDRESSES[LLAMACPP], "/v1/models", timeout=3)["data"]:
            status = model.get("status")
            options = (status.get("args") if isinstance(status, dict) else None) or []
            layers = options[options.index("--n-gpu-layers") + 1] if "--n-gpu-layers" in options[:-1] else ""
            # "auto" uses what the music models leave free; a fixed number may not fit next to them.
            place = "gpu" if layers.isdigit() and int(layers) else "auto" if layers == "auto" else ""
            found.append({"name": model["id"], "place": place})
        return found

    out = []
    for provider, models in ((OLLAMA, ollama), (LLAMACPP, llamacpp)):
        try:
            out.append({"id": provider, "models": sorted(models(), key=lambda m: m["name"].lower())})
        except (OSError, ValueError, KeyError, TypeError):
            out.append({"id": provider, "models": [], "error": "unreachable"})
    return out


def checked(answer: dict, segment: Segment, sung: bool) -> tuple[str, str]:
    """The caption and lyrics of an answer, made safe for a crossfade, or ValueError."""
    caption, lyrics = answer.get("caption"), answer.get("lyrics")
    if not isinstance(caption, str) or not isinstance(lyrics, str):
        raise ValueError("The caption and the lyrics must be text")
    caption = " ".join(caption.split())
    if not SHORTEST <= len(caption) <= LONGEST:
        raise ValueError(f"The caption has {len(caption)} characters")
    if not sung and re.search(
        VOICE, re.sub(r"\b(?:no|without|zero)\s+(?:\w+\s+)?vocals?\b", "", caption, flags=re.I), re.I
    ):
        raise ValueError("An instrumental caption should not describe a voice")
    if not sung and "instrumental" not in caption.lower():
        caption = f"Instrumental, no vocals. {caption}"
    caption = f"{caption.rstrip('. ')}. {boundary_sentence(not sung)}"
    lyrics = lyrics.replace("\r\n", "\n").strip()
    if sung and not is_sung(lyrics):
        raise ValueError("The song should have words to sing")
    if not sung and (is_sung(lyrics) or not lyrics):
        lyrics = segment.lyrics if not is_sung(segment.lyrics) else ""
    if lyrics:
        lyrics = with_edges(lyrics)
    if len(caption) + len(lyrics) > MAX_PROMPT_CHARS:
        raise ValueError(f"The text is longer than {MAX_PROMPT_CHARS} characters")
    return caption, lyrics


class Scribe:
    """Writes the next song's text in a thread, so that music never waits for words."""

    def __init__(self, source: CaptionWriter, clock=time.monotonic):
        self.source = source
        self.clock = clock
        self.segment: Segment | None = None  # The one being written.
        self.began = 0.0
        self.thread: threading.Thread | None = None
        self.settled: set[int] = set()  # id() of segments that keep the director's text.
        self.kept: list[Segment] = []  # Holds them, so that an id is never used again.
        self.error: str | None = None

    @property
    def busy(self) -> bool:
        return self.segment is not None

    def settle(self, segment: Segment) -> None:
        self.settled.add(id(segment))
        self.kept.append(segment)

    def task(self, director: Director, segment: Segment) -> tuple[bool, bool] | None:
        """Whether the song is sung and whether the user's own caption stays; None for nothing to write."""
        leg = next(leg for leg in director.legs if leg.number == segment.leg)
        side = leg.end if segment.t >= 0.5 else leg.start
        sung = director.wants_vocals(side)
        own = segment.t in (0.0, 1.0) and not segment.frozen
        if own and (not sung or is_sung(side.lyrics)):
            return None
        return sung, own

    def written(self, director: Director, segment: Segment) -> bool:
        """Whether the segment's text is final, unless the listener changes it."""
        settled = segment.writer != DIRECTOR or id(segment) in self.settled
        return settled or self.task(director, segment) is None

    def begin(self, radio, segment: Segment) -> None:
        """Start on this segment's text, unless it is done, under way or not needed. Holds the radio's lock."""
        if self.busy or segment.writer != DIRECTOR or id(segment) in self.settled:
            return
        task = self.task(radio.director, segment)
        if task is None:
            self.settle(segment)
            return
        sung, own = task
        leg = next(leg for leg in radio.director.legs if leg.number == segment.leg)
        before = radio.segments[segment.index - 1].caption if segment.index else ""
        words = segment.duration - 2 * radio.station.crossfade_seconds
        params = {
            "bpm": segment.bpm,
            "key": segment.keyscale,
            "beats_per_bar": segment.timesignature,
            "seconds": segment.duration,
            "suggested_instruments": segment.fields.instruments,
            "sung": sung,
        }
        if sung:
            language = radio.station.language
            params.update(language=LANGUAGES.get(language.lower(), language), sung_lines=max(4, round(words / 4.5)))
        self.segment, self.began = segment, self.clock()
        caption = radio.director.own_caption(leg.end if segment.t else leg.start, not sung) if own else None
        arguments = (radio, segment, (before, leg.start, leg.end, segment.t, params), sung, caption)
        self.thread = threading.Thread(target=self.work, args=arguments, daemon=True)
        self.thread.start()

    def work(self, radio, segment: Segment, arguments: tuple, sung: bool, own: str | None) -> None:
        result = error = None
        for _ in range(ATTEMPTS):
            try:
                result = checked(self.source.write(*arguments), segment, sung)
                break
            except (OSError, ValueError, KeyError, TypeError, IndexError) as problem:
                error = f"{self.source.name}: {problem}"
                log.warning("%s", error)
        with radio.lock:
            current = self.segment is segment
            if current:
                self.segment = None
            self.error = None if result else error
            wanted = any(known is segment for known in radio.segments) and segment.status == PLANNED
            wanted = wanted and segment.writer == DIRECTOR  # The listener's words stay.
            if result and current and wanted:
                segment.lyrics = result[1]
                segment.caption = own or result[0]
                segment.lyrics = segment.lyrics[: MAX_PROMPT_CHARS - len(segment.caption)]
                segment.writer = self.source.name
            elif current:
                self.settle(segment)
        radio.woken.set()

    def prepare(self, radio, segment: Segment) -> bool:
        """Whether the segment can go to the music model now. Holds the radio's lock."""
        if segment.writer == LISTENER:
            return True
        self.begin(radio, segment)
        if self.segment is not segment:
            # Busy with a segment the listener has since replaced: its text is not used.
            if self.busy and not any(known is self.segment for known in radio.segments):
                self.segment = None
                self.begin(radio, segment)
                return self.segment is not segment
            return not self.busy or segment.writer != DIRECTOR or id(segment) in self.settled
        waited = self.clock() - self.began
        if waited > PATIENCE or (radio.current >= 0 and radio.buffered() < LOW_BUFFER):
            self.error = f"{self.source.name}: too slow"
            self.segment = None
            self.settle(segment)
            return True
        return False
