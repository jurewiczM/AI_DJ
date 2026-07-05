"""djai command-line interface."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from . import config, db

DEFAULT_DB = Path(
    os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")
) / "djai" / "library.db"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="djai", description="AI Virtual DJ")
    parser.add_argument("--db", default=str(DEFAULT_DB), help=f"database path (default: {DEFAULT_DB})")
    parser.add_argument("--config", default=None, metavar="PATH",
                        help=f"config file (default: {config.DEFAULT_PATH})")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="analyze a music library into the database")
    p_scan.add_argument("paths", nargs="+", help="directories or files to analyze")

    sub.add_parser("list", help="show analyzed tracks")

    p_play = sub.add_parser("play", help="auto-mix the library to the sound card")
    _mix_args(p_play)

    p_render = sub.add_parser("render", help="render an auto-mix to an audio file")
    p_render.add_argument("output", help="output file (e.g. mix.wav)")
    _mix_args(p_render)

    p_stream = sub.add_parser("stream", help="broadcast the auto-mix to an Icecast server")
    p_stream.add_argument("url", nargs="?", default=None,
                          help="icecast://user:pass@host:port/mount (default: config [stream] url)")
    _mix_args(p_stream)

    sub.add_parser("config", help="print a documented config file (redirect to save)")

    args = parser.parse_args(argv)
    try:
        cfg = config.load(args.config)
    except (ValueError, FileNotFoundError) as e:
        print(e)
        return 1
    config.export_keys(cfg)  # [keys] section -> the env vars everything reads

    if args.command == "config":
        print(config.sample(cfg), end="")
        return 0

    conn = db.connect(args.db)

    if args.command == "scan":
        from . import scan
        analyzed, skipped = scan.scan(conn, args.paths)
        print(f"done: {analyzed} analyzed, {skipped} up to date")
        return 0

    if args.command == "list":
        tracks = db.all_tracks(conn)
        for t in tracks:
            print(f"[{t.id:3d}] {t.bpm:6.1f} BPM  {t.key or '--':>3s}  {t.duration:6.1f}s  "
                  f"cues {t.cue_in:6.1f}->{t.cue_out:6.1f}  {t.name}")
        print(f"{len(tracks)} tracks")
        return 0

    # play / render / stream
    import threading

    from . import playback, sequencer, webui

    tracks = db.all_tracks(conn)
    if not tracks:
        print("library is empty - run `djai scan <dir>` first")
        return 1

    stream_url = None
    if args.command == "stream":
        stream_url = args.url or cfg.stream_url
        if not stream_url:
            print("no Icecast URL: pass one (djai stream icecast://source:pw@host:8000/djai)"
                  " or set [stream] url in the config")
            return 1

    start = db.get_track(conn, args.start) if args.start else None
    vibe = args.vibe or cfg.vibe

    # One shared brain drives both track picks and banter (any provider).
    from . import brain as brainmod
    try:
        the_brain = brainmod.create_brain(cfg)
    except Exception as e:
        print(f"brain: {e}; continuing without an LLM")
        the_brain = None
    if the_brain is not None:
        print(f"brain: {the_brain.name} ({getattr(the_brain, 'model', '?')})")

    llm_selector = None
    if vibe:
        from . import selector
        llm_selector = selector.LLMSelector(vibe, tracks, brain=the_brain)
    radio_host = None
    if args.voice:
        from . import host, tts
        try:
            engine = tts.create(cfg)
        except Exception as e:
            print(f"voice disabled: {e}")
            engine = None
        if engine is None and cfg.tts == "auto":
            print("no TTS engine available (tried piper/elevenlabs/espeak) - "
                  "see README 'The talking host'; continuing without voice-overs")
        if engine is not None:
            print(f"host voice: {engine.name}")
            radio_host = host.Host(
                engine,
                vibe=vibe,
                brain=the_brain,
                station=cfg.station,
                persona=cfg.persona,
                talk_every=cfg.talk_every,
                deslop=cfg.deslop,
            )

    state = webui.StationState(
        cfg, mode=args.command, stream_url=stream_url,
        selector=llm_selector, host=radio_host, pool=tracks, brain=the_brain,
        config_path=Path(args.config) if args.config else config.DEFAULT_PATH,
        fade_beats=args.fade_beats,  # None -> config value
    )
    if args.web is not None:
        webui.start_web(state, args.web if args.web >= 0 else cfg.web_port, cfg.web_host)

    def on_track(t):
        print(f"now playing: {t.name}  ({t.bpm:.1f} BPM, {t.key or '?'})", flush=True)
        state.on_track(t)
        if stream_url:  # push now-playing to the Icecast mount, off-thread
            threading.Thread(target=playback.update_metadata,
                             args=(stream_url, t.name), daemon=True).start()

    # Everything tweakable goes through `state`, so the web panel's edits
    # (vibe, engine, ducking, fades - even enabling the voice) apply live.
    blocks = sequencer.stream_mix(
        tracks,
        start=start,
        limit=args.limit,
        fade_beats=lambda: state.fade_beats,
        on_track=on_track,
        choose=state.choose,
        voice_for=state.voice_for if (radio_host or args.web is not None) else None,
        duck_gain=lambda: state.duck_gain,
        controls=state.controls,
    )

    try:
        if args.command == "render":
            duration = playback.render(blocks, args.output)
            print(f"wrote {args.output} ({duration:.1f}s)")
        elif args.command == "stream":
            _start_key_listener(state.controls)
            playback.stream_icecast(
                blocks, stream_url,
                fmt=cfg.stream_format, bitrate=cfg.stream_bitrate,
                name=cfg.station, description=cfg.stream_description,
                genre=cfg.stream_genre,
            )
        else:
            _start_key_listener(state.controls)
            playback.play(blocks, controls=state.controls)
    except KeyboardInterrupt:
        print("\nstopped")
    return 0


def _start_key_listener(controls) -> None:
    """Terminal music controls for interactive sessions (POSIX TTYs only).

    Single keystrokes on stdin: space/p pause, n/. skip, q quit. Silently a
    no-op when stdin isn't a terminal (piped, redirected) or on non-POSIX
    platforms - the web panel provides the same controls everywhere.
    """
    import sys

    if not sys.stdin.isatty():
        return
    try:
        import select
        import termios
        import tty
    except ImportError:
        return

    def loop() -> None:
        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)  # leaves signals on, so Ctrl-C still quits
            while not controls.stopped:
                if not select.select([sys.stdin], [], [], 0.2)[0]:
                    continue
                ch = sys.stdin.read(1)
                if ch in (" ", "p"):
                    print("paused" if controls.toggle_pause() else "resumed", flush=True)
                elif ch in ("n", "."):
                    controls.skip()
                    print("skip", flush=True)
                elif ch in ("q",):
                    controls.stop()
                    print("stopping", flush=True)
                    return
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)

    import threading
    print("controls: space/p pause, n next, q quit", flush=True)
    threading.Thread(target=loop, daemon=True).start()


def _mix_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--limit", type=int, default=None,
                   help="number of tracks to play (default: forever)")
    p.add_argument("--fade-beats", type=int, default=None,
                   help="crossfade length in beats (default: 8, or config [mix])")
    p.add_argument("--start", type=int, default=None, metavar="ID",
                   help="track id to start from (see `djai list`)")
    p.add_argument("--vibe", default=None, metavar="TEXT",
                   help='vibe directive for the LLM selector, e.g. "chill sunday '
                        'afternoon" (needs a brain provider key, see [brain] in '
                        '`djai config`; default: BPM heuristic)')
    p.add_argument("--voice", action="store_true",
                   help="radio-host voice-overs between tracks (needs a Piper "
                        "voice model; LLM banter if a brain key is set, "
                        "canned lines otherwise)")
    p.add_argument("--web", nargs="?", const=-1, type=int, default=None, metavar="PORT",
                   help="serve the status/config page (default port: config [web], 8330)")


if __name__ == "__main__":
    raise SystemExit(main())
