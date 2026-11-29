# /// script
# requires-python = ">=3.11"
# dependencies = ["numpy", "pillow"]
# ///
"""Generate the three textures the report and banner use: a wildflower meadow
(seat circles), a blurred field, and a film-grain tile. Seeded, so the same
seed always gives the same pixels.

    uv run scripts/textures.py --out /tmp/textures --seed 7

The shipped images in council/assets/ came from the design mockups; this
reproduces their look (not their exact pixels), so the textures can be
rebuilt or varied without the design files.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


def fbm(rng: np.random.Generator, w: int, h: int, cells: int, octaves: int = 4) -> np.ndarray:
    """Smooth noise in [0, 1]: random grids upscaled and summed, coarse to fine."""
    out = np.zeros((h, w), np.float32)
    amp, total = 1.0, 0.0
    for o in range(octaves):
        cw = max(2, cells * 2 ** o)
        ch = max(2, round(cw * h / w))
        grid = Image.fromarray((rng.random((ch, cw)) * 255).astype(np.uint8))
        out += amp * np.asarray(grid.resize((w, h), Image.BICUBIC), np.float32) / 255
        total += amp
        amp *= 0.5
    out /= total
    return (out - out.min()) / (out.max() - out.min() + 1e-6)


def lerp(a, b, t):
    return a + (b - a) * t


def meadow(seed: int, w: int = 1800, h: int = 1200) -> Image.Image:
    rng = np.random.default_rng(seed)
    light = fbm(rng, w, h, 5)
    dark, bright = np.array([38, 92, 26], np.float32), np.array([128, 178, 58], np.float32)
    base = lerp(dark, bright, light[..., None] ** 1.2)
    img = Image.fromarray(base.astype(np.uint8))

    # Grass: many short, nearly upright strokes, lighter or darker than the ground.
    blades = Image.new("RGBA", (w, h))
    d = ImageDraw.Draw(blades)
    for _ in range(140000):
        x, y = rng.random() * w, rng.random() * h
        length = 10 + rng.random() * 30 * (0.5 + y / h)
        lean = rng.normal(0, 0.25)
        g = lerp(dark, bright, min(1.0, max(0.0, light[int(y), int(x)] + rng.normal(0, 0.45))))
        d.line([(x, y), (x + lean * length, y - length)], fill=(*g.astype(int), 190), width=1)
    img = Image.alpha_composite(img.convert("RGBA"), blades).filter(ImageFilter.GaussianBlur(0.6))

    # Flowers: dots in drifts, denser and larger towards the bottom (nearer).
    flowers = Image.new("RGBA", (w, h))
    d = ImageDraw.Draw(flowers)
    drift = fbm(rng, w, h, 6, 3) ** 3  # clumps, with bare grass between
    colours = [(250, 248, 236), (250, 248, 236), (246, 206, 64), (226, 70, 44), (238, 120, 60),
               (150, 120, 200), (236, 150, 180)]
    placed = 0
    while placed < 26000:
        x, y = rng.random() * w, rng.random() * h
        if rng.random() > drift[int(y), int(x)] * (0.2 + 0.8 * y / h):
            continue
        r = (0.8 + rng.random() * 1.6) * (0.6 + 0.9 * y / h)
        c = colours[rng.integers(len(colours))]
        d.ellipse([x - r, y - r, x + r, y + r], fill=(*c, 235))
        if c == colours[0] and r > 1.6:
            d.ellipse([x - r / 3, y - r / 3, x + r / 3, y + r / 3], fill=(240, 196, 60, 255))
        placed += 1
    img = Image.alpha_composite(img, flowers)

    # Depth of field: the far (top) part is soft.
    soft = img.filter(ImageFilter.GaussianBlur(5))
    mask = np.clip(1 - np.linspace(0, 1, h) / 0.45, 0, 1)[:, None].repeat(w, 1)
    img = Image.composite(soft, img, Image.fromarray((mask * 255).astype(np.uint8)))
    return img.convert("RGB")


def field(seed: int, w: int = 2400, h: int = 1000) -> Image.Image:
    rng = np.random.default_rng(seed)
    sky = lerp(np.array([204, 214, 220], np.float32), np.array([226, 229, 226], np.float32),
               np.linspace(0, 1, h)[:, None, None])
    sky = np.broadcast_to(sky, (h, w, 3)).copy()

    # Land: horizontal bands of straw, olive and earth, stretched sideways as if
    # seen from a moving train.
    palette = np.array([[86, 112, 56], [198, 188, 118], [226, 216, 150], [122, 96, 62], [160, 150, 90]], np.float32)
    rows, y = [], 0
    while y < h * 2:
        band = int(14 + rng.random() * 60)
        c = palette[rng.integers(len(palette))] + rng.normal(0, 10, 3)
        rows += [c] * band
        y += band
    narrow = np.array(rows[: h * 2], np.float32)[:, None, :].repeat(max(8, w // 60), 1)
    narrow += rng.normal(0, 22, (narrow.shape[0] // 3 + 1, narrow.shape[1], 1)).repeat(3, 0)[: narrow.shape[0]]  # light, not hue
    land = Image.fromarray(np.clip(narrow, 0, 255).astype(np.uint8)).resize((w, h * 2), Image.BILINEAR)
    land = land.filter(ImageFilter.GaussianBlur(3))
    # Tilt the bands to follow the slope of the hill.
    slope = 0.3 * h / w
    land = land.transform((w, h), Image.AFFINE, (1, 0, 0, slope, 1, h * 0.35), Image.BILINEAR)

    horizon = (0.3 - 0.3 * np.linspace(0, 1, w)) * h
    yy = np.arange(h)[:, None]
    mask = np.clip((yy - horizon[None, :]) / 6, 0, 1)
    out = sky * (1 - mask[..., None]) + np.asarray(land, np.float32) * mask[..., None]
    return Image.fromarray(out.astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.2))


def grain(seed: int, size: int = 256) -> Image.Image:
    """Black and white specks at low, random opacity: a tile to lay over paper."""
    rng = np.random.default_rng(seed)
    v = rng.integers(0, 2, (size, size)).astype(np.uint8) * 255
    a = rng.integers(0, 61, (size, size)).astype(np.uint8)
    return Image.fromarray(np.dstack([v, v, v, a]))


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--seed", type=int, default=7)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    meadow(args.seed).save(args.out / "meadow.jpg", quality=82, optimize=True, progressive=True)
    field(args.seed).save(args.out / "field.jpg", quality=82, optimize=True, progressive=True)
    grain(args.seed).save(args.out / "grain.png", optimize=True)
    print(f"wrote meadow.jpg, field.jpg, grain.png to {args.out}")


if __name__ == "__main__":
    main()
