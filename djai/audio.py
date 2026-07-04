"""Audio decoding via ffmpeg, so mp3/flac/m4a/wav all behave identically."""

from __future__ import annotations

import subprocess

import numpy as np

SAMPLE_RATE = 44100


def decode(path: str, sr: int = SAMPLE_RATE, mono: bool = False) -> np.ndarray:
    """Decode any ffmpeg-readable file to float32 PCM.

    Returns shape (n,) if mono else (n, 2).
    """
    channels = 1 if mono else 2
    cmd = [
        "ffmpeg", "-v", "error",
        "-i", path,
        "-f", "f32le", "-acodec", "pcm_f32le",
        "-ac", str(channels), "-ar", str(sr),
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed on {path}: {proc.stderr.decode(errors='replace').strip()}")
    # bytearray copy makes the array writable (frombuffer on bytes is read-only,
    # and the sequencer duck-mixes voice-overs into decoded tracks in place).
    audio = np.frombuffer(bytearray(proc.stdout), dtype=np.float32)
    if not mono:
        audio = audio.reshape(-1, 2)
    return audio
