"""Derive the built-in rooms' weather maps (src/weather/*-open.png, *-depth.png) from src/weather/rooms.json.

A development tool, not shipped: run it with ``nix develop -c python3 scripts/weather-masks.py``.

Each room's open air is authored as hand-shaped polygons in painting units (0..1 across and down),
checked by eye against the painting (``--review DIR`` writes the overlays):

* open: polygons of open air (sky, panes, the view past a railing);
* sky: polygons inside which only sky-like pixels stay open: the painting itself decides where
  foliage, branches and wires cross the sky (greener than the sky, or darker than the sky near it);
* canopy: polygons taken out of the open polygons before the sky rule, so tree crowns are solid
  but the sky between them (found by a sky rule over them) stays open;
* solid: polygons taken out again (frames, lamps, figures, foreground objects);
* bars: thick polylines taken out ({"points": [[x, y], ...], "width": w}), for mullions, rails, trunks;
* depth: a vertical profile ({"rows": [[y, d], ...]}, 0 near .. 1 far) with polygons painted over it.

The open map is drawn at the painting's size with 4x supersampling, then pulled one pixel inside
its edge, so no open pixel touches a frame. Run without arguments to rewrite the maps; ``--check``
fails when a committed map differs from its derivation.
"""
import argparse
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter

HERE = Path(__file__).resolve().parents[1] / 'src'
SPEC = HERE / 'weather' / 'rooms.json'
SUPER = 4
DEPTH_SCALE = 4


def painting(name):
    """The painting a spec entry describes, as an RGB image at its native size."""
    if name.startswith('scene-'):
        import room_weather
        directory = HERE / 'bundled_scenes' / name.removeprefix('scene-')
        spec = json.loads(SPEC.read_text())[name]
        return room_weather._painting_from_still(directory, spec['aspect'])
    import visual_scenes
    return Image.open(HERE / 'artwork' / visual_scenes.SCENES['room-' + name]['plate']).convert('RGB')


def _poly(draw, points, size, fill):
    w, h = size
    draw.polygon([(x * w, y * h) for x, y in points], fill=fill)


def _bars(draw, bars, size, fill):
    w, h = size
    for bar in bars:
        points = [(x * w, y * h) for x, y in bar['points']]
        width = max(1, round(bar['width'] * h))
        draw.line(points, fill=fill, width=width, joint='curve')
        for x, y in points:
            r = width / 2
            draw.ellipse([x - r, y - r, x + r, y + r], fill=fill)


def sky_pixels(image, rule):
    """Where the painting looks like sky: not greener than the sky, not much darker than the sky around it."""
    rgb = np.asarray(image, dtype=np.float32) / 255.0
    lum = rgb @ np.array([.2126, .7152, .0722], np.float32)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    # Sky is bluish, grey or warm (sunset); leaves and needles are greener than they are blue.
    skylike = (b >= rule.get('blue', .85) * g) | (r >= g + rule.get('warm', .08))
    size = max(3, int(round(rule.get('reach', .03) * image.height)) | 1)
    small = Image.fromarray(np.round(lum * 255).astype(np.uint8)).reduce(4)
    bright = small.filter(ImageFilter.MaxFilter(max(3, (size // 4) | 1))).resize(image.size, Image.Resampling.BILINEAR)
    bright = np.asarray(bright, dtype=np.float32) / 255.0
    keep = skylike & (lum >= rule.get('bright', .72) * bright) & (lum >= rule.get('min', 0.0))
    mask = Image.fromarray((keep * 255).astype(np.uint8))
    # Specks of sky between leaves are too small to show weather; drop them, keep the leaves' holes.
    return mask.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(3))


def derive(name, spec, image):
    size = image.size
    big = (size[0] * SUPER, size[1] * SUPER)
    canvas = Image.new('L', big, 0)
    draw = ImageDraw.Draw(canvas)
    for points in spec.get('open', []):
        _poly(draw, points, big, 255)
    for points in spec.get('canopy', []):
        _poly(draw, points, big, 0)
    open_map = canvas.resize(size, Image.Resampling.BOX)
    for region in spec.get('sky', []):
        area = Image.new('L', big, 0)
        _poly(ImageDraw.Draw(area), region['poly'], big, 255)
        area = area.resize(size, Image.Resampling.BOX)
        sky = ImageChops.multiply(sky_pixels(image, region), area)
        open_map = ImageChops.lighter(open_map, sky)
    cut = Image.new('L', big, 0)
    cut_draw = ImageDraw.Draw(cut)
    for points in spec.get('solid', []):
        _poly(cut_draw, points, big, 255)
    _bars(cut_draw, spec.get('bars', []), big, 255)
    cut = cut.resize(size, Image.Resampling.BOX).point(lambda v: 255 if v else 0)
    open_map = ImageChops.subtract(open_map, cut)
    # One pixel inside every edge: an open pixel never touches a frame.
    open_map = open_map.filter(ImageFilter.MinFilter(3))
    depth = derive_depth(spec.get('depth', {}), (max(1, size[0] // DEPTH_SCALE), max(1, size[1] // DEPTH_SCALE)))
    return open_map, depth


def derive_depth(spec, size):
    w, h = size
    rows = spec.get('rows') or [[0, 1.0], [1, 1.0]]
    ys = np.array([r[0] for r in rows], np.float32)
    ds = np.array([r[1] for r in rows], np.float32)
    profile = np.interp((np.arange(h) + .5) / h, ys, ds)
    depth = Image.fromarray(np.round(np.repeat(profile[:, None], w, axis=1) * 255).astype(np.uint8))
    draw = ImageDraw.Draw(depth)
    for region in spec.get('regions', []):
        _poly(draw, region['poly'], size, int(round(region['depth'] * 255)))
    return depth.filter(ImageFilter.GaussianBlur(1.5))


def review(name, image, open_map, out):
    """The open air tinted over the painting, and its edge, for checking by eye."""
    base = np.asarray(image, dtype=np.float32)
    m = np.asarray(open_map, dtype=np.float32)[..., None] / 255.0
    tint = base * (1 - .45 * m) + np.array([255, 40, 40], np.float32) * .45 * m
    edge = np.asarray(open_map.filter(ImageFilter.FIND_EDGES), dtype=np.float32) > 40
    tint[edge] = (0, 255, 255)
    Image.fromarray(np.clip(tint, 0, 255).astype(np.uint8)).save(out / (name + '-review.png'))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--check', action='store_true', help='fail when a committed map differs from its derivation')
    parser.add_argument('--review', type=Path, help='write overlays of the open air here')
    parser.add_argument('names', nargs='*')
    args = parser.parse_args(argv)
    sys.path.insert(0, str(HERE))
    specs = json.loads(SPEC.read_text())
    names = args.names or [n for n in specs if not n.startswith('_')]
    stale = []
    for name in names:
        image = painting(name)
        open_map, depth = derive(name, specs[name], image)
        targets = {HERE / 'weather' / (name + '-open.png'): open_map, HERE / 'weather' / (name + '-depth.png'): depth}
        for path, value in targets.items():
            if args.check:
                try:
                    same = np.array_equal(np.asarray(Image.open(path)), np.asarray(value))
                except OSError:
                    same = False
                if not same:
                    stale.append(path.name)
            else:
                value.save(path, optimize=True)
        if args.review:
            args.review.mkdir(parents=True, exist_ok=True)
            review(name, image, open_map, args.review)
    if stale:
        print('weather maps differ from their derivation: ' + ', '.join(stale), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
