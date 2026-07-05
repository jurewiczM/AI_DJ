"""Live playback controls: a small message channel between the UI and the mix.

A single thread-safe object shared between whoever issues commands (the web
panel, terminal keys) and whoever honours them (the sequencer skips the rest
of a track; playback pauses/stops). Three latching Events, no queue, since the
only commands are pause, skip and stop.

The sequencer polls `take_skip()`/`stopped` between blocks and playback checks
`paused`/`stopped` before each write, so control latency is one audio block
(about 1.5 s) and no realtime DSP is involved.
"""

from __future__ import annotations

import threading


class Controls:
    """Pause / skip / stop signalling, safe to poke from any thread."""

    def __init__(self):
        self._paused = threading.Event()
        self._skip = threading.Event()
        self._stopped = threading.Event()

    # ---- state queried by playback / sequencer ----

    @property
    def paused(self) -> bool:
        return self._paused.is_set()

    @property
    def stopped(self) -> bool:
        return self._stopped.is_set()

    def take_skip(self) -> bool:
        """Consume a pending skip (one-shot): True means 'end this track now'."""
        if self._stopped.is_set():
            return False
        if self._skip.is_set():
            self._skip.clear()
            return True
        return False

    # ---- commands issued by the UI / keyboard ----

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    def toggle_pause(self) -> bool:
        """Flip pause; returns the new paused state."""
        if self._paused.is_set():
            self._paused.clear()
        else:
            self._paused.set()
        return self._paused.is_set()

    def skip(self) -> None:
        """Skip the rest of the current track (also un-pauses so it takes effect)."""
        self._paused.clear()
        self._skip.set()

    def stop(self) -> None:
        """End the mix entirely at the next block boundary."""
        self._paused.clear()
        self._stopped.set()

    def apply(self, action: str) -> str:
        """Run a named command (from the web panel); returns a human note."""
        action = (action or "").strip().lower()
        if action in ("pause", "resume", "toggle"):
            if action == "pause":
                self.pause()
            elif action == "resume":
                self.resume()
            else:
                self.toggle_pause()
            return "paused" if self.paused else "playing"
        if action in ("skip", "next"):
            self.skip()
            return "skipping"
        if action == "stop":
            self.stop()
            return "stopping"
        return f"unknown control {action!r}"
