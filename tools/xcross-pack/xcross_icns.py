#!/usr/bin/env python3
"""
XCodeCross Pure-Python macOS .icns Icon Generator (Windows Native)

Generates Apple-compliant .icns files (PNG-in-ICNS chunks: ic07=128, ic08=256,
ic09=512, ic10=1024) from any source PNG image, or synthesizes a clean dark
rounded-rect badge icon when no source image is supplied.
"""

from __future__ import annotations

import argparse
import io
import struct
from pathlib import Path

ICNS_SIZES = [
    (b"ic07", 128),
    (b"ic08", 256),
    (b"ic09", 512),
    (b"ic10", 1024),
]


def _render_default_icon(size: int = 1024, label: str = "XC") -> "Image.Image":
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = int(size * 0.08)
    radius = int(size * 0.22)
    # Deep indigo rounded square with cyan accent border
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(22, 32, 56, 255),
        outline=(78, 196, 255, 255),
        width=max(4, size // 48),
    )
    # Inner subtle highlight ring
    pad2 = int(size * 0.14)
    draw.rounded_rectangle(
        [pad2, pad2, size - pad2, size - pad2],
        radius=int(size * 0.17),
        fill=(30, 48, 84, 255),
        outline=(56, 128, 200, 180),
        width=max(2, size // 96),
    )
    # Geometric "X" emblem in crisp cyan & gold
    c = size // 2
    arm = int(size * 0.23)
    w = max(8, size // 18)
    draw.line([(c - arm, c - arm), (c + arm, c + arm)], fill=(96, 224, 255, 255), width=w)
    draw.line([(c + arm, c - arm), (c - arm, c + arm)], fill=(255, 198, 86, 255), width=w)
    r_dot = max(6, size // 24)
    draw.ellipse([c - r_dot, c - r_dot, c + r_dot, c + r_dot], fill=(245, 250, 255, 255))
    return img


def generate_icns(out_path: Path, source_png: Path | None = None, label: str = "XC") -> Path:
    from PIL import Image

    if source_png and source_png.exists():
        base_img = Image.open(source_png).convert("RGBA")
    else:
        base_img = _render_default_icon(1024, label=label)

    chunks: list[bytes] = []
    for ostype, dim in ICNS_SIZES:
        resized = base_img.resize((dim, dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        resized.save(buf, format="PNG")
        png_data = buf.getvalue()
        chunks.append(ostype + struct.pack(">I", 8 + len(png_data)) + png_data)

    body = b"".join(chunks)
    total_len = 8 + len(body)
    icns_bytes = b"icns" + struct.pack(">I", total_len) + body

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(icns_bytes)
    return out_path


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate macOS .icns icon natively on Windows")
    ap.add_argument("--out", required=True, type=Path, help="Output .icns file path")
    ap.add_argument("--png", type=Path, default=None, help="Optional source PNG image")
    ap.add_argument("--label", default="XC")
    args = ap.parse_args()
    out = generate_icns(args.out, args.png, args.label)
    print(f"[OK] Generated .icns: {out} ({out.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
