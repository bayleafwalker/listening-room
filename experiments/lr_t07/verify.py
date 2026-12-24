"""Check an LR-T07 replay against the archived evidence, excluding machine timings."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import tempfile

import trial
import pixel_corrections
import pixel_corpus
import pixel_scene


def check(ok, label):
    if not ok:
        raise ValueError('LR-T07 evidence mismatch in ' + label)


def compared(run, file):
    """Match sample identities, ordered edits and renders, even on a different host."""
    data = trial.read(file)
    check(data['schema'] == 'listening-room.lr-t07/v1', 'schema')
    check(data['samples'] == trial.SAMPLES, 'sample grid')
    expected = {(slug, method) for slug in trial.by_id('layouts') for method in trial.METHODS}
    rows = {(r['scene'], r['method']): r for r in data['runs']}
    check(len(data['runs']) == len(expected) and set(rows) == expected, 'trial membership')
    pairs = []
    for (slug, method), row in rows.items():
        key = slug+'-'+method
        base = run / key
        meta, folder, original = trial.frozen(base)
        for field in ('scene_sha256', 'world_sha256', 'plate_sha256'):
            check(meta[field] == row[field], key+' '+field)
        path = base / 'review.json'
        record = pixel_corrections.verify(path, original)
        check(record['sha256'] == row['record_sha256'], key+' record')
        check(record['proposal'] == dict(source=original.spec, world=original.world.spec), key+' first proposal')
        check(record['outcome'] == row['outcome'] and record['method'] == method, key+' decision')
        check([p['request'] for p in record['proofs']] == trial.SAMPLES, key+' proof grid')
        final = pixel_scene.load(base / 'final' / key)
        check(record['final'] == dict(source=final.spec, world=final.world.spec), key+' final')
        check(pixel_corrections._plate(final) == record['plate_sha256'], key+' indexed plate')
        for proof in record['proofs']:
            rgba = final.rgba_at(**proof['request'])
            check(sha256(rgba).hexdigest() == proof['final']['rgba_sha256'], key+' reopened RGBA')
        pairs.append((folder, path))
    with tempfile.TemporaryDirectory() as work:
        target = Path(work) / 'corpus'
        manifest = pixel_corpus.export(target, pairs, [p for p, _ in pairs])
        check(manifest['samples'] == data['corpus'], 'sample counts')
        for p in target.rglob('*'):
            if p.is_file():
                check(p.read_bytes() == (run / 'corpus' / p.relative_to(target)).read_bytes(), 'corpus')
    return len(pairs) * len(trial.SAMPLES)


if __name__ == '__main__':
    cli = ArgumentParser(description=__doc__)
    cli.add_argument('run', type=Path)
    args = cli.parse_args()
    expected = trial.HERE / 'results' / 'comparison.json'
    check(trial.read(expected)['inputs'] == trial.protocol(), 'implementation or inputs changed')
    count = compared(args.run, expected)
    print(f'{count} matched proof pairs, reloaded packs and regenerated corpus verified')
