#!/usr/bin/env bash
# Cross-build native Win64 GUI launcher (.exe) + 100% self-contained bundle + NSIS Setup.exe
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PY_BIN="${ANM2_PYTHON:-/Library/Frameworks/Python.framework/Versions/3.14/bin/python3}"
if [ ! -x "$PY_BIN" ]; then
  PY_BIN="$(command -v python3)"
fi

for tool in x86_64-w64-mingw32-gcc x86_64-w64-mingw32-windres makensis; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "error: required Windows cross-build tool '$tool' not found (brew install mingw-w64 makensis)" >&2
    exit 1
  fi
done

sign_with_pfx_if_configured() {
  local target="$1"
  local pfx="${ANM2_CODESIGN_PFX:-}"
  if [ -z "$pfx" ]; then
    return 0
  fi
  if [ ! -f "$pfx" ]; then
    echo "error: ANM2_CODESIGN_PFX file not found: $pfx" >&2
    exit 1
  fi
  if ! command -v osslsigncode >/dev/null 2>&1; then
    echo "error: ANM2_CODESIGN_PFX is set but 'osslsigncode' is not installed (brew install osslsigncode)" >&2
    exit 1
  fi
  local signed_tmp="${target}.signed.tmp"
  local ts_url="${ANM2_TIMESTAMP_URL:-http://timestamp.digicert.com}"
  local args=(
    sign
    -pkcs12 "$pfx"
    -n "Audio Note Monitor"
    -h sha256
    -t "$ts_url"
    -in "$target"
    -out "$signed_tmp"
  )
  if [ -n "${ANM2_CODESIGN_PASS:-}" ]; then
    args+=(-pass "$ANM2_CODESIGN_PASS")
  fi
  osslsigncode "${args[@]}"
  mv -f "$signed_tmp" "$target"
  osslsigncode verify -in "$target"
  echo "[signed] $target"
}

# 1. Ensure AppIcon.ico exists
if [ ! -f "$ROOT/windows/AppIcon.ico" ]; then
  arch -arm64 "$PY_BIN" "$ROOT/windows/generate_ico.py" "$ROOT/windows/AppIcon.ico"
fi

# 2. Compile Win32 resources (icon + PerMonitorV2 DPI manifest + VS_VERSION_INFO) & GUI .exe
RES_TMP="$(mktemp /tmp/anm2_win_res_XXXXXX.res)"
trap 'rm -f "$RES_TMP"' EXIT

x86_64-w64-mingw32-windres "$ROOT/windows/launcher_win.rc" -I "$ROOT/windows" -O coff -o "$RES_TMP"
x86_64-w64-mingw32-gcc -O2 -Wall -Wextra -municode -mwindows -static-libgcc \
  -o "$ROOT/windows/Audio Note Monitor.exe" \
  "$ROOT/windows/launcher_win.c" "$RES_TMP"

echo "Built Win64 launcher: $ROOT/windows/Audio Note Monitor.exe"
file "$ROOT/windows/Audio Note Monitor.exe"
sign_with_pfx_if_configured "$ROOT/windows/Audio Note Monitor.exe"

# 3. Assemble 100% self-contained Windows folder (Python 3.12 + win_amd64 wheels + FFmpeg + Deno) & ZIP
arch -arm64 "$PY_BIN" "$ROOT/packaging/build_windows_bundle.py"

# 4. Compile single-file offline Windows installer wizard via NSIS
makensis -V3 "$ROOT/windows/installer.nsi"
sign_with_pfx_if_configured "$ROOT/dist/Audio-Note-Monitor-Windows-Setup.exe"

echo "Built Windows Setup EXE: $ROOT/dist/Audio-Note-Monitor-Windows-Setup.exe"
file "$ROOT/dist/Audio-Note-Monitor-Windows-Setup.exe"
ls -lh "$ROOT/dist/Audio-Note-Monitor-Windows-Setup.exe" "$ROOT/dist/Audio-Note-Monitor-Windows/Audio Note Monitor.exe" "$ROOT/dist/Audio-Note-Monitor-Windows-Portable.zip"
