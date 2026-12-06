#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "[SliCut] Warning: ffmpeg not found in PATH. Export and probing require ffmpeg."
fi

if ! ldconfig -p 2>/dev/null | grep -q "libmpv.so"; then
    echo "[SliCut] Notice: libmpv.so not detected. Falling back to FFmpeg preview."
    echo "[SliCut] Fedora: sudo dnf install mpv-libs mpv-devel"
    echo "[SliCut] Ubuntu/Debian: sudo apt install libmpv2 libmpv-dev"
fi

# Prefer Python 3.13 (best prebuilt wheel support for PySide6, faster-whisper/av, piper-tts)
PYTHON_BIN=""
for cand in python3.13 python3.12 python3.14 python3; do
    if command -v "$cand" >/dev/null 2>&1; then
        PYTHON_BIN="$cand"
        break
    fi
done

if [ -z "$PYTHON_BIN" ]; then
    echo "[SliCut] Error: No python3 interpreter found."
    exit 1
fi

if [ ! -d ".venv" ]; then
    echo "[SliCut] Creating virtual environment with $PYTHON_BIN..."
    "$PYTHON_BIN" -m venv .venv
fi
source .venv/bin/activate

# Repair missing Python dependencies on existing as well as new environments.
if ! python3 -c "import PySide6, mpv, numpy" >/dev/null 2>&1; then
    echo "[SliCut] Installing or repairing Python dependencies..."
    python3 -m pip install --upgrade pip
    python3 -m pip install -r requirements.txt
fi

exec python3 main.py "$@"
