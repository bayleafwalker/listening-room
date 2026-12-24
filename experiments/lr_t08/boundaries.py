"""Exploratory vertical phase discontinuities. Separate from the frozen four-arm trial."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
import json
from pathlib import Path

import numpy as np

from signal_features import HERE, author_score, authoring, extract, observe
import author_projects
import critic
import study


def breaks(obs):
    """Report the upper image row of each suspect adjacent pair of rows."""
    track, xy, rgb = obs['track'], obs['xy'], obs['rgb']
    if track['kind'] not in ('rain', 'flow', 'embers', 'bubbles'):
        raise ValueError('This diagnostic covers vertical streams only')
    rate = track['cycles']
    span = np.ptp(rgb, axis=0)
    channel = int(span.mean(axis=0).argmax())
    series = rgb[:, :, channel].astype(float)
    wave = np.fft.rfft(series, axis=0)[rate].conj()
    # Ignore pixels with no reliable temporal signal and links across a missing row.
    valid = (span[:, channel] >= 5) & (np.abs(wave) > 1.)
    x, y = xy.T
    address = y*8192+x
    j = np.searchsorted(address, address+8192).clip(max=len(address)-1)
    linked = valid & valid[j] & (address[j] == address+8192)
    if not linked.any():
        return dict(rows=[], supported=False)
    sign = -1 if track['kind'] in ('embers', 'bubbles') else 1
    step = sign/min(96//rate, track['box'][3]-track['box'][1]+1)
    turn = np.angle(wave[j]*wave.conj())/(2*np.pi)
    residual = np.abs((turn-step+.5) % 1-.5)
    counts = np.bincount(y[linked])
    suspect = np.bincount(y[linked & (residual > 1/6)], minlength=len(counts))
    rows = np.flatnonzero((suspect >= 2) & (suspect >= .30*counts))
    return dict(rows=rows.tolist(), supported=bool((counts >= 2).any()))


def probe(job):
    """New seeds on the same plates. A common rotation and gradual drift are legal."""
    root, name, index, seed = job
    _, brief, original, blank = author_projects._open(root / name)
    track = brief['tracks'][index]
    track['cycles'] = (2, 3, 4)[seed % 3]
    rng = np.random.default_rng(seed)
    track['count'] = max(4, round(track['count']*rng.uniform(.65, 1.15)))
    drawing, world, _ = author_score.propose(dict(original['source'], seed=seed), blank, brief)
    layer = drawing['layers'][index]
    path = np.asarray(layer['path'])
    y = path[:, 1]
    lo = int(y.min() + np.ptp(y)*rng.uniform(.23, .43))
    hi = int(y.min() + np.ptp(y)*rng.uniform(.61, .78))
    period = len(layer['colors'])
    bands = ((y > lo) & (y <= hi)).astype(float)
    shift = int(rng.integers(1, period))
    phases = np.arange(len(y)) % period / period
    model = authoring.read_json(critic.MODEL)
    records = {}
    for kind, delta in [('rotate', None), ('drift', .22*np.sin(y/38)),
                        ('large', bands*.34), ('small', bands*.125)]:
        version = deepcopy(drawing)
        edited = version['layers'][index]
        edited['colors'] = layer['colors'][shift:]+layer['colors'][:shift]
        if delta is not None:
            edited['path'] = path[author_score._order(phases+delta, period)].tolist()
        obs = observe(authoring.compile_scene(version, world, blank), track)
        score = float(critic.predict(model, extract(obs)[1]))
        found = breaks(obs)
        records[kind] = dict(rows=found['rows'], supported=found['supported'],
                             score=round(score, 6), referred=score < model['threshold'])
    return dict(scene=name, track=track['id'], seed=seed, edges=[lo, hi], probes=records)


def check(projects, workers):
    jobs = [(projects, name, index, 1900000+6*i+j)
            for i, (name, index) in enumerate([('kuonapaja', 0), ('kuonapaja', 1),
                                               ('pilvitelakka', 0), ('syvanne', 0)])
            for j in range(6)]
    with ProcessPoolExecutor(workers) as pool:
        records = list(pool.map(probe, jobs))
    summary = {}
    for label in ('rotate', 'drift', 'large', 'small'):
        probes = [r['probes'][label] for r in records]
        summary[label] = dict(tracks=len(probes), supported=sum(p['supported'] for p in probes),
                              critic_flags=sum(p['referred'] for p in probes),
                              boundary_flags=sum(bool(p['rows']) for p in probes),
                              exact_rows=sum(p['rows'] == (r['edges'] if label in ('large', 'small') else [])
                                             for r, p in zip(records, probes)))
    return dict(summary=summary, records=records)


def locate(pack, path):
    _, scene = authoring.documents.open_scene(pack)
    brief = authoring.read_brief(path, [scene.width, scene.height])
    return {t['id']: breaks(observe(scene, t)) for t in brief['tracks']
            if t['kind'] in ('rain', 'flow', 'embers', 'bubbles')}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    modes = p.add_subparsers(dest='mode', required=True)
    measure = modes.add_parser('probe')
    measure.add_argument('projects', type=Path)
    measure.add_argument('output', type=Path)
    measure.add_argument('--workers', type=int, default=4)
    review = modes.add_parser('inspect')
    review.add_argument('painting', type=Path)
    review.add_argument('brief', type=Path)
    args = p.parse_args()
    if args.mode == 'inspect':
        print(json.dumps(locate(args.painting, args.brief), indent=2))
    else:
        result = check(args.projects, args.workers)
        study.write(args.output, result)
        print(json.dumps(result['summary'], indent=2))
