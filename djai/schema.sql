-- djai library schema. Loaded by db.connect() on every open (idempotent).

CREATE TABLE IF NOT EXISTS tracks (
    id          INTEGER PRIMARY KEY,
    path        TEXT UNIQUE NOT NULL,
    mtime       REAL NOT NULL,
    duration    REAL NOT NULL,
    bpm         REAL NOT NULL,
    beats       BLOB NOT NULL,   -- float64 beat times in seconds
    energy      BLOB NOT NULL,   -- float32 RMS curve
    energy_hop  REAL NOT NULL,   -- seconds per energy frame
    cue_in      REAL NOT NULL,   -- mix-in point (seconds, on a beat)
    cue_out     REAL NOT NULL,   -- mix-out point (seconds, on a beat)
    key         TEXT,            -- Camelot key code (e.g. '8B'), NULL if undetectable
    analyzed_at REAL NOT NULL
);
