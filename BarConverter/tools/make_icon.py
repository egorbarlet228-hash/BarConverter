"""Иконка для BarConverter.

Каждый размер рисуется отдельно: мелкие — попроще и поконтрастнее,
крупные — с градиентом. Запуск: python tools/make_icon.py
"""

from __future__ import annotations

import io
import struct
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent

VIOLET = (94, 79, 255)
PURPLE = (150, 76, 255)
TEAL = (20, 196, 178)
BARS = [
    (0.220, 0.34, 0.66, 0.115),
    (0.4425, 0.20, 0.80, 0.115),
    (0.665, 0.39, 0.61, 0.115),
]


def rounded_mask(size: int, radius: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return mask


def render(size: int, detailed: bool) -> Image.Image:
    scale = 6 if size <= 32 else 4
    side = size * scale
    radius = max(2, round(side * 0.245))

    if detailed:
        yy, xx = np.mgrid[0:side, 0:side].astype(np.float32)
        t = np.clip((xx + yy) / (2 * (side - 1)), 0, 1)
        base = (
            np.array(VIOLET, dtype=np.float32)[None, None, :] * (1 - t[..., None])
            + np.array(PURPLE, dtype=np.float32)[None, None, :] * t[..., None]
        )
        distance = np.sqrt((xx - side * 0.96) ** 2 + (yy - side * 0.94) ** 2) / side
        glow = np.clip(1 - distance / 0.68, 0, 1) ** 2 * 0.30
        color = base * (1 - glow[..., None]) + np.array(TEAL, dtype=np.float32)[None, None, :] * glow[..., None]
        body = Image.fromarray(np.clip(color, 0, 255).astype(np.uint8), "RGB").convert("RGBA")
    else:
        body = Image.new("RGBA", (side, side), VIOLET + (255,))

    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(body, (0, 0), rounded_mask(side, radius))
    draw = ImageDraw.Draw(canvas)

    if detailed:
        draw.rounded_rectangle(
            (5, 5, side - 6, side - 6), radius=max(1, radius - 4),
            outline=(255, 255, 255, 22), width=max(2, side // 150),
        )

    for x, top, bottom, width in BARS:
        left = x * side
        right = (x + width) * side
        draw.rounded_rectangle(
            (left, top * side, right, bottom * side),
            radius=(right - left) / 2,
            fill=(255, 255, 255, 255),
        )

    return canvas.resize((size, size), Image.Resampling.LANCZOS)


def write_ico(path: Path, images: dict[int, Image.Image]) -> None:
    payloads = []
    for size, image in images.items():
        buffer = io.BytesIO()
        image.save(buffer, format="PNG", optimize=True)
        payloads.append((size, buffer.getvalue()))

    output = io.BytesIO()
    output.write(struct.pack("<HHH", 0, 1, len(payloads)))
    offset = 6 + 16 * len(payloads)
    for size, data in payloads:
        dimension = 0 if size >= 256 else size
        output.write(struct.pack("<BBBBHHII", dimension, dimension, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    for _, data in payloads:
        output.write(data)
    path.write_bytes(output.getvalue())


def main() -> None:
    sizes = [16, 20, 24, 32, 40, 48, 64, 96, 128, 180, 256]
    images = {size: render(size, detailed=size >= 48) for size in sizes}

    write_ico(ROOT / "icon.ico", images)
    write_ico(ROOT / "app" / "icon.ico", images)
    render(512, detailed=True).save(ROOT / "icon.png")
    render(64, detailed=False).save(ROOT / "app" / "icon.png")

    print("icon.ico / app/icon.ico / icon.png готовы")


if __name__ == "__main__":
    main()
