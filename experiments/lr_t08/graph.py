"""Blinded LR-T08 graph ranker. Higher is better.

Each pixel sends its observed Fourier phase, advanced by the expected travel
time, to neighbours along the stream. Lamp chases first pool pixels by lens.
The messages refine an auxiliary phase field only. The candidates, observed
frames and brief are immutable, and no preferred starting phase is assumed.
"""
import math

import numpy as np


THRESHOLD = .65


def _unit(values):
    return values / np.maximum(np.abs(values), 1e-8)


def _pool(index, values, n):
    return (np.bincount(index, weights=values.real, minlength=n) +
            1j * np.bincount(index, weights=values.imag, minlength=n))


def _graph(obs, phase):
    """Return observed labels, directed edges, phase transport and support."""
    track = obs['track']
    kind = track['kind']
    x, y = obs['xy'].T
    if kind.startswith('chase-'):
        centres = np.asarray(obs['centres'])
        n = len(centres)
        if n < 2:
            return phase, None, None, None, 0.
        boundaries = (centres[:-1, 0] + centres[1:, 0]) / 2
        lens = np.searchsorted(boundaries, x)
        labels = _pool(lens, phase, n) / np.maximum(1, np.bincount(lens, minlength=n))
        order = np.arange(n) if kind == 'chase-right' else np.arange(n)[::-1]
        step = math.tau * max(1, round(n / 6)) / n
        # Empty lenses and contradictory phases within a lens reduce support.
        return (_unit(labels), order[:-1], order[1:], np.full(n - 1, step),
                float(np.abs(labels).mean()))

    # Row-major sparse lookup. Use a short edge for continuity and a longer
    # one for velocity, allowing the centre line of rising streams to sway.
    rising = kind in ('bubbles', 'embers')
    stride = int(x.max()) + 6
    key = y * stride + x
    height = track['box'][3] - track['box'][1] + 1
    step = math.tau / min(height, len(obs['rgb']) // track['cycles'])
    sources, targets, angles = [], [], []
    for distance in (1, 4):
        desired = key + stride * distance * (-1 if rising else 1)
        right = np.searchsorted(key, desired).clip(max=len(key) - 1)
        left = (right - 1).clip(min=0)
        nearest = np.where(abs(key[left] - desired) < abs(key[right] - desired), left, right)
        tolerance = (1 if distance == 1 else 2) if rising else 0
        keep = np.flatnonzero(abs(key[nearest] - desired) <= tolerance)
        sources.append(keep)
        targets.append(nearest[keep])
        angles.append(np.full(len(keep), step * distance))
    # Isolated pixels cannot vouch for a travelling wave.
    linked = np.zeros(len(x), bool)
    linked[sources[0]] = linked[targets[0]] = True
    support = np.mean(linked * np.abs(phase))
    return (phase, np.concatenate(sources), np.concatenate(targets),
            np.concatenate(angles), float(support))


def _refine(observed, src, dst, angle):
    """Three synchronous passes with a fixed anchor and Cauchy edge weights."""
    advance = np.exp(1j * angle)
    nodes = np.concatenate((src, dst))
    present = (np.abs(observed[src]) > 0) & (np.abs(observed[dst]) > 0)
    labels = observed
    for _ in range(3):
        forward = labels[src] * advance
        backward = labels[dst] * advance.conj()
        weight = present / (1 + (np.abs(forward - labels[dst]) / .55)**2)
        incoming = np.concatenate((backward * weight, forward * weight))
        labels = _unit(observed + _pool(nodes, incoming, len(labels)))

    # Score all edges, including outliers downweighted during refinement.
    residual = np.abs(labels[src] * advance - labels[dst])
    continuity = np.mean(present / (1 + (residual / .45)**2))
    drift = np.mean(np.abs(labels - observed))
    # Measure progress on the original labels so smoothing cannot manufacture
    # a direction when every pixel blinks at once.
    signed = (observed[dst] * observed[src].conj()).imag.mean()
    progress = float(np.clip(signed / np.sin(angle).mean(), 0, 1))
    return float(continuity), float(drift), progress


def score(obs):
    """Rank one observation from the registered brief and one rendered loop."""
    track, rgb, base = obs['track'], obs['rgb'], obs['base']
    if not len(base):
        return 0., {'reason': 'empty'}
    chase = track['kind'].startswith('chase-')
    opacity = track['opacity'] * (.44 if chase else 1)
    ground = np.percentile(base, 10 if chase else 50, axis=0)
    expected = (track['color'] - ground) * opacity
    swing = np.ptp(rgb, axis=0).mean(axis=0)
    channel = int(swing.argmax())
    if swing[channel] == 0:
        return 0., {'reason': 'static'}

    # Use one common axis throughout the loop, including for isoluminant hues.
    signal = np.ascontiguousarray(rgb[:, :, channel].T, dtype=np.float32)
    if expected[channel] < 0:
        signal *= -1
    pixels = np.arange(len(base))
    high = rgb[signal.argmax(axis=1), pixels].mean(axis=0)
    low = rgb[signal.argmin(axis=1), pixels].mean(axis=0)
    measured = high - low
    strength = float(np.linalg.norm(measured))
    target = float(np.linalg.norm(expected))
    contrast = min(strength, target) / max(strength, target, 4.)
    hue = float(np.clip(measured @ expected / max(1., strength * target), 0, 1))

    cycles = track['cycles']
    spectrum = np.fft.rfft(signal)
    power = np.abs(spectrum[:, 1:])**2
    total = power.sum(axis=0, dtype=np.float64)
    rate = int(total.argmax() + 1)
    # A pulse may be far from sinusoidal. Its harmonics still share a clock.
    # Energy between those harmonics indicates a dropped or uneven cadence.
    harmonic = float(total[cycles - 1::cycles].sum()) / max(1., float(total.sum()))
    cadence = min(1., harmonic) * float(total[cycles - 1] / max(1., total.max()))
    shared = float(np.mean(power.argmax(axis=1) + 1 == cycles))
    phase = _unit(spectrum[:, cycles].conj())
    observed, src, dst, angle, support = _graph(obs, phase)
    if src is None or not len(src):
        return 0., {'reason': 'no neighbours'}
    continuity, drift, progress = _refine(observed, src, dst, angle)
    quality = continuity * math.exp(-drift) * math.sqrt(
        contrast * hue * cadence * shared * progress * support)
    return float(np.clip(quality, 0, 1)), dict(
        contrast=contrast, hue=hue, rate=rate, cadence=cadence, shared=shared,
        support=support, progress=progress, continuity=continuity, drift=drift,
        nodes=len(observed), edges=len(src))
