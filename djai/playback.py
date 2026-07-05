"""Gapless output of a mix stream: sound card, file, or Icecast server.

Icecast: ffmpeg encodes the raw float32 stream and speaks the icecast://
protocol itself (same tool that already decodes and time-stretches). `-re`
paces the pipe at realtime so listeners stay in sync, and a dropped
connection is retried forever - an online radio must outlive its hiccups.
"""

from __future__ import annotations

import subprocess
import time
import urllib.parse
import urllib.request
from collections.abc import Iterator

import numpy as np

from .audio import SAMPLE_RATE

RECONNECT_SECONDS = 3.0

FORMATS = {  # stream format -> (codec args, container, content-type)
    "mp3": (["-c:a", "libmp3lame"], "mp3", "audio/mpeg"),
    "ogg": (["-c:a", "libvorbis"], "ogg", "application/ogg"),
}


def play(blocks: Iterator[np.ndarray], sr: int = SAMPLE_RATE, controls=None) -> None:
    import sounddevice as sd  # deferred: needs PortAudio, not required for rendering

    # While paused we feed silence (keeps the stream from underrunning) and
    # hold the pulled block until resume, so no audio is lost. `stop` ends it.
    silence = np.zeros((sr // 4, 2), dtype=np.float32)

    # Blocking writes + high latency = simple and gapless; the sequencer
    # prefetches decodes so block production stays ahead of realtime.
    with sd.OutputStream(samplerate=sr, channels=2, dtype="float32", latency="high") as stream:
        for block in blocks:
            if controls is not None:
                while controls.paused and not controls.stopped:
                    stream.write(silence)
                if controls.stopped:
                    break
            if len(block):
                stream.write(np.ascontiguousarray(block))


def render(blocks: Iterator[np.ndarray], out_path: str, sr: int = SAMPLE_RATE) -> float:
    """Write the mix to an audio file; returns duration in seconds."""
    import soundfile as sf

    frames = 0
    with sf.SoundFile(out_path, "w", samplerate=sr, channels=2) as f:
        for block in blocks:
            if len(block):
                f.write(block)
                frames += len(block)
    return frames / sr


def parse_icecast_url(url: str) -> urllib.parse.SplitResult:
    """Accept icecast:// or plain http(s):// mount URLs; fill in defaults."""
    u = urllib.parse.urlsplit(url if "://" in url else f"icecast://{url}")
    host = u.hostname or "localhost"
    netloc = f"{u.username or 'source'}:{u.password or ''}@{host}:{u.port or 8000}"
    return urllib.parse.SplitResult("icecast", netloc, u.path or "/djai", "", "")


def icecast_cmd(
    url: str, fmt: str = "mp3", bitrate: str = "192k",
    name: str = "DJ AI", description: str = "", genre: str = "",
    sr: int = SAMPLE_RATE,
) -> list[str]:
    """The ffmpeg command that encodes stdin and feeds the Icecast mount."""
    codec, container, content_type = FORMATS[fmt]
    return [
        "ffmpeg", "-v", "error",
        "-re",  # pace the pipe at realtime: listeners hear now, not a burst
        "-f", "f32le", "-ar", str(sr), "-ac", "2", "-i", "-",
        *codec, "-b:a", bitrate, "-f", container,
        "-content_type", content_type,
        "-ice_name", name, "-ice_description", description, "-ice_genre", genre,
        parse_icecast_url(url).geturl(),
    ]


def metadata_request(url: str, song: str) -> urllib.request.Request:
    """Now-playing update for the mount (Icecast admin API, source creds)."""
    u = parse_icecast_url(url)
    query = urllib.parse.urlencode({"mount": u.path, "mode": "updinfo", "song": song})
    req = urllib.request.Request(
        f"http://{u.hostname}:{u.port}/admin/metadata?{query}",
        headers={"User-Agent": "djai"},
    )
    import base64

    creds = base64.b64encode(f"{u.username}:{u.password}".encode()).decode()
    req.add_header("Authorization", f"Basic {creds}")
    return req


def update_metadata(url: str, song: str) -> None:
    """Best-effort now-playing push; never disturbs the stream."""
    try:
        with urllib.request.urlopen(metadata_request(url, song), timeout=5):
            pass
    except Exception:
        pass


def stream_icecast(blocks: Iterator[np.ndarray], url: str, **cmd_kwargs) -> None:
    """Encode and push the mix to an Icecast mount, reconnecting on failure."""
    cmd = icecast_cmd(url, **cmd_kwargs)

    def connect() -> subprocess.Popen:
        return subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)

    proc = connect()
    try:
        for block in blocks:
            if not len(block):
                continue
            data = np.ascontiguousarray(block, dtype=np.float32).tobytes()
            while True:
                try:
                    proc.stdin.write(data)
                    break
                except (BrokenPipeError, OSError):
                    err = (proc.stderr.read() or b"").decode(errors="replace").strip()
                    proc.wait()
                    print(f"stream: connection lost ({err or 'ffmpeg exited'}), "
                          f"reconnecting in {RECONNECT_SECONDS:.0f}s", flush=True)
                    time.sleep(RECONNECT_SECONDS)
                    proc = connect()
    finally:
        if proc.stdin:
            try:
                proc.stdin.close()
            except OSError:
                pass
        proc.wait()
