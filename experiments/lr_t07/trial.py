"""Reproduce the matched, offline LR-T07 comparison. See README.md."""
from argparse import ArgumentParser
from hashlib import sha256
import importlib
import json
from pathlib import Path
import platform
import resource
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter_ns, process_time_ns

import numpy as np
from PIL import Image

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / 'src'))
import pixel_catalogue
import pixel_corrections
import pixel_corpus
import pixel_documents
import pixel_scene
import pixel_world

METHODS = ('direct', 'layout', 'reference')
TIMES = (0, 1599, 3999, 4000, 4250, 4500, 4750, 5000, 5500, 7000, 9000, 9750, 11000, 11500, 13427, 15999)
SAMPLES = [dict(elapsed_ms=t, branch=b) for t in TIMES for b in ('active', 'quiet')]
BRIEFS = HERE / 'briefs'


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2) + '\n', encoding='utf-8')


def by_id(name):
    values = read(BRIEFS / (name + '.json'))
    return {entry['id']: entry for entry in values}


def registration(slug, scoring=False):
    return dict(by_id('layouts')[slug], **by_id('scoring' if scoring else 'landmarks')[slug])


def protocol():
    files = [HERE / name for name in ('layout.py', 'direct.py', 'reference.py', 'judge.py', 'trial.py')]
    files += sorted(BRIEFS.glob('*.json')) + sorted((HERE / 'plates').glob('*.png'))
    files += sorted((HERE.parents[1] / 'src').glob('pixel_*.py'))
    return {str(p.relative_to(HERE.parents[1])): sha256(p.read_bytes()).hexdigest() for p in files}


def wrap(brief, program, method):
    """The three arms get the same player, clocks, proof markers and branch names."""
    source = dict(schema=pixel_catalogue.SCHEMA, id=brief['id']+'-'+method, revision=1,
                  title=brief['title']+' · '+method, description=brief['brief'], motion=brief['brief'],
                  accent='#%02x%02x%02x' % tuple(brief['color']), size=[1720, 720], focal=[.66, .52],
                  fps=24, frames=96, seed=20261224, signals={}, layers=program['layers'])
    signals = {name: dict(op='curve', event='cue', idle=0, keys=program['keys'][name])
               for name in ('source', 'spill')}
    timeline = dict(duration_ms=16000, branches=dict(active='Cue', quiet='Quiet'),
                    default_branch='active', axes=dict(daylight=.5, season=.5, weather=.5),
                    events=[dict(id='cue', at_ms=program['at_ms'], branches=['active'])], signals=signals)
    markers = [(0, 'At rest'), (4000, 'Cue'), (4500, 'Light reaches the surface'),
               (7000, 'Both illuminated'), (9750, 'Fade'), (11500, 'Quiet again')]
    world = dict(schema=pixel_world.SCHEMA, size=source['size'], timeline=timeline,
                 markers=[dict(at_ms=t, title=label) for t, label in markers],
                 regions=program['regions'],
                 effects=[dict(op='add', region=k, signal=k, neutral=0, delta=program['deltas'][k])
                          for k in ('source', 'spill')])
    return source, world


def pack(root, source, world, plate):
    folder = root / source['id']
    folder.mkdir(parents=True)
    shutil.copyfile(plate, folder / 'plate.png')
    (folder / 'scene.json').write_text(pixel_documents.manifest_text(pixel_documents.compile_spec(source)),
                                      encoding='utf-8')
    (folder / 'world.json').write_bytes(pixel_world.encode(world))
    (folder / 'ARTWORK.md').write_text(
        '# '+source['title']+'\n\n'+source['description']+'\n\n'
        'Original generated artwork for Listening Room LR-T07, dedicated under CC0-1.0. '
        'The registered indexed plate is shared across the three experimental scores. '
        'Review its trial record before adopting this version.\n', encoding='utf-8')
    scene = pixel_scene.load(folder)
    return folder, scene


def measure(fn):
    start, cpu = perf_counter_ns(), process_time_ns()
    result = fn()
    return result, dict(wall_ms=round((perf_counter_ns()-start)/1e6, 3),
                        cpu_ms=round((process_time_ns()-cpu)/1e6, 3))


def rate(scene):
    """Use process time per frame to reduce sensitivity to contention."""
    scene.rgba_at(0)
    timings = []
    for i in range(96):
        start = process_time_ns()
        scene.rgba_at((i*971) % 16000, branch='active')
        timings.append((process_time_ns()-start)/1e6)
    return dict(cpu_p50_ms=round(float(np.median(timings)), 3),
                cpu_p95_ms=round(float(np.percentile(timings, 95)), 3))


def propose(output, slug, method):
    brief = registration(slug)
    plate = HERE / 'plates' / (slug + '.png')
    with Image.open(plate) as im:
        rgb = np.asarray(im.convert('RGB'))
    arm = importlib.import_module(method)
    (program, diagnostics), elapsed = measure(lambda: arm.propose(rgb, brief))
    source, world = wrap(brief, program, method)
    root = output / source['id']
    root.mkdir()
    folder, _ = pack(root / 'first', source, world, plate)
    write(root / 'proposal.json', dict(scene=slug, method=method, proposal=elapsed,
          diagnostics=diagnostics, plate_sha256=sha256(plate.read_bytes()).hexdigest(),
          scene_sha256=sha256((folder / 'scene.json').read_bytes()).hexdigest(),
          world_sha256=sha256((folder / 'world.json').read_bytes()).hexdigest(),
          proposal_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss))


def frozen(root):
    meta = read(root / 'proposal.json')
    folder = root / 'first' / root.name
    for part in ('scene', 'world', 'plate'):
        path = folder / (part + ('.png' if part == 'plate' else '.json'))
        if sha256(path.read_bytes()).hexdigest() != meta[part+'_sha256']:
            raise ValueError('proposal changed before review')
    return meta, folder, pixel_scene.load(folder)


def review(output, slug, method):
    import judge
    root = output / (slug+'-'+method)
    meta, folder, engine = frozen(root)
    brief = registration(slug, scoring=True)
    history, review_time = measure(lambda: judge.improve(engine.spec, engine.world.spec, engine, brief))
    if (history[0]['source'], history[0]['world']) != (engine.spec, engine.world.spec):
        raise ValueError('judge changed step zero')
    best = [h for h in history if h['kept']][-1]
    result, final = pack(root / 'final', best['source'], best['world'], folder / 'plate.png')
    audit, audit_time = measure(lambda: judge.evaluate(final, brief, audit=True))
    passed = best['metrics']['passed'] and audit['passed']
    outcome = 'accepted' if passed else 'rejected'
    # The review schema's untimed import path excludes generated corrections
    # from human statistics. Per-stage machine times live in the run manifest.
    log = pixel_corrections.Capture(engine.spec, engine.world.spec, method=method,
                                    brief=brief['brief'], imported=True)
    observations = []
    for index, step in enumerate(history):
        log.record(step['source'], step['world'], step['action'][:128])
        observations.append({k: step[k] for k in ('action', 'kept', 'metrics')})
        if not step['kept']:
            log.record(best['source'], best['world'], 'Return to the last improvement')
    path = log.write(root / 'records', engine, outcome=outcome, samples=SAMPLES,
                     note='Automated technical review. A human preference has not been recorded.')
    saved = root / 'review.json'
    path.rename(saved)
    path.parent.rmdir()
    record = pixel_corrections.read(saved)
    for check in record['proofs']:
        raw = final.rgba_at(**check['request'])
        if sha256(raw).hexdigest() != check['final']['rgba_sha256']:
            raise ValueError('reopened pack differs from correction')
    meta.update(review=review_time, audit_time=audit_time, steps=observations, audit=audit,
                outcome=outcome, first_pass=history[0]['metrics']['passed'], attempts=len(history)-1,
                retained=sum(1 for h in history[1:] if h['kept']), record_sha256=record['sha256'],
                bytes=sum(p.stat().st_size for p in result.iterdir()),
                program_bytes=sum((result/p).stat().st_size for p in ('scene.json', 'world.json')),
                review_peak_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, **rate(final))
    write(root / 'result.json', meta)
    return meta


def summary(rows):
    results = {}
    for method in METHODS:
        group = [r for r in rows if r['method'] == method]
        passed = sum(r['outcome'] == 'accepted' for r in group)
        cpu = sum(sum(r[k]['cpu_ms'] for k in ('proposal', 'review', 'audit_time')) for r in group)
        results[method] = dict(first_pass=sum(r['first_pass'] for r in group), accepted=passed, trials=len(group),
                               repair_attempts=sum(r['attempts'] for r in group), retained=sum(r['retained'] for r in group),
                               cpu_ms_per_accept=round(cpu/passed, 2) if passed else None,
                               human_ms=None, currency_per_accept=None)
    return results


def run(output):
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError('choose a fresh output directory under an existing parent')
    order = [(slug, METHODS[(index + j) % 3]) for index, slug in enumerate(by_id('layouts')) for j in range(3)]
    inputs = protocol()
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / 'run'
        stage.mkdir(mode=0o700)
        # Freeze every proposal before the first judge call. Fresh processes
        # keep construction peak RSS independent from review and other arms.
        for command in ('propose', 'review'):
            for slug, method in order:
                print(command, slug, method, flush=True)
                subprocess.run([sys.executable, __file__, stage, '--worker', command, slug, method], check=True)
        roots = [stage / (slug+'-'+method) for slug, method in order]
        rows = [read(root / 'result.json') for root in roots]
        pairs = [(r / 'first' / r.name, r / 'review.json') for r in roots]
        corpus = pixel_corpus.export(stage / 'corpus', pairs, [p for p, _ in pairs])
        if len(corpus['records']) != len(rows) or any(entry['human_elapsed_ms'] is not None
                                                     for entry in corpus['records'].values()):
            raise ValueError('unexpected corpus cardinality or timer')
        if inputs != protocol():
            raise ValueError('experiment inputs changed while running')
        report = dict(schema='listening-room.lr-t07/v1', inputs=inputs,
                      python=platform.python_version(), numpy=np.__version__,
                      system=platform.system(), samples=SAMPLES, corpus=corpus['samples'],
                      summary=summary(rows), runs=rows)
        write(stage / 'comparison.json', report)
        print(json.dumps(report['summary'], indent=2))
        if output.exists() or output.is_symlink():
            raise ValueError('destination already occupied')
        stage.rename(output)


if __name__ == '__main__':
    cli = ArgumentParser(description=__doc__)
    cli.add_argument('output', type=Path)
    cli.add_argument('--worker', nargs=3, metavar=('PHASE', 'SCENE', 'METHOD'))
    args = cli.parse_args()
    if args.worker:
        op, slug, method = args.worker
        if slug not in by_id('layouts') or method not in METHODS:
            cli.error('unknown scene or method')
        {'propose': propose, 'review': review}[op](args.output, slug, method)
    else:
        run(args.output)
