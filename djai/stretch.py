"""Time-stretching (tempo change without pitch change) via ffmpeg filters.

Prefers the rubberband filter (same engine Mixxx uses) when ffmpeg was built
with librubberband; falls back to atempo, which is fine for the small
ratios (±6%) we use for beatmatching.
"""

from __future__ import annotations

import functools
import subprocess

import numpy as np

from .audio import SAMPLE_RATE


@functools.cache
def stretch_filter() -> str:
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True
    ).stdout
    return "rubberband" if " rubberband " in out else "atempo"


def time_stretch(audio: np.ndarray, rate: float, sr: int = SAMPLE_RATE) -> np.ndarray:
    """Stretch stereo float32 audio by `rate` (>1 = faster/shorter), keeping pitch."""
    if abs(rate - 1.0) < 1e-4 or len(audio) == 0:
        return audio
    name = stretch_filter()
    filt = f"rubberband=tempo={rate}" if name == "rubberband" else f"atempo={rate}"
    cmd = [
        "ffmpeg", "-v", "error",
        "-f", "f32le", "-ac", "2", "-ar", str(sr), "-i", "-",
        "-filter:a", filt,
        "-f", "f32le", "-acodec", "pcm_f32le", "-ac", "2", "-ar", str(sr),
        "-",
    ]
    proc = subprocess.run(cmd, input=np.ascontiguousarray(audio).tobytes(), capture_output=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg time-stretch failed: {proc.stderr.decode(errors='replace').strip()}")
    return np.frombuffer(proc.stdout, dtype=np.float32).reshape(-1, 2)


def fit_length(audio: np.ndarray, n: int) -> np.ndarray:
    """Trim or zero-pad to exactly n frames (stretch output length is approximate)."""
    if len(audio) >= n:
        return audio[:n]
    return np.vstack([audio, np.zeros((n - len(audio), 2), dtype=np.float32)])
