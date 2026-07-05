# djai — AI Virtual DJ

[![CI](https://github.com/jurewiczM/AI_DJ/actions/workflows/ci.yml/badge.svg)](https://github.com/jurewiczM/AI_DJ/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)

An AI radio station for your own music library. djai analyzes your tracks
(tempo, beat grid, musical key, energy, cue points), beatmatches and
auto-mixes them with proper DJ transitions, picks what to play next based on
a vibe you describe, and talks between songs like a radio host.

Listen locally through your sound card, or broadcast to an Icecast server and
run an online radio station, with a built-in web control panel where nearly
everything is a live knob. Everything runs locally; the only network calls
are the optional LLM API for track selection and banter (Claude, OpenAI,
Groq, xAI, Mistral, Gemini, or a local model) and the optional cloud TTS API
for the host's voice.

```
now playing: Midnight Mirage  (122.0 BPM, 9A)
pick: Sliding into the relative major keeps the groove but lifts the mood a notch.
host: You are locked in with DJ AI. Up next, Neon Causeway.
now playing: Neon Causeway  (124.1 BPM, 9B)
```

## Features

- Beatmatched, EQ-swapped, cue-point-aware transitions, pre-rendered so there are no glitches
- Per-track analysis: BPM, dynamic beat grid, Camelot key, energy curve, cue points
- An LLM picks the next track from a harmonically and tempo-compatible shortlist, steered by a plain-language vibe directive (Claude, OpenAI, Groq, xAI, Mistral, Gemini, or a local model)
- Radio-host voice-overs: LLM banter, filtered for clichés, rendered by local TTS (Piper), ducked over the intro
- Output to a sound card, an audio file, or an Icecast mount (internet radio)
- Live transport controls (pause, skip, stop) from the web panel or terminal keys
- Web control panel: on-air status plus live editing of vibe, model provider, voice engine, persona, station name, ducking and fades, mid-broadcast, with one-click save back to the config file
- Degrades gracefully: with no API key, no voice model or no C compiler it keeps playing
- Optional C DSP core for the audio hot paths, with a tested numpy fallback

**Contents:** [How the mixing works](#how-the-mixing-works),
[Architecture](#architecture), [Requirements](#requirements),
[Install](#install), [Quickstart](#quickstart),
[Online radio](#online-radio-icecast), [Web panel](#web-control-panel),
[Customization](#customization), [Command reference](#command-reference),
[Project layout](#project-layout), [Development](#development)

## How the mixing works

- **Beatmatched transitions.** The outgoing track's fade window is
  time-stretched so its beats land on the incoming track's beat grid. The
  incoming track always plays at native tempo, so there is no tempo jump after
  the fade.
- **EQ bass swap.** Only one track owns the bass at a time; the lows hand over
  mid-fade. This is most of what keeps transitions from sounding muddy.
- **Cue-point aware.** Mixes out of the outro and into the point where the
  intro ends, both snapped to beats.
- **Heuristics prune, the LLM chooses.** Candidates are filtered by BPM
  (within 6%), Camelot-wheel key compatibility and recency; the model picks
  from that shortlist using your vibe directive. With no API key, a
  nearest-BPM heuristic takes over.
- **Radio host.** Banter is written per segue (by the LLM, or from canned
  lines offline), rendered with a local TTS (Piper), and duck-mixed over the
  incoming track's intro. Everything is pre-rendered on background threads, so
  there is no dead air.

## Architecture

```
 ~/Music ──► scan ──► analysis (BPM, beat grid, key, energy, cues)
                          │
                          ▼ SQLite
        ┌──────────── sequencer ────────────┐   one stream of audio blocks
        │  choose next   plan    render     │
        │  (heuristics   (beat   (stretch,  │──►  play    → sound card
        │   + LLM)       math)   EQ swap,   │     render  → .wav
        │       │                 duck)     │     stream  → Icecast mount
        │       ▼                   ▲       │              (ffmpeg-encoded)
        │   host banter ──► Piper TTS       │
        └───────────────────────────────────┘
                          ▲
       web control panel (status + live settings hub)
```

Transitions and voice-overs are computed ahead of playback on background
threads, then the finished audio is streamed, so there are no real-time DSP
constraints. The same block stream feeds all three outputs.

## Requirements

- Python 3.11+
- `ffmpeg` on PATH (decoding all formats plus time-stretching; a build with
  the `rubberband` filter sounds best, plain `atempo` works as a fallback)
- Optional: a C compiler and `make` for the native DSP fast path
- Optional: an API key for one LLM provider (Anthropic, OpenAI, Groq, xAI,
  Mistral or Gemini), or a local OpenAI-compatible server, for track selection
  and banter
- Optional, for the host's voice (any one of): a
  [Piper](https://github.com/OHF-Voice/piper1-gpl) voice model, an
  [ElevenLabs](https://elevenlabs.io/) API key, `espeak-ng`, or any CLI TTS

## Install

```bash
git clone <this repo> && cd dj_ai
./install.sh          # venv + deps + native DSP build + voice model + tests
```

Or by hand:

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev,voice]"   # drop `voice` to skip TTS deps
make native                                # optional C fast path (needs cc)

# For --voice: download a Piper voice model (~60 MB, one time)
.venv/bin/python -m piper.download_voices en_US-lessac-medium \
    --data-dir ~/.local/share/djai/voices
```

## Quickstart

```bash
.venv/bin/djai scan ~/Music        # analyze your library (once; incremental after)
.venv/bin/djai list                # see BPM / key / cue points per track
.venv/bin/djai play --web          # radio mode: auto-mix forever, panel on :8330
```

Ctrl-C stops playback. Analysis is cached in a SQLite database
(`~/.local/share/djai/library.db`; every command accepts `--db` to override).
From the [web panel](#web-control-panel) you can turn on the voice, set a
vibe, rename the station and tune the mix without restarts or file editing.

### Vibe directives (LLM selection)

```bash
export ANTHROPIC_API_KEY=sk-ant-...
.venv/bin/djai play --vibe "chill sunday afternoon"
.venv/bin/djai play --vibe "11pm, bring the energy up slowly"
```

The brain picks each next track from the beatmatchable shortlist and explains
its choice. Without a key (or if the API fails) djai falls back to the
heuristic pick, so the music never stops.

Any provider can be the brain, not just Claude. Set `[brain] provider`, or
leave it `auto` to use whichever key is present:

| Provider | Value | Key |
|---|---|---|
| Anthropic Claude | `anthropic` | `ANTHROPIC_API_KEY` |
| OpenAI | `openai` | `OPENAI_API_KEY` |
| Groq | `groq` | `GROQ_API_KEY` |
| xAI (Grok) | `xai` | `XAI_API_KEY` |
| Mistral | `mistral` | `MISTRAL_API_KEY` |
| Google Gemini | `gemini` | `GOOGLE_API_KEY` |
| Local / OpenAI-compatible | `local` | none; set `[brain] base_url` (Ollama, LM Studio, vLLM) |

```toml
[brain]
provider = "openai"      # or auto | anthropic | groq | xai | mistral | gemini | local
model = "gpt-4o-mini"    # blank = a sensible default for the provider
# base_url = "http://localhost:11434/v1"   # only for provider = "local"
```

The strict-JSON contract is the same everywhere (native structured output
where the provider supports it, prompt-enforced otherwise), as is the fallback
to heuristics when the model is unavailable.

### The talking host

```bash
.venv/bin/djai play --voice                    # canned lines, fully offline
.venv/bin/djai play --voice --vibe "late night warehouse"   # the LLM writes the banter
```

The voice is pluggable: set `[host] tts` in the config (default `auto`), or
switch engines live from the web panel.

| Engine | What it is | Needs |
|---|---|---|
| `piper` | Local neural TTS, free and private | a downloaded `.onnx` voice (see Install) |
| `elevenlabs` | Cloud TTS | `ELEVENLABS_API_KEY`; voice/model in config |
| `openai` | OpenAI TTS (`gpt-4o-mini-tts`, alloy/nova/…), or any OpenAI-compatible server (local Kokoro-FastAPI, LM Studio, openedai-speech) via `openai_base_url` | `OPENAI_API_KEY` (optional for local servers) |
| `groq` | Groq's PlayAI voices | `GROQ_API_KEY` |
| `espeak` | espeak-ng, robotic but zero setup | `apt install espeak-ng` |
| `command` | Any CLI TTS via a `{text}`/`{out}` template | whatever the command needs |
| `auto` | First available of piper, elevenlabs, openai, groq, espeak | none |

Deslopify is on by default (`[host] deslop = true`): banter that leans on
tired radio/AI filler ("buckle up", "without further ado", "take you on a
journey") is rejected and regenerated once. Set it `false` to keep whatever
the model writes.

Examples:

```toml
[host]                          # ElevenLabs host
tts = "elevenlabs"
elevenlabs_voice = "21m00Tcm4TlvDq8ikWAM"   # any voice id from your account
elevenlabs_model = "eleven_multilingual_v2"
```

```toml
[host]                          # OpenAI voices (or gpt-4o-mini-tts steerable voice)
tts = "openai"
openai_voice = "nova"
```

```toml
[host]                          # local Kokoro via its OpenAI-compatible server
tts = "openai"
openai_base_url = "http://localhost:8880/v1"   # kokoro-fastapi; no API key needed
openai_model = "kokoro"
openai_voice = "af_heart"
```

```toml
[host]                          # any other TTS (mimic3, flite, say...)
tts = "command"
tts_command = "flite -voice slt -t {text} -o {out}"
```

Whatever the engine emits (wav, mp3, anything ffmpeg reads) is normalized to
the mix format. If the configured engine can't start, djai says why and keeps
playing without voice-overs.

### Rendering to a file

```bash
.venv/bin/djai render mix.wav --limit 5 --voice --vibe "golden hour rooftop"
```

## Online radio (Icecast)

Point djai at any Icecast 2 mount and it becomes an internet radio station:

```bash
.venv/bin/djai stream icecast://source:hackme@localhost:8000/djai \
    --voice --vibe "eclectic evening radio"
```

Listeners tune in at `http://yourhost:8000/djai`. Details:

- ffmpeg encodes (mp3 or ogg, see config) and feeds the mount, paced at
  realtime, so listeners stay live rather than receiving a burst.
- Now-playing metadata is pushed to the mount on every track change.
- If the connection drops, djai reconnects every few seconds, and transitions
  keep being pre-rendered in the background meanwhile.
- The URL (with credentials) can live in the config file instead of the shell
  history: set `[stream] url`, then just run `djai stream`.

Plain `http://host:port/mount` URLs are accepted too; the username defaults to
`source`. To try it locally: `docker run -p 8000:8000 libretime/icecast`
(default source password `hackme`).

## Web control panel

```bash
.venv/bin/djai play --web            # http://127.0.0.1:8330/
.venv/bin/djai stream --web 9000     # any port
```

The panel shows what's on air (track, BPM, key, elapsed), recent history, mode
and uptime, and nearly everything is editable live, mid-broadcast:

- **Transport controls:** pause/resume, skip to the next track, stop. In a
  terminal session the same controls are on the keyboard: `space`/`p` pause,
  `n` skip, `q` quit.
- **Station name** and **host persona**, used by the next banter.
- **Vibe directive,** which steers the brain's picks. Clearing it returns to
  the BPM autopilot; setting it when no selector was running starts one.
- **Model provider and model:** Anthropic, OpenAI, Groq, xAI, Mistral, Gemini
  or a local OpenAI-compatible server (base URL), swappable on the fly.
- **Deslop,** to toggle the cliché-banter filter.
- **Voice engine:** switch between piper, elevenlabs, openai, groq, espeak and
  command, or enable the voice on a station that started silent.
- **Talk cadence, ducking depth, crossfade length.**
- **Services and keys** (collapsible): paste API keys for every brain and TTS
  provider and set per-service voices, models, the OpenAI-compatible base URL,
  the Piper model path or a custom TTS command. Keys take effect immediately
  (live clients are rebuilt); the panel never shows a key back, only its last
  four characters. Leave a key field blank to keep it, enter `-` to clear it.

Two buttons: **apply** changes the running session only; **apply & save** also
writes the settings to your config file, so the station restarts the same way.
Saved keys go into a `[keys]` section and the file is written with mode 600;
environment variables keep working, but a key set in the config or panel wins.
The config file and the panel edit the same settings.

The page binds to `127.0.0.1` and has no authentication. To expose it (for
example on a radio server), set `[web] host = "0.0.0.0"` and put it behind a
reverse proxy or firewall rule you trust.

## Customization

Two ways to the same settings:

- The [web panel](#web-control-panel): edit live, then *apply & save* to
  persist.
- `~/.config/djai/config.toml` (override with `--config PATH`); print a
  documented sample and save it:

```bash
.venv/bin/djai config > ~/.config/djai/config.toml
```

```toml
[station]
name = "Radio Nocturne"        # what the host calls the station on air

[host]
persona = "dry wit, slow late-night drawl"  # style notes for the banter LLM
talk_every = 3                 # speak every 3rd segue (0 = never)
tts = "auto"                   # auto | piper | elevenlabs | espeak | command
voice = "/path/to/voice.onnx"  # specific Piper voice (default: auto-detect)

[mix]
fade_beats = 16                # longer, blendier crossfades
duck_gain = 0.35               # keep the music louder under the voice

[brain]
provider = "auto"              # auto | anthropic | openai | groq | xai | mistral | gemini | local
model = "claude-opus-4-8"      # model for picks + banter (blank = provider default)
vibe = "eclectic radio"        # default directive when --vibe is omitted

[stream]
url = "icecast://source:hackme@localhost:8000/djai"
format = "mp3"                 # mp3 | ogg
bitrate = "192k"
description = "an AI radio station"
genre = "eclectic"

[web]
port = 8330
host = "127.0.0.1"             # "0.0.0.0" to expose (no auth, so proxy it)
```

CLI flags beat the config file; the config file beats built-in defaults.

### Environment variables

API keys can also be set from the web panel or a `[keys]` config section
(those win over the environment):

| Variable | Effect |
|---|---|
| `ANTHROPIC_API_KEY` | Enables the Claude brain (`--vibe`) and banter |
| `OPENAI_API_KEY` | Enables the OpenAI brain and/or TTS engine |
| `GROQ_API_KEY` | Enables the Groq brain and/or TTS engine |
| `XAI_API_KEY` | Enables the xAI (Grok) brain |
| `MISTRAL_API_KEY` | Enables the Mistral brain |
| `GOOGLE_API_KEY` | Enables the Google Gemini brain |
| `ELEVENLABS_API_KEY` | Enables the ElevenLabs TTS engine |
| `DJAI_MODEL` | Brain model id (same as `[brain] model`) |
| `DJAI_VOICE` | Path to a Piper voice model (same as `[host] voice`) |
| `DJAI_NO_NATIVE` | Force the numpy DSP path even if the C library is built |
| `DJAI_NATIVE_LIB` | Explicit path to `libdjaidsp.so` |

## Command reference

| Command | What it does |
|---|---|
| `djai scan <dir>...` | Analyze new/changed audio files into the database |
| `djai list` | Show analyzed tracks (BPM, key, cues) |
| `djai play` | Auto-mix to the sound card, forever (`--limit N` to stop) |
| `djai render out.wav` | Render the same mix to a file |
| `djai stream [URL]` | Broadcast the mix to an Icecast mount |
| `djai config` | Print a documented config file to stdout |

Mix options for `play`/`render`/`stream`: `--limit N`, `--start ID`,
`--fade-beats N`, `--vibe TEXT`, `--voice`, `--web [PORT]`.
Global: `--db PATH`, `--config PATH`.

## Project layout

Polyglot, using each language where it pulls its weight:

```
djai/            Python: analysis, sequencing, the brain, CLI
djai/web/        HTML + CSS + JavaScript: the status/config frontend
djai/schema.sql  SQL: the library schema
native/dsp.c     C: DSP hot paths (ducking, crossfade) as a shared library
Makefile         build/test orchestration
install.sh       one-command setup (shell)
tests/           pytest suite (synthetic audio, fake LLM/Icecast, no
                 credentials or music files needed)
```

The C core is optional: `djai/native.py` loads it via ctypes when built and
falls back to the identical numpy implementations otherwise (`DJAI_NO_NATIVE=1`
forces the fallback). Both paths are tested for parity.

## Development

```bash
make native     # build the C DSP library
make test       # run the suite twice: native path + numpy fallback
```

Tests synthesize click tracks and chords with known BPM/key, so no real music
files (or API key) are needed.
