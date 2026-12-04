#!/usr/bin/env bash
# Build and install Audio Note Monitor V2.app (Pastel Pink Liquid Glass Edition).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
APP_NAME="Audio Note Monitor.app"
DEST_DIR="${1:-$HOME/Applications}"
APP_PATH="$DEST_DIR/$APP_NAME"

echo "Installing $APP_NAME -> $APP_PATH"

mkdir -p "$DEST_DIR"
rm -rf "$APP_PATH"

mkdir -p "$APP_PATH/Contents/MacOS"
mkdir -p "$APP_PATH/Contents/Resources/app"
mkdir -p "$APP_PATH/Contents/Resources/icon.iconset"

# Info.plist
cp "$ROOT/packaging/Info.plist" "$APP_PATH/Contents/Info.plist"

# Native ARM64 SwiftUI macOS 26+ Liquid Glass Binary (eliminates Rosetta 2 / macOS 28 warning)
if ! command -v swift >/dev/null 2>&1; then
  echo "error: Swift toolchain is required to build macos-swift" >&2
  exit 1
fi
echo "Building native SwiftUI macOS 26+ frontend..."
(cd "$ROOT/macos-swift" && swift build -c release --arch arm64)
SWIFT_BIN="$ROOT/macos-swift/.build/arm64-apple-macosx/release/AudioNoteMonitorV2"
if [ ! -x "$SWIFT_BIN" ]; then
  SWIFT_BIN="$ROOT/macos-swift/.build/release/AudioNoteMonitorV2"
fi
if [ ! -x "$SWIFT_BIN" ]; then
  echo "error: built SwiftUI binary not found at $SWIFT_BIN" >&2
  exit 1
fi
cp "$SWIFT_BIN" "$APP_PATH/Contents/MacOS/Audio Note Monitor"
chmod +x "$APP_PATH/Contents/MacOS/Audio Note Monitor"

# Python sources (clean, excluding __pycache__)
cp "$ROOT/main.py" "$APP_PATH/Contents/Resources/app/"
cp "$ROOT/requirements.txt" "$APP_PATH/Contents/Resources/app/" 2>/dev/null || true
cp -R "$ROOT/anm2" "$APP_PATH/Contents/Resources/app/"
find "$APP_PATH/Contents/Resources/app" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true
find "$APP_PATH/Contents/Resources/app" -name "*.pyc" -type f -delete 2>/dev/null || true

# Native system-audio helper
if [ ! -x "$ROOT/native/system-audio-capture" ]; then
  if [ -x "$ROOT/native/build.sh" ]; then
    echo "Building system-audio-capture helper..."
    (cd "$ROOT/native" && bash build.sh) || echo "warning: helper build failed"
  fi
fi
if [ -x "$ROOT/native/system-audio-capture" ]; then
  mkdir -p "$APP_PATH/Contents/Resources/native"
  cp "$ROOT/native/system-audio-capture" "$APP_PATH/Contents/Resources/native/"
  chmod +x "$APP_PATH/Contents/Resources/native/system-audio-capture"
fi

# Generate supersampled Pastel Pink Liquid Glass app icon
ICONSET="$APP_PATH/Contents/Resources/icon.iconset"
ICON_PY="/Library/Frameworks/Python.framework/Versions/3.14/bin/python3"
if [ ! -x "$ICON_PY" ]; then
  ICON_PY="$(command -v python3)"
fi

if [ "${ANM2_THIN_BUNDLE:-0}" != "1" ]; then
  echo "Bundling self-contained Python 3.12 arm64 + AI/DSP + FFmpeg/Deno runtime..."
  arch -arm64 "$ICON_PY" "$ROOT/packaging/build_macos_bundle.py" --dest "$APP_PATH/Contents/Resources"
fi

"$ICON_PY" - <<'PY' "$ICONSET"
import math
import sys
from pathlib import Path

out = Path(sys.argv[1])

try:
    from PIL import Image, ImageDraw, ImageFilter

    S = 1024
    # 1. Soft pastel blush-to-sakura gradient background inside macOS rounded squircle
    bg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    grad = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    px = grad.load()
    for y in range(S):
        fy = y / (S - 1)
        for x in range(S):
            fx = x / (S - 1)
            t = 0.55 * fy + 0.45 * fx
            # #FFEBF4 -> #F9A8D4 -> #EC4899
            if t < 0.5:
                u = t * 2.0
                r = int(255 + (249 - 255) * u)
                g = int(235 + (168 - 235) * u)
                b = int(244 + (212 - 244) * u)
            else:
                u = (t - 0.5) * 2.0
                r = int(249 + (236 - 249) * u)
                g = int(168 + (72 - 168) * u)
                b = int(212 + (153 - 212) * u)
            px[x, y] = (r, g, b, 255)

    mask = Image.new("L", (S, S), 0)
    md = ImageDraw.Draw(mask)
    pad = 84
    md.rounded_rectangle([pad, pad, S - pad, S - pad], radius=210, fill=255)
    bg.paste(grad, (0, 0), mask)

    # 2. Inner translucent Liquid Glass frosted ring + top specular arc
    glass = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glass)
    gd.rounded_rectangle(
        [pad + 10, pad + 10, S - pad - 10, S - pad - 10],
        radius=200,
        outline=(255, 255, 255, 210),
        width=10,
    )
    gd.ellipse([150, 90, S - 150, 510], fill=(255, 255, 255, 78))
    gd.ellipse([230, 215, S - 230, S - 215], fill=(255, 245, 250, 56), outline=(255, 255, 255, 165), width=6)
    glass = glass.filter(ImageFilter.GaussianBlur(radius=3))
    bg = Image.alpha_composite(bg, glass)

    # Re-mask cleanly after blur
    clipped = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    clipped.paste(bg, (0, 0), mask)
    bg = clipped

    # 3. Crisp white beamed musical note with soft rose drop shadow
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    note_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    nd = ImageDraw.Draw(note_layer)

    def draw_note(draw, col, dy=0):
        # Left & right noteheads
        draw.ellipse([292, 610 + dy, 444, 728 + dy], fill=col)
        draw.ellipse([546, 560 + dy, 698, 678 + dy], fill=col)
        # Stems
        draw.rounded_rectangle([404, 326 + dy, 444, 668 + dy], radius=14, fill=col)
        draw.rounded_rectangle([658, 276 + dy, 698, 618 + dy], radius=14, fill=col)
        # Angled beam
        draw.polygon(
            [(404, 322 + dy), (698, 272 + dy), (698, 344 + dy), (404, 394 + dy)],
            fill=col,
        )

    draw_note(sd, (165, 32, 95, 115), dy=18)
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=18))
    draw_note(nd, (255, 255, 255, 252), dy=0)

    bg = Image.alpha_composite(bg, shadow)
    bg = Image.alpha_composite(bg, note_layer)

    for s in [16, 32, 64, 128, 256, 512]:
        img1x = bg.resize((s, s), Image.Resampling.LANCZOS)
        img2x = bg.resize((s * 2, s * 2), Image.Resampling.LANCZOS)
        img1x.save(out / f"icon_{s}x{s}.png")
        img2x.save(out / f"icon_{s}x{s}@2x.png")
    print("Pastel Pink Liquid Glass icons written (Pillow)")
except Exception:
    # Minimal stdlib fallback PNG writer
    import struct, zlib

    def write_png(path, w, h):
        rows = []
        for y in range(h):
            row = bytearray([0])
            for x in range(w):
                r = int(255 - 18 * (x / max(1, w)))
                g = int(225 - 95 * (y / max(1, h)))
                b = int(238 - 55 * (y / max(1, h)))
                row.extend([r, g, b, 255])
            rows.append(bytes(row))
        raw = b"".join(rows)
        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))

    for s in [16, 32, 64, 128, 256, 512]:
        write_png(out / f"icon_{s}x{s}.png", s, s)
        write_png(out / f"icon_{s}x{s}@2x.png", s * 2, s * 2)
    print("Pastel icons written (fallback)")
PY

if command -v iconutil >/dev/null 2>&1; then
  iconutil -c icns "$ICONSET" -o "$APP_PATH/Contents/Resources/AppIcon.icns" 2>/dev/null || true
fi
rm -rf "$ICONSET"

echo -n "APPL????" > "$APP_PATH/Contents/PkgInfo"

# Clean bottom-up ad-hoc signature (regular Mach-O files first, then main binary, then .app bundle)
xattr -cr "$APP_PATH" 2>/dev/null || true
if command -v codesign >/dev/null 2>&1; then
  arch -arm64 "$ICON_PY" - <<'PY' "$APP_PATH/Contents/Resources"
import concurrent.futures
import os
import subprocess
import sys
from pathlib import Path

res_dir = Path(sys.argv[1])
magics = (b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca")
targets = []
for sub in ("bin", "native", "runtime"):
    sub_dir = res_dir / sub
    if not sub_dir.is_dir():
        continue
    for root_dir, _dirs, files in os.walk(sub_dir):
        for fname in files:
            p = Path(root_dir, fname)
            if p.is_symlink() or not p.is_file():
                continue
            try:
                with p.open("rb") as fh:
                    if fh.read(4) in magics:
                        targets.append(p)
            except OSError:
                pass

def sign_one(p: Path) -> str | None:
    r = subprocess.run(["codesign", "--force", "--sign", "-", str(p)], capture_output=True, text=True)
    if r.returncode != 0:
        return f"{p}: {r.stderr.strip()}"
    return None

errors = []
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    for err in pool.map(sign_one, targets):
        if err:
            errors.append(err)
if errors:
    raise SystemExit("Nested codesign failed:\n" + "\n".join(errors[:20]))
print(f"Ad-hoc signed {len(targets)} nested Mach-O files")
PY
  codesign --force --sign - "$APP_PATH/Contents/MacOS/Audio Note Monitor"
  codesign --force --sign - "$APP_PATH"
  codesign --verify --deep --strict "$APP_PATH"
fi

LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
if [ -x "$LSREG" ]; then
  "$LSREG" -f "$APP_PATH" 2>/dev/null || true
fi

if [ "$DEST_DIR" = "$HOME/Applications" ] && [ -w /Applications ] 2>/dev/null; then
  echo "Also installing to /Applications..."
  rm -rf "/Applications/$APP_NAME"
  cp -R "$APP_PATH" "/Applications/$APP_NAME"
  [ -x "$LSREG" ] && "$LSREG" -f "/Applications/$APP_NAME" 2>/dev/null || true
fi

echo ""
echo "Done: $APP_PATH"
echo "Or: open \"$APP_PATH\""
