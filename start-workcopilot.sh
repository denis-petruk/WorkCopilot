#!/usr/bin/env bash
# Opens WorkCopilot in your browser. The first start downloads what it needs with uv.
cd "$(dirname "$0")" || exit 1
PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"  # a double click has a short PATH

pause() { if [ -t 0 ]; then read -r -p "Press Enter to close this window. " _; fi; }

if ! command -v uv >/dev/null 2>&1; then
  echo "WorkCopilot needs the free tool 'uv', which is not installed."
  echo "Install it by following https://docs.astral.sh/uv/getting-started/installation/"
  echo "then open this file again."
  pause
  exit 1
fi
if ! command -v google-chrome >/dev/null 2>&1 && ! command -v google-chrome-stable >/dev/null 2>&1 \
  && [ ! -d "/Applications/Google Chrome.app" ] && [ ! -d "$HOME/Applications/Google Chrome.app" ]; then
  echo "Google Chrome was not found. You can set things up now, but filling forms needs Chrome:"
  echo "https://www.google.com/chrome/"
fi
echo "Starting WorkCopilot. The first start can take a few minutes."
uv run --locked python -m job_automation "$@" || { echo "WorkCopilot could not start. The message above says why."; pause; exit 1; }
