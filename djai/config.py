"""User configuration: TOML file + built-in defaults, CLI flags override both.

Default location is ~/.config/djai/config.toml (XDG aware). A missing file
means defaults; a present file with unknown keys is an error so typos don't
get silently ignored. `djai config` prints a documented sample; `save()`
writes the same document back (used by the web panel's "apply & save"), so
the file and the panel edit the same settings.
"""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path(
    os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")
) / "djai" / "config.toml"


@dataclass
class Config:
    station: str = "DJ AI"      # what the host calls the station on air
    persona: str = ""           # extra style notes for the host, e.g. "dry wit, slow drawl"
    talk_every: int = 1         # voice-over every Nth segue (0 = never talk)
    deslop: bool = True         # reject cliché banter and regenerate once
    tts: str = "auto"           # auto | piper | elevenlabs | openai | groq | espeak | command
    voice: str | None = None    # path to a Piper .onnx model (default: auto-detect)
    elevenlabs_voice: str = "21m00Tcm4TlvDq8ikWAM"   # ElevenLabs voice id
    elevenlabs_model: str = "eleven_multilingual_v2"
    openai_voice: str = "alloy"          # alloy | echo | nova | onyx | shimmer | ...
    openai_model: str = "gpt-4o-mini-tts"
    openai_base_url: str | None = None   # any OpenAI-compatible server (local Kokoro etc.)
    groq_voice: str = "Fritz-PlayAI"
    groq_model: str = "playai-tts"
    tts_command: str | None = None  # CLI template with {text} and {out}
    fade_beats: int = 8         # crossfade length in beats
    duck_gain: float = 0.25     # music level under the voice (0..1)
    brain_provider: str | None = None  # auto | anthropic | openai | groq | xai | mistral | gemini | local
    brain_base_url: str | None = None  # OpenAI-compatible server for a "local" brain
    model: str | None = None    # LLM model id (provider-dependent; default per provider)
    vibe: str | None = None     # default vibe directive (enables the LLM selector)
    stream_url: str | None = None    # icecast mount, e.g. icecast://source:pw@host:8000/djai
    stream_format: str = "mp3"       # mp3 | ogg
    stream_bitrate: str = "192k"
    stream_description: str = "an AI radio station"
    stream_genre: str = "eclectic"
    web_port: int = 8330        # status/config page port (--web enables it)
    web_host: str = "127.0.0.1" # bind address; 0.0.0.0 exposes it (no auth!)
    # [keys] - API keys may live here instead of env vars; the file is
    # chmod 600 on save. A key set here overrides the environment.
    anthropic_key: str | None = None
    elevenlabs_key: str | None = None
    openai_key: str | None = None
    groq_key: str | None = None
    google_key: str | None = None
    xai_key: str | None = None
    mistral_key: str | None = None


# (section, key) in the TOML file -> Config attribute.
_KEYS = {
    ("station", "name"): "station",
    ("host", "persona"): "persona",
    ("host", "talk_every"): "talk_every",
    ("host", "deslop"): "deslop",
    ("host", "tts"): "tts",
    ("host", "voice"): "voice",
    ("host", "elevenlabs_voice"): "elevenlabs_voice",
    ("host", "elevenlabs_model"): "elevenlabs_model",
    ("host", "openai_voice"): "openai_voice",
    ("host", "openai_model"): "openai_model",
    ("host", "openai_base_url"): "openai_base_url",
    ("host", "groq_voice"): "groq_voice",
    ("host", "groq_model"): "groq_model",
    ("host", "tts_command"): "tts_command",
    ("mix", "fade_beats"): "fade_beats",
    ("mix", "duck_gain"): "duck_gain",
    ("brain", "provider"): "brain_provider",
    ("brain", "base_url"): "brain_base_url",
    ("brain", "model"): "model",
    ("brain", "vibe"): "vibe",
    ("stream", "url"): "stream_url",
    ("stream", "format"): "stream_format",
    ("stream", "bitrate"): "stream_bitrate",
    ("stream", "description"): "stream_description",
    ("stream", "genre"): "stream_genre",
    ("web", "port"): "web_port",
    ("web", "host"): "web_host",
    ("keys", "anthropic"): "anthropic_key",
    ("keys", "elevenlabs"): "elevenlabs_key",
    ("keys", "openai"): "openai_key",
    ("keys", "groq"): "groq_key",
    ("keys", "google"): "google_key",
    ("keys", "xai"): "xai_key",
    ("keys", "mistral"): "mistral_key",
}

# Config attribute -> the environment variable the rest of the code reads.
ENV_KEYS = {
    "anthropic_key": "ANTHROPIC_API_KEY",
    "elevenlabs_key": "ELEVENLABS_API_KEY",
    "openai_key": "OPENAI_API_KEY",
    "groq_key": "GROQ_API_KEY",
    "google_key": "GOOGLE_API_KEY",
    "xai_key": "XAI_API_KEY",
    "mistral_key": "MISTRAL_API_KEY",
}


def export_keys(cfg: Config) -> None:
    """Publish config-file keys as env vars (a set config key wins).

    Everything downstream (anthropic SDK, TTS backends) reads the standard
    env vars, so this is the single bridge between the two.
    """
    for attr, env in ENV_KEYS.items():
        value = getattr(cfg, attr)
        if value:
            os.environ[env] = value


def load(path: str | Path | None = None) -> Config:
    """Load config; an explicitly given path must exist, the default may not."""
    p = Path(path) if path else DEFAULT_PATH
    cfg = Config()
    if not p.exists():
        if path:
            raise FileNotFoundError(f"config file not found: {p}")
        return cfg

    data = tomllib.loads(p.read_text())
    known_by_section: dict[str, set[str]] = {}
    for (sec, key), attr in _KEYS.items():
        known_by_section.setdefault(sec, set()).add(key)
        if isinstance(data.get(sec), dict) and key in data[sec]:
            setattr(cfg, attr, data[sec][key])

    for sec, body in data.items():
        if sec not in known_by_section or not isinstance(body, dict):
            raise ValueError(f"{p}: unknown section [{sec}]")
        for key in body:
            if key not in known_by_section[sec]:
                raise ValueError(f"{p}: unknown key '{key}' in [{sec}]")
    return cfg


def _line(key: str, value, comment: str = "", example: str = "") -> str:
    """One documented TOML line; unset values become commented examples."""
    if value is None:
        s = f"# {key} = {example}"
    else:
        s = f"{key} = {json.dumps(value)}"  # JSON scalars are valid TOML values
    return f"{s}  # {comment}" if comment else s


def sample(cfg: Config | None = None) -> str:
    """A fully commented config file reflecting the given (or default) values."""
    c = cfg or Config()
    lines = [
        f"# djai configuration - place at {DEFAULT_PATH}",
        "# Every setting is optional; delete anything you don't want to override.",
        "",
        "[station]",
        _line("name", c.station, "what the host calls the station on air"),
        "",
        "[host]",
        _line("persona", c.persona, 'style notes, e.g. "dry wit, slow late-night drawl"'),
        _line("talk_every", c.talk_every, "voice-over every Nth segue (0 = never talk)"),
        _line("deslop", c.deslop, "reject cliché banter and regenerate once"),
        _line("tts", c.tts, "auto | piper | elevenlabs | openai | groq | espeak | command"),
        _line("voice", c.voice, "Piper .onnx model (default: auto-detect, or $DJAI_VOICE)",
              '"/path/to/voice.onnx"'),
        _line("elevenlabs_voice", c.elevenlabs_voice, "needs $ELEVENLABS_API_KEY"),
        _line("elevenlabs_model", c.elevenlabs_model),
        _line("openai_voice", c.openai_voice, "needs $OPENAI_API_KEY (or a local server)"),
        _line("openai_model", c.openai_model),
        _line("openai_base_url", c.openai_base_url,
              "any OpenAI-compatible TTS server", '"http://localhost:8880/v1"'),
        _line("groq_voice", c.groq_voice, "needs $GROQ_API_KEY"),
        _line("groq_model", c.groq_model),
        _line("tts_command", c.tts_command, "any CLI TTS",
              '"flite -voice slt -t {text} -o {out}"'),
        "",
        "[mix]",
        _line("fade_beats", c.fade_beats, "crossfade length in beats"),
        _line("duck_gain", c.duck_gain, "music level while the host talks (0..1)"),
        "",
        "[brain]",
        _line("provider", c.brain_provider,
              "auto | anthropic | openai | groq | xai | mistral | gemini | local",
              '"openai"'),
        _line("base_url", c.brain_base_url,
              "OpenAI-compatible server for provider = \"local\"",
              '"http://localhost:11434/v1"'),
        _line("model", c.model, "LLM model for picks + banter ($DJAI_MODEL also works)",
              '"claude-opus-4-8"'),
        _line("vibe", c.vibe, "default vibe directive (--vibe overrides)",
              '"eclectic radio"'),
        "",
        "[stream]",
        _line("url", c.stream_url, "`djai stream` target",
              '"icecast://source:hackme@localhost:8000/djai"'),
        _line("format", c.stream_format, "mp3 | ogg"),
        _line("bitrate", c.stream_bitrate),
        _line("description", c.stream_description),
        _line("genre", c.stream_genre),
        "",
        "[web]",
        _line("port", c.web_port, "status/config page (--web enables it)"),
        _line("host", c.web_host, 'bind address; "0.0.0.0" exposes it (no auth!)'),
        "",
        "[keys]",
        "# API keys may live here instead of env vars (this file is chmod 600 on save).",
        "# A key set here overrides the environment.",
        _line("anthropic", c.anthropic_key, "Claude track picks + banter", '"sk-ant-..."'),
        _line("elevenlabs", c.elevenlabs_key, "", '"..."'),
        _line("openai", c.openai_key, "OpenAI brain and/or TTS", '"sk-..."'),
        _line("groq", c.groq_key, "Groq brain and/or TTS", '"gsk_..."'),
        _line("google", c.google_key, "Gemini brain", '"..."'),
        _line("xai", c.xai_key, "xAI Grok brain", '"xai-..."'),
        _line("mistral", c.mistral_key, "Mistral brain", '"..."'),
        "",
    ]
    return "\n".join(lines)


def save(cfg: Config, path: str | Path | None = None) -> Path:
    """Write the config back as the documented sample document (mode 600 -
    it may contain API keys)."""
    p = Path(path) if path else DEFAULT_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(sample(cfg))
    p.chmod(0o600)
    return p
