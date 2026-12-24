#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

IS_TERMUX=0
if [[ "${PREFIX:-}" == *"com.termux"* ]] && command -v pkg >/dev/null 2>&1; then
  IS_TERMUX=1
fi

if [[ "$IS_TERMUX" -eq 1 ]]; then
  echo "[run.sh] Termux environment detected."
  if ! command -v python3 >/dev/null 2>&1; then
    echo "[run.sh] Installing Python via pkg..."
    pkg update -y && pkg install -y python
  fi
  if command -v termux-wake-lock >/dev/null 2>&1; then
    termux-wake-lock || true
    trap 'command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock || true' EXIT
  fi
fi

PYTHON_BIN="python3"
if [[ ! -d ".venv" ]]; then
  echo "[run.sh] Creating virtual environment (.venv)..."
  if ! "$PYTHON_BIN" -m venv .venv 2>/dev/null; then
    echo "[run.sh] venv unavailable; using system python3 with --user fallback."
  fi
fi

if [[ -f ".venv/bin/activate" ]]; then
  # shellcheck disable=SC1091
  source ".venv/bin/activate"
  PYTHON_BIN="python"
  pip install --quiet --upgrade pip
  pip install --quiet -r requirements.txt
else
  pip3 install --quiet --user -r requirements.txt
fi

exec "$PYTHON_BIN" main.py "$@"
