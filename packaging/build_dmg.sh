#!/usr/bin/env bash
# Build compressed UDZO macOS .dmg installer for Audio Note Monitor V2
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="Audio Note Monitor.app"
VOL_NAME="Audio Note Monitor"
DMG_OUT="$ROOT/dist/Audio-Note-Monitor-macOS.dmg"

PY_BIN="${ANM2_PYTHON:-/Library/Frameworks/Python.framework/Versions/3.14/bin/python3}"
if [ ! -x "$PY_BIN" ]; then
  PY_BIN="$(command -v python3)"
fi

mkdir -p "$ROOT/dist"
rm -f "$DMG_OUT"

STAGE_DIR="$(mktemp -d /tmp/anm2_dmg_stage_XXXXXX)"
RW_DMG="/tmp/anm2_rw_$$.dmg"
MOUNT_DEV=""
MOUNT_DIR=""

cleanup() {
  if [ -n "$MOUNT_DEV" ]; then
    hdiutil detach "$MOUNT_DEV" -quiet 2>/dev/null || hdiutil detach -force "$MOUNT_DEV" -quiet 2>/dev/null || true
  elif [ -n "$MOUNT_DIR" ] && [ -d "$MOUNT_DIR" ]; then
    hdiutil detach "$MOUNT_DIR" -quiet 2>/dev/null || hdiutil detach -force "$MOUNT_DIR" -quiet 2>/dev/null || true
  fi
  rm -rf "$STAGE_DIR" "$RW_DMG"
}
trap cleanup EXIT

# 1. Build a fresh, clean-signed .app directly into staging dir (never packs runtime __pycache__),
#    and add Applications symlink, .VolumeIcon.icns, and HiDPI Liquid Glass background
bash "$ROOT/install_app.sh" "$STAGE_DIR" >/dev/null
ln -s /Applications "$STAGE_DIR/Applications"

mkdir -p "$STAGE_DIR/.background"
BG_PATH="$(arch -arm64 "$PY_BIN" "$ROOT/packaging/generate_dmg_bg.py" "$STAGE_DIR/.background/dmg_bg.tiff" | tail -n 1)"
BG_FILE="dmg_bg.tiff"
if [ -f "$STAGE_DIR/.background/dmg_bg.png" ] && [ ! -f "$STAGE_DIR/.background/dmg_bg.tiff" ]; then
  BG_FILE="dmg_bg.png"
fi

if [ -f "$STAGE_DIR/$APP_NAME/Contents/Resources/AppIcon.icns" ]; then
  cp "$STAGE_DIR/$APP_NAME/Contents/Resources/AppIcon.icns" "$STAGE_DIR/.VolumeIcon.icns"
fi

# 2. Compute generous image size (app size + 33% slack + 160 MB HFS+ catalog headroom) and create writable HFS+ image
APP_MB="$(du -sm "$STAGE_DIR" | awk '{print $1}')"
IMG_MB=$((APP_MB + APP_MB / 3 + 160))

hdiutil create -srcfolder "$STAGE_DIR" \
  -volname "$VOL_NAME" \
  -fs HFS+ \
  -fsargs "-c c=64,a=16,e=16" \
  -format UDRW \
  -size "${IMG_MB}m" \
  "$RW_DMG" >/dev/null

# 3. Attach read-write image to set custom Volume Icon bit and optional Finder layout
ATTACH_PLIST="$(hdiutil attach -readwrite -noverify -noautoopen -plist "$RW_DMG")"
MOUNT_INFO="$(arch -arm64 "$PY_BIN" - <<'PY' "$ATTACH_PLIST"
import plistlib, sys
data = plistlib.loads(sys.argv[1].encode("utf-8"))
dev = ""
mnt = ""
for ent in data.get("system-entities", []):
    if ent.get("mount-point"):
        mnt = ent["mount-point"]
        dev = ent.get("dev-entry", "")
        break
print(f"{dev}\t{mnt}")
PY
)"
MOUNT_DEV="$(echo "$MOUNT_INFO" | cut -f1)"
MOUNT_DIR="$(echo "$MOUNT_INFO" | cut -f2)"

if [ -n "$MOUNT_DIR" ] && [ -d "$MOUNT_DIR" ]; then
  if [ -f "$MOUNT_DIR/.VolumeIcon.icns" ] && command -v SetFile >/dev/null 2>&1; then
    SetFile -a C "$MOUNT_DIR" || true
  fi

  # Watchdog-guarded Finder layout (max 3s preflight + 5s layout so Automation blocks never hang builds)
  arch -arm64 "$PY_BIN" - <<'PY' "$VOL_NAME" "$BG_FILE" "$APP_NAME" || true
import subprocess, sys

vol_name, bg_file, app_name = sys.argv[1:4]
preflight = 'tell application "Finder" to get name'
try:
    r = subprocess.run(["/usr/bin/osascript", "-e", preflight], capture_output=True, text=True, timeout=3.0)
    if r.returncode != 0:
        sys.exit(0)
except Exception:
    sys.exit(0)

script = f'''
tell application "Finder"
    tell disk "{vol_name}"
        open
        set current view of container window to icon view
        set toolbar visible of container window to false
        set statusbar visible of container window to false
        set the bounds of container window to {{200, 140, 860, 560}}
        set viewOptions to the icon view options of container window
        set arrangement of viewOptions to not arranged
        set icon size of viewOptions to 112
        set text size of viewOptions to 13
        try
            set background picture of viewOptions to file ".background:{bg_file}"
        end try
        set position of item "{app_name}" of container window to {{180, 235}}
        set position of item "Applications" of container window to {{480, 235}}
        close
        open
        update without registering applications
        delay 1
        close
    end tell
end tell
'''
try:
    subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True, timeout=6.0)
except Exception:
    pass
PY
  sync
  sleep 1
fi

if [ -n "$MOUNT_DEV" ]; then
  hdiutil detach "$MOUNT_DEV" -quiet || hdiutil detach -force "$MOUNT_DEV" -quiet
  MOUNT_DEV=""
  MOUNT_DIR=""
fi

# 4. Compress into final read-only UDZO .dmg and verify integrity
hdiutil convert "$RW_DMG" -format UDZO -imagekey zlib-level=9 -o "$DMG_OUT" >/dev/null
chmod 0644 "$DMG_OUT"
hdiutil verify "$DMG_OUT"

echo "Built macOS DMG: $DMG_OUT"
ls -lh "$DMG_OUT"
