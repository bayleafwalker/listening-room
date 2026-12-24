"""Fit a tiny temporal classifier from synthetic indexed plates and real renderer ticks."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256
import json
from pathlib import Path

import numpy as np

from signal_features import KINDS, author_score, authoring, extract, observe
import critic
import pixel_catalogue
import pixel_scene
import variants

SEED = 817063
TRAIN = 216
VALID = 60
CONTROLS = ('clean', 'reverse', 'tempo', 'faint', 'hue', 'snap', 'jitter', 'gap')


def family(group):
    """All variants of the same background, track and motion seed share a partition."""
    rng = np.random.default_rng([SEED, group])
    kind = KINDS[group % len(KINDS)]
    w, h = int(rng.integers(108, 254)), int(rng.integers(48, 132))
    color = rng.integers(50, 256, 3)
    color[rng.integers(3)] = 255
    target = dict(id='action', kind=kind, box=[2, 2, w-3, h-3],
                  cycles=int(rng.integers(2, 7)), count=int(rng.integers(5, 16)),
                  opacity=float(rng.uniform(.31, .99)), color=color.tolist())
    brief = authoring.validate(dict(schema=authoring.SCHEMA, intent='One material study',
                                    size=[w, h], tracks=[target]), [w, h])
    source = dict(schema=pixel_catalogue.SCHEMA, id='painting', title='Study', description='Synthetic',
                  motion='One track', revision=1, fps=24, frames=96, size=[w, h],
                  focal=[.5, .5], accent='#7ababa', signals={}, seed=SEED+group, layers=[])
    palette = np.clip(rng.normal(rng.uniform(8, 151, 3), rng.uniform(5, 46), (256, 3)),
                      0, 255).astype(np.int16)
    field = rng.integers(0, 255, (h, w), dtype=np.uint8)
    if kind.startswith('chase'):
        palette[255] = color
        for i in range(target['count']):
            x = 2+int((i+.5)*(w-4)/target['count'])
            field[h//2-2:h//2+2, x-2:x+2] = 255
    blank = pixel_scene.Scene(source, field, palette)
    drawing, _, _ = author_score.propose(source, blank, brief)
    result = []
    for fault in CONTROLS:
        layer = variants.change(drawing['layers'][0], fault, rng, target)
        scene = authoring.compile_scene(dict(drawing, layers=[layer]), None, blank)
        result.append(extract(observe(scene, target))[1])
    return np.array(result)


def fit(x, y, seed=SEED, epochs=100):
    """Balanced binary cross entropy. NumPy Adam, fixed width, batches and learning rate."""
    rng = np.random.default_rng(seed)
    mean, scale = x.mean(axis=0), np.maximum(.01, x.std(axis=0))
    z = ((x-mean)/scale).clip(-5, 5)
    width = 16
    params = [rng.normal(0, 1/np.sqrt(x.shape[1]), (x.shape[1], width)),
              np.zeros(width), rng.normal(0, 1/np.sqrt(width), width), np.array(0.)]
    m, s = [np.zeros_like(p) for p in params], [np.zeros_like(p) for p in params]
    weights = .5 / np.where(y, y.mean(), 1-y.mean())
    step = 0
    for _ in range(epochs):
        for ids in np.array_split(rng.permutation(len(y)), max(1, len(y)//96)):
            step += 1
            w, b, v, bias = params
            hidden = np.tanh(z[ids] @ w+b)
            prob = 1/(1+np.exp(-(hidden @ v + bias)))
            err = (prob-y[ids])*weights[ids]/len(ids)
            grad = err[:, None]*v*(1-hidden**2)
            grads = [z[ids].T @ grad+.0003*w, grad.sum(axis=0),
                     hidden.T @ err+.0003*v, err.sum()]
            for i, g in enumerate(grads):
                m[i] = .9*m[i]+.1*g
                s[i] = .999*s[i]+.001*g*g
                params[i] -= .004*(m[i]/(1-.9**step))/(np.sqrt(s[i]/(1-.999**step))+1e-8)
    weights = dict(zip(('mean', 'scale', 'input', 'hidden', 'output', 'bias'),
                       (np.round(a, 9).tolist() for a in (mean, scale, *params))))
    return dict(schema=critic.SCHEMA, kinds=list(KINDS), threshold=.5, **weights)


def counts(y, p, threshold):
    yes = p >= threshold
    return dict(clean_retained=int((yes & y).sum()), clean_total=int(y.sum()),
                defects_referred=int((~yes & ~y).sum()), defect_total=int((~y).sum()))


def calibrate(y, p):
    def score(cut):
        ok = (p >= cut) == y
        return (ok[y].mean()+ok[~y].mean(), -abs(cut-.5))
    return max([i/100 for i in range(1, 100)], key=score)


def train(workers):
    with ProcessPoolExecutor(workers) as pool:
        data = np.array(list(pool.map(family, range(TRAIN+VALID))))
    x = data.reshape(-1, data.shape[-1])
    y = np.tile(np.array(CONTROLS) == 'clean', TRAIN+VALID)
    n = TRAIN*len(CONTROLS)
    model = fit(x[:n], y[:n])
    p = critic.predict(model, x[n:])
    cut = model['threshold'] = calibrate(y[n:], p)
    model['training'] = dict(seed=SEED, train_groups=TRAIN, calibration_groups=VALID,
                             features=x.shape[1], controls=list(CONTROLS),
                             training_sha256=sha256(x[:n].astype('<f8').tobytes()).hexdigest(),
                             calibration=counts(y[n:], p, cut),
                             by_control={c: int((q >= cut).sum())
                                         for c, q in zip(CONTROLS, p.reshape(VALID, -1).T)})
    return model


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('output', type=Path)
    p.add_argument('--workers', type=int, default=4)
    args = p.parse_args()
    model = train(args.workers)
    authoring.write_json(args.output, model)
    print(json.dumps(dict(model['training'], threshold=model['threshold']), indent=2))
