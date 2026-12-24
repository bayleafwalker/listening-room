"""Private offline LR-T07 commissioning. No inference and no participant data in Git."""
import argparse
from hashlib import sha256
from itertools import permutations
import json
import os
from pathlib import Path
import random
import shutil
import sys
import tempfile

import numpy as np
from PIL import Image

from families import PLATES, painting

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import trial
import lamps
import author_projects as projects
import authoring as author
import pixel_corrections as reviews
from pixel_catalogue import _require as require

ARMS = trial.METHODS
SCHEMA = 'lr-t07.block.v1'


def initialise(root):
    with projects._create(root) as stage:
        for name in PLATES:
            image, brief = painting(name)
            image.save(stage / 'input.png')
            author.write_json(stage / (name+'.json'), brief)
            projects.create(stage / name, stage / 'input.png', stage / (name+'.json'),
                            title='Motion study')
        (stage / 'input.png').unlink()


def design(rng):
    slots = {}
    letters = list(permutations(ARMS))
    methods = rng.sample(ARMS, 3)
    shifts = rng.sample([0, 1, 2]*2, 6)
    for i, plate in enumerate(PLATES):
        for j, order in enumerate(rng.sample(letters, 6)):
            slots.setdefault(f'v{j+1}', []).append((plate, order))
        for j in range(3):
            slots.setdefault(f'e{j+1}', []).append((plate, [methods[(j+shifts[i]) % 3]]))
    rows = {}
    for slot, tasks in slots.items():
        rng.shuffle(tasks)
        for i, (plate, order) in enumerate(tasks):
            token = f'{rng.getrandbits(64):016x}'
            require(token not in rows, 'Duplicate task')
            rows[token] = dict(slot=slot, index=i+1, plate=plate, arms=list(order))
    return rows


def simulated(project, folder):
    """Plumbing only. Generate a separate native loop for reference fitting."""
    _, brief, base, scene = projects._open(project)
    reply = author.read_json(project / 'request.json')['response']
    brief['tracks'][0]['opacity'] = .51
    draft = author.run(base['source'], None, scene, brief, max_passes=0)
    layer = draft.first[0]['layers'][0].copy()
    layer.pop('kind')
    reply['tracks'] = [dict(layer, mode='path')]
    brief['tracks'][0]['opacity'] = .89
    result = author.run(base['source'], None, scene, brief, max_passes=0)
    loop = author.compile_scene(*result.first, scene)
    folder.mkdir()
    for tick in range(96):
        frame = Image.frombytes('RGBA', (scene.width, scene.height), loop.rgba(tick))
        frame.convert('RGB').save(folder / f'{tick:03}.png')
    return reply


def lamp_check(scene, box):
    bulbs = lamps.register(scene, dict(material=box))
    # These native loops have no history. Sample the quiet local ticks directly.
    traces = []
    for tick in range(96):
        rgb = np.frombuffer(scene.rgba(tick), np.uint8).reshape(-1, 4)[:, :3]
        traces.append([(rgb[at] @ [.2126, .7152, .0722]).mean() for _, at in bulbs])
    return lamps.score(np.array(traces))


def film(scene, target):
    frames = [Image.frombytes('RGBA', (scene.width, scene.height), scene.rgba(t))
              for t in range(96)]
    frames[0].save(target, save_all=True, append_images=frames[1:], loop=0,
                   duration=[42, 41, 42]*32, format='PNG')
    with Image.open(target) as saved:
        require(saved.n_frames == 96, 'Unexpected preview cadence')
        for i, frame in enumerate(frames):
            saved.seek(i)
            require(saved.convert('RGBA').tobytes() == frame.tobytes(), 'Preview drift')


def accounting(data):
    require(set(data) == set(ARMS), 'Supply every arm')
    for item in data.values():
        require(set(item) == {'cost_eur_micros', 'input_tokens', 'output_tokens', 'attempts'},
                'Missing generation fields')
        require(all(v is None or (type(v) is int and v >= 0) for v in item.values())
                and (item['attempts'] or 0) >= 1, 'Invalid accounting')
    return data


def prepare(stage, inputs, name, rehearsal):
    project = stage / name
    original = inputs / name
    image, brief = painting(name)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        image.save(tmp / 'input.png')
        author.write_json(tmp / 'brief.json', brief)
        projects.create(project, tmp / 'input.png', tmp / 'brief.json', title='Motion study')
        a, b = projects._open(original)[0], projects._open(project)[0]
        require(all(a[k] == b[k] for k in ('plate_sha256', 'brief_sha256', 'baseline_sha256', 'credit_sha256')),
                'Registered input changed')
        if rehearsal:
            frames = tmp / 'frames'
            proposal = simulated(project, frames)
            costs = {arm: dict(cost_eur_micros=None, input_tokens=None, output_tokens=None,
                               attempts=1) for arm in ARMS}
            provenance = 'simulated'
        else:
            frames = original / 'frames'
            proposal = author.read_json(original / 'direct.json', 2*1024*1024)
            require(all(t['mode'] in ('path', 'strokes') for t in proposal['tracks']),
                    'Supply the frozen sparse proposal, not a layout recipe')
            intake = author.read_json(original / 'intake.json')
            require(intake['natural'] is True and intake['permission'] is True
                    and all(isinstance(intake[k], str) and intake[k].strip()
                            for k in ('source', 'direct_origin')), 'Document source and rights')
            costs = accounting(intake['generation'])
            provenance = reviews._digest(intake)
            author.write_json(project / 'intake.json', intake)
        info = {}
        for arm in ARMS:
            run = projects.build(project, arm, method=arm,
                                 proposal=proposal if arm == 'direct' else None,
                                 reference=frames if arm == 'reference' else None,
                                 cost_micros=costs[arm]['cost_eur_micros'])
            data, snapshot, scene, spec = projects._verified(project, arm)
            loop = author.compile_scene(snapshot['source'], snapshot['world'], scene)
            film(loop, project / (arm+'.png'))
            check = lamp_check(loop, spec['tracks'][0]['box']) if name.startswith('observatory') else None
            info[arm] = dict(generation=costs[arm], run=data['sha256'], passed=run['report']['passed'],
                             lamp=check, preview=sha256((project / (arm+'.png')).read_bytes()).hexdigest(),
                             final=reviews._digest(snapshot))
        require(rehearsal or len({a['preview'] for a in info.values()}) == 3,
                'Identical stimuli. Record the collision before revising protocol')
        return dict(provenance=provenance, runs=info)


def freeze(inputs, root, rehearsal=False):
    with projects._create(root) as stage:
        cases = {name: prepare(stage, inputs, name, rehearsal) for name in PLATES}
        tasks = design(random.Random(73812) if rehearsal else random.SystemRandom())
        packets = stage / 'packets'
        packets.mkdir()
        (stage / 'responses').mkdir()
        for token, task in tasks.items():
            project = stage / task['plate']
            folder = packets / task['slot'] / f"{task['index']:02}-{token}"
            folder.mkdir(parents=True)
            intent = author.read_json(project / 'brief.json')['intent']
            (folder / 'task.txt').write_text(('REHEARSAL ONLY\n' if rehearsal else '')+intent+'\n'+token+'\n')
            if len(task['arms']) == 1:
                pack = project / 'runs' / task['arms'][0] / 'final' / 'painting'
                shutil.copytree(pack, folder / 'painting')
            else:
                for letter, arm in zip('ABC', task['arms']):
                    shutil.copyfile(project / (arm+'.png'), folder / (letter+'.png'))
        projects._signed(stage / 'key.json', dict(schema=SCHEMA, rehearsal=rehearsal,
                                                   tasks=tasks, cases=cases))
        verify_packets(stage)


def verify_packets(root):
    key = projects._check(root / 'key.json', SCHEMA)
    for token, task in key['tasks'].items():
        folder = root / 'packets' / task['slot'] / f"{task['index']:02}-{token}"
        project = root / task['plate']
        intent = author.read_json(project / 'brief.json')['intent']
        prefix = 'REHEARSAL ONLY\n' if key['rehearsal'] else ''
        require((folder / 'task.txt').read_text() == prefix+intent+'\n'+token+'\n', 'Task changed')
        runs = key['cases'][task['plate']]['runs']
        if len(task['arms']) == 1:
            arm, = task['arms']
            snapshot, scene = projects._read(folder / 'painting')
            original = project / 'runs' / arm / 'final' / 'painting'
            require({p.name: p.read_bytes() for p in (folder / 'painting').iterdir()} ==
                    {p.name: p.read_bytes() for p in original.iterdir()}, 'Altered pack files')
            require(reviews._digest(snapshot) == runs[arm]['final'] and
                    reviews._plate(scene) == projects._open(project)[0]['plate_sha256'],
                    'Changed editing pack')
            expected = {'task.txt', 'painting'}
        else:
            expected = {'task.txt', 'A.png', 'B.png', 'C.png'}
            for letter, arm in zip('ABC', task['arms']):
                digest = sha256((folder / (letter+'.png')).read_bytes()).hexdigest()
                require(digest == runs[arm]['preview'], 'Changed preview')
        require({p.name for p in folder.iterdir()} == expected, 'Unexpected participant file')
    return key


def rehearsal_report(root):
    key = verify_packets(root)
    require(key['rehearsal'], 'Rehearsal only')
    preview = sum(len(t['arms']) == 3 for t in key['tasks'].values())
    return dict(mode='simulation', participants=0, human_ms=None, charges=None,
                preview_tasks=preview, editing_tasks=len(key['tasks'])-preview,
                plates={p: {a: {k: v[k] for k in ('preview', 'passed', 'lamp', 'final')}
                            for a, v in d['runs'].items()} for p, d in key['cases'].items()})


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['init', 'rehearse', 'freeze', 'verify'])
    parser.add_argument('inputs', type=Path)
    parser.add_argument('block', nargs='?', type=Path)
    args = parser.parse_args()
    if args.action == 'verify':
        print(verify_packets(args.inputs)['sha256'])
    elif args.action == 'init':
        initialise(args.inputs)
    else:
        if not args.block:
            parser.error('Choose a fresh private block directory')
        freeze(args.inputs, args.block, args.action == 'rehearse')
        if args.action == 'rehearse':
            print(json.dumps(rehearsal_report(args.block), sort_keys=True, indent=2))
