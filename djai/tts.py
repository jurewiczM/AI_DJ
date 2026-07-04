"""TTS backends for the radio host - one `speak(text) -> stereo audio` seam.

Engines (config `[host] tts`, default "auto"):

  piper       local neural TTS (free, private; needs a downloaded .onnx voice)
  elevenlabs  cloud TTS (charismatic voices; needs ELEVENLABS_API_KEY)
  openai      OpenAI /v1/audio/speech (needs OPENAI_API_KEY) - or ANY
              OpenAI-compatible server via `openai_base_url` (Kokoro-FastAPI,
              LM Studio, openedai-speech, ...), where a key is optional
  groq        Groq's OpenAI-compatible speech endpoint (needs GROQ_API_KEY)
  espeak      espeak-ng CLI (robotic but installed nearly everywhere, zero setup)
  command     any CLI: a template with {text} and {out} placeholders
  auto        first available of: piper -> elevenlabs -> openai -> groq -> espeak

Every backend renders to a temp file and returns through audio.decode, so
whatever the engine produces (wav/mp3/anything ffmpeg reads) arrives at the
mix sample rate and layout. All failures raise; host.Host.render catches and
skips the voice-over rather than stopping the music.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import tempfile
import urllib.request
import wave
from pathlib import Path

import numpy as np

from .audio import SAMPLE_RATE, decode

DEFAULT_VOICE_DIR = Path(
    os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")
) / "djai" / "voices"

ELEVENLABS_URL = "https://api.elevenlabs.io/v1/text-to-speech"
ELEVENLABS_DEFAULT_VOICE = "21m00Tcm4TlvDq8ikWAM"  # "Rachel"
ELEVENLABS_DEFAULT_MODEL = "eleven_multilingual_v2"

OPENAI_SPEECH_URL = "https://api.openai.com/v1"
GROQ_SPEECH_URL = "https://api.groq.com/openai/v1"


def find_piper_voice(voice_dir: Path = DEFAULT_VOICE_DIR) -> Path | None:
    """Locate a Piper voice model: $DJAI_VOICE, else first .onnx in the dir."""
    env = os.environ.get("DJAI_VOICE")
    if env:
        return Path(env)
    models = sorted(voice_dir.glob("*.onnx"))
    return models[0] if models else None


def _decode_temp(data: bytes, suffix: str) -> np.ndarray:
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:
        f.write(data)
        tmp = f.name
    try:
        return decode(tmp, sr=SAMPLE_RATE, mono=False)
    finally:
        os.unlink(tmp)


class PiperTTS:
    """Local neural TTS via Piper (onnxruntime)."""

    name = "piper"

    def __init__(self, model_path: str | Path):
        from piper import PiperVoice  # deferred: onnxruntime import is slow

        self.voice = PiperVoice.load(model_path)

    def speak(self, text: str) -> np.ndarray:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            tmp = f.name
        try:
            with wave.open(tmp, "wb") as w:
                self.voice.synthesize_wav(text, w)
            return decode(tmp, sr=SAMPLE_RATE, mono=False)
        finally:
            os.unlink(tmp)


class ElevenLabsTTS:
    """Cloud TTS via the ElevenLabs HTTP API (no SDK needed)."""

    name = "elevenlabs"

    def __init__(self, voice: str = ELEVENLABS_DEFAULT_VOICE,
                 model: str = ELEVENLABS_DEFAULT_MODEL, api_key: str | None = None):
        self.api_key = api_key or os.environ.get("ELEVENLABS_API_KEY")
        if not self.api_key:
            raise RuntimeError("ELEVENLABS_API_KEY is not set")
        self.voice = voice
        self.model = model

    def speak(self, text: str) -> np.ndarray:
        req = urllib.request.Request(
            f"{ELEVENLABS_URL}/{self.voice}?output_format=mp3_44100_128",
            data=json.dumps({"text": text, "model_id": self.model}).encode(),
            headers={
                "xi-api-key": self.api_key,
                "Content-Type": "application/json",
                "User-Agent": "djai",
            },
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return _decode_temp(resp.read(), ".mp3")


class OpenAISpeechTTS:
    """Any OpenAI-compatible `/v1/audio/speech` endpoint.

    Covers OpenAI itself, Groq, and self-hosted compatible servers
    (Kokoro-FastAPI, LM Studio, openedai-speech...) - they all take the same
    request: POST {base}/audio/speech with {model, voice, input}.
    """

    def __init__(self, name: str, base_url: str, model: str, voice: str,
                 api_key: str | None, response_format: str = "mp3"):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.voice = voice
        self.api_key = api_key  # optional: local servers usually need none
        self.response_format = response_format

    def speak(self, text: str) -> np.ndarray:
        headers = {"Content-Type": "application/json", "User-Agent": "djai"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            f"{self.base_url}/audio/speech",
            data=json.dumps({
                "model": self.model,
                "voice": self.voice,
                "input": text,
                "response_format": self.response_format,
            }).encode(),
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            return _decode_temp(resp.read(), f".{self.response_format}")


class EspeakTTS:
    """espeak-ng CLI - the zero-setup fallback."""

    name = "espeak"

    def __init__(self, voice: str = "en-us", speed: int = 155):
        self.binary = shutil.which("espeak-ng") or shutil.which("espeak")
        if not self.binary:
            raise RuntimeError("espeak-ng is not installed")
        self.voice = voice
        self.speed = speed

    def speak(self, text: str) -> np.ndarray:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            tmp = f.name
        try:
            subprocess.run(
                [self.binary, "-v", self.voice, "-s", str(self.speed), "-w", tmp, text],
                check=True, capture_output=True,
            )
            return decode(tmp, sr=SAMPLE_RATE, mono=False)
        finally:
            os.unlink(tmp)


class CommandTTS:
    """Any CLI TTS: `[host] tts_command` with {text} and {out} placeholders.

    Example: tts_command = "flite -voice slt -t {text} -o {out}"
    The command must write an ffmpeg-readable audio file to {out}.
    """

    name = "command"

    def __init__(self, template: str):
        if "{out}" not in template:
            raise ValueError("tts_command must contain an {out} placeholder")
        self.template = template

    def speak(self, text: str) -> np.ndarray:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            tmp = f.name
        try:
            cmd = [tok.replace("{text}", text).replace("{out}", tmp)
                   for tok in shlex.split(self.template)]
            subprocess.run(cmd, check=True, capture_output=True)
            return decode(tmp, sr=SAMPLE_RATE, mono=False)
        finally:
            os.unlink(tmp)


def create(cfg):
    """Build the configured TTS engine; None means no engine is available.

    Raises with an actionable message when an explicitly requested engine
    can't start (missing key, missing model, missing binary).
    """
    engine = cfg.tts
    if engine == "auto":
        if cfg.voice or find_piper_voice():
            engine = "piper"
        elif os.environ.get("ELEVENLABS_API_KEY"):
            engine = "elevenlabs"
        elif os.environ.get("OPENAI_API_KEY") or cfg.openai_base_url:
            engine = "openai"
        elif os.environ.get("GROQ_API_KEY"):
            engine = "groq"
        elif shutil.which("espeak-ng") or shutil.which("espeak"):
            engine = "espeak"
        else:
            return None

    if engine == "piper":
        model = Path(cfg.voice).expanduser() if cfg.voice else find_piper_voice()
        if model is None:
            raise RuntimeError(
                f"no Piper voice model in {DEFAULT_VOICE_DIR} - download one with:\n"
                "  python -m piper.download_voices en_US-lessac-medium "
                f"--data-dir {DEFAULT_VOICE_DIR}"
            )
        return PiperTTS(model)
    if engine == "elevenlabs":
        return ElevenLabsTTS(voice=cfg.elevenlabs_voice, model=cfg.elevenlabs_model)
    if engine == "openai":
        key = os.environ.get("OPENAI_API_KEY")
        if not key and not cfg.openai_base_url:
            raise RuntimeError("OPENAI_API_KEY is not set "
                               "(or point [host] openai_base_url at a local server)")
        return OpenAISpeechTTS("openai", cfg.openai_base_url or OPENAI_SPEECH_URL,
                               cfg.openai_model, cfg.openai_voice, key)
    if engine == "groq":
        key = os.environ.get("GROQ_API_KEY")
        if not key:
            raise RuntimeError("GROQ_API_KEY is not set")
        return OpenAISpeechTTS("groq", GROQ_SPEECH_URL, cfg.groq_model,
                               cfg.groq_voice, key, response_format="wav")
    if engine == "espeak":
        return EspeakTTS()
    if engine == "command":
        if not cfg.tts_command:
            raise ValueError("[host] tts = \"command\" needs [host] tts_command")
        return CommandTTS(cfg.tts_command)
    raise ValueError(f"unknown tts engine {engine!r} "
                     "(piper|elevenlabs|openai|groq|espeak|command|auto)")
