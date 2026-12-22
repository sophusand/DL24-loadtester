#!/bin/bash
# Double-click to start the DL24P app on macOS. Installs what it needs the first time.
cd "$(dirname "$0")" || exit 1
[ -x .venv/bin/python ] || python3 -m venv .venv || exit 1
.venv/bin/python -c "import bleak, flask, webview" 2>/dev/null || .venv/bin/pip install -r requirements.txt || exit 1
exec .venv/bin/python dl24_gui.py "$@"
