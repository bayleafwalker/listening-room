"""Directed phase transport on sparse, row-major composite samples."""
import numpy as np


def residuals(obs, distances):
    """Return signed turns per supported edge, keyed by upper row and scale."""
    track = obs['track']
    rate = track['cycles']
    if track['kind'] not in ('rain', 'flow', 'embers', 'bubbles'):
        raise ValueError('Expected a vertical material')
    sign = -1 if track['kind'] in ('embers', 'bubbles') else 1
    step = sign / min(96 // rate, track['box'][3] - track['box'][1] + 1)
    span = np.ptp(obs['rgb'], axis=0)
    channel = int(span.mean(axis=0).argmax())
    wave = np.fft.rfft(obs['rgb'][:, :, channel].astype(float), axis=0)[rate].conj()
    valid = (span[:, channel] >= 5) & (np.abs(wave) > 1)
    x, y = obs['xy'].T
    stride = int(x.max()) + max(distances) + 1
    key = y * stride + x
    if np.any(np.diff(key) <= 0):
        raise ValueError('Expected unique row-major pixels')
    result = {}
    for distance in distances:
        goal = key + stride * distance
        right = np.searchsorted(key, goal).clip(max=len(key)-1)
        left = (right-1).clip(min=0)
        dest = np.where(abs(key[left]-goal) <= abs(key[right]-goal), left, right)
        keep = valid & valid[dest] & (abs(key[dest]-goal) <= distance)
        turns = np.angle(wave[dest]*wave.conj()) / (2*np.pi)
        errors = (turns - distance*step + .5) % 1 - .5
        for row in np.unique(y[keep]):
            result[int(row), distance] = errors[keep & (y == row)]
    return result


def detect(obs, scales=(1, 2, 4)):
    """Return an actionable pair, a supported clear result or explicit abstention."""
    abstain = dict(action='abstain', rows=[])
    y = obs['xy'][:, 1]
    lo, hi = obs['track']['box'][1::2]
    if hi <= lo or len(np.unique(y)) != hi-lo+1 or y.min() != lo or y.max() != hi:
        return abstain
    edges = residuals(obs, scales)
    found, jumps = [], []
    for row in range(lo, hi):
        near = edges.get((row, 1), ())
        if len(near) < 4:
            return abstain
        if np.mean(np.abs(near) > .08) < .25:
            continue
        direction = np.sign(np.median(near))
        for distance in scales:
            samples = edges.get((row, distance))
            if samples is None or len(samples) < 4 or np.mean(direction*samples > .08) < .60:
                return abstain
        found.append(row)
        jumps.append(float(np.median(near)))
    if not found:
        return dict(action='clear', rows=[])
    if len(found) != 2 or jumps[0]*jumps[1] >= 0 or abs(sum(jumps)) > 1/48:
        return abstain
    return dict(action='flag', rows=found, turns=round((jumps[0]-jumps[1])/2, 6))
