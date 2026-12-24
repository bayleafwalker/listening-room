"""Controlled changes to native layers. Only the evaluator sees the intervention label."""
from copy import deepcopy
import numpy as np
from signal_features import author_score


def change(layer, fault, rng, track):
    out = deepcopy(layer)
    palette = np.array(out['colors'])
    if fault == 'clean':
        return out
    if fault == 'reverse':
        out['path'].reverse()
    elif fault == 'tempo':
        # The same path with a different period, respecting the v1 sampling cap.
        rate = out['cycles']
        if rate >= 2:
            out['cycles'] = max(1, rate-int(rng.integers(1, rate)))
        else:
            out['cycles'] = 2
            out['colors'] = out['colors'][::2]
    elif fault == 'faint':
        out['opacity'] *= float(rng.uniform(.14, .43))
    elif fault == 'hue':
        target = (np.asarray(track['color']) + 128) % 256
        fraction = float(rng.uniform(.60, .98))
        ground = np.median(palette, axis=0)
        amount = np.linalg.norm(palette-ground, axis=1)
        amount /= max(1., amount.max())
        out['colors'] = np.rint(palette+amount[:, None]*(target-track['color'])*fraction).clip(0, 255).astype(int).tolist()
    elif fault == 'snap':
        # Stable direction, but no transition into or out of the brightest frames.
        out['colors'] = [palette[0 if min(i, len(palette)-i) <= len(palette)//6 else len(palette)//2].tolist()
                         for i in range(len(palette))]
    elif fault in ('fracture', 'jitter', 'gap', 'crosswind'):
        path = np.asarray(out['path'])
        col = 0 if track['kind'].startswith('chase') else 1
        position = path[:, col]
        z = (position-position.min())/max(1, position.max()-position.min())
        start = float(rng.uniform(.15, .55))
        area = (z > start) & (z < start+.32)
        period = len(palette)
        phase = np.arange(len(path)) % period / period
        if fault == 'gap':
            path = path[~area]
            phase = phase[~area]
        elif fault == 'jitter':
            phase[area] += rng.uniform(-.48, .48, int(area.sum()))
        elif fault == 'fracture':
            phase[area] += float(rng.uniform(.28, .49))
        else:
            phase[area] *= -1
        if len(path) < 2:
            raise ValueError('Cannot build sparse control')
        out['path'] = path[author_score._order(phase, period)].tolist()
    else:
        raise ValueError('Unknown control')
    return out
