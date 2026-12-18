#!/bin/zsh
# Build a self-contained OCRnTrans2Epub.app (Apple Silicon, macOS 14+).
# Usage: ./build_release.sh [version]
set -euo pipefail
setopt nullglob
cd "$(dirname "$0")"
APP_DIR="$PWD"
PROJECT="$(cd .. && pwd)"
VERSION="${1:-$(/usr/libexec/PlistBuddy -c "Print :CFBundleShortVersionString" Resources/Info.plist)}"
CONFIG="release"
TARGET="arm64-apple-macosx14.0"

# --- 1) Build the SwiftUI shell ---
swift build -c "$CONFIG" >/tmp/ocrntrans2epub_build.log 2>&1 || { tail -30 /tmp/ocrntrans2epub_build.log; exit 1; }

APP="dist/OCRnTrans2Epub.app"
ENGINE="$APP/Contents/Resources/engine"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$ENGINE/tools"

cp ".build/$CONFIG/OCRnTrans2EpubApp" "$APP/Contents/MacOS/OCRnTrans2EpubApp"
chmod +x "$APP/Contents/MacOS/OCRnTrans2EpubApp"
cp Resources/Info.plist "$APP/Contents/Info.plist"

# --- 2) Engine Python sources ---
rsync -a --exclude '__pycache__' --exclude '*.pyc' "$PROJECT/ocrntrans2epub" "$ENGINE/"
cp "$PROJECT/LICENSE" "$APP/Contents/Resources/LICENSE.txt" 2>/dev/null || true

# --- 3) OCR tools built for macOS 14 (not just this host OS) ---
swiftc -O -target "$TARGET" "$PROJECT/tools/ocr.swift" -o "$ENGINE/tools/ocrntrans2epub-ocr" 2>/tmp/ocrntrans2epub_ocr_build.log || { tail -20 /tmp/ocrntrans2epub_ocr_build.log; exit 1; }
swiftc -O -target "$TARGET" "$PROJECT/tools/line_ocr.swift" -o "$ENGINE/tools/ocrntrans2epub-line-ocr" 2>/tmp/ocrntrans2epub_line_build.log || { tail -20 /tmp/ocrntrans2epub_line_build.log; exit 1; }

# --- 4) Embedded CPython runtime + third-party packages ---
BASE_PY="$(readlink "$PROJECT/.venv/bin/python")"
BASE_DIR="$(dirname "$(dirname "$BASE_PY")")"
echo "runtime: $BASE_DIR"

rm -rf "$ENGINE/python"
mkdir -p "$ENGINE/python/bin" "$ENGINE/python/lib"
cp "$BASE_DIR/bin/python3.13" "$ENGINE/python/bin/python3.13"
chmod +x "$ENGINE/python/bin/python3.13"
ln -sf python3.13 "$ENGINE/python/bin/python3"
ln -sf python3.13 "$ENGINE/python/bin/python"
cp "$BASE_DIR/lib/libpython3.13.dylib" "$ENGINE/python/lib/"
rsync -a --exclude '__pycache__' --exclude '*.pyc' --exclude 'site-packages' \
  "$BASE_DIR/lib/python3.13" "$ENGINE/python/lib/"

# Third-party packages from the dev venv (only what the engine imports)
SITE="$ENGINE/python/lib/python3.13/site-packages"
mkdir -p "$SITE"
for pkg in pypdfium2 pypdfium2_raw pypdfium2_cfg PIL; do
  [ -e "$PROJECT/.venv/lib/python3.13/site-packages/$pkg" ] && \
    rsync -a --exclude '__pycache__' --exclude '*.pyc' \
      "$PROJECT/.venv/lib/python3.13/site-packages/$pkg" "$SITE/"
done
for meta in "$PROJECT/.venv/lib/python3.13/site-packages"/*.dist-info; do
  case "$(basename "$meta")" in
    pypdfium2-*|pillow-*) cp -R "$meta" "$SITE/" ;;
  esac
done

# Trim optional stdlib parts not used by the engine (GUI/Tk/tests/pip)
rm -rf "$SITE/pip" "$SITE/README.txt"
for d in idlelib ensurepip tkinter turtledemo pydoc_data unittest test; do
  rm -rf "$ENGINE/python/lib/python3.13/$d"
done
rm -rf "$ENGINE/python/lib"/tcl8* "$ENGINE/python/lib"/tk8* \
       "$ENGINE/python/lib"/itcl* "$ENGINE/python/lib"/thread* \
       "$ENGINE/python/lib"/pkgconfig "$ENGINE/python/lib"/python3.13/config-3.13-darwin "$ENGINE/python/share"
find "$SITE" -maxdepth 1 -name 'pip-*.dist-info' -exec rm -rf {} +

# --- 5) Ad-hoc sign everything (required on Apple Silicon) ---
find "$APP" \( -name '*.so' -o -name '*.dylib' \) -print0 | \
  xargs -0 -I{} codesign --force --sign - {} >/dev/null 2>&1 || true
codesign --force --deep --sign - "$APP" >/dev/null 2>&1 || true
codesign --verify --deep --strict "$APP" 2>&1 | head -5 || true

# --- 6) Zip for GitHub Release ---
ZIP="dist/OCRnTrans2Epub-${VERSION}-macos-arm64.zip"
rm -f "$ZIP"
ditto -c -k --sequesterRsrc --keepParent "$APP" "$ZIP"
echo "built: $(pwd)/$APP"
echo "zip:   $(pwd)/$ZIP ($(du -sh "$ZIP" | cut -f1))"
shasum -a 256 "$ZIP"
