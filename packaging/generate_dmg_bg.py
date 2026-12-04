#!/usr/bin/env python3
"""
Generate Retina HiDPI Crystal-Obsidian & Luminous Rose Liquid Glass background artwork
for Audio Note Monitor V2.dmg (660x420 @1x + 1320x840 @2x combined via tiffutil).
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path


def _load_font(size: int, *, bold: bool = False):
    from PIL import ImageFont

    candidates = (
        [
            "/System/Library/Fonts/SFNS.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
        ]
        if bold
        else [
            "/System/Library/Fonts/SFNS.ttf",
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/System/Library/Fonts/Helvetica.ttc",
        ]
    )
    for path in candidates:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _render_bg(scale: int) -> "Image.Image":
    from PIL import Image, ImageDraw, ImageFilter

    W = 660 * scale
    H = 420 * scale
    img = Image.new("RGBA", (W, H), (10, 12, 18, 255))

    # 1. Deep dark obsidian gradient with optical rose/indigo caustics
    grad = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    px = grad.load()
    for y in range(H):
        fy = y / max(1, H - 1)
        for x in range(W):
            fx = x / max(1, W - 1)
            r = int(10 + 18 * fx + 12 * (1.0 - fy))
            g = int(12 + 8 * (1.0 - fx) + 6 * fy)
            b = int(20 + 18 * (1.0 - fx) + 12 * fx)
            px[x, y] = (r, g, b, 255)
    img = Image.alpha_composite(img, grad)

    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    # Soft rose caustic aura bottom-left & indigo aura top-right
    gd.ellipse([40 * scale, 120 * scale, 340 * scale, 410 * scale], fill=(244, 102, 162, 54))
    gd.ellipse([330 * scale, -40 * scale, 650 * scale, 280 * scale], fill=(96, 165, 250, 38))
    gd.ellipse([240 * scale, 160 * scale, 420 * scale, 320 * scale], fill=(255, 146, 198, 42))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=42 * scale))
    img = Image.alpha_composite(img, glow)

    # 2. Translucent inner Liquid Glass tray + icon dock wells
    panel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(panel)
    pad = 24 * scale
    pd.rounded_rectangle(
        [pad, pad, W - pad, H - pad],
        radius=22 * scale,
        fill=(255, 255, 255, 14),
        outline=(255, 255, 255, 58),
        width=max(1, scale),
    )
    # Top specular meniscus highlight
    pd.line(
        [(pad + 24 * scale, pad + scale), (W - pad - 24 * scale, pad + scale)],
        fill=(255, 255, 255, 130),
        width=max(1, scale),
    )

    # Subtle glass drop rings under icon positions: App at (180, 235), Applications at (480, 235)
    for cx, cy in ((180 * scale, 235 * scale), (480 * scale, 235 * scale)):
        rad = 68 * scale
        pd.rounded_rectangle(
            [cx - rad, cy - rad, cx + rad, cy + rad],
            radius=28 * scale,
            fill=(255, 255, 255, 12),
            outline=(255, 255, 255, 42),
            width=max(1, scale),
        )
    img = Image.alpha_composite(img, panel)

    # 3. Luminous Rose-Pink Arrow centered at (330, 235)
    arrow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ad = ImageDraw.Draw(arrow)
    ax0, ax1 = 278 * scale, 378 * scale
    ay = 235 * scale
    # Soft glow around arrow
    ad.line([(ax0, ay), (ax1 - 14 * scale, ay)], fill=(255, 126, 182, 110), width=10 * scale)
    ad.polygon(
        [
            (ax1 - 24 * scale, ay - 20 * scale),
            (ax1 + 4 * scale, ay),
            (ax1 - 24 * scale, ay + 20 * scale),
        ],
        fill=(255, 126, 182, 110),
    )
    arrow = arrow.filter(ImageFilter.GaussianBlur(radius=6 * scale))
    ad = ImageDraw.Draw(arrow)
    ad.rounded_rectangle(
        [ax0, ay - 3 * scale, ax1 - 16 * scale, ay + 3 * scale],
        radius=3 * scale,
        fill=(255, 168, 208, 235),
    )
    ad.polygon(
        [
            (ax1 - 22 * scale, ay - 15 * scale),
            (ax1 + 2 * scale, ay),
            (ax1 - 22 * scale, ay + 15 * scale),
        ],
        fill=(255, 168, 208, 245),
    )
    img = Image.alpha_composite(img, arrow)

    # 4. Crisp title & drag instruction
    td = ImageDraw.Draw(img)
    title_font = _load_font(22 * scale, bold=True)
    sub_font = _load_font(13 * scale, bold=False)

    title_txt = "Audio Note Monitor"
    sub_txt = "Drag Audio Note Monitor into Applications to install"

    tb = td.textbbox((0, 0), title_txt, font=title_font)
    tw = tb[2] - tb[0]
    td.text(((W - tw) * 0.5, 52 * scale), title_txt, font=title_font, fill=(248, 250, 252, 245))

    sb = td.textbbox((0, 0), sub_txt, font=sub_font)
    sw = sb[2] - sb[0]
    td.text(((W - sw) * 0.5, 86 * scale), sub_txt, font=sub_font, fill=(184, 194, 212, 220))

    return img.convert("RGB")


def generate_dmg_background(out_tiff: Path) -> Path:
    out_tiff.parent.mkdir(parents=True, exist_ok=True)
    p1x = out_tiff.with_name(out_tiff.stem + "_1x.png")
    p2x = out_tiff.with_name(out_tiff.stem + "_2x.png")

    _render_bg(1).save(str(p1x), format="PNG")
    _render_bg(2).save(str(p2x), format="PNG")

    try:
        r = subprocess.run(
            ["/usr/bin/tiffutil", "-cathidpicheck", str(p1x), str(p2x), "-out", str(out_tiff)],
            capture_output=True,
            text=True,
        )
        if r.returncode == 0 and out_tiff.is_file():
            p1x.unlink(missing_ok=True)
            p2x.unlink(missing_ok=True)
            return out_tiff
    except Exception:
        pass

    fallback_png = out_tiff.with_suffix(".png")
    p2x.replace(fallback_png)
    p1x.unlink(missing_ok=True)
    return fallback_png


if __name__ == "__main__":
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("/tmp/dmg_bg.tiff")
    res = generate_dmg_background(dest)
    print(f"Generated DMG background: {res} ({res.stat().st_size} bytes)")
