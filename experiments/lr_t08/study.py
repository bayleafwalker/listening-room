"""Generate frozen native alternatives, an anonymous packet, and separate audit evidence."""
import argparse
from concurrent.futures import ProcessPoolExecutor
from copy import deepcopy
from hashlib import sha256
import itertools
import json
from pathlib import Path
from time import process_time_ns

import numpy as np

from signal_features import HERE, authoring, author_score, extract, observe
import author_critic
import author_projects
import ballot
import critic
import graph
import rank
import variants

SEED = 947168
PLATES = HERE / 'plates'
NAMES = dict(pilvitelakka='Pilvitelakka', kuonapaja='Kuonapaja', syvanne='Syvänne')
FAULTS = ('reverse', 'tempo', 'faint', 'hue', 'snap', 'gap', 'fracture', 'crosswind')
CONDITIONS = ('clean', *FAULTS, 'absent')
FROZEN = ('rank.py', 'graph.py', 'ballot.py', 'model.json', 'signal_features.py',
          'train.py', 'variants.py', 'protocol.md', 'critic.py', 'study.py')


def write(path, obj):
    with path.open('x', encoding='utf-8') as out:
        json.dump(obj, out, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
        out.write('\n')


def cases():
    specs = list(itertools.product(NAMES, range(2), CONDITIONS))
    rng = np.random.default_rng(SEED)
    rng.shuffle(specs)
    return {f'q{i:03d}': (name, index, condition, SEED+i)
            for i, (name, index, condition) in enumerate(specs, 1)}


def slate(condition, rng):
    pool = list(FAULTS)
    rng.shuffle(pool)
    if condition == 'absent':
        options = ['fracture', 'crosswind', 'snap', 'hue']
    else:
        options = ['clean']
        if condition != 'clean':
            options.append(condition)
        options += [f for f in pool if f != condition][:4-len(options)]
    incoming = options[0] if condition == 'absent' else condition
    rng.shuffle(options)
    labels = dict(zip(ballot.LABELS, options))
    return labels, ballot.LABELS[options.index(incoming)], (
        'pass' if condition == 'absent' else ballot.LABELS[options.index('clean')])


def materialize(root, spec):
    name, index, condition, seed = spec
    _, brief, baseline, blank = author_projects._open(root / name)
    rng = np.random.default_rng(seed)
    track = brief['tracks'][index]
    track['cycles'] = int(rng.choice([2, 3, 4]))
    track['color'] = np.clip(np.array(track['color'])+rng.integers(-12, 13, 3), 0, 255).tolist()
    track['opacity'] = round(float(track['opacity']*rng.uniform(.88, 1.01)), 3)
    brief = authoring.validate(brief, list(brief['size']))
    clean, world, _ = author_score.propose(dict(baseline['source'], seed=seed), blank, brief)
    faults, incoming, truth = slate(condition, rng)
    options = {}
    for key, fault in faults.items():
        layers = clean['layers'][:]
        layer = variants.change(layers[index], fault, rng, track)
        # Rotation avoids using the phase at time zero as a label.
        phase = int(rng.integers(len(layer['colors'])))
        layer['colors'] = layer['colors'][phase:] + layer['colors'][:phase]
        layers[index] = layer
        options[key] = dict(clean, layers=layers)
    return brief, blank, world, options, dict(scene=name, track=track['id'], condition=condition,
                                             faults=faults, incoming=incoming, truth=truth)


def measure(job):
    root, q, spec = job
    brief, blank, world, options, row = materialize(root, spec)
    track = brief['tracks'][spec[1]]
    model = authoring.read_json(critic.MODEL)
    target = {k: track[k] for k in ('cycles', 'color', 'opacity')}
    summary = dict(id=q, kind=track['kind'], target=target, options={})
    scored, fingerprints = {}, {}
    durations = dict(render=0, extract=0, Vision=0, Graph=0, Rules=0)
    for k, drawing in options.items():
        t = process_time_ns()
        engine = authoring.compile_scene(drawing, world, blank)
        obs = observe(engine, track)
        u = process_time_ns()
        card, x = extract(obs)
        v = process_time_ns()
        learned = float(critic.predict(model, x))
        w = process_time_ns()
        phase, _ = graph.score(obs)
        z = process_time_ns()
        fixed = rank.rules(card, obs)
        for stage, ns in zip(durations, (u-t, v-u, w-v, z-w, process_time_ns()-z)):
            durations[stage] += ns
        summary['options'][k] = card
        scored[k] = dict(Rules=fixed, Vision=learned, Graph=phase)
        fingerprints[k] = sha256(obs['xy'].astype('<i4').tobytes()+obs['rgb'].tobytes()).hexdigest()
    if len(set(fingerprints.values())) != 4:
        raise ValueError(f'{q} contains indistinguishable rendered tracks')
    picks = rank.rank(scored, model['threshold'], graph.THRESHOLD)
    return summary, dict(row, scores=scored, picks=picks, render_sha256=fingerprints), durations


def gate(engine, brief):
    first = author_critic.evaluate(engine, brief)
    final = author_critic.evaluate(engine, brief, audit=True)
    return dict(passed=first['passed'] and final['passed'],
                protected=max(r['metrics']['protected_pixels'] for r in (first, final)),
                failures=sorted(set(first['failures']+final['failures'])))


def audit(job):
    root, q, spec = job
    brief, blank, world, options, _ = materialize(root, spec)
    t = process_time_ns()
    verdicts = {k: gate(authoring.compile_scene(drawing, world, blank), brief)
                for k, drawing in options.items()}
    return q, verdicts, process_time_ns()-t


def setup(job):
    root, name = job
    project = root / name
    meta = author_projects.create(project, PLATES / (name+'.png'), PLATES / (name+'.json'),
                                  title=NAMES[name], credit='Original generated artwork for Listening Room LR-T08.')
    run = author_projects.build(project, 'layout')
    if not run['report']['passed']:
        raise ValueError(name+' baseline failed')
    _, brief, _, blank = author_projects._open(project)
    drawing, world, _ = author_score.propose(blank.spec, blank, brief)
    blocked = brief['protect'][0][:2]
    control = deepcopy(drawing)
    control['layers'][0]['path'][0] = blocked
    negative = gate(authoring.compile_scene(control, world, blank), brief)
    if negative['passed'] or negative['protected'] != 1:
        raise AssertionError('Expected the protected write to be vetoed')
    return name, dict(plate_sha256=meta['plate_sha256'], brief_sha256=meta['brief_sha256'],
                      first=run['report']['first']['passed'], final=run['report']['passed'],
                      protected_control=negative)


def run(folder, workers):
    folder.mkdir()
    root = folder / 'projects'
    root.mkdir()
    jobs = [(root, q, spec) for q, spec in cases().items()]
    hashes = {k: sha256((HERE/k).read_bytes()).hexdigest() for k in FROZEN}
    with ProcessPoolExecutor(workers) as pool:
        scenes = dict(pool.map(setup, [(root, k) for k in NAMES]))
        cards, rows, cpu = [], {}, {}
        for card, row, durations in pool.map(measure, jobs):
            cards.append(card)
            rows[card['id']] = row
            for k, ns in durations.items():
                cpu[k] = cpu.get(k, 0)+ns
        packet = ballot.packet(cards)
        write(folder / 'packet.json', packet)
        print(f'{len(cards)} cards ready. Starting the independent audit.', flush=True)
        for i, (q, verdicts, duration) in enumerate(pool.map(audit, jobs), 1):
            rows[q]['gate'] = verdicts
            cpu['gate'] = cpu.get('gate', 0)+duration
            if i % 10 == 0:
                print(f'{i} slates audited', flush=True)
    if any(sha256((HERE/k).read_bytes()).hexdigest() != h for k, h in hashes.items()):
        raise ValueError('Study changed during execution')
    write(folder / 'cases.json', dict(packet_sha256=ballot.digest(packet), frozen=hashes,
                                      scenes=scenes, cases=rows))
    authoring.write_json(folder / 'cpu.json', dict(numpy=np.__version__, workers=workers,
                         candidates=4*len(rows), cpu_ms={k:round(v/1e6, 3) for k,v in cpu.items()}))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path)
    parser.add_argument('--workers', type=int, default=4)
    args = parser.parse_args()
    run(args.folder, args.workers)
