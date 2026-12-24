"""Layout first. Snap the motion guides to the indexed art, then apply material rules.

No scoring annotations, observed video or judge results are inputs. The initial
layout precedes the plate. The shared landmarks register its objects to the art.
"""
from math import cos, pi
import numpy as np


def _ramp(base, hot, length, kind):
    palette = []
    for i in range(length):
        u = i/length
        if kind == 'rain':
            # A brief head with a long, dim tail behind it.
            strength = max(0., 1 - ((1-u) % 1) * 4.5) ** 2 if u != 0 else .7
        elif kind == 'bubble':
            d = min(u, 1-u) * length
            strength = .95 if d <= 1 else .27 if d <= 3 else 0
        else:
            strength = (.5 + .5*cos(2*pi*u))**2
        palette.append(np.rint(base + strength*(hot-base)).clip(0, 255).astype(int).tolist())
    return palette


def _layer(kind, path, base, hot, length, opacity):
    return dict(id=kind, kind='cycle', path=path, colors=_ramp(base, hot, length, kind),
                cycles=96//length, opacity=opacity)


def _rain(rgb, box, hot, rng):
    # Stratify the rain, giving distant streaks a fraction of the contrast of
    # the sky. Each separate run contains a whole number of palette periods.
    x0, y0, x1, y1 = box
    path = []
    for x in range(x0, x1-9, 10):
        column = int(x + rng.integers(0, 9))
        height = int(rng.choice([48, 96, 144, 192]))
        y = int(rng.integers(y0, y1-height+2))
        path.extend([column, k] for k in range(y, y+height))
    base = np.median(rgb[y0:y1+1, x0:x1+1], axis=(0, 1))
    return [_layer('rain', path, base, hot, 48, .26)], {'drops': len(path)//48}


def _bubbles(rgb, box, hot, rng):
    x0, y0, x1, y1 = box
    tank = rgb[y0:y1+1, x0:x1+1].astype(int)
    # Anchor near the bright chain in the water. Three narrow shafts rise
    # independently, with a bright edge and a dimmer edge two pixels away.
    glint = (tank[:, :, 1] > 170) & (tank[:, :, 2] > 170)
    middle = int(np.clip(x0+glint.sum(axis=0).argmax(), x0+21, x1-21))
    base = np.median(tank, axis=(0, 1))
    layers = []
    for side in range(2):
        paths = []
        for j, dx in enumerate([-16, 0, 17]):
            for k in range(384):
                x = middle + dx + round(2*cos((k+29*j)*pi/72)) + side
                paths.append([x, y1-31*j-k])
        layer = _layer('bubble', paths, base, hot, 96, .55 if not side else .32)
        layer['id'] += '-' + str(side)
        layers.append(layer)
    return layers, {'centre': middle, 'shafts': 3}


def _diodes(rgb, box):
    x0, y0, x1, y1 = box
    patch = rgb[y0:y1+1, x0:x1+1].astype(int)
    r, g, b = patch.transpose(2, 0, 1)
    bright = (g-r > 60) & (b > 135)
    row = int(bright.sum(axis=1).argmax()) + y0
    lit = np.flatnonzero(bright.sum(axis=0) >= 3)
    groups = np.split(lit, np.flatnonzero(np.diff(lit) > 3)+1)
    centres = [x0 + int(np.median(xs)) for xs in groups if len(xs) >= 4]
    if len(centres) < 3:
        raise ValueError('runway guide could not be registered')
    # Advance across the lit glass, skipping the gaps. Offset successive
    # lamps by 8/48 of one period. The bright phase moves left to right.
    path = [[x+dx, y] for y in range(row-3, row+4) for x in centres for dx in range(-4, 4)]
    return [_layer('diodes', path, np.array([3, 35, 57]), np.array([242, 255, 255]), 48, .75)], {
        'lamps': len(centres), 'row': row}


def _lit_region(rgb, box):
    x0, y0, x1, y1 = box
    patch = rgb[y0:y1+1, x0:x1+1].astype(int)
    r, _, b = patch.transpose(2, 0, 1)
    # Estimate the lower edge of the warm cluster in the landmark. Bound
    # the threshold so a white-hot centre does not hide the rest of the lamp.
    amber = (r - b)[r > 85]
    if not amber.size:
        raise ValueError('empty warm landmark')
    cut = int(np.clip(np.percentile(amber, 18), 24, 55))
    return dict(area=[[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]],
                select={'red_minus_blue': [cut, 255], 'red': [85, 255]})


def propose(rgb, brief):
    rng = np.random.default_rng(20261224)
    hot = np.array(brief['color'])
    dx, dy = brief['direction']
    material = brief['material']
    if dy > 0:
        layers, guide = _rain(rgb, material, hot, rng)
    elif dy < 0:
        layers, guide = _bubbles(rgb, material, hot, rng)
    elif dx == 1:
        layers, guide = _diodes(rgb, material)
    else:
        raise ValueError('no material rule for this guide')
    regions = {k: _lit_region(rgb, brief[k]) for k in ('source', 'spill')}
    # Derive the secondary envelope from its parent to preserve the lag.
    cue = [[0, 0], [1000, 1], [5000, 1], [7000, 0]]
    echo = [[0, 0]] + [[t+500, level] for t, level in cue]
    delta = brief['delta']
    return dict(layers=layers, regions=regions, at_ms=4000,
                keys=dict(source=cue, spill=echo),
                deltas=dict(source=delta, spill=[round(v*.6) for v in delta])), guide
