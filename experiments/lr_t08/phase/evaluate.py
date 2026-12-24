"""Offline LR-T08 phase study. Print deterministic JSON, never write scenes."""
from hashlib import sha256
import json
from pathlib import Path
import sys

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from signal_features import authoring, extract, observe
import boundaries
import critic
import graph
import pixel_catalogue
import pixel_scene
from localise import detect
from paintings import FAMILIES, H, W, paint

GEOMETRY = ('straight', 'curve', 'cross', 'occluded')
FAULTS = dict(small=3, large=8, partial=3)
CONDITIONS = ('rotate', 'drift', 'pulse', *FAULTS)
MODEL = authoring.read_json(critic.MODEL)


def plate(name, version):
    kind, color, _ = FAMILIES[name]
    source = dict(schema=pixel_catalogue.SCHEMA, id='study', title='Transfer',
                  description='Pixel study', motion='Stream', revision=1, fps=24,
                  frames=96, size=[W, H], focal=[.5, .5], accent='#fedabc',
                  signals={}, seed=90421+version, layers=[])
    track = dict(id='stream', kind=kind, box=[0, 8, W-1, 103], cycles=4,
                 count=24, opacity=.68, color=color)
    return pixel_scene.Scene(source, *paint(name, version)), track


def layout(geometry, seed):
    rng = np.random.default_rng(seed)
    start = int(rng.integers(24, 48))
    end = int(rng.integers(62, 89))
    y, lane = np.indices((96, 24))
    y += 8
    x = 19 + lane*8
    if geometry == 'curve':
        x += np.rint(9*np.sin((y+seed%17)/12)).astype(int)
    elif geometry == 'cross':
        # Pairs trade sides between successive rows without sharing an address.
        shift = np.clip(y-51, 0, 7)
        x += (1-2*(lane % 2))*shift
        x += lane % 2
        x += (1-2*(lane % 2))*(shift == 7)*2
    keep = np.ones_like(y, bool)
    if geometry == 'occluded':
        keep &= abs(y-start) > 3
    return np.stack((x, y), axis=-1)[keep].reshape(-1, 24, 2), rng.permutation(24), [start, end]


def cycle(blank, track, layout_data, condition):
    xy, offsets, (a, b) = layout_data
    y = xy[:, :, 1]
    arrival = offsets + (-y if track['kind'] == 'embers' else y)
    if condition == 'drift':
        arrival += np.rint(4*np.sin(y/19)).astype(int)
    if condition in FAULTS:
        band = (y > a) & (y <= b)
        if condition == 'partial':
            band &= offsets % 3 == 0
        arrival += band*FAULTS[condition]
    # Every row contains one address per phase, even after a partial slip.
    order = np.argsort(arrival % 24, axis=1)
    path = np.take_along_axis(xy, order[:, :, None], axis=1)
    phase = (np.arange(24)+12) % 24 - 12
    weight = .5+.5*np.cos(np.pi*np.clip(phase/7, -1, 1))
    if condition == 'pulse':
        weight = (abs(phase) <= 3).astype(float)
    base = np.median(blank.palette[blank.indices[xy[:, :, 1], xy[:, :, 0]]], axis=(0, 1))
    colors = np.rint(base+weight[:, None]*(track['color']-base)).astype(int)
    return dict(id=track['id'], kind='cycle', path=path.reshape(-1, 2).tolist(),
                colors=colors.tolist(), cycles=4, opacity=track['opacity'])


def correct(layer, decision):
    """Only for this fixture encoding. Rotate complete row blocks on a copy."""
    if decision['action'] != 'flag':
        return layer
    path = np.array(layer['path']).reshape(-1, 24, 2)
    if not np.all(path[:, :, 1] == path[:, :1, 1]):
        raise ValueError('Expected row blocks')
    a, b = decision['rows']
    inside = (path[:, 0, 1] > a) & (path[:, 0, 1] <= b)
    path[inside] = np.roll(path[inside], -round(decision['turns']*24), axis=1)
    return dict(layer, path=path.reshape(-1, 2).tolist())


def render(blank, track, layer, allowed):
    scene = authoring.compile_scene(dict(blank.spec, layers=[layer]), None, blank)
    protected = np.ones((H, W), bool)
    protected[allowed[:, :, 1], allowed[:, :, 0]] = False
    if not np.array_equal(scene.mask(layer), ~protected):
        raise ValueError('Path differs from registered mask')
    obs = observe(scene, track)
    background = np.frombuffer(blank.rgba(0), np.uint8).reshape(H, W, 4)
    digest = sha256()
    for tick in range(96):
        frame = scene.rgba(tick)
        pixels = np.frombuffer(frame, np.uint8).reshape(H, W, 4)
        if np.any((pixels != background) & protected[:, :, None]):
            raise ValueError('Protected pixel changed')
        digest.update(frame)
    return obs, digest.hexdigest()


def classify(obs):
    row = boundaries.breaks(obs)
    action = 'flag' if row['rows'] else 'clear' if row['supported'] else 'abstain'
    result = dict(row=dict(action=action, rows=row['rows']),
                  adjacent=detect(obs, (1,)), multiscale=detect(obs))
    for name, score, threshold in [
            ('trained', critic.predict(MODEL, extract(obs)[1]), MODEL['threshold']),
            ('graph', graph.score(obs)[0], graph.THRESHOLD)]:
        if not np.isfinite(score):
            raise ValueError('Invalid score')
        result[name] = dict(action='flag' if score < threshold else 'clear',
                            score=round(float(score), 6))
    return result


def group(family, version, geometry):
    blank, track = plate(family, version)
    seed = 711000 + 8*list(FAMILIES).index(family) + 4*version + GEOMETRY.index(geometry)
    plan = layout(geometry, seed)
    for condition in CONDITIONS:
        layer = cycle(blank, track, plan, condition)
        obs, before = render(blank, track, layer, plan[0])
        if condition == 'rotate':
            reference = before
        expected = reference if condition in FAULTS else before
        if condition in FAULTS and before == expected:
            raise ValueError('Empty intervention')
        methods = classify(obs)
        changed = correct(layer, methods['multiscale'])
        after = before if changed is layer else render(blank, track, changed, plan[0])[1]
        yield dict(family=family, version=version, geometry=geometry, seed=seed,
                   condition=condition, truth=plan[2] if condition in FAULTS else [],
                   methods=methods, before=before, after=after, expected=expected)


def summary(records):
    output = {}
    for method in records[0]['methods']:
        counts = {}
        for case in records:
            decision = case['methods'][method]
            label = 'fault' if case['truth'] else 'legal'
            key = label+'_'+decision['action']
            counts[key] = counts.get(key, 0)+1
            if label == 'fault' and 'rows' in decision and decision['rows'] == case['truth']:
                counts['exact'] = counts.get('exact', 0)+1
        output[method] = counts
    output['shadow'] = dict(
        attempts=sum(c['methods']['multiscale']['action'] == 'flag' for c in records),
        restored=sum(c['after'] == c['expected'] for c in records if c['truth']),
        damaged=sum(c['after'] != c['expected'] for c in records if not c['truth']),
        remaining=sum(c['after'] != c['expected'] for c in records if c['truth']))
    return output


def study():
    records = [r for f in FAMILIES for v in range(2) for g in GEOMETRY for r in group(f, v, g)]
    splits = {key: {k: summary([r for r in records if r[key] == k]) for k in values}
              for key, values in [('family', FAMILIES), ('geometry', GEOMETRY),
                                  ('condition', CONDITIONS)]}
    return dict(summary=summary(records), splits=splits, records=records)


if __name__ == '__main__':
    print(json.dumps(study(), sort_keys=True, separators=(',', ':'), allow_nan=False))
