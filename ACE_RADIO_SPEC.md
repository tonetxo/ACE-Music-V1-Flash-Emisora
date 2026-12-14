# ACE Radio — a generative music station with evolving prompts

Instructions for a coding agent. You will work on a **fork of
[ACE-Music/ACE-Music-V1-Flash](https://github.com/ACE-Music/ACE-Music-V1-Flash)**.

> **Language:** this spec is in English, but **always talk to the user in Spanish**:
> questions, progress updates, summaries, explanations and `RADIO_NOTES.md`.
> Code, identifiers, code comments and commit messages stay in English, following the repository's style.

First read the repository's `AGENTS.md`, `docs/API.md`, `docs/PROMPTING.md`, `docs/HOW_IT_WORKS.md`
and `docs/ENGINE_PROTOCOL.md`: they are the source of truth. Where this document contradicts
the code, the code wins; record the discrepancy in `RADIO_NOTES.md`.

---

## 1. Goal

A "radio station" that plays without pause. The user provides:

- An **initial prompt** (caption + optional lyrics + optional parameters: bpm, key, time signature).
- A **final prompt** (same fields).
- The **total length of the journey** (e.g. 60 min) or a **number of segments**, and a transition
  **curve** (linear, ease-in-out, steps, "ping-pong").
- Optional: **loop** mode (on reaching the end, pick a new destination or return to the start) and
  **free drift** mode (no final prompt: the director improvises within constraints).

The system generates a sequence of pieces whose style, instrumentation, mood, tempo and key
shift gradually from the initial prompt to the final one, and plays them with no silence between them.

The key fact that makes this possible: Flash generates **faster than real time** (RTF 1.2× to 8×
depending on the GPU, first audio in ~4–11 s) and **streams audio while it is being written**. So while
segment *k* is playing, segment *k+1* is already being generated.

---

## 2. Fork or external client? Decision

**Work inside the repository itself**, but in two phases so nothing breaks:

| Phase | Where | What | Why |
| --- | --- | --- | --- |
| **1** | New module inside the fork (`radio/` + a page `src/web/radio.*`), **core untouched** | Prompt director + lookahead queue + crossfading player, using only the existing HTTP API | Works now, testable without models, validates the idea |
| **2** | Core (`acemusic/session.py`, `engine.py`, `lm/stages.py`, `daemon/api.rs`) | **Continuation with a new prompt**: fork a song keeping its last N s of music tokens as context, but with a new caption/lyrics | Musically continuous transitions, not a crossfade between two independent songs |

Phase 1 must be working and deliverable before phase 2 starts. Phase 2 is enabled by a
flag (`transition: "crossfade" | "continue"`) and falls back to crossfade if it fails.

Keep the repository's style: Rust for the service/HTTP, Python for the engine, framework-free JS
for the web page. Follow the rules in `AGENTS.md` (tests, clippy, golden files,
`write_cli_reference.py` if you change the CLI).

---

## 3. What the repository already provides (checked in the code)

- HTTP service at `http://127.0.0.1:23765` (`acemusic service start`).
- `POST /api/sessions` with `caption`, `lyrics`, `duration`, `seed`, `bpm`, `keyscale`
  (`"B♭ major"`, `"F# minor"`), `timesignature`, `abc`, `sampling`, `concurrency`, `workspace`.
  Songs are **queued**: a new one waits while another is being generated.
- `GET /api/sessions/{id}/events?since=N`: events `metadata` (the plan, with the actual bpm/key),
  `audio {start,end}` (samples available at 48 kHz), `first_pcm`, `status`, `error`.
- `GET /api/sessions/{id}/pcm?start=S&end=E`: float32 LE interleaved stereo PCM, ≤32 s per request.
  This is what the web player uses (`src/web/player.js`, `src/web/worklet.js`): **reuse them**.
- `POST /api/sessions/{id}/retake {"seconds": S, "seed": N}`: a new song that **keeps the first
  S s** (tokens + audio) and rewrites the rest. Implemented in `Session.fork`
  (`acemusic/session.py`). It **inherits the caption and lyrics** of the original: no new prompt.
- Streaming: the DiT renders windows of 768 frames (30.72 s); each later window re-renders
  256 frames to continue the audio and adds 512. 25 tokens/s.
- LM prompt (`acemusic/lm/contract.py`): `# Caption\n…\n\n# Lyric\n…`, at most 4096 characters.
  Empty lyrics, or lyrics with only tags, become `[Instrumental]`.

---

## 4. Phase 1: director, queue and player (core untouched)

### 4.1 Layout

```
radio/
  director.py        # builds the segment plan (intermediate prompts)
  interpolate.py     # interpolation of numeric/tonal parameters
  scheduler.py       # keeps the lookahead queue filled through the HTTP API
  llm.py             # optional adapter to an LLM (local or online) that writes captions
  schema.py          # dataclasses / JSON Schema for Station, Segment
  tests/
src/web/radio.html, radio.js, radio.css   # the station page (served by web_files.rs)
```

Add the page to `src/crates/acemusic/src/daemon/web_files.rs` so it is served at
`/radio`. If you prefer not to touch Rust in phase 1, `radio/` may include its own minimal
server (aiohttp/FastAPI) proxying to the service; document the choice.

### 4.2 Data model

```jsonc
// Station (what the user defines)
{
  "start": { "caption": "...", "lyrics": "", "bpm": 72, "keyscale": "D minor", "timesignature": 4 },
  "end":   { "caption": "...", "lyrics": "", "bpm": 128, "keyscale": "A minor", "timesignature": 4 },
  "total_minutes": 60,          // or "segments": 20
  "segment_seconds": [120, 240],// range; the director picks within it
  "curve": "ease-in-out",       // linear | ease-in-out | steps | pingpong | custom [[t,v],...]
  "vocals": "auto",             // auto | instrumental | always
  "language": "es",             // language of the lyrics, if any
  "transition": "crossfade",    // crossfade | continue (phase 2)
  "crossfade_seconds": 6,
  "lookahead_segments": 2,
  "loop": "none",               // none | restart | new-destination | drift
  "seed": 1234                  // master seed; segment k uses seed + k
}

// Segment (what the director produces)
{
  "index": 7, "t": 0.35,        // normalized position in the journey after applying the curve
  "caption": "...", "lyrics": "...",
  "bpm": 94, "keyscale": "F major", "timesignature": 4,
  "duration": 180, "seed": 1241,
  "session_id": null, "status": "planned|queued|generating|ready|playing|done|failed"
}
```

### 4.3 Prompt director (the core of the feature)

Input: a Station. Output: a list of Segments, produced **lazily** (only the next
`lookahead_segments + 1`), so the destination can be changed live.

**a) Numeric/musical parameters** (`interpolate.py`, deterministic):

- `t_k = curve(k / (N-1))`.
- **BPM**: interpolate on a logarithmic scale, round to an integer; cap the jump between
  consecutive segments (e.g. ≤ 8 %) so the crossfade does not clash.
- **Key**: do not interpolate linearly. Take the shortest path on the **circle of fifths**
  between start and end, modulating to neighbouring or relative keys (major↔relative minor
  costs 0.5 of a step). Spread the steps over the segments according to the curve.
  Use the spelling the repository accepts (`"B♭ major"`, `"F# minor"`).
- **Time signature**: changes at a single point (the segment where `t` crosses 0.5), or never if both are equal.
- **Duration**: within `segment_seconds`, adjusted so the total matches `total_minutes`.

**b) Text (caption and lyrics)**: two strategies; the first must always be available:

1. **Descriptor interpolation (no LLM, deterministic).**
   Split each caption into fields as in `docs/PROMPTING.md`: genre, voice, instruments,
   mood/energy, production, tempo. Either ask the user for the fields already separated or
   extract them with heuristics + vocabulary lists. For each `t`:
   - Instruments: those of the start drop out and those of the end come in, staggered
     (each instrument has a random threshold fixed by the seed). Never fewer than 2 or
     more than ~7 named instruments.
   - Genre: `t<0.3` start, `0.3–0.7` explicit blend ("X with Y undertones", "X blended with Y"),
     `t>0.7` destination.
   - Mood and production: the same, with bridging adjectives.
   - Result: an English caption (recommended by the repository), 150–450 characters, with no
     contradictions (e.g. never "slow" + "high-energy").
2. **Writing with an LLM (optional, `llm.py`).**
   Interface `CaptionWriter.write(prev_caption, start, end, t, params) -> {caption, lyrics}`.
   Adapters: a local OpenAI-compatible LLM (Ollama/llama.cpp/LM Studio) and a configurable
   online one. The system prompt must include the rules of `docs/PROMPTING.md`
   (describe what is heard, no artist names; section tags with arrangement notes; choruses
   written out in full; ≤4096 characters in total), the previous segment (for continuity), both
   endpoints, `t`, and the parameters already fixed by `interpolate.py` (the LLM does **not** decide
   bpm or key: it receives them). Ask for JSON output and validate it; after two failures, fall back to strategy 1.
   Important: **do not load the LLM on the same GPU** if it does not fit alongside ACE; default to CPU or remote.

**c) Lyrics.**
- `vocals: instrumental` → lyrics with section tags only (instrumental structure, see PROMPTING.md).
- With vocals: the lyrics must also evolve thematically (imagery of the start → of the end) and
  their length must fit `duration`. Tags carry arrangement notes consistent with the caption,
  e.g. `[Intro - Solo Piano, Rain Ambience]`.
- For clean crossfades: **every segment starts with an `[Intro …]` and ends with an
  `[Outro - … fades out]`** without vocals, each at least `crossfade_seconds` long.

**d) Live editing.** The user can change the final prompt or the curve, or "freeze"
(hold `t` fixed) while music plays. The director only recomputes segments still `planned`.

### 4.4 Scheduler (lookahead queue)

- An async loop that guarantees there are always `lookahead_segments` segments in
  `queued|generating|ready` state ahead of the one playing.
- Creates each session with `POST /api/sessions` (`streaming: true`, its own workspace "Radio")
  and follows `events?since=N`.
- A segment is **ready to play** when its available audio exceeds
  `expected_playback_position + margin`; compute the margin from the measured RTF
  (`audio` events against `elapsed`). If the observed RTF < 1.1, automatically lengthen
  the following segments or reduce the lookahead, and warn in the UI.
- Use the actual `metadata` of the plan (the bpm/key the model chose) for the next
  segment: if the plan drifted, correct the next segment's target instead of accumulating error.
- Errors/`failed`: retry once with `seed+1000003`; if it fails again, skip the segment
  and let the director recompute.
- Optional minimum-quality check: discard a segment shorter than 50 % of what was requested or
  silent (RMS); this must never block the broadcast.

### 4.5 Player

- Based on `src/web/player.js` + `worklet.js` (the AudioWorklet that already consumes PCM from `/pcm`).
- Two decks, A/B. Constant-power crossfade (sine/cosine curves) of `crossfade_seconds`
  between the outro of segment *k* and the intro of *k+1*. Optional: align the start of the crossfade
  to the beat using the bpm from `metadata` (start on a bar boundary).
- Loudness: the service already delivers −16 LUFS in files; for streamed PCM, apply a gentle
  gain measured on the first window to avoid volume jumps.
- UI: now playing (title, caption, bpm, key, journey `t`), a journey bar start→end
  with segments coloured by state, the next two captions, buttons for
  pause / skip / freeze / "more like this" (sets the current caption as the new destination) /
  save segment, and an editor for start/end/curve.
- Export the whole set (`radio export`) to a single FLAC with the crossfades applied,
  plus a `.cue`/JSON with captions and timings.

### 4.6 CLI

Add `acemusic radio` (or, in phase 1, `python -m radio`):

```
acemusic radio --start "..." --end "..." --minutes 60 --curve ease-in-out \
               [--start-lyrics f.txt] [--end-lyrics f.txt] [--instrumental] \
               [--llm ollama:qwen3:8b | --llm none] [--transition crossfade|continue] \
               [--export set.flac] [--plan-only]
```

`--plan-only` prints the planned segments (JSON) without generating audio: useful for
reviewing the director and for tests. If you touch the Rust parser, run
`python src/tools/write_cli_reference.py`.

---

## 5. Phase 2: continuation with a new prompt (core changes)

Goal: instead of two independent songs joined by a crossfade, segment *k+1*
**musically continues** the last seconds of *k*, but conditioned on the new caption/lyrics.

Starting point: `Session.fork` (`acemusic/session.py`) already copies the music-token prefix
(`state["ids"]`, `state["music_tokens"]`), the `timeline` and the PCM up to an even
frame. What is missing:

1. **API**: `POST /api/sessions/{id}/continue` with
   `{"caption", "lyrics", "context_seconds": 20, "duration", "seed", "bpm"?, "keyscale"?}`.
   Route in `src/crates/acemusic/src/daemon/api.rs` (next to `retake`), a new message in the
   executor protocol (`docs/ENGINE_PROTOCOL.md`, `acemusic/engine.py`, with `retake` as the model).
2. **LM**: build the new song's state as
   `prompt(new_caption, new_lyrics) + plan + the previous song's last context_seconds·25 music tokens`
   and keep generating in the `music` stage. Study `acemusic/lm/stages.py` and
   `contract.py` to see how `ids` and the plan are built; decide whether the plan is **rewritten**
   (let the LM write a new plan, then inject the context tokens) or **synthesized**
   from the director's bpm/key. Document which works better by listening.
   Note: the LM uses mixed attention (3 of every 4 layers are linear with state): the prefix must be
   fully re-prefilled, not reuse the previous song's state.
3. **DiT**: the window spanning the change must use the new conditioning and continue the
   previous latent (as the 256-frame overlap does). Look at `acemusic/pipeline.py` and
   `timeline.py` (`first_packet_latent`, `fork`). The context audio is **not** emitted again:
   the new song starts at the cut and the player chains it with no crossfade (or with a short
   one of 0.5–1 s to hide phase differences).
4. **Constraint**: continuation needs the previous song to have generated at least
   `context_seconds` of tokens; the scheduler issues `continue` when segment *k* has reached
   `duration − context_seconds − margin` in generation (not in playback).
5. **Validation** (a repository rule): compare numerically (SNR of latents/audio) against a
   normal retake with the same caption to check nothing broke, and **listen** to
   real transitions before calling it right. Keep 3–5 examples in `radio/samples/`
   (out of git if they are large) and describe what you heard in `RADIO_NOTES.md`.

If phase 2 turns out unstable (glitches, the LM ignores the new caption), keep it
behind the flag, document why, and leave crossfade as the default.

---

## 6. Tests and acceptance criteria

Without models (CI):

- `radio/tests`: bpm/key interpolation (circle-of-fifths path, jump limits),
  curves, duration totals, determinism per seed, ≤4096-character validation,
  fallback when the LLM returns garbage.
- Scheduler against the repository's fake service (`src/tests/cli/fake_engine.py` / HTTP fixtures):
  keeps the lookahead, retries failures, leaves no gaps.
- Web: a crossfade test (with `src/tests/web/*.test.cjs` as the model).
- Run what `AGENTS.md` asks: `cargo build --locked`, `cargo clippy --locked --all-targets -- -D warnings`,
  `python -m unittest discover -s src/tests -t src`, and if you touch the service, `cargo test --locked`
  and the HTTP parity tests. If you change a behaviour on purpose, update the golden file and say why.

With models (manual):

- 30 minutes of continuous broadcast with no silences > 0.5 s and no underruns on the target GPU.
- By ear, minute 0 sounds like the initial prompt and the last minute like the final one, and there are no
  abrupt jumps between consecutive segments.
- Changing the destination live takes effect at the latest on segment `current + lookahead + 1`.

---

## 7. Suggested order of work

1. Read the documents listed above; start the service; generate a song over HTTP and play it through `/pcm`.
2. `interpolate.py` + `director.py` (strategy 1) + `--plan-only` + tests.
3. `scheduler.py` against the real service, then against the fake one in tests.
4. The `/radio` page with two decks and crossfade.
5. The optional LLM adapter.
6. Set export.
7. Phase 2 on a separate branch (`radio-continue`).

Small commits, one per step, with the reason in the message. Never commit model weights or large audio files.
At the end of each step, summarize to the user **in Spanish** what was done, how to try it, and what comes next.

---

## 8. Licences

The repository's code is Apache-2.0; the **weights** are under the *ACE Music v1 Flash Community License*.
Review it before any public or commercial use of the station (e.g. live streaming
to third parties) and add a notice to the fork's README.
