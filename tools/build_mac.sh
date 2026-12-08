#!/bin/bash
# Build dist/VSC.app on a Mac.   tools/build_mac.sh [python3]
# Makes its own virtual environment in .build-venv; nothing else on the Mac is touched.
set -e
cd "$(dirname "$0")/.."
PY="${1:-python3}"
[ -d .build-venv ] || "$PY" -m venv .build-venv
.build-venv/bin/pip -q install -r requirements.txt rumps pyinstaller
rm -rf build dist
.build-venv/bin/pyinstaller --noconfirm --log-level WARN VSC.spec
codesign --force --deep --sign - dist/VSC.app
echo "built: $(pwd)/dist/VSC.app"
