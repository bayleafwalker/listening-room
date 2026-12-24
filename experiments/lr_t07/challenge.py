"""Inject five known defects into clean direct proposals, in memory only.

The three reversible corruptions must recover the original program exactly.
A destroyed palette must remain unresolved. The last fault sits between review
samples. A separate audit must veto it without feeding the answer back.
"""
from argparse import ArgumentParser
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile

if __package__:
    from . import trial, judge
else:
    import trial
    import judge


# Fault name, required diagnostic and expected disposition.
CONTROLS = {
    'reverse': ('motion_direction', 'recover'),
    'protected_pixel': ('protected', 'recover'),
    'premature_spill': ('spill_early', 'recover'),
    'flat_motion': ('motion_activity', 'abstain'),
    'off_grid_dip': ('source_envelope', 'veto'),
}


def corrupt(source, world, brief, fault):
    """Make one independent edit group on a fresh copy. Keep the clean control."""
    source, world = deepcopy(source), deepcopy(world)
    layers = source['layers']
    curves = world['timeline']['signals']
    if fault == 'reverse':
        for layer in layers:
            layer['path'].reverse()
    elif fault == 'protected_pixel':
        x0, y0, x1, y1 = brief['protectedBox']
        layers[0]['path'].append([(x0+x1)//2, (y0+y1)//2])
    elif fault == 'premature_spill':
        curves['spill']['keys'] = deepcopy(curves['source']['keys'])
    elif fault == 'flat_motion':
        for layer in layers:
            layer['colors'] = [layer['colors'][0][:] for _ in layer['colors']]
    elif fault == 'off_grid_dip':
        # The clean source holds its level from age 1 to 5 seconds. Fade out
        # and back between the 5.5 and 7 s review samples, without a hard jump.
        keys = curves['source']['keys']
        keys[2:2] = [[1500, 1], [2500, .4], [3000, 1]]
    else:
        raise ValueError('unknown challenge')
    return source, world


def _digest(source, world):
    raw = json.dumps([source, world], sort_keys=True, allow_nan=False, separators=(',', ':'))
    return sha256(raw.encode()).hexdigest()


def _compact(metrics):
    result = dict(passed=metrics['passed'], failures=metrics['failures'])
    if 'error' in metrics:
        result.update(error=metrics['error'])
    else:
        result.update(samples_per_branch=metrics['history_samples'],
                      direction=metrics['motion']['direction'], moving_pixels=metrics['motion']['pixels'],
                      protected_pixels=metrics['protected_pixels'], visible_leaks=metrics['visible_protected_pixels'],
                      premature_spill_pixels=metrics['premature_spill_pixels'],
                      source_error=metrics['source']['shape_error'], spill_error=metrics['spill']['shape_error'])
    return result


def exercise(scene, brief, fault):
    code, expect = CONTROLS[fault]
    original = _digest(scene.spec, scene.world.spec)
    source, world = corrupt(scene.spec, scene.world.spec, brief, fault)
    history = judge.improve(source, world, scene, brief)
    kept = [h for h in history if h['kept']]
    best = kept[-1]
    result = judge._compile(best['source'], best['world'], scene)
    audit = judge.evaluate(result, brief, audit=True)
    before = history[0]['metrics']
    final = best['metrics']
    selected = _digest(best['source'], best['world'])
    detected = code in before['failures']
    veto = final['passed'] and not audit['passed']
    accepted = final['passed'] and audit['passed']
    recovered = detected and len(kept) > 1 and accepted
    abstained = not final['passed'] and len(kept) == 1
    checks = {
        'recover': recovered and selected == original,
        'abstain': detected and abstained and code in audit['failures'],
        'veto': before['passed'] and len(history) == 1 and veto and code in audit['failures'],
    }
    attempts = [dict(action=h['action'], kept=h['kept'], metrics=_compact(h['metrics']),
                     program_sha256=_digest(h['source'], h['world'])) for h in history[1:]]
    return dict(scene=brief['id'], fault=fault, expected=expect, diagnostic=code,
                injected_sha256=_digest(source, world), selected_sha256=selected,
                before=_compact(before), attempted=attempts, audit=_compact(audit),
                detected_in_review=detected, detected=detected or code in audit['failures'],
                recovered=recovered, original_restored=selected == original,
                abstained=abstained, audit_veto=veto, accepted=accepted,
                expectation_met=checks[expect])


def _baseline(root, slug, meta):
    if (meta['outcome'] != 'accepted' or not meta['first_pass'] or meta['retained'] or
            meta['method'] != 'direct' or meta['scene'] != slug):
        raise ValueError('expected an unmodified successful direct baseline for '+slug)
    folder = root / (slug+'-direct') / 'final' / (slug+'-direct')
    for key in ('plate', 'scene', 'world'):
        path = folder / (key + ('.png' if key == 'plate' else '.json'))
        if sha256(path.read_bytes()).hexdigest() != meta[key+'_sha256']:
            raise ValueError('direct baseline changed for '+slug)
    return trial.pixel_scene.load(folder)


def run(root, output):
    if (output.exists() or output.is_symlink() or output.suffix != '.json' or
            not output.parent.is_dir()):
        raise ValueError('choose a fresh JSON file in an existing directory')
    if output.resolve().is_relative_to(root.resolve()) and output.parent.resolve() != root.resolve():
        raise ValueError('keep control results outside the measured packs')
    comparison = root / 'comparison.json'
    rows = {r['scene']: r for r in trial.read(comparison)['runs'] if r['method'] == 'direct'}
    baselines, cases = [], []
    for slug in trial.by_id('layouts'):
        brief = trial.registration(slug, scoring=True)
        scene = _baseline(root, slug, rows[slug])
        audit = judge.evaluate(scene, brief, audit=True)
        if not audit['passed']:
            raise ValueError('clean baseline failed the current judge for '+slug)
        original = _digest(scene.spec, scene.world.spec)
        baselines.append(dict(scene=slug, program_sha256=original, audit=_compact(audit)))
        for fault in CONTROLS:
            cases.append(exercise(scene, brief, fault))
            if _digest(scene.spec, scene.world.spec) != original:
                raise ValueError('mutated baseline for '+slug)
    fields = ('detected_in_review', 'detected', 'recovered', 'original_restored', 'abstained',
              'audit_veto', 'accepted', 'expectation_met')
    summary = dict(controls=len(cases), **{field: sum(c[field] for c in cases) for field in fields})
    report = dict(schema='listening-room.lr-t07-challenge/v1',
                  comparison_sha256=sha256(comparison.read_bytes()).hexdigest(),
                  challenge_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                  judge_sha256=sha256(Path(judge.__file__).read_bytes()).hexdigest(),
                  baselines=baselines, summary=summary, cases=cases)
    # Publish only a complete report and never replace an existing file.
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        staged = Path(temp) / 'report'
        trial.write(staged, report)
        output.hardlink_to(staged)
    return summary


if __name__ == '__main__':
    cli = ArgumentParser(description=__doc__)
    cli.add_argument('run_dir', type=Path)
    cli.add_argument('output', type=Path)
    args = cli.parse_args()
    summary = run(args.run_dir, args.output)
    print(json.dumps(summary, indent=2))
    if summary['expectation_met'] != summary['controls']:
        raise SystemExit(1)
