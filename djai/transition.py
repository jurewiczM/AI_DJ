"""Phase-2 transition rendering: beatmatched, EQ-swapped crossfades.

For each transition the outgoing track's fade window (N beats ending at its
cue_out) is time-stretched so its beats land exactly on the incoming track's
beat grid, then the two are crossfaded with a bass handoff: the outgoing
track's lows are cut as the incoming track's lows enter. The incoming track
plays at native tempo throughout, so the mix continues seamlessly after the
fade with no tempo jump.

Planning (beat math only) is separate from rendering (audio DSP) so the
sequencer can stream the track body while the next track is still decoding.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import butter, sosfiltfilt

from . import native
from .audio import SAMPLE_RATE
from .db import Track
from .stretch import fit_length, time_stretch

BASS_CROSSOVER_HZ = 200.0
# Max tempo adjustment we'll attempt; beyond this a plain crossfade sounds
# better than an audible stretch artifact.
MAX_STRETCH = 0.16


@dataclass
class TransitionPlan:
    out_start_f: int   # outgoing frame where the fade begins
    out_end_f: int     # outgoing frame where the fade ends
    in_start_f: int    # incoming frame where it enters (its cue_in beat)
    in_end_f: int      # incoming frame where the fade ends / body resumes
    rate: float        # tempo factor applied to the outgoing fade window
    n_beats: int
    beatmatch: bool    # False = tempo gap too wide, plain (unstretched) fade


def plan_transition(
    out_track: Track, in_track: Track, out_len: int,
    fade_beats: int, sr: int = SAMPLE_RATE,
) -> TransitionPlan:
    """Compute fade windows from the two beat grids. No audio needed."""
    out_beats, in_beats = out_track.beats, in_track.beats
    end_idx = int(np.argmin(np.abs(out_beats - out_track.cue_out)))
    in_idx = int(np.argmin(np.abs(in_beats - in_track.cue_in)))

    n_beats = min(fade_beats, end_idx, len(in_beats) - 1 - in_idx)
    if n_beats >= 2:
        out_start_f = int(out_beats[end_idx - n_beats] * sr)
        out_end_f = min(out_len, int(out_beats[end_idx] * sr))
        in_start_f = int(in_beats[in_idx] * sr)
        in_end_f = int(in_beats[in_idx + n_beats] * sr)
        rate = (out_end_f - out_start_f) / max(1, in_end_f - in_start_f)
        if abs(rate - 1.0) <= MAX_STRETCH and out_end_f > out_start_f:
            return TransitionPlan(out_start_f, out_end_f, in_start_f, in_end_f,
                                  rate, n_beats, beatmatch=True)

    # Fallback: plain on-beat crossfade, no stretch (still EQ-swapped).
    fade_end = out_track.cue_out
    fade_start = max(0.0, fade_end - 2.0) if n_beats < 2 else float(out_beats[end_idx - n_beats])
    out_start_f = min(out_len, int(fade_start * sr))
    out_end_f = min(out_len, int(fade_end * sr))
    if out_end_f <= out_start_f:
        out_start_f, out_end_f = max(0, out_len - 2 * sr), out_len
    in_start_f = int(in_track.cue_in * sr)
    return TransitionPlan(
        out_start_f, out_end_f, in_start_f,
        in_start_f + (out_end_f - out_start_f),
        rate=1.0, n_beats=max(1, n_beats), beatmatch=False,
    )


def render_transition(
    plan: TransitionPlan, out_audio: np.ndarray, in_audio: np.ndarray,
    sr: int = SAMPLE_RATE,
) -> np.ndarray:
    """Pre-render the planned transition as one stereo segment."""
    target_len = plan.in_end_f - plan.in_start_f
    out_seg = out_audio[plan.out_start_f : plan.out_end_f]
    if plan.beatmatch:
        out_seg = time_stretch(out_seg, plan.rate, sr)
    out_seg = fit_length(out_seg, target_len)
    in_seg = fit_length(in_audio[plan.in_start_f :], target_len)
    return eq_crossfade(out_seg, in_seg, sr, beat_frames=target_len // plan.n_beats)


def bass_split(seg: np.ndarray, sr: int = SAMPLE_RATE) -> tuple[np.ndarray, np.ndarray]:
    """(bass, rest) with bass + rest == seg exactly."""
    sos = butter(4, BASS_CROSSOVER_HZ, "low", fs=sr, output="sos")
    bass = sosfiltfilt(sos, seg, axis=0).astype(np.float32)
    return bass, seg - bass


def eq_crossfade(out_seg: np.ndarray, in_seg: np.ndarray, sr: int = SAMPLE_RATE,
                 beat_frames: int | None = None) -> np.ndarray:
    """Equal-power crossfade on the highs, bass handoff at the midpoint.

    Only one track owns the bass at a time - the single trick that stops
    transitions sounding muddy.
    """
    n = len(out_seg)
    assert len(in_seg) == n
    if n == 0:
        return out_seg
    t = np.linspace(0.0, 1.0, n, dtype=np.float32)[:, None]
    g_out = np.cos(t * np.pi / 2)
    g_in = np.sin(t * np.pi / 2)

    bass_out, high_out = bass_split(out_seg, sr)
    bass_in, high_in = bass_split(in_seg, sr)

    # Outgoing holds the lows until mid-fade, then hands off over one beat.
    ramp = min(beat_frames or max(1, n // 8), n - n // 2)
    swap = n // 2
    b_in = np.zeros((n, 1), dtype=np.float32)
    b_in[swap : swap + ramp, 0] = np.linspace(0.0, 1.0, ramp, dtype=np.float32)
    b_in[swap + ramp :] = 1.0
    b_out = 1.0 - b_in

    mixed = high_out * g_out + high_in * g_in + bass_out * b_out + bass_in * b_in
    return np.clip(mixed, -1.0, 1.0)


# Voice-over ducking (phase 4). Sidechain-style: music dips while the host
# talks, then swells back. Values tuned for speech intelligibility over music.
DUCK_GAIN = 0.25
DUCK_FADE_SECONDS = 0.4


def duck_in(
    music: np.ndarray, voice: np.ndarray, start_f: int, sr: int = SAMPLE_RATE,
    duck_gain: float = DUCK_GAIN, fade_s: float = DUCK_FADE_SECONDS,
    voice_peak: float = 0.75,
) -> None:
    """Mix a voice-over into `music` (in place) starting near frame start_f.

    Music ducks to `duck_gain` over `fade_s`, holds while the voice plays,
    then releases. The voice is peak-normalized so any TTS level works. The
    voice is truncated if the track is too short to fit it.
    """
    if len(voice) == 0:
        return
    fade = int(fade_s * sr)
    start_f = max(0, min(start_f, len(music)))
    voice = voice[: max(0, len(music) - start_f - fade)]
    if len(voice) == 0:
        return

    peak = float(np.max(np.abs(voice)))
    if peak > 0:
        voice = voice * (voice_peak / peak)
    voice = np.ascontiguousarray(voice, dtype=np.float32)

    if native.duck_mix(music, voice, start_f, fade, duck_gain):
        return  # C core did the envelope + mix + clip in place

    region = min(len(music) - start_f, fade + len(voice) + fade)
    gain = np.ones((region, 1), dtype=np.float32)
    attack = min(fade, region)
    gain[:attack, 0] = np.linspace(1.0, duck_gain, attack, dtype=np.float32)
    hold_end = min(fade + len(voice), region)
    gain[attack:hold_end] = duck_gain
    release = region - hold_end
    if release > 0:
        gain[hold_end:, 0] = np.linspace(duck_gain, 1.0, release, dtype=np.float32)

    music[start_f : start_f + region] *= gain
    v0 = start_f + fade
    music[v0 : v0 + len(voice)] += voice
    np.clip(music[start_f : start_f + region], -1.0, 1.0,
            out=music[start_f : start_f + region])
