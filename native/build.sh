#!/usr/bin/env bash
# Build the system-audio-capture helper (Core Audio process taps).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
OUT="${1:-$ROOT/system-audio-capture}"
SRC="$ROOT/system_audio_capture.swift"
PLIST="$ROOT/Info.plist"

if ! command -v swiftc >/dev/null 2>&1; then
  echo "error: swiftc not found (install Xcode Command Line Tools)" >&2
  exit 1
fi

# Require macOS 14.2+ for process taps
MIN_OS="14.2"

swiftc \
  -O \
  -target "arm64-apple-macosx${MIN_OS}" \
  -framework CoreAudio \
  -framework AudioToolbox \
  -framework Foundation \
  -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker "$PLIST" \
  -o "$OUT" \
  "$SRC"

# Also try building universal if on Apple Silicon with x86_64 support — skip for simplicity.
chmod +x "$OUT"
echo "Built: $OUT"
"$OUT" --help 2>/dev/null || true
