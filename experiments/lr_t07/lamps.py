"""Post-hoc Varjokuu lamp audit. Keep this separate from the frozen LR-T07 trial.

Compare rendered light around each painted bulb, independent of path ordering.
The thresholds are operational checks for this plate, not a human preference.
"""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import tempfile

import numpy as np

if __package__:
    from . import trial, judge
else:
    import trial
    import judge

import pixel_corrections
import pixel_scene

COUNT = 19
OPACITIES = (.48, .68, .84)
LIMITS = dict(east_fraction=.80, coherence=.85, min_prominence=10., max_prominence=36., score_gain=.10)


def register(scene, brief):
    """Locate the cyan glass in the indexed art, then mask out the white cores."""
    x0, y0, x1, y1 = brief['material']
    patch = scene.indices[y0:y1+1, x0:x1+1]
    r, g, b = scene.palette[patch].astype(np.int16).transpose(2, 0, 1)
    bright = (g >= 230) & (b >= 230)
    cyan = bright & (g-r >= 50)
    columns = np.flatnonzero(cyan.sum(axis=0) >= 3)
    groups = np.split(columns, np.flatnonzero(np.diff(columns) > 3)+1)
    if len(groups) != COUNT or any(len(xs) < 4 for xs in groups):
        raise ValueError('expected 19 distinct cyan lamps on the registered runway')
    yy, xx = np.ogrid[:patch.shape[0], :patch.shape[1]]
    bulbs = []
    for xs in groups:
        ys = np.where(cyan[:, xs])[0]
        cx = int((xs.min()+xs.max())//2)
        cy = int((ys.min()+ys.max())//2)
        halo = ((xx-cx)/16)**2 + ((yy-cy)/10)**2 <= 1
        halo &= ~(bright & (r >= 180))
        y, x = np.where(halo)
        bulbs.append(((x0+cx, y0+cy), (y0+y)*scene.width + x0+x))
    if any(b[0][0] - a[0][0] <= 32 for a, b in zip(bulbs, bulbs[1:])):
        raise ValueError('overlapping lamp regions')
    return bulbs


def score(traces):
    """Fold on the strongest common rendered frequency. Units are 8-bit luma.

    Ties and half-period jumps do not carry direction. A dark lamp contributes
    no valid pairs, but stays in the denominator. The circular concentration
    of neighbouring delays is independent of the chosen starting frame.
    """
    frames, n = traces.shape
    frequencies = [k for k in range(1, frames//4+1) if frames % k == 0]
    energy = abs(np.fft.rfft(traces, axis=0)[frequencies]).sum(axis=1)
    cycles = frequencies[int(energy.argmax())]
    period = frames//cycles
    folded = traces.reshape(cycles, period, n).mean(axis=0)
    peaks = folded.argmax(axis=0)
    prominence = folded.max(axis=0) - np.median(folded, axis=0)
    delays = np.diff(peaks) % period
    valid = (prominence[1:] > 1e-6) & (prominence[:-1] > 1e-6)
    east = valid & (delays > 0) & (2*delays < period)
    fraction = float(east.mean())
    coherence = float(abs((valid*np.exp(2j*np.pi*delays/period)).mean()))
    low, high = float(prominence.min()), float(prominence.max())
    # Reward the weakest lamp. Additional brightness above the target earns
    # no credit and an excessive pulse at even one lamp vetoes the result.
    quality = fraction * coherence * min(1., low/LIMITS['min_prominence'])
    failures = []
    for key, value in (('east_fraction', fraction), ('coherence', coherence), ('min_prominence', low)):
        if value < LIMITS[key]:
            failures.append(key)
    if high > LIMITS['max_prominence']:
        failures.append('max_prominence')
    return dict(passed=not failures, failures=failures, score=round(quality, 5), period_frames=period,
                peaks=peaks.tolist(), prominence=prominence.round(3).tolist(),
                min_prominence=round(low, 3), max_prominence=round(high, 3),
                east_pairs=int(east.sum()), pairs=n-1, east_fraction=round(fraction, 5),
                delays=delays.tolist(), coherence=round(coherence, 5))


def measure(scene, bulbs):
    """Read the entire rendered quiet loop, including unchanged halo pixels."""
    pixels = np.concatenate([at for _, at in bulbs])
    counts = np.array([len(at) for _, at in bulbs])
    offsets = np.cumsum(counts) - counts
    traces = np.empty((scene.frames, len(bulbs)))
    for tick in range(scene.frames):
        ms = (tick*1000 + scene.fps-1)//scene.fps
        rgba = np.frombuffer(scene.rgba_at(ms, branch='quiet'), np.uint8).reshape(-1, 4)
        luma = rgba[pixels, :3] @ [.2126, .7152, .0722]
        traces[tick] = np.add.reduceat(luma, offsets) / counts
    return score(traces)


def layers(scene, brief, bulbs):
    """Two v1 cycles with a softer outer edge. Six lamps share a 48-frame wave.

    Divide the same number of slots among the three or four lamps sharing a
    phase. Each side of a bulb carries an eight-frame sweep across the glass.
    """
    blocked = judge._box(scene, brief['protectedBox'])
    blocked |= scene.palette[scene.indices.ravel(), 1] >= 230
    for original in scene.spec['layers']:
        x, y = np.asarray(original['path']).T
        blocked[y*scene.width+x] = True
    rings = [[[] for _ in range(6)] for _ in range(2)]
    for phase in range(6):
        group = bulbs[phase::6]
        count = 96//len(group)
        for (cx, cy), at in group:
            y, x = np.divmod(at[~blocked[at]], scene.width)
            distance = ((x-cx)/16)**2 + ((y-cy)/10)**2
            for half in (x < cx, x > cx):
                ids = np.flatnonzero(half)
                if len(ids) < 2*count:
                    raise ValueError('insufficient unoccupied halo pixels')
                ids = ids[np.argsort(distance[ids], kind='stable')[:2*count]]
                for ring, selection in zip(rings, np.split(ids, 2)):
                    ordered = sorted(zip(x[selection], y[selection]))
                    sweeps = np.array(ordered).reshape(8, -1, 2).transpose(1, 0, 2)
                    ring[phase].extend(sweeps.tolist())

    # Centre the first crest on the middle of its eight-pixel sweep.
    d = (np.arange(48)-3.5+24) % 48 - 24
    pulse = np.cos(np.pi*np.clip(d/22, -.5, .5))**2
    result = []
    for name, ring in zip(('inner', 'outer'), rings):
        path = [xy for wave in zip(*ring) for row in wave for xy in row]
        x, y = np.asarray(path).T
        base = np.median(scene.palette[scene.indices[y, x]], axis=0)
        ramp = base + pulse[:, None]*(brief['color']-base)
        result.append(dict(id='runway-'+name, kind='cycle', cycles=2, path=path,
                           colors=ramp.round().astype(int).tolist()))
    return result


def improve(scene, brief, capture):
    bulbs = register(scene, brief)
    initial = measure(scene, bulbs)
    report = dict(centres=[list(c) for c, _ in bulbs], before=initial, after=initial,
                  attempts=[], retained=False, reason='already passes')
    source, world = scene.spec, scene.world.spec
    if initial['passed']:
        return source, report
    try:
        inner, outer = layers(scene, brief, bulbs)
    except ValueError as exc:
        report['reason'] = str(exc)
        return source, report
    for opacity in OPACITIES:
        attempt = dict(opacity=opacity, kept=False)
        report['attempts'].append(attempt)
        extra = [dict(inner, opacity=opacity), dict(outer, opacity=opacity/2)]
        proposal = dict(source, layers=source['layers']+extra)
        try:
            candidate = judge._compile(proposal, world, scene)
        except ValueError as exc:
            report['reason'] = str(exc)
            break
        capture.record(proposal, world, f'Add a local runway halo at {opacity:.0%} opacity')
        result = attempt['lamps'] = measure(candidate, bulbs)
        gain = result['score'] - initial['score']
        if result['passed'] and gain >= LIMITS['score_gain']:
            check = attempt['review'] = judge.evaluate(candidate, brief)
            if check['passed']:
                audit = attempt['audit'] = judge.evaluate(candidate, brief, audit=True)
                if audit['passed']:
                    attempt['kept'] = True
                    report.update(after=result, retained=True, reason='passed both technical and lamp checks')
                    return proposal, report
                report['reason'] = 'audit veto'
            else:
                report['reason'] = 'technical veto'
        else:
            report['reason'] = 'lamp check failed or gain too small'
        capture.record(source, world, 'Restore the original runway')
        # A failed technical check or overbright pulse ends the search. Never
        # tune on an audit result. Only insufficient visibility permits a retry.
        if 'review' in attempt or 'max_prominence' in result['failures'] or result['passed']:
            break
    return source, report


def process(root, output, method):
    key = 'varjokuu-'+method
    folder = root / key / 'final' / key
    plate = folder / 'plate.png'
    scene = pixel_scene.load(folder)
    original = pixel_corrections.read(root / key / 'review.json')
    if (plate.read_bytes() != (trial.HERE / 'plates' / 'varjokuu.png').read_bytes() or
            original['final'] != dict(source=scene.spec, world=scene.world.spec) or
            original['outcome'] != 'accepted' or original['method'] != method):
        raise ValueError('expected an accepted, unchanged Varjokuu final pack')
    brief = trial.registration('varjokuu', scoring=True)
    capture = pixel_corrections.Capture(scene.spec, scene.world.spec, method='lamp-critic',
                                        brief=brief['brief'], imported=True)
    source, report = improve(scene, brief, capture)
    _, final = trial.pack(output, source, scene.world.spec, plate)
    if not report['retained']:
        report['review'] = judge.evaluate(final, brief)
        report['audit'] = judge.evaluate(final, brief, audit=True)
    else:
        for name in ('review', 'audit'):
            report[name] = report['attempts'][-1][name]
    passed = all(report[name]['passed'] for name in ('after', 'review', 'audit'))
    outcome = 'accepted' if passed else 'rejected'
    record = output / (key+'.json')
    capture.write(output, scene, outcome=outcome, samples=trial.SAMPLES,
                  note='Automated post-hoc lamp check, '+report['reason']+'.').rename(record)
    verified = pixel_corrections.verify(record, scene)
    if verified['final'] != dict(source=final.spec, world=final.world.spec):
        raise ValueError('reopened pack differs from verified correction')
    report.update(method=method, outcome=outcome, record_sha256=verified['sha256'],
                  input_record_sha256=original['sha256'])
    return report


def run(root, output):
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError('choose a fresh output directory under an existing parent')
    if output.resolve().is_relative_to(root.resolve()):
        raise ValueError('keep the post-hoc audit outside the original run')
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / 'lamps'
        stage.mkdir(mode=0o700)
        rows = [process(root, stage, method) for method in trial.METHODS]
        summary = {r['method']: dict(outcome=r['outcome'], retained=r['retained'],
                                     attempts=len(r['attempts'])) for r in rows}
        trial.write(stage / 'report.json', dict(schema='listening-room.lr-t07-lamps/v1',
                    critic_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                    limits=LIMITS, summary=summary, runs=rows))
        if output.exists() or output.is_symlink():
            raise ValueError('destination already occupied')
        stage.rename(output)
    return summary


if __name__ == '__main__':
    cli = ArgumentParser(description=__doc__)
    cli.add_argument('run_dir', type=Path)
    cli.add_argument('output', type=Path)
    args = cli.parse_args()
    print(json.dumps(run(args.run_dir, args.output), indent=2))
