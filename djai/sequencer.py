"""Sequencer: BPM-nearest track picking + pre-rendered beatmatched transitions.

The mix is produced as a stream of stereo float32 blocks so playback and
file rendering share one code path. Transitions are planned from beat grids
(cheap) and rendered offline (time-stretch + EQ swap, see transition.py)
while the current track plays - no realtime DSP constraints.
"""

from __future__ import annotations

import random
import threading
from collections import deque
from collections.abc import Callable, Iterator

import numpy as np

from . import native
from .audio import SAMPLE_RATE, decode
from .db import Track
from .transition import DUCK_GAIN, duck_in, plan_transition, render_transition

FADE_BEATS = 8          # crossfade length in outgoing-track beats
HISTORY_SIZE = 10       # don't repeat within this many tracks
BLOCK_FRAMES = 65536


def choose_next(current: Track, pool: list[Track], recent_ids: set[int]) -> Track:
    """Dumb heuristic: nearest BPM (log scale), avoiding recent plays."""
    candidates = [t for t in pool if t.id != current.id and t.id not in recent_ids]
    if not candidates:
        candidates = [t for t in pool if t.id != current.id] or [current]
    return min(
        candidates,
        key=lambda t: abs(np.log2(t.bpm / current.bpm)) + random.random() * 0.01,
    )


class _Prefetcher:
    """Decode the next track on a background thread so playback never stalls."""

    def __init__(self, track: Track):
        self.track = track
        self._audio: np.ndarray | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        self._audio = decode(self.track.path)

    def get(self) -> np.ndarray:
        self._thread.join()
        assert self._audio is not None
        return self._audio


class _VoiceJob:
    """Pre-render a voice-over (banter + TTS) while the track body streams -
    no dead air waiting on the LLM or the synthesizer."""

    def __init__(self, voice_for: Callable, prev: Track, nxt: Track):
        self._audio: np.ndarray | None = None
        self._thread = threading.Thread(
            target=self._run, args=(voice_for, prev, nxt), daemon=True
        )
        self._thread.start()

    def _run(self, voice_for: Callable, prev: Track, nxt: Track) -> None:
        try:
            self._audio = voice_for(prev, nxt)
        except Exception:  # a broken voice-over must never stop the music
            self._audio = None

    def get(self) -> np.ndarray | None:
        self._thread.join()
        return self._audio


def _blocks(audio: np.ndarray, block: int) -> Iterator[np.ndarray]:
    for i in range(0, len(audio), block):
        yield audio[i : i + block]


def _crossfade(out_seg: np.ndarray, in_seg: np.ndarray) -> np.ndarray:
    """Equal-power crossfade; segments may differ in length (pad with silence)."""
    mixed = native.equal_power_mix(out_seg, in_seg)
    if mixed is not None:
        return mixed
    n = max(len(out_seg), len(in_seg))
    mixed = np.zeros((n, 2), dtype=np.float32)
    t = np.linspace(0.0, 1.0, n, dtype=np.float32)[:, None]
    gain_out = np.cos(t * np.pi / 2)
    gain_in = np.sin(t * np.pi / 2)
    if len(out_seg):
        mixed[: len(out_seg)] += out_seg * gain_out[: len(out_seg)]
    if len(in_seg):
        mixed[: len(in_seg)] += in_seg * gain_in[: len(in_seg)]
    return np.clip(mixed, -1.0, 1.0)


def _live(value):
    """Settings may be plain values or zero-arg callables (live web tweaks)."""
    return value() if callable(value) else value


def stream_mix(
    pool: list[Track],
    start: Track | None = None,
    limit: int | None = None,
    fade_beats: int | Callable[[], int] = FADE_BEATS,
    sr: int = SAMPLE_RATE,
    block: int = BLOCK_FRAMES,
    on_track: Callable[[Track], None] | None = None,
    choose: Callable[[Track, list[Track], set[int]], Track] | None = None,
    voice_for: Callable[[Track, Track], np.ndarray | None] | None = None,
    duck_gain: float | Callable[[], float] = DUCK_GAIN,
    controls=None,
) -> Iterator[np.ndarray]:
    """Yield a continuous stereo float32 mix of the pool, crossfading on beats.

    `limit` bounds the number of tracks played (None = radio mode, forever).
    `choose` overrides track selection (e.g. selector.LLMSelector); the
    default is the nearest-BPM heuristic. `voice_for` (e.g. host.Host.render)
    returns a voice-over for each segue, duck-mixed over the incoming intro.
    `fade_beats`/`duck_gain` may be zero-arg callables, re-read per
    transition so the web panel can adjust them mid-mix.
    `controls` (controls.Controls) lets the mix be skipped or stopped live:
    a skip ends the current track's body early, straight into the next segue.
    """
    choose = choose or choose_next
    if not pool:
        return
    history: deque[int] = deque(maxlen=min(HISTORY_SIZE, max(0, len(pool) - 2)))

    def emit(segment, skippable=True):
        """Yield a segment blockwise; stop early on a live skip/stop command.

        Returns "stop", "skip", or None (played out) - captured via
        `reason = yield from emit(...)`.
        """
        for blk in _blocks(segment, block):
            if controls is not None:
                if controls.stopped:
                    return "stop"
                if skippable and controls.take_skip():
                    return "skip"
            yield blk
        return None

    current = start or random.choice(pool)
    audio = decode(current.path)
    pos = int(current.cue_in * sr)
    played = 1

    while True:
        if on_track:
            on_track(current)
        history.append(current.id)

        last = limit is not None and played >= limit
        if last or len(pool) < 2:
            # Play out to cue_out with a short fade to silence, then stop.
            end = min(len(audio), int(current.cue_out * sr))
            if (yield from emit(audio[pos:end], skippable=False)) != "stop":
                tail = audio[end : end + sr]
                yield from emit(_crossfade(tail, np.zeros((0, 2), np.float32)),
                                skippable=False)
            return

        nxt = choose(current, pool, set(history))
        prefetch = _Prefetcher(nxt)
        voice = _VoiceJob(voice_for, current, nxt) if voice_for else None

        # Plan the transition from beat grids alone, stream the track body
        # while the next track decodes, then render the beatmatched,
        # EQ-swapped fade (pre-rendered - no realtime DSP constraints). A skip
        # here ends the body early and cuts straight into the prepared segue.
        plan = plan_transition(current, nxt, len(audio), max(2, int(_live(fade_beats))), sr)
        if (yield from emit(audio[pos : plan.out_start_f])) == "stop":
            return

        next_audio = prefetch.get()
        # The segue itself isn't skippable: a stray skip belongs to the next track.
        if (yield from emit(render_transition(plan, audio, next_audio, sr),
                            skippable=False)) == "stop":
            return

        current, audio = nxt, next_audio
        pos = min(len(audio), plan.in_end_f)
        if voice is not None:
            v = voice.get()
            if v is not None and len(v):
                # The host talks over the incoming intro, right after the fade.
                duck_in(audio, v, pos, sr, duck_gain=float(_live(duck_gain)))
        played += 1
