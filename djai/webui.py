"""Web status/config server - stdlib only, runs on a daemon thread.

The frontend is a real static app (djai/web/: index.html, style.css, app.js)
served from the package directory; this module only exposes the API:

GET  /             index.html
GET  /static/<f>   frontend assets
GET  /status.json  now playing, history, uptime, settings
POST /config       live tweaks: vibe directive, host talk cadence

Changes apply to the running session only (the TOML file is not rewritten).
Binds to 127.0.0.1 by default; set [web] host = "0.0.0.0" to expose it -
there is no auth, so only do that behind a firewall or reverse proxy.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from . import config as cfgmod
from .controls import Controls
from .db import Track

# Panel form field -> Config attribute, for the per-service TTS settings.
# Attributes in _CLEARABLE accept "-" to reset to None.
_SETTING_FIELDS = {
    "elevenlabs_voice": "elevenlabs_voice",
    "elevenlabs_model": "elevenlabs_model",
    "openai_voice": "openai_voice",
    "openai_model": "openai_model",
    "openai_base_url": "openai_base_url",
    "groq_voice": "groq_voice",
    "groq_model": "groq_model",
    "piper_voice": "voice",
    "tts_command": "tts_command",
}
_CLEARABLE = {"openai_base_url", "voice", "tts_command"}

# Which service keys feed the brain vs. the TTS engine (openai/groq feed both).
_BRAIN_KEYS = {"anthropic_key", "openai_key", "groq_key",
               "google_key", "xai_key", "mistral_key"}
_TTS_KEYS = {"elevenlabs_key", "openai_key", "groq_key"}


def _mask(secret: str | None) -> str | None:
    return f"•••{secret[-4:]}" if secret else None

WEB_DIR = Path(__file__).parent / "web"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}


class StationState:
    """The live control hub shared by the mix pipeline and the web UI.

    The sequencer reaches everything through this object (choose, voice_for,
    duck_gain, fade_beats), so the panel can change settings - and even
    create the LLM selector or the voiced host - mid-session. `apply` also
    mirrors every change into self.config, so "apply & save" persists the
    exact on-air settings back to the TOML file.
    """

    def __init__(self, config, mode: str = "local", stream_url: str | None = None,
                 selector=None, host=None, pool: list[Track] | None = None,
                 config_path=None, fade_beats: int | None = None, brain=None):
        self.config = config
        self.mode = mode
        self.stream_url = stream_url
        self.selector = selector
        self.host = host
        self.brain = brain
        self.pool = pool or []
        self.controls = Controls()  # live skip / pause / stop
        self.config_path = config_path
        self.duck_gain = config.duck_gain
        self.fade_beats = fade_beats if fade_beats is not None else config.fade_beats
        self.started = time.time()
        self.current: dict | None = None
        self.history: deque[dict] = deque(maxlen=20)
        self.notice = ""

    # ---- pipeline-facing seams (passed into sequencer.stream_mix) ----

    def choose(self, current: Track, pool: list[Track], recent_ids: set[int]) -> Track:
        from . import sequencer  # deferred: avoid an import cycle

        if self.selector is not None:
            return self.selector(current, pool, recent_ids)
        return sequencer.choose_next(current, pool, recent_ids)

    def voice_for(self, prev: Track, nxt: Track):
        return self.host.render(prev, nxt) if self.host is not None else None

    def on_track(self, track: Track) -> None:
        if self.current:
            self.history.appendleft(self.current)
        self.current = {
            "name": track.name,
            "bpm": round(track.bpm, 1),
            "key": track.key,
            "started": time.time(),
        }

    # ---- web-facing state ----

    @property
    def vibe(self) -> str | None:
        return self.selector.vibe if self.selector else (
            self.host.vibe if self.host else self.config.vibe
        )

    def snapshot(self) -> dict:
        return {
            "station": self.config.station,
            "persona": self.config.persona,
            "mode": self.mode,
            "stream_url": self.stream_url,
            "uptime": round(time.time() - self.started),
            "current": self.current,
            "history": list(self.history),
            "paused": self.controls.paused,
            "vibe": self.vibe,
            "brain_provider": self.config.brain_provider or "auto",
            "brain_base_url": self.config.brain_base_url,
            "brain_active": getattr(self.brain, "name", None),
            "model": self.config.model or getattr(self.brain, "model", None) or "",
            "llm_selector": self.selector is not None,
            "voice": self.host is not None,
            "tts": self.config.tts,
            "tts_active": getattr(getattr(self.host, "tts", None), "name", None),
            "talk_every": self.host.talk_every if self.host else self.config.talk_every,
            "deslop": "on" if (self.host.deslop if self.host else self.config.deslop) else "off",
            "duck_gain": self.duck_gain,
            "fade_beats": self.fade_beats,
            "config_path": str(self.config_path) if self.config_path else None,
            "notice": self.notice,
            # per-service settings (never the secrets themselves)
            "elevenlabs_voice": self.config.elevenlabs_voice,
            "elevenlabs_model": self.config.elevenlabs_model,
            "openai_voice": self.config.openai_voice,
            "openai_model": self.config.openai_model,
            "openai_base_url": self.config.openai_base_url,
            "groq_voice": self.config.groq_voice,
            "groq_model": self.config.groq_model,
            "piper_voice": self.config.voice,
            "tts_command": self.config.tts_command,
            "keys": {
                attr.removesuffix("_key"): _mask(getattr(self.config, attr)
                                                 or os.environ.get(env))
                for attr, env in cfgmod.ENV_KEYS.items()
            },
        }

    def apply(self, form: dict[str, list[str]]) -> None:
        """Apply panel edits live + mirror them into the config object."""
        notes: list[str] = []

        def field(key: str) -> str | None:
            return form[key][0].strip() if key in form else None

        # -- service keys first: anything (re)created below must see them.
        # Panel semantics: empty = keep, "-" = clear, anything else = replace.
        brain_dirty = tts_dirty = False
        for attr, env in cfgmod.ENV_KEYS.items():
            v = field(attr)
            if not v:
                continue
            if v == "-":
                setattr(self.config, attr, None)
                os.environ.pop(env, None)
            else:
                setattr(self.config, attr, v)
                os.environ[env] = v
            if attr in _BRAIN_KEYS:
                brain_dirty = True
            if attr in _TTS_KEYS:
                tts_dirty = True

        for form_key, attr in _SETTING_FIELDS.items():
            v = field(form_key)
            if not v:
                continue
            setattr(self.config, attr, None if v == "-" and attr in _CLEARABLE else v)
            tts_dirty = True

        # Brain provider / base_url / model are all rebuild triggers.
        for form_key, attr in (("brain_provider", "brain_provider"),
                               ("brain_base_url", "brain_base_url"), ("model", "model")):
            if (v := field(form_key)) is not None:
                setattr(self.config, attr, None if v in ("", "-") else v)
                brain_dirty = True

        if brain_dirty:
            try:
                from . import brain as brainmod

                self.brain = brainmod.create_brain(self.config)
                if self.selector:
                    self.selector.brain = self.brain
                if self.host:
                    self.host.brain = self.brain
                notes.append(f"brain: {self.brain.name}" if self.brain
                             else "brain: heuristics only (no key)")
            except Exception as e:
                notes.append(f"brain: {e}")

        if (v := field("station")) is not None and v:
            self.config.station = v
            if self.host:
                self.host.set_style(station=v)
        if (v := field("persona")) is not None:
            self.config.persona = v
            if self.host:
                self.host.set_style(persona=v)
        if (v := field("vibe")) is not None:
            self.config.vibe = v or None
            if v:
                if self.selector:
                    self.selector.vibe = v
                else:
                    from . import selector as selmod

                    self.selector = selmod.LLMSelector(v, self.pool, brain=self.brain)
                if self.host:
                    self.host.vibe = v
            else:
                self.selector = None  # back to the pure BPM heuristic

        requested_tts = field("tts")
        engine_change = bool(requested_tts) and (
            requested_tts != self.config.tts or self.host is None
        )
        if engine_change or (tts_dirty and self.host is not None):
            previous = self.config.tts
            v = requested_tts if engine_change else self.config.tts
            self.config.tts = v
            try:
                from . import host as hostmod
                from . import tts as ttsmod

                engine = ttsmod.create(self.config)
                if engine is None:
                    raise RuntimeError("no engine available for 'auto'")
                if self.host:
                    self.host.tts = engine
                else:
                    self.host = hostmod.Host(
                        engine, vibe=self.vibe, brain=self.brain,
                        station=self.config.station, persona=self.config.persona,
                        talk_every=self.config.talk_every, deslop=self.config.deslop,
                    )
            except Exception as e:
                self.config.tts = previous  # failed engines aren't committed
                notes.append(f"tts: {e}")

        if (v := field("talk_every")) is not None:
            try:
                n = max(0, int(v))
                self.config.talk_every = n
                if self.host:
                    self.host.talk_every = n
            except ValueError:
                notes.append("talk_every must be a number")
        if (v := field("deslop")) is not None:
            self.config.deslop = v in ("on", "1", "true", "yes")
            if self.host:
                self.host.deslop = self.config.deslop
        if (v := field("duck_gain")) is not None:
            try:
                self.duck_gain = self.config.duck_gain = min(1.0, max(0.0, float(v)))
            except ValueError:
                notes.append("duck_gain must be a number")
        if (v := field("fade_beats")) is not None:
            try:
                self.fade_beats = self.config.fade_beats = min(64, max(2, int(v)))
            except ValueError:
                notes.append("fade_beats must be a number")

        if field("save") == "1":
            try:
                path = cfgmod.save(self.config, self.config_path)
                notes.append(f"saved to {path}")
            except Exception as e:
                notes.append(f"save failed: {e}")

        self.notice = "; ".join(notes) if notes else "applied"


class _Handler(BaseHTTPRequestHandler):
    state: StationState  # set on the subclass by start_web

    def do_GET(self) -> None:
        if self.path == "/status.json":
            self._send(200, "application/json",
                       json.dumps(self.state.snapshot()).encode())
        elif self.path == "/":
            self._send_file(WEB_DIR / "index.html")
        elif self.path.startswith("/static/"):
            name = Path(self.path.removeprefix("/static/")).name  # no traversal
            self._send_file(WEB_DIR / name)
        else:
            self._send(404, "text/plain", b"not found")

    def _send_file(self, path: Path) -> None:
        ctype = CONTENT_TYPES.get(path.suffix)
        if ctype is None or not path.is_file():
            self._send(404, "text/plain", b"not found")
            return
        self._send(200, ctype, path.read_bytes())

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode()
        if self.path == "/config":
            self.state.apply(parse_qs(body))
            self.send_response(303)
            self.send_header("Location", "/")
            self.end_headers()
        elif self.path == "/control":
            action = parse_qs(body).get("action", [""])[0]
            note = self.state.controls.apply(action)
            self._send(200, "application/json",
                       json.dumps({"note": note, "paused": self.state.controls.paused}).encode())
        else:
            self._send(404, "text/plain", b"not found")

    def _send(self, code: int, ctype: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:  # keep the mix log readable
        pass


def start_web(state: StationState, port: int, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    """Serve the UI on a daemon thread; returns the server (for its port)."""
    handler = type("Handler", (_Handler,), {"state": state})
    server = ThreadingHTTPServer((host, port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"web ui: http://{host}:{server.server_port}/", flush=True)
    return server
