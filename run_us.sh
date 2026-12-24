#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [[ "${PREFIX:-}" == *"com.termux"* ]] && command -v pkg >/dev/null 2>&1; then
  if ! command -v python3 >/dev/null 2>&1; then
    pkg update -y && pkg install -y python
  fi
  if command -v termux-wake-lock >/dev/null 2>&1; then
    termux-wake-lock || true
    trap 'command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock || true' EXIT
  fi
fi

PYTHON_BIN="python3"
if [[ ! -d ".venv" ]]; then
  "$PYTHON_BIN" -m venv .venv 2>/dev/null || true
fi

if [[ -f ".venv/bin/activate" ]]; then
  # shellcheck disable=SC1091
  source ".venv/bin/activate"
  PYTHON_BIN="python"
  pip install --quiet -r requirements.txt
else
  pip3 install --quiet --user -r requirements.txt
fi

exec "$PYTHON_BIN" us_stocks_bot.py "$@"
