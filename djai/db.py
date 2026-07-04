"""SQLite metadata store for analyzed tracks."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SCHEMA = (Path(__file__).parent / "schema.sql").read_text()


@dataclass
class Track:
    id: int
    path: str
    duration: float
    bpm: float
    beats: np.ndarray
    energy: np.ndarray
    energy_hop: float
    cue_in: float
    cue_out: float
    key: str | None = None

    @property
    def name(self) -> str:
        return Path(self.path).stem


def connect(db_path: str | Path) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn


def _row_to_track(row: sqlite3.Row | tuple) -> Track:
    (id_, path, duration, bpm, beats, energy, energy_hop, cue_in, cue_out, key) = row
    return Track(
        id=id_,
        path=path,
        duration=duration,
        bpm=bpm,
        beats=np.frombuffer(beats, dtype=np.float64),
        energy=np.frombuffer(energy, dtype=np.float32),
        energy_hop=energy_hop,
        cue_in=cue_in,
        cue_out=cue_out,
        key=key,
    )


_SELECT = "SELECT id, path, duration, bpm, beats, energy, energy_hop, cue_in, cue_out, key FROM tracks"


def upsert_track(conn: sqlite3.Connection, path: str, mtime: float, analysis: dict) -> None:
    conn.execute(
        """INSERT INTO tracks (path, mtime, duration, bpm, beats, energy, energy_hop,
                               cue_in, cue_out, key, analyzed_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(path) DO UPDATE SET
               mtime=excluded.mtime, duration=excluded.duration, bpm=excluded.bpm,
               beats=excluded.beats, energy=excluded.energy, energy_hop=excluded.energy_hop,
               cue_in=excluded.cue_in, cue_out=excluded.cue_out, key=excluded.key,
               analyzed_at=excluded.analyzed_at""",
        (
            path,
            mtime,
            analysis["duration"],
            analysis["bpm"],
            np.asarray(analysis["beats"], dtype=np.float64).tobytes(),
            np.asarray(analysis["energy"], dtype=np.float32).tobytes(),
            analysis["energy_hop"],
            analysis["cue_in"],
            analysis["cue_out"],
            analysis.get("key"),
            time.time(),
        ),
    )
    conn.commit()


def needs_analysis(conn: sqlite3.Connection, path: str, mtime: float) -> bool:
    row = conn.execute("SELECT mtime FROM tracks WHERE path = ?", (path,)).fetchone()
    return row is None or row[0] != mtime


def all_tracks(conn: sqlite3.Connection) -> list[Track]:
    return [_row_to_track(r) for r in conn.execute(_SELECT + " ORDER BY path")]


def get_track(conn: sqlite3.Connection, track_id: int) -> Track:
    row = conn.execute(_SELECT + " WHERE id = ?", (track_id,)).fetchone()
    if row is None:
        raise KeyError(f"no track with id {track_id}")
    return _row_to_track(row)
