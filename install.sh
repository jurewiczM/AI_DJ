#!/usr/bin/env bash
# djai setup: venv + Python deps + native DSP library + (optional) TTS voice.
# Usage: ./install.sh [--no-voice]
set -euo pipefail
cd "$(dirname "$0")"

WITH_VOICE=1
[[ "${1:-}" == "--no-voice" ]] && WITH_VOICE=0

say()  { printf '\033[1;35m»\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31m✗\033[0m %s\n' "$*" >&2; exit 1; }

# --- system prerequisites ----------------------------------------------------
command -v ffmpeg >/dev/null || fail "ffmpeg not found - install it first (apt install ffmpeg)"
command -v python3 >/dev/null || fail "python3 not found"
python3 - <<'EOF' || fail "Python 3.11+ required"
import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)
EOF

# (grep without -q: with pipefail, -q's early exit would SIGPIPE ffmpeg)
if ffmpeg -hide_banner -filters 2>/dev/null | grep rubberband >/dev/null; then
    say "ffmpeg has the rubberband filter (best time-stretch quality)"
else
    say "ffmpeg lacks rubberband - djai will fall back to atempo (still fine)"
fi

# --- python environment -------------------------------------------------------
if [[ ! -d .venv ]]; then
    say "creating virtualenv at .venv"
    python3 -m venv .venv
fi

EXTRAS="dev"
[[ $WITH_VOICE == 1 ]] && EXTRAS="dev,voice"
say "installing djai ($EXTRAS)"
.venv/bin/pip install --quiet -e ".[$EXTRAS]"

# --- native DSP library (optional speed-up) -----------------------------------
if command -v cc >/dev/null && command -v make >/dev/null; then
    say "building native DSP library"
    make --silent native
else
    say "no C compiler/make - skipping native DSP (numpy fallback is used)"
fi

# --- TTS voice model ------------------------------------------------------------
VOICE_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/djai/voices"
if [[ $WITH_VOICE == 1 ]]; then
    if compgen -G "$VOICE_DIR/*.onnx" >/dev/null; then
        say "Piper voice model already present in $VOICE_DIR"
    else
        say "downloading Piper voice model (~60 MB, one time)"
        mkdir -p "$VOICE_DIR"
        .venv/bin/python -m piper.download_voices en_US-lessac-medium \
            --data-dir "$VOICE_DIR" || say "voice download failed - --voice will be unavailable"
    fi
fi

# --- done -----------------------------------------------------------------------
if [[ -d tests ]]; then
    say "running test suite"
    .venv/bin/python -m pytest tests/ -q
fi

cat <<'EOF'

djai is ready. Next:
    .venv/bin/djai scan ~/Music
    .venv/bin/djai play --voice --web
    .venv/bin/djai config > ~/.config/djai/config.toml   # optional tuning

Optional: export ANTHROPIC_API_KEY=... for LLM track picks + banter.
EOF
