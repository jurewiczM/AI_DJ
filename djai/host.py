"""Voice personality: host banter text -> a pluggable TTS engine.

The Host writes a one-liner for each segue (LLM if available, canned
templates otherwise - a missing API key must never mean dead air) and
renders it with whatever TTS engine it was given (see tts.py: Piper,
ElevenLabs, espeak, or any CLI). Voice-overs are pre-rendered on a
background thread by the sequencer and duck-mixed over the incoming
track's intro (see transition.duck_in).
"""

from __future__ import annotations

import json
import random

import numpy as np

from .db import Track

HISTORY_LINES = 10

BANTER_SCHEMA = {
    "type": "object",
    "properties": {"script": {"type": "string"}},
    "required": ["script"],
    "additionalProperties": False,
}

# Overused radio/AI filler the "deslop" pass rejects. Kept distinct from the
# TEMPLATES fallback phrasing below so the two never contradict each other.
DESLOP_PHRASES = (
    "buckle up", "without further ado", "sit back", "settle in",
    "dive in", "dive right in", "let's dive", "take you on a journey",
    "sonic journey", "get ready", "brace yourself", "hold onto your",
    "hold on to your", "in the world of", "we've got a treat", "coming at you",
    "let's get into it", "take it away", "get lost in", "prepare to",
    "let the music", "close your eyes",
)

# System prompt template; rendered once per session so the prefix stays
# byte-stable (cacheable) even with a custom station name / persona.
BANTER_SYSTEM = (
    "You are the charismatic host of {station}, an AI radio station playing "
    "the listener's own music library. Write what you say over the intro of "
    "the incoming track: one or two short sentences, warm late-night radio "
    "energy, mention the incoming track naturally. The text is read aloud by "
    "TTS, so use plain speakable words only - no emojis, hashtags, "
    "abbreviations or stage directions. Vary your phrasing; never repeat the "
    "structure of recent lines. Sound like a real person, not ad copy: no "
    "generic hype or filler clichés (\"buckle up\", \"without further ado\", "
    "\"sit back and relax\", \"take you on a journey\", \"dive in\"), no "
    "em-dash \"not just X, it's Y\" constructions."
)

TEMPLATES = [
    "That was {prev}. This is {nxt}, only on {station}.",
    "{prev} taking us out. Here comes {nxt}.",
    "You are locked in with {station}. Up next, {nxt}.",
    "Keeping it rolling: {nxt}.",
    "And straight into {nxt}. Stay with us.",
]


def speakable(name: str) -> str:
    """Track names come from filenames; make them TTS-friendly."""
    return name.replace("_", " ").replace("-", " ").strip()


class Host:
    """Produces the voice-over for a segue: text -> speech, all pre-rendered.

    `render(prev, nxt)` is the sequencer-facing entry point; any failure
    returns None so the mix simply continues without a voice-over.
    """

    def __init__(
        self,
        tts,
        vibe: str | None = None,
        model: str | None = None,
        client=None,
        brain=None,
        quiet: bool = False,
        station: str = "DJ AI",
        persona: str = "",
        talk_every: int = 1,
        deslop: bool = True,
    ):
        self.tts = tts
        self.vibe = vibe or "freeform - read the room"
        self.quiet = quiet
        self.talk_every = talk_every  # mutable at runtime (web UI); 0 = silent
        self.deslop = deslop  # reject cliché banter and regenerate once
        self._segues = 0
        self.set_style(station, persona)
        self.history: list[str] = []
        # `brain` is any object with pick_json(); `client` is the legacy
        # anthropic-SDK seam (wrapped). A missing brain just means template banter.
        if brain is not None:
            self.brain = brain
        elif client is not None:
            from .brain import AnthropicBrain

            self.brain = AnthropicBrain(model=model, client=client)
        else:
            try:
                from .brain import AnthropicBrain

                self.brain = AnthropicBrain(model=model)
            except Exception:
                self.brain = None  # template banter still works

    def set_style(self, station: str | None = None, persona: str | None = None) -> None:
        """(Re)build the on-air identity; callable mid-session from the web UI.

        The system prompt stays byte-stable between calls so prompt caching
        only resets when the style actually changes.
        """
        if station is not None:
            self.station = station
        if persona is not None:
            self.persona = persona
        self.persona = getattr(self, "persona", "")
        self.system = BANTER_SYSTEM.format(station=self.station)
        if self.persona:
            self.system += f"\nHost persona: {self.persona}"

    def banter_text(self, prev: Track, nxt: Track) -> str:
        text = self._llm_banter(prev, nxt) if self.brain is not None else None
        if text is None:
            text = random.choice(TEMPLATES).format(
                prev=speakable(prev.name), nxt=speakable(nxt.name), station=self.station
            )
        self.history.append(text)
        del self.history[:-HISTORY_LINES]
        return text

    def render(self, prev: Track, nxt: Track) -> np.ndarray | None:
        """Banter + TTS for one segue; None disables the voice-over."""
        self._segues += 1
        if self.talk_every <= 0 or (self._segues - 1) % self.talk_every:
            return None  # talk_every=N: speak on the 1st segue, then every Nth
        try:
            text = self.banter_text(prev, nxt)
            if not self.quiet:
                print(f"host: {text}", flush=True)
            return self.tts.speak(text)
        except Exception as e:
            if not self.quiet:
                print(f"host: skipping voice-over ({e})", flush=True)
            return None

    @staticmethod
    def slop(text: str) -> str | None:
        """First overused-cliché phrase in `text`, or None if it reads clean."""
        low = text.lower()
        return next((p for p in DESLOP_PHRASES if p in low), None)

    def _llm_banter(self, prev: Track, nxt: Track) -> str | None:
        text = self._banter_once(prev, nxt)
        # Deslop: one regeneration if the first draft leans on filler clichés.
        if text and self.deslop and (bad := self.slop(text)):
            retry = self._banter_once(prev, nxt, avoid=bad)
            if retry and not self.slop(retry):
                return retry
        return text

    def _banter_once(self, prev: Track, nxt: Track, avoid: str | None = None) -> str | None:
        prompt = (
            f"Vibe directive: {self.vibe}\n"
            f"Your recent lines (do not repeat their phrasing): "
            f"{json.dumps(self.history) if self.history else '(none yet)'}\n"
            f"Outgoing track: {speakable(prev.name)} ({prev.bpm:.0f} BPM)\n"
            f"Incoming track: {speakable(nxt.name)} ({nxt.bpm:.0f} BPM)\n"
            "Write your line."
        )
        if avoid:
            prompt += (f'\nYour last attempt used the cliché "{avoid}". Write a fresh, '
                       "specific line that avoids it and any similar radio filler.")
        try:
            data = self.brain.pick_json(self.system, prompt, BANTER_SCHEMA)
            return data["script"].strip() or None
        except Exception as e:
            if not self.quiet:
                print(f"host: template banter ({e})", flush=True)
            return None
