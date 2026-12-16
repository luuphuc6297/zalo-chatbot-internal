"""Draw the water pictures of the thom house OpenMausBot theme (tools/openmausbot/theme/assets, docs/contracts.md 14.11).

  python3 -I scripts/build_theme_assets.py

Writes, deterministically:
  water-light.webp  light on the bottom of still water (caustics), a seamless 512px tile with alpha, pearl-white
  water-warm.webp   the same light, warm kim gold, for the night look
  waves-pearl.svg   three bands of water at the foot of the window (day), seamless across 1408px
  waves-night.svg   the same bands, warm light on dark water (night)

The caustic tile is the classic "water caustic" iteration. The iteration is periodic over the tile, but its 1/hypot
term scales with the position p itself, which changes by 2.5% across the tile, so opposite edges differ by about one
pixel step (at most 1.6% of full light, measured): no seam the eye can see at the layers' opacity, and the theme
slides the tile by exactly one tile per loop. Same bytes for the same numpy, Pillow and libwebp. Needs numpy and
Pillow in the interpreter's own site-packages (python3 -I ignores the user site-packages).
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
from PIL import Image

ASSETS = Path(__file__).resolve().parent.parent / "tools" / "openmausbot" / "theme" / "assets"
TILE = 512
TAU = 2 * np.pi


def caustic(size: int = TILE, time: float = 11.3, iterations: int = 5) -> np.ndarray:
    """Intensity 0..1 of light on the floor of a shallow pool, seamless over the tile."""
    y, x = np.mgrid[0:size, 0:size].astype(np.float64)
    p = np.stack([x / size * TAU - 250.0, y / size * TAU - 250.0])
    i = p.copy()
    c = np.ones((size, size))
    inten = 0.005
    for n in range(iterations):
        t = time * (1.0 - (3.5 / (n + 1)))
        i = p + np.stack([np.cos(t - i[0]) + np.sin(t + i[1]), np.sin(t - i[1]) + np.cos(t + i[0])])
        c += 1.0 / np.hypot(p[0] / (np.sin(i[0] + t) / inten), p[1] / (np.cos(i[1] + t) / inten))
    c /= iterations
    c = 1.17 - np.power(c, 1.4)
    light = np.power(np.abs(c), 8.0)
    return np.clip(light / np.percentile(light, 99.7), 0.0, 1.0)


def tile(light: np.ndarray, rgb: tuple[int, int, int], peak_alpha: float, gamma: float) -> Image.Image:
    alpha = np.power(light, gamma) * peak_alpha * 255.0
    img = np.zeros(light.shape + (4,), dtype=np.uint8)
    img[..., 0], img[..., 1], img[..., 2] = rgb
    img[..., 3] = np.clip(alpha, 0, 255).astype(np.uint8)
    return Image.fromarray(img, "RGBA")


def wave_path(width: int, height: int, base: float, amp: float, periods: int, phase: float, harmonics: float) -> str:
    """A closed band from a sum of sines whose periods divide `width`, so the band repeats with no seam."""
    pts = []
    for k in range(0, width + 1, 8):
        a = TAU * k / width
        yv = base + amp * np.sin(periods * a + phase) + amp * harmonics * np.sin(2 * periods * a + phase * 1.7)
        pts.append(f"{k},{yv:.1f}")
    return f"M0,{height} L" + " L".join(pts) + f" L{width},{height} Z"


def waves_svg(colour: str, strengths: tuple[float, float, float], crest: str, crest_alpha: float,
              width: int = 1408, height: int = 240) -> str:
    """Three bands, each lit along its crest and fading into the floor. An image cannot read the theme's custom
    properties, so each look gets its own file."""
    bands = [(150, 26, 2, 0.3, 0.22), (176, 18, 3, 1.9, 0.30), (202, 12, 4, 4.1, 0.40)]
    grads, paths = [], []
    for n, (band, top) in enumerate(zip(bands, strengths), start=1):
        grads.append(f'<linearGradient id="w{n}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{colour}" '
                     f'stop-opacity="{top:.3f}"/><stop offset="1" stop-color="{colour}" stop-opacity="0"/></linearGradient>')
        d = wave_path(width, height, *band)
        paths.append(f'<path d="{d}" fill="url(#w{n})"/>')
        crest_d = d.split(" L", 1)[1].rsplit(" L", 1)[0]          # the top edge only, 0 to width
        paths.append(f'<path d="M{crest_d}" fill="none" stroke="{crest}" stroke-opacity="{crest_alpha:.3f}" '
                     'stroke-width="1.2"/>')
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">'
            f'<defs>{"".join(grads)}</defs>{"".join(paths)}</svg>\n')


def main() -> int:
    ASSETS.mkdir(parents=True, exist_ok=True)
    light = caustic()
    tile(light, (255, 255, 255), 0.85, 1.1).save(ASSETS / "water-light.webp", "WEBP", quality=88, method=6)
    tile(light, (236, 205, 150), 0.80, 1.1).save(ASSETS / "water-warm.webp", "WEBP", quality=88, method=6)
    (ASSETS / "waves-pearl.svg").write_text(waves_svg("#ffffff", (0.55, 0.42, 0.34), "#ffffff", 0.8), encoding="utf-8")
    (ASSETS / "waves-night.svg").write_text(waves_svg("#e8c99a", (0.10, 0.08, 0.065), "#f0d6a8", 0.22), encoding="utf-8")
    (ASSETS / "waves.svg").unlink(missing_ok=True)
    for name in ("water-light.webp", "water-warm.webp", "waves-pearl.svg", "waves-night.svg"):
        print(name, (ASSETS / name).stat().st_size)
    return 0


if __name__ == "__main__":
    sys.exit(main())
