#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${DRAW_VENV:-$HOME/.cache/draw/venv}"
PYTHON_BIN="${DRAW_PYTHON:-$VENV_DIR/bin/python3}"

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "[ERROR] pixsembly-cut Python environment is missing: $PYTHON_BIN" >&2
  echo "Install requirements.txt in the authorized Skill environment, or set DRAW_PYTHON to that interpreter." >&2
  exit 2
fi

if ! "$PYTHON_BIN" -c "import google.genai, openai, PIL" >/dev/null 2>&1; then
  echo "[ERROR] pixsembly-cut dependencies are missing. Install requirements.txt in the Skill environment before running image generation." >&2
  exit 2
fi

# --frame <path>: prepend a frame reference image before all other --ref args.
# Usage: ask_draw.sh --frame /path/to/frame.png [other args...]
# This injects --ref <frame> at the front so the frame is always ref[0].
FRAME_PATH=""
REMAINING_ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --frame)
      FRAME_PATH="$2"
      shift 2
      ;;
    *)
      REMAINING_ARGS+=("$1")
      shift
      ;;
  esac
done

if [[ -n "$FRAME_PATH" ]]; then
  exec env PYTHONDONTWRITEBYTECODE=1 "$PYTHON_BIN" "$SCRIPT_DIR/generate_image.py" --ref "$FRAME_PATH" "${REMAINING_ARGS[@]}"
else
  exec env PYTHONDONTWRITEBYTECODE=1 "$PYTHON_BIN" "$SCRIPT_DIR/generate_image.py" "${REMAINING_ARGS[@]}"
fi
