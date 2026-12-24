"""One fixed visual front end. No recipe paths, scores, answers or seeds enter the model."""
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'src'))

import author_score
import authoring

KINDS = ('rain', 'flow', 'embers', 'bubbles', 'chase-left', 'chase-right')


def observe(engine, track):
    """Sample actual composite local pixels in image order. Keep no candidate phase order."""
    layer = next(layer for layer in engine.spec['layers'] if layer['id'] == track['id'])
    if layer['kind'] != 'cycle' or (engine.frames, engine.fps) != (96, 24):
        raise ValueError('Expected a 96-tick authoring cycle')
    ys, xs = np.nonzero(engine.mask(layer))
    if not 2 <= len(xs) <= 16000:
        raise ValueError('Expected a sparse path with 2 to 16000 addresses')
    rgb = np.empty((96, len(xs), 3), dtype=np.uint8)
    at = ys * engine.width + xs
    for tick in range(96):
        rgb[tick] = np.frombuffer(engine.rgba(tick), np.uint8).reshape(-1, 4)[at, :3]
    lamps = author_score.lamps(engine, track) if track['kind'].startswith('chase') else []
    return dict(xy=np.column_stack((xs, ys)).astype(np.int32), rgb=rgb,
                base=engine.palette[engine.indices[ys, xs]].astype(np.uint8),
                track=track, centres=lamps)


def _neighbours(xy, wave, obs):
    """Relative phase along a material's intended travel direction."""
    track = obs['track']
    if obs['centres']:
        centres = np.asarray(obs['centres'])
        owner = np.abs(xy[:, :1] - centres[:, 0]).argmin(axis=1)
        traced = np.array([wave[owner == i].sum() for i in range(len(centres))])
        if track['kind'] == 'chase-left':
            traced = traced[::-1]
        pairs = traced[1:] * traced[:-1].conj()
        ideal = max(1, round(len(traced)/6)) / len(traced)
    else:
        addresses = xy[:, 1]*8192 + xy[:, 0]
        rising = track['kind'] in ('bubbles', 'embers')
        goal = addresses + (-8192 if rising else 8192)
        q = np.searchsorted(addresses, goal).clip(0, len(wave)-1)
        matched = addresses[q] == goal
        pairs = wave[q[matched]]*wave[matched].conj()
        ideal = 1/min(track['box'][3]-track['box'][1]+1, 96//track['cycles'])
    if not len(pairs):
        return np.zeros(1), 0., 0.
    turns = np.angle(pairs)/(2*np.pi)
    support = (np.abs(pairs) > 1e-4)
    turns = np.where(support, turns, 0)
    # A plateau has no useful sign. Small quantisation plateaus still count in density.
    signed = float(np.sign(turns[np.abs(turns) > .001]).mean()) if (np.abs(turns) > .001).any() else 0.
    return turns, signed, ideal


def extract(obs):
    """Return a brief-relative numeric card and a richer temporal feature vector."""
    t = obs['track']
    xy, base = obs['xy'], obs['base'].astype(float)
    frames = obs['rgb'].astype(np.float32)
    # All programmes are finite. A deterministic spatial subsample bounds the transform.
    if len(xy) > 9000:
        k = np.arange(0, len(xy), 2)
        xy, base, frames = xy[k], base[k], frames[:, k]
    lamps = bool(obs['centres'])
    target = np.asarray(t['color'], float)
    ground = np.percentile(base, 10 if lamps else 50, axis=0)
    amplitude = t['opacity'] * (.44 if lamps else 1.)
    wanted = amplitude*(target-ground)
    scale = max(8., float(np.linalg.norm(wanted)))
    lo, hi = frames.min(axis=0), frames.max(axis=0)
    span = hi-lo
    channel = int(span.mean(axis=0).argmax())
    series = frames[:, :, channel]
    fft = np.fft.rfft(series, axis=0)
    power = (np.abs(fft[1:])**2).sum(axis=1)
    rate = int(power.argmax()+1)
    wave = fft[rate].conj()
    turns, forward, ideal = _neighbours(xy, wave, obs)
    diff = np.abs(turns-ideal)
    residual = np.minimum(diff, 1-diff)
    step = np.abs(series-np.roll(series, 1, axis=0))
    jump = float(np.percentile(step, 99.5))
    contrast = float(np.median(span.max(axis=1)))
    # Aligned intensity sections supply a learned 16-position temporal shape.
    down = series.min(axis=0)
    normalized = (series-down)/np.maximum(1, span[:, channel])
    aligned = np.rint(np.angle(wave)*96/(2*np.pi*rate)).astype(int)
    offsets = np.rint(np.arange(16)*96/(16*rate)).astype(int)
    phases = normalized[(aligned[None, :]+offsets[:, None]) % 96, np.arange(len(xy))]
    peak = np.where(target >= ground, hi, lo).mean(axis=0)
    colour_error = np.linalg.norm(np.mean(span, axis=0)-np.abs(wanted))/scale
    axis = 0 if lamps else 1
    extent = (t['box'][axis+2]-t['box'][axis]+1)
    bands = (xy[:, axis]-t['box'][axis])*16//extent
    filled = np.bincount(bands.clip(0, 15), minlength=16)
    coverage = np.count_nonzero(filled)/16
    coherence = float(abs(np.mean(np.exp(2j*np.pi*turns))))
    continuity = np.mean(residual < max(.035, ideal*.6))
    smoothness = float(np.clip(1.-jump/max(1., contrast), 0, 1))
    card = dict(cycles=rate, peak_rgb=peak.round().astype(int).tolist(),
                contrast=round(contrast, 2), forward=round(forward, 4), consistency=round(coherence, 4),
                continuity=round(float(continuity), 4), smoothness=round(smoothness, 4),
                coverage=round(float(coverage), 4), jump=round(jump, 2))
    band_ratio = filled/filled.mean()
    spectrum = power/(power.sum()+1e-8)
    features = np.r_[
        [float(k == t['kind']) for k in KINDS],
        np.log2(rate/t['cycles']), abs(rate-t['cycles'])/t['cycles'], spectrum[rate-1],
        spectrum[t['cycles']-1], contrast/scale, jump/scale, smoothness, coverage, coherence,
        continuity, forward, len(turns)/len(xy), colour_error,
        np.mean(span, axis=0)/scale, np.abs(wanted)/scale, (peak-base.mean(axis=0))/scale,
        np.percentile(residual, [50, 80, 90, 95, 98, 100]),
        np.mean(residual), np.mean(np.abs(turns)<.001), np.std(band_ratio),
        phases.mean(axis=1), phases.std(axis=1),
    ]
    if not np.isfinite(features).all():
        raise ValueError('Non-finite visual measurement')
    return card, features.astype(float)
