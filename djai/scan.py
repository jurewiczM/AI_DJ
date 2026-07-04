"""Library scanning: walk directories, analyze new/changed files into the DB."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from . import analysis, db

AUDIO_EXTENSIONS = {".mp3", ".flac", ".m4a", ".wav", ".ogg", ".opus", ".aac", ".aiff"}


def find_audio_files(roots: list[str]) -> list[Path]:
    files: list[Path] = []
    for root in roots:
        p = Path(root).expanduser()
        if p.is_file():
            files.append(p)
        else:
            files.extend(
                f for f in sorted(p.rglob("*"))
                if f.is_file() and f.suffix.lower() in AUDIO_EXTENSIONS
            )
    return files


def scan(conn: sqlite3.Connection, roots: list[str], verbose: bool = True) -> tuple[int, int]:
    """Analyze new or modified files. Returns (analyzed, skipped)."""
    files = find_audio_files(roots)
    analyzed = skipped = 0
    for f in files:
        path = str(f.resolve())
        mtime = f.stat().st_mtime
        if not db.needs_analysis(conn, path, mtime):
            skipped += 1
            continue
        if verbose:
            print(f"analyzing {f.name} ...", flush=True)
        try:
            result = analysis.analyze_file(path)
        except Exception as e:  # keep scanning past broken files
            print(f"  SKIP {f.name}: {e}")
            continue
        db.upsert_track(conn, path, mtime, result)
        analyzed += 1
        if verbose:
            print(
                f"  {result['bpm']:.1f} BPM, {result['duration']:.0f}s, "
                f"cues {result['cue_in']:.1f}s -> {result['cue_out']:.1f}s"
            )
    return analyzed, skipped
