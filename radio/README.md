# ACE Radio

A station that plays without pause and moves gradually from one style to another. You describe a start
and a destination; the radio plans the way between them, has ACE Music write each song while the previous
one plays, and fades from one to the next.

```sh
(cd ~ && acemusic service start)   # the models; inside the checkout it would use its .venv
uv run python -m radio        # the station's page, http://127.0.0.1:23790/radio
```

`radio/start.sh` does both on Linux and opens the page. It asks first when the GPU has little free memory.
Ctrl+C ends the page; the models go on until `acemusic service stop` or **Stop the models** on the page.

## On the page

The dial is the journey: one lamp per song, its tempo above and its key below. Songs that are ready, being
written or left out look different, and the needle shows where the music is.

- **Sequence of keys** takes your own, such as `Am, F, C, G`, and spreads them evenly over the songs, in place of
  the keys of both ends. Without it the radio goes round the circle of fifths, one neighbouring key at a time.
  **Change the destination** begins the sequence in the form; going back to the start plays it backwards.
- **Freeze** holds the current style; **More like this** makes it the destination; **Change the
  destination** takes the one in the form. Songs already made are still played, so a change is heard after
  the lookahead, two songs by default.
- **Instrumental** leaves out voices and lyrics, also those the descriptions mention.
- **Who writes the words**: the radio's own rules, Ollama or llama.cpp. The list says where each model
  runs. Cloud models of Ollama receive your texts. The radio still decides tempo, key and length, and uses
  its own words when the model is too slow or answers with something unusable.
- **What the lyrics are about**: with a language model, each end of the journey can have a theme, and the
  songs between lead from one to the other. Your own lyrics are sung in the first and last songs.
- **Edit the lyrics** changes the words of the next song that has not been started. The radio holds that song
  while you write, unless less than a minute of music is left. Your words are never replaced.
- **Crossfades** meet on a downbeat and last whole bars, as near the length asked for as the two tempos
  allow: the further apart they are, the shorter the fade. Skip waits for the next bar.
- **End the broadcast** leaves the models loaded for the next one. **Stop the models** also ends the ACE
  Music service and frees the GPU, unless it is making a song for someone else.
- **Export** writes the finished songs to `~/.local/share/acemusic/radio/` as one FLAC, with `.cue` and
  `.json`. The FLAC's `WORKFLOW` tag holds the station and every prompt and seed.

Every song is kept in the library's *Radio* workspace, at about 1.4 GB per hour. The radio deletes nothing.

## On the command line

```sh
python -m radio --plan-only --start "Solo piano, calm" --end "Big band jazz, brass, lively" --segments 8
python -m radio --instrumental --start "..." --end "..." --minutes 60 --export set.flac
python -m radio --llm ollama:MODEL --vocals always --language gl --start "..." --end "..."
python -m radio --help
```

`--station FILE` reads a station from JSON, in the form of `Station.parse` in [schema.py](schema.py).
`--plan-only` needs only Python's standard library. `--llm openai:MODEL --llm-address URL` uses any
OpenAI-compatible server; a key, if it needs one, is read from `ACE_RADIO_LLM_KEY`.

## How it is made

| File | What |
| --- | --- |
| `schema.py` | The station the listener asks for and the segments the director writes |
| `interpolate.py`, `descriptors.py`, `director.py` | Tempo, key, descriptors and lyrics along the journey; no network, no models |
| `service.py`, `scheduler.py`, `audio.py` | Requests to the ACE Music service, the queue ahead of the playback, where each song's sound begins and ends |
| `beats.py` | The bars of each song and the crossfade that joins two of them |
| `llm.py` | Captions and lyrics by a language model |
| `server.py`, `../src/web/radio/` | The page and its API. The service itself is not changed |
| `export.py` | The set as a file |

Tests: `python -m unittest discover -s src/tests -t src -p "test_radio_*.py"` and
`node --test src/tests/web/radio.test.cjs`. `RADIO_NOTES.md` has the measurements and decisions.

The code is under the Apache License 2.0. The **model weights** are under the ACE Music v1 Flash Community
License: read it before broadcasting to others or using the station commercially.
