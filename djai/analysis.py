"""Per-track analysis: BPM, beat grid, energy curve, cue points, musical key."""

from __future__ import annotations

import numpy as np

from .audio import SAMPLE_RATE, decode

# Energy curve resolution: one RMS value per ~0.5 s.
ENERGY_HOP_SECONDS = 0.5

# A usable mix region must be at least this long, else fall back to full track.
MIN_MIX_REGION = 30.0

# Krumhansl-Schmuckler key profiles (perceived pitch-class weight per scale
# degree, tonic first). Chroma is correlated against all 24 rotations.
KS_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
KS_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


def analyze_file(path: str, sr: int = SAMPLE_RATE) -> dict:
    y = decode(path, sr=sr, mono=True)
    return analyze_audio(y, sr)


def analyze_audio(y: np.ndarray, sr: int = SAMPLE_RATE) -> dict:
    import librosa  # deferred: slow import, keep CLI startup snappy

    duration = len(y) / sr

    tempo, beat_times = librosa.beat.beat_track(y=y, sr=sr, units="time")
    bpm = float(np.atleast_1d(tempo)[0])
    beat_times = np.asarray(beat_times, dtype=np.float64)

    hop = int(ENERGY_HOP_SECONDS * sr)
    rms = librosa.feature.rms(y=y, frame_length=2 * hop, hop_length=hop)[0].astype(np.float32)

    cue_in, cue_out = detect_cues(beat_times, rms, ENERGY_HOP_SECONDS, duration)

    return {
        "duration": duration,
        "bpm": bpm,
        "beats": beat_times,
        "energy": rms,
        "energy_hop": ENERGY_HOP_SECONDS,
        "cue_in": cue_in,
        "cue_out": cue_out,
        "key": detect_key(y, sr),
    }


def detect_key(y: np.ndarray, sr: int) -> str | None:
    """Estimate the musical key as a Camelot code (e.g. '8B' = C major).

    Mean chroma correlated against Krumhansl-Schmuckler profiles in all 24
    rotations - no essentia dependency needed for harmonic-mixing purposes.
    """
    import librosa  # deferred: slow import

    chroma = librosa.feature.chroma_cqt(y=y, sr=sr).mean(axis=1)
    if np.std(chroma) < 1e-6:  # silence / atonal clicks: correlation undefined
        return None

    best_score, best = -np.inf, None
    for profile, mode in ((KS_MAJOR, "major"), (KS_MINOR, "minor")):
        for pc in range(12):
            score = np.corrcoef(chroma, np.roll(profile, pc))[0, 1]
            if score > best_score:
                best_score, best = score, (pc, mode)
    if best is None:
        return None
    return camelot(*best)


def camelot(pitch_class: int, mode: str) -> str:
    """Map (pitch class, major/minor) to its Camelot wheel code.

    Adjacent numbers are a fifth apart; A ring is minor, B ring is major,
    same number A<->B are relative keys - so wheel neighbours mix cleanly.
    """
    if mode == "minor":  # relative major sits 3 semitones up, same number
        pitch_class = (pitch_class + 3) % 12
    number = (pitch_class * 7 + 7) % 12 + 1
    return f"{number}{'A' if mode == 'minor' else 'B'}"


def detect_cues(
    beats: np.ndarray, energy: np.ndarray, energy_hop: float, duration: float
) -> tuple[float, float]:
    """Phase-1 heuristic: the mix region is where the track is 'loud enough'.

    cue_in = first beat once energy rises above threshold (intro ends),
    cue_out = last beat before energy falls below it (outro starts).
    """
    if len(beats) < 2 or len(energy) == 0:
        return 0.0, duration

    threshold = 0.25 * float(np.percentile(energy, 90))
    loud = np.flatnonzero(energy >= threshold)
    if len(loud) == 0:
        return snap_to_beat(beats, 0.0), snap_to_beat(beats, duration)

    loud_start = loud[0] * energy_hop
    loud_end = (loud[-1] + 1) * energy_hop

    cue_in = snap_to_beat(beats, loud_start)
    cue_out = snap_to_beat(beats, min(loud_end, duration))
    if cue_out - cue_in < MIN_MIX_REGION:
        cue_in, cue_out = beats[0], beats[-1]
    return float(cue_in), float(cue_out)


def snap_to_beat(beats: np.ndarray, t: float) -> float:
    """Nearest beat-grid time to t."""
    return float(beats[np.argmin(np.abs(beats - t))])
