#!/bin/zsh
set -euo pipefail
cd "$(dirname "$0")"

CONFIG="${1:-release}"
swift build -c "$CONFIG" >/tmp/pdf2epub_build.log 2>&1 || { tail -30 /tmp/pdf2epub_build.log; exit 1; }

BIN=".build/$CONFIG/PDF2EPUBApp"
APP="dist/PDF2EPUB.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/PDF2EPUBApp"
cp Resources/Info.plist "$APP/Contents/Info.plist"
chmod +x "$APP/Contents/MacOS/PDF2EPUBApp"

# ad-hoc signature so the local build runs without Gatekeeper complaints
codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || true

echo "built: $(pwd)/$APP"
