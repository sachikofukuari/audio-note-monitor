#!/usr/bin/env python3
"""Generate multi-size Pastel Pink Liquid Glass Windows AppIcon.ico (16..256 px)."""

from __future__ import annotations

import sys
from pathlib import Path


def generate_ico(out_path: Path) -> None:
    from PIL import Image, ImageDraw, ImageFilter

    S = 1024
    bg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    grad = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    px = grad.load()
    for y in range(S):
        fy = y / (S - 1)
        for x in range(S):
            fx = x / (S - 1)
            t = 0.55 * fy + 0.45 * fx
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
    pad = 64
    md.rounded_rectangle([pad, pad, S - pad, S - pad], radius=220, fill=255)
    bg.paste(grad, (0, 0), mask)

    glass = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glass)
    gd.rounded_rectangle(
        [pad + 10, pad + 10, S - pad - 10, S - pad - 10],
        radius=210,
        outline=(255, 255, 255, 215),
        width=12,
    )
    gd.ellipse([140, 80, S - 140, 510], fill=(255, 255, 255, 82))
    gd.ellipse(
        [220, 205, S - 220, S - 205],
        fill=(255, 245, 250, 58),
        outline=(255, 255, 255, 170),
        width=6,
    )
    glass = glass.filter(ImageFilter.GaussianBlur(radius=3))
    bg = Image.alpha_composite(bg, glass)

    clipped = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    clipped.paste(bg, (0, 0), mask)
    bg = clipped

    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    note_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    nd = ImageDraw.Draw(note_layer)

    def draw_note(draw: ImageDraw.ImageDraw, col: tuple[int, int, int, int], dy: int = 0) -> None:
        draw.ellipse([282, 610 + dy, 444, 734 + dy], fill=col)
        draw.ellipse([546, 558 + dy, 708, 682 + dy], fill=col)
        draw.rounded_rectangle([400, 316 + dy, 444, 670 + dy], radius=14, fill=col)
        draw.rounded_rectangle([664, 264 + dy, 708, 618 + dy], radius=14, fill=col)
        draw.polygon(
            [(400, 312 + dy), (708, 260 + dy), (708, 336 + dy), (400, 388 + dy)],
            fill=col,
        )

    draw_note(sd, (165, 32, 95, 120), dy=18)
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=18))
    draw_note(nd, (255, 255, 255, 254), dy=0)

    bg = Image.alpha_composite(bg, shadow)
    bg = Image.alpha_composite(bg, note_layer)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    bg.save(str(out_path), format="ICO", sizes=sizes)
    print(f"Wrote {out_path} ({out_path.stat().st_size} bytes)")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent / "AppIcon.ico"
    generate_ico(target)
