"""Phase 3 brain: heuristic shortlist + LLM final pick with vibe directives.

Heuristics prune (BPM window, Camelot key compatibility, recency), then the
LLM makes the final call from a handful of candidates - the whole library is
never sent to the model. Any LLM failure (no API key, network, bad output)
falls back to the top heuristic candidate so the music never stops.
"""

from __future__ import annotations

import json
import os

import numpy as np

from .db import Track

BPM_WINDOW = 0.06        # candidates within +/-6% of current tempo
SHORTLIST_SIZE = 8
HISTORY_LINES = 10       # recent plays shown to the LLM
DEFAULT_MODEL = "claude-opus-4-8"

PICK_SCHEMA = {
    "type": "object",
    "properties": {
        "track_id": {"type": "integer"},
        "reason": {"type": "string"},
    },
    "required": ["track_id", "reason"],
    "additionalProperties": False,
}

# Static system prompt (keep byte-stable: it is the cacheable prefix).
SYSTEM = (
    "You are the music director of an AI radio station mixing the user's own "
    "library. Given the current track, recent history, a vibe directive and a "
    "pre-filtered candidate list, pick the next track. All candidates are "
    "roughly beatmatchable; judge flow instead: honour the vibe directive, "
    "shape a coherent energy arc, prefer harmonically compatible keys "
    "(Camelot: same number, or +/-1 with same letter), and avoid whiplash "
    "between moods. Reply with the chosen track_id and a reason of one short "
    "sentence, phrased like a DJ's log note."
)


def camelot_compatible(a: str | None, b: str | None) -> bool:
    """Same number (relative major/minor) or +/-1 on the same ring mixes cleanly.

    Unknown keys never block a pick - BPM and the LLM still constrain those.
    """
    if not a or not b:
        return True
    na, ra = int(a[:-1]), a[-1]
    nb, rb = int(b[:-1]), b[-1]
    if na == nb:
        return True
    return ra == rb and (na - nb) % 12 in (1, 11)


def shortlist(
    current: Track, pool: list[Track], recent_ids: set[int], size: int = SHORTLIST_SIZE
) -> list[Track]:
    """Cheap deterministic pruning before the LLM sees anything."""
    fresh = [t for t in pool if t.id != current.id and t.id not in recent_ids]
    if not fresh:  # tiny library: allow repeats rather than stopping
        fresh = [t for t in pool if t.id != current.id]
    if not fresh:
        return []

    limit = abs(np.log2(1 + BPM_WINDOW))
    in_window = [t for t in fresh if abs(np.log2(t.bpm / current.bpm)) <= limit]

    def rank(t: Track) -> tuple:
        return (
            not camelot_compatible(current.key, t.key),
            abs(np.log2(t.bpm / current.bpm)),
        )

    # If nothing beatmatches, fall through to the nearest tempos anyway -
    # the transition renderer degrades to a plain crossfade beyond MAX_STRETCH.
    return sorted(in_window or fresh, key=rank)[:size]


class LLMSelector:
    """Drop-in `choose` callable for sequencer.stream_mix.

    Holds the vibe directive and play history; asks the model to pick from
    the heuristic shortlist and prints its reasoning like a DJ log.
    """

    def __init__(
        self,
        vibe: str,
        pool: list[Track],
        model: str | None = None,
        client=None,
        quiet: bool = False,
    ):
        self.vibe = vibe
        self.model = model or os.environ.get("DJAI_MODEL", DEFAULT_MODEL)
        self.quiet = quiet
        self.history: list[str] = []
        # Library-relative energy scale so per-track levels are comparable.
        self._energy_scale = max(
            (float(np.mean(t.energy)) for t in pool if len(t.energy)), default=1.0
        ) or 1.0
        if client is not None:
            self.client = client
        else:
            try:
                import anthropic  # deferred: optional at runtime

                self.client = anthropic.Anthropic()
            except Exception as e:
                self._say(f"selector: LLM unavailable ({e}) - heuristics only")
                self.client = None

    def __call__(self, current: Track, pool: list[Track], recent_ids: set[int]) -> Track:
        self.history.append(current.name)
        del self.history[:-HISTORY_LINES]

        candidates = shortlist(current, pool, recent_ids)
        if not candidates:
            return current
        if self.client is None or len(candidates) == 1:
            return candidates[0]

        pick = self._llm_pick(current, candidates)
        return pick if pick is not None else candidates[0]

    def _describe(self, t: Track) -> dict:
        energy = float(np.mean(t.energy)) / self._energy_scale if len(t.energy) else 0.0
        return {
            "id": t.id,
            "name": t.name,
            "bpm": round(t.bpm, 1),
            "key": t.key,
            "energy": round(energy, 2),
            "minutes": round(t.duration / 60, 1),
        }

    def _llm_pick(self, current: Track, candidates: list[Track]) -> Track | None:
        prompt = (
            f"Vibe directive: {self.vibe}\n"
            f"Recently played: {', '.join(self.history) or '(start of session)'}\n"
            f"Now playing: {json.dumps(self._describe(current))}\n"
            "Candidates:\n"
            + "\n".join(json.dumps(self._describe(t)) for t in candidates)
        )
        try:
            response = self.client.messages.create(
                model=self.model,
                max_tokens=1024,
                system=SYSTEM,
                output_config={"format": {"type": "json_schema", "schema": PICK_SCHEMA}},
                messages=[{"role": "user", "content": prompt}],
            )
            if response.stop_reason not in ("end_turn", "stop_sequence"):
                raise ValueError(f"unexpected stop_reason {response.stop_reason!r}")
            text = next(b.text for b in response.content if b.type == "text")
            data = json.loads(text)
            pick = next((t for t in candidates if t.id == data["track_id"]), None)
            if pick is None:
                raise ValueError(f"model chose unknown track_id {data['track_id']}")
            self._say(f"🧠 {data['reason']}")
            return pick
        except Exception as e:
            self._say(f"selector: falling back to heuristics ({e})")
            return None

    def _say(self, msg: str) -> None:
        if not self.quiet:
            print(msg, flush=True)
