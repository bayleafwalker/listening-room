#!/usr/bin/env python3
"""Package the Christmas room paintings (outcome XMAS) the way src/artwork keeps the others.

    nix develop -c python3 scripts/xmas-art.py SOURCE_DIR

SOURCE_DIR holds the generator's PNGs (advent-window.png, jouluaatto.png, blue-hour-snow.png). Each becomes
src/artwork/<room>.jpg (JPEG quality 90) and docs/rooms/<room>.jpg (1280x720). Deterministic: the same PNGs give
the same files.

Advent window is painted with its four candles unlit, wicks ready (the painter's notes). The plate gets the four
flames and their light composited here, procedurally (no image model), so the still, the loop and the card show the
fourth week; src/scene_tuning/advent-window-unlit.png keeps the painted, unlit candle tops so the window can show
the week's count (advent_candles.py). The boxes are printed for visual_scenes.SCENES['room-advent-window'].
"""
import math
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
ROOMS = ('advent-window', 'jouluaatto', 'blue-hour-snow')

# Advent window, in the 1672x941 painting: each wick's column and the top of the candle it stands in.
WICKS = ((710, 497), (768, 497), (826, 497), (883, 497))
FLAME_H, FLAME_W = 34, 11           # pixels at 1672 wide: a still beeswax flame, taller than the wick
PATCH = (60, 84)                    # an unlit patch: the flame, its tight glow and the candle's lit shoulder
SUPER = 4


def _flame_layer(size):
    """RGBA flames (supersampled, then reduced) for the four wicks."""
    w, h = size
    big = Image.new('RGBA', (w * SUPER, h * SUPER), (0, 0, 0, 0))
    draw = ImageDraw.Draw(big)

    def teardrop(cx, base, height, width, colour, start=0., stop=1.):
        points_left, points_right = [], []
        steps = 48
        for i in range(steps + 1):
            t = min(1., start + (stop - start) * i / steps)
            half = width / 2 * (1 - t) ** .85 * min(1., t / .2 + .25) ** .5
            y = base - t * height
            points_left.append((cx - half, y))
            points_right.append((cx + half, y))
        draw.polygon([(x * SUPER, y * SUPER) for x, y in points_left + points_right[::-1]], fill=colour)

    for x, base in WICKS:
        cx = x + .5
        teardrop(cx, base, FLAME_H, FLAME_W, (255, 150, 58, 235))                    # outer flame
        teardrop(cx, base - 2, FLAME_H - 6, FLAME_W * .62, (255, 214, 130, 255), .12)  # body
        teardrop(cx, base - 5, FLAME_H - 13, FLAME_W * .38, (255, 246, 214, 255), .2)  # core
        draw.line([(cx * SUPER, (base - 1) * SUPER), (cx * SUPER, (base - 9) * SUPER)],
                  fill=(60, 34, 24, 200), width=SUPER)                                   # charred wick foot
        draw.ellipse([((cx - 2.5) * SUPER, (base - 4) * SUPER), ((cx + 2.5) * SUPER, base * SUPER)],
                     fill=(120, 140, 230, 90))                                          # the blue root
    small = big.resize(size, Image.Resampling.LANCZOS)
    return small.filter(ImageFilter.GaussianBlur(.5))


def _glow(size):
    """Additive warm light around each flame: a tight halo and a wide, faint one (float RGB, 0-1)."""
    w, h = size
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    light = np.zeros((h, w), np.float32)
    for x, base in WICKS:
        cy = base - FLAME_H * .45
        d2 = (xx - x) ** 2 + ((yy - cy) * 1.15) ** 2
        light += .42 * np.exp(-d2 / (2 * 10. ** 2)) + .05 * np.exp(-d2 / (2 * 42. ** 2))
    colour = np.array([1., .70, .36], np.float32)
    return light[..., None] * colour


def advent(source):
    """(lit plate, unlit patch strip, boxes normalised to the plate)."""
    original = source.convert('RGB')
    w, h = original.size
    base = np.asarray(original, np.float32) / 255
    lit = 1 - (1 - base) * (1 - np.clip(_glow((w, h)), 0, 1))         # screen: light never darkens
    lit = Image.fromarray(np.uint8(np.round(np.clip(lit, 0, 1) * 255)))
    lit = Image.alpha_composite(lit.convert('RGBA'), _flame_layer((w, h))).convert('RGB')
    pw, ph = PATCH
    strip = Image.new('RGBA', (pw * len(WICKS), ph), (0, 0, 0, 0))
    feather = Image.new('L', (pw, ph), 0)
    ImageDraw.Draw(feather).ellipse((5, 5, pw - 6, ph - 6), fill=255)
    feather = feather.filter(ImageFilter.GaussianBlur(4))
    boxes = []
    for index, (x, wick_base) in enumerate(WICKS):
        left, top = x - pw // 2, wick_base - FLAME_H - 26
        patch = original.crop((left, top, left + pw, top + ph)).convert('RGBA')
        patch.putalpha(feather)
        strip.paste(patch, (index * pw, 0))
        boxes.append(tuple(round(v, 6) for v in (left / w, top / h, (left + pw) / w, (top + ph) / h)))
    return lit, strip, boxes


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    source = Path(sys.argv[1])
    for room in ROOMS:
        path = source / (room + '.png')
        if not path.is_file():
            print('skipped %s: no %s' % (room, path))
            continue
        with Image.open(path) as image:
            image.load()
            plate = image.convert('RGB')
        if room == 'advent-window':
            plate, strip, boxes = advent(plate)
            strip.save(ROOT / 'src/scene_tuning/advent-window-unlit.png', optimize=True)
            print('advent-window unlit boxes (left, top, right, bottom):')
            for box in boxes:
                print('   ', list(box))
        plate.save(ROOT / 'src/artwork' / (room + '.jpg'), quality=90)
        plate.resize((1280, 720), Image.Resampling.LANCZOS).save(ROOT / 'docs/rooms' / (room + '.jpg'), quality=85,
                                                                  optimize=True)
        print('wrote %s' % room)


if __name__ == '__main__':
    main()
