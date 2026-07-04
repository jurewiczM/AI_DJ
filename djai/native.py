"""ctypes bridge to the C DSP core (native/dsp.c).

Optional by design: if the shared library isn't built (`make native`) or
DJAI_NO_NATIVE is set, callers use their numpy fallbacks. Both paths are
kept in the codebase and tested for parity, so the C library is purely a
CPU/latency win, never a correctness dependency.
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path

import numpy as np

_LIB_NAME = "libdjaidsp.so"


def _find_library() -> Path | None:
    candidates = [
        os.environ.get("DJAI_NATIVE_LIB"),
        Path(__file__).parent / _LIB_NAME,                    # installed alongside package
        Path(__file__).parent.parent / "native" / _LIB_NAME,  # dev checkout (make native)
    ]
    for c in candidates:
        if c and Path(c).exists():
            return Path(c)
    return None


def _load():
    if os.environ.get("DJAI_NO_NATIVE"):
        return None
    path = _find_library()
    if path is None:
        return None
    try:
        lib = ctypes.CDLL(str(path))
        f32p = ctypes.POINTER(ctypes.c_float)
        lib.djai_duck_mix.argtypes = [
            f32p, ctypes.c_long, f32p, ctypes.c_long,
            ctypes.c_long, ctypes.c_long, ctypes.c_float,
        ]
        lib.djai_duck_mix.restype = None
        lib.djai_equal_power_mix.argtypes = [
            f32p, ctypes.c_long, f32p, ctypes.c_long, f32p, ctypes.c_long,
        ]
        lib.djai_equal_power_mix.restype = None
        return lib
    except OSError:
        return None


_lib = _load()


def available() -> bool:
    return _lib is not None


def _ptr(a: np.ndarray):
    return a.ctypes.data_as(ctypes.POINTER(ctypes.c_float))


def duck_mix(music: np.ndarray, voice: np.ndarray, start: int, fade: int,
             duck_gain: float) -> bool:
    """C fast path for the ducking envelope + voice add + clip (in place).

    Returns False when the library isn't loaded or the arrays aren't in the
    exact layout the C code expects - callers then run the numpy fallback.
    """
    if _lib is None:
        return False
    if not (music.flags.c_contiguous and voice.flags.c_contiguous
            and music.dtype == np.float32 and voice.dtype == np.float32):
        return False
    _lib.djai_duck_mix(_ptr(music), len(music), _ptr(voice), len(voice),
                       start, fade, duck_gain)
    return True


def equal_power_mix(out_seg: np.ndarray, in_seg: np.ndarray) -> np.ndarray | None:
    """C fast path for the equal-power crossfade; None -> use numpy."""
    if _lib is None:
        return None
    out_seg = np.ascontiguousarray(out_seg, dtype=np.float32)
    in_seg = np.ascontiguousarray(in_seg, dtype=np.float32)
    n = max(len(out_seg), len(in_seg))
    dst = np.empty((n, 2), dtype=np.float32)
    _lib.djai_equal_power_mix(_ptr(out_seg), len(out_seg),
                              _ptr(in_seg), len(in_seg), _ptr(dst), n)
    return dst
