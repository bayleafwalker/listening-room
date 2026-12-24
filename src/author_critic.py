"""Measure an authored program on its real renderer and try bounded local edits.

All measurements use the registered plate. A technical pass is neither a
human preference nor permission to publish. The final audit is read-only.
"""
from copy import deepcopy

import numpy as np

import author_score
import pixel_corrections


def _rgb(frame, at):
    return np.frombuffer(frame, np.uint8).reshape(-1, 4)[at, :3]


def _ratio(n, d):
    return round(float(n) / float(d), 6) if d else 0.


def _inside(addresses, box, width):
    x0, y0, x1, y1 = box
    y, x = np.divmod(addresses, width)
    return (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)


def _path(layer, width):
    return np.asarray(layer['path']) @ [1, width]


def _clip(layer, keep):
    # Removing a single address shifts the phase of every subsequent pixel.
    # Preserve the old phase ordering while redistributing the remaining slots.
    phases = len(layer['colors'])
    chosen = sorted(np.flatnonzero(keep), key=lambda i: i % phases)
    slots = sorted(range(len(chosen)), key=lambda i: i % phases)
    path = [None] * len(chosen)
    for slot, i in zip(slots, chosen):
        path[slot] = layer['path'][i]
    layer['path'] = path


def _advance(samples, at, width, direction, cycles):
    """Signed phase difference between on-screen neighbours at the loop harmonic.

    A time shift cancels in the complex product. A constant colour has no vote.
    Never infer travel from the order of addresses in the proposal.
    """
    dx, dy = direction
    phase = np.exp(2j * np.pi * cycles * np.arange(len(samples)) / len(samples))
    response = np.einsum('t,tpc->pc', phase, samples - samples[0].astype(np.int16))
    target = at + dy * width + dx
    other = np.searchsorted(at, target).clip(0, len(at) - 1)
    pairs = (at[other] == target) & (target % width == at % width + dx)
    moving = np.abs(response).max(axis=1) > 1
    pairs &= moving & moving[other]
    cross = response[pairs].conj() * response[other[pairs]]
    return _ratio(cross.imag.sum(), np.abs(cross).sum()), int(pairs.sum())


def _incompatible(scene, brief):
    if list(brief['size']) != [scene.width, scene.height]:
        return 'Brief and painting dimensions differ'
    if (scene.fps, scene.frames) != (24, 96):
        return 'Authoring checks need a 96-frame loop at 24 fps'
    expected = {t['id']: 'ripple' if t['kind'] == 'ripple' else 'cycle' for t in brief['tracks']}
    kinds = {layer['id']: layer['kind'] for layer in scene.spec['layers']}
    if kinds.keys() != expected.keys():
        return 'Layer IDs differ from the brief: ' + ', '.join(sorted(expected.keys() ^ kinds.keys()))
    if kinds != expected:
        return 'Wrong layer type for ' + ', '.join(k for k in kinds if kinds[k] != expected[k])
    cue = brief['cue']
    world = scene.world
    if not cue or world is None:
        if bool(cue) != bool(world):
            return 'Brief and score disagree on whether a light cue is present'
        return None
    effects = world.spec['effects']
    names = {'source', 'spill'}
    if (set(world.branches) != {'active', 'quiet'} or world.default_branch != 'active'
            or world.duration_ms != cue['duration_ms'] or world.event_ids != {'cue'}
            or world.signal_names != names or set(world.spec['regions']) != names
            or any(v['op'] != 'curve' for v in world.spec['timeline']['signals'].values())
            or len(effects) != 2 or {e['region'] for e in effects} != names
            or any(e['op'] != 'add' for e in effects) or world.snow_gain is not None):
        return 'Expected one active cue, quiet alternative and two additive source and spill effects'


def _box(mask, box):
    left, top, right, bottom = box
    return mask[top:bottom+1, left:right+1]


def _windows(scene, track, protected):
    """Sample a neighbourhood of each registered lamp, including unchanged art."""
    centres = author_score.lamps(scene, track)
    left, top, right, bottom = track['box']
    xs = [x for x, _ in centres]
    spacing = min(np.diff(xs))
    rx = max(1, min(14, int(spacing * .28)))
    ry = max(1, min(9, int((bottom-top+1)*.45), round(rx*.75)))
    windows = []
    for x, y in centres:
        yy, xx = np.mgrid[max(top, y-ry):min(bottom, y+ry)+1,
                          max(left, x-rx):min(right, x+rx)+1]
        keep = ((xx-x)**2 / rx**2 + (yy-y)**2 / ry**2 <= 1) & ~protected[yy, xx]
        windows.append((yy[keep] * scene.width + xx[keep]).tolist())
    if track['kind'] == 'chase-left':
        windows.reverse()
    return windows


def _lamps(samples, cycles):
    # Phase relative to a neighbouring lamp is stable even if a crest crosses
    # the loop boundary. Missing lamps have no vote but stay in the denominator.
    wave = np.exp(2j * np.pi * cycles * np.arange(len(samples)) / len(samples))
    response = np.einsum('t,tl->l', wave, samples - samples[0])
    offset = np.angle(response[1:] * response[:-1].conj())
    prominence = samples.max(axis=0) - np.median(samples, axis=0)
    lit = (prominence > .1) & (abs(response) > .1)
    valid = lit[1:] & lit[:-1]
    forward = valid & (offset > .03) & (offset < np.pi - .03)
    backward = valid & (offset < -.03) & (offset > .03 - np.pi)
    return dict(prominence=prominence.round(3).tolist(), forward=round(float(forward.mean()), 4),
                backward=round(float(backward.mean()), 4),
                coherence=round(float(abs((valid*np.exp(1j*offset)).mean())), 4))


def _plan(scene, tracks, protected, audit):
    """Count every address, including invisible ones. Sample only visible paths.

    Later local layers write over the original plate at each address. Their
    animation cannot count towards a covered track's visibility or direction.
    """
    occupied = np.zeros_like(protected)
    stats, selections, bulbs = {}, {}, {}
    for layer in reversed(scene.spec['layers']):
        name = layer['id']
        track = tracks[name]
        mask = scene.mask(layer)
        total = int(mask.sum())
        outside = total - int(_box(mask, track['box']).sum())
        stats[name] = dict(addresses=total, outside=outside,
                           protected=int((mask & protected).sum()), hidden=int((mask & occupied).sum()))
        visible = mask & ~occupied
        occupied |= mask
        at = np.flatnonzero(visible)
        if len(at) > 8192:
            # Thin dense material deterministically but keep adjacent pairs
            # together. The audit shifts the sample within each stratum.
            stride = len(at)/4096
            points = at[((np.arange(4096)+(.75 if audit else .25))*stride).astype(int)]
            other = points + scene.width
            other = other[other < visible.size]
            at = np.union1d(points, other[visible.ravel()[other]])
        selections[name] = at
        if track['kind'].startswith('chase-'):
            windows = _windows(scene, track, protected)
            # If another layer alone lights a registered lamp, this track
            # cannot claim that success. A fully obscured lamp must fail.
            stats[name]['missing_lamps'] = [i+1 for i, group in enumerate(windows)
                                            if not group or not visible.ravel()[group].any()]
            # Measure the composite on review. At audit, hold neighbours
            # constant by counting only this track's visible contribution
            # with the same window area in the denominator. The omitted
            # steady background cancels in phase and peak-minus-median.
            counts = np.asarray(list(map(len, windows)))
            if audit:
                windows = [[p for p in group if visible.ravel()[p]] for group in windows]
            bulbs[name] = windows, counts
    return stats, selections, bulbs, occupied


def _render(scene, selections, bulbs):
    """Full composite each tick. Keep only the sparse material and lamp measurements."""
    points = np.concatenate(list(selections.values()))
    samples = np.empty((scene.frames, len(points), 3), dtype=np.uint8)
    traces, lamps = {}, {}
    for name, (windows, area) in bulbs.items():
        counts = np.asarray(list(map(len, windows)))
        traces[name] = np.zeros((scene.frames, len(windows)))
        indexes = np.array([p for group in windows for p in group], dtype=int)
        lit = counts > 0
        lamps[name] = indexes, lit, (counts.cumsum()-counts)[lit], area[lit]
    for tick in range(scene.frames):
        raw = scene.rgba(tick)
        samples[tick] = _rgb(raw, points)
        for name, (addresses, lit, starts, area) in lamps.items():
            rgb = _rgb(raw, addresses)
            luma = np.einsum('pc,c->p', rgb, [.2126, .7152, .0722])
            traces[name][tick, lit] = np.add.reduceat(luma, starts)/area
    return np.split(samples, np.cumsum([len(x) for x in selections.values()])[:-1], axis=1), traces


def _material(scene, track, layer, m, at, samples, traces):
    issues = m['issues'] = []
    if m['protected']:
        issues.append('protected pixels')
    if m['outside']:
        issues.append('outside guide')
    m['sampled'] = len(at)
    if not len(at):
        issues.append('fully covered')
        return
    levels = np.ptp(samples, axis=0).max(axis=1)
    moving = levels >= 5
    m['visible'] = int(moving.sum())
    m['contrast'] = round(float(np.percentile(levels, 95)), 2)
    if m['visible'] < min(8, len(at)) or m['contrast'] < 7:
        issues.append('faint motion')
    change = np.abs(samples.astype(np.int16) - np.roll(samples, 1, axis=0))
    steps = change.mean(axis=(1, 2))
    usual = np.percentile(steps[1:][steps[1:] > 0], 95) if steps[1:].any() else 0
    m['seam_ratio'] = _ratio(steps[0], max(usual, 1))
    m['jump'] = round(float(np.percentile(change.max(axis=2), 99, axis=1).max()), 2)
    if m['seam_ratio'] > 2:
        issues.append('loop seam')
    if m['jump'] > 100:
        issues.append('abrupt flash')
    kind = track['kind']
    if kind.startswith('chase-'):
        lights = m['lamps'] = _lamps(traces, layer['cycles'])
        if m['missing_lamps']:
            issues.append('missing lamps')
        if min(lights['prominence']) < 6:
            issues.append('faint lamps')
        if max(lights['prominence']) > 64:
            issues.append('harsh lamps')
        if lights['forward'] < .75 or lights['coherence'] < .60:
            issues.append('lamp order')
    elif kind != 'ripple':
        direction = [0, -1 if kind in ('bubbles', 'embers') else 1]
        score, pairs = _advance(samples, at, scene.width, direction, layer['cycles'])
        m.update(advance=score, pairs=pairs)
        if pairs < 2 or score <= .02:
            issues.append('reversed travel' if score < -.02 else 'unclear travel')
        height = track['box'][3] - track['box'][1] + 1
        rows = (at[moving] // scene.width) - track['box'][1]
        rows = rows[(rows >= 0) & (rows < height)]
        m['span'] = len(np.unique(rows * 8 // height)) / 8
        if len(at) < 8 or m['span'] < .25:
            issues.append('short travel')


def _cue(scene, cue, protected, occupied, audit):
    world = scene.world
    start, lag, rise, hold, fade = (cue[k + '_ms'] for k in ('at', 'lag', 'rise', 'hold', 'fade'))
    event = world.spec['timeline']['events'][0]
    effects = {e['region']: e for e in world.spec['effects']}
    issues = []
    if event['at_ms'] != start or event.get('branches') != ['active']:
        issues.append('cue onset or branch')
    age_end = rise + hold + fade
    times = {0, start - 1, start + lag//2, world.duration_ms - 1}
    knots = set()
    stats = dict(issues=issues)
    selected = {}
    for name, effect in effects.items():
        at = world._masks[name]
        collision = int(occupied.ravel()[at].sum())
        occupied.ravel()[at] = True
        onset = start + (lag if name == 'spill' else 0)
        times.update([onset, onset + rise, onset + rise + hold, onset + age_end])
        if audit:
            # Audit off-grid instants and both sides of any extra key. A
            # short excursion between normal observations must veto approval.
            times.update([onset + rise * 3//7, onset + rise + hold * 5//9,
                          onset + rise + hold + fade * 4//7])
            for t, _ in world.spec['timeline']['signals'][name].get('keys', []):
                knots.update([t + event['at_ms'], t + event['at_ms'] - 1])
        delta = cue['delta'] if name == 'source' else [round(c*.6) for c in cue['delta']]
        if effect['signal'] != name or effect['neutral'] != 0 or effect['delta'] != delta:
            issues.append(name+' binding')
        outside = int((~_inside(at, cue[name], scene.width)).sum())
        blocked = int(protected.ravel()[at].sum())
        if outside:
            issues.append(name+' outside guide')
        if blocked:
            issues.append(name+' protected pixels')
        free = _box(protected, cue[name])
        available = free.size - int(free.sum())
        coverage = _ratio(len(at) - outside, available)
        if coverage < .05 or len(at) < min(available, 4):
            issues.append(name+' tiny light')
        stats[name] = dict(addresses=len(at), outside=outside, protected=blocked, onset=onset,
                           coverage=coverage, overlap=collision,
                           delta=delta, gain=0., level_error=0., rgb_error=0)
        # Compare actual pixels with clipping accounted for at each instant.
        step = max(1, len(at)//4096)
        selected[name] = at[(step//2 if audit else 0)::step]
    moments = [t for t in sorted(times | knots) if 0 <= t < world.duration_ms]
    stats['measurements'] = len(moments)
    stats['rendered'] = len(times)
    quiet_errors = 0
    for ms in moments:
        active = world.at(ms, 'active')
        quiet = world.at(ms, 'quiet')
        # Signal interpolation is piecewise linear. The audit checks every
        # knot analytically, but does not render hundreds of redundant frames.
        for name in effects:
            record = stats[name]
            age = ms - record['onset']
            level = max(0., min(age/rise, 1., (age_end-age)/fade))
            record['level_error'] = max(record['level_error'], abs(active.values[name]-level), quiet.values[name])
        if ms not in times:
            continue
        actual = scene.rgba_at(ms, branch='active')
        quiet = scene.rgba_at(ms, branch='quiet')
        quiet_errors += int(quiet != scene.rgba(scene.frame_at(ms)))
        for name, at in selected.items():
            record = stats[name]
            age = ms - record['onset']
            level = max(0., min(age/rise, 1., (age_end-age)/fade))
            prior = _rgb(quiet, at).astype(np.int16)
            expected = np.rint(prior + level*np.asarray(record['delta'])).clip(0, 255)
            rendered = _rgb(actual, at)
            record['rgb_error'] = max(record['rgb_error'], int(np.abs(rendered-expected).max()))
            record['gain'] = max(record['gain'], round(float((rendered-prior).max(axis=1).mean()), 3))
    if quiet_errors:
        issues.append('quiet branch changes')
    for name in effects:
        record = stats[name]
        record['level_error'] = round(float(record['level_error']), 5)
        if record['level_error'] > .02 or record['rgb_error'] > 3:
            issues.append(name+' timing or gain')
        if record['gain'] < 4:
            issues.append(name+' indistinct light')
    return stats


def evaluate(engine, brief, *, audit=False):
    """Check a compiled scene against a normalized brief. No proposal method is needed."""
    mismatch = _incompatible(engine, brief)
    if mismatch:
        return dict(passed=False, failures=[mismatch], metrics={})
    tracks = {t['id']: t for t in brief['tracks']}
    layers = {l['id']: l for l in engine.spec['layers']}
    protected = np.zeros_like(engine.indices, dtype=bool)
    for box in brief['protect']:
        _box(protected, box)[:] = True
    stats, selections, bulbs, occupied = _plan(engine, tracks, protected, audit)
    samples, traces = _render(engine, selections, bulbs)
    failures = []
    for (name, at), pixels in zip(selections.items(), samples):
        _material(engine, tracks[name], layers[name], stats[name], at, pixels, traces.get(name))
        failures.extend(name + ': ' + issue for issue in stats[name]['issues'])
    metrics = dict(tracks=stats, ticks=engine.frames)
    if brief['cue']:
        light = _cue(engine, brief['cue'], protected, occupied, audit)
        metrics['cue'] = light
        failures.extend(light['issues'])
    metrics['protected_pixels'] = int((occupied & protected).sum())
    if engine.rgba(0) != engine.rgba(engine.frames) or engine.rgba(-1) != engine.rgba(engine.frames-1):
        failures.append('Loop does not repeat')
    return dict(passed=not failures, failures=failures, metrics=metrics)


def _trim(region, box, protect, size):
    """Cut out forbidden addresses. Keep hand-drawn polygons and colour selectors."""
    left, top, right, bottom = box
    width, height = size
    exclusions = list(protect)
    if left:
        exclusions.append([0, 0, left-1, height-1])
    if top:
        exclusions.append([0, 0, width-1, top-1])
    if right < width-1:
        exclusions.append([right+1, 0, width-1, height-1])
    if bottom < height-1:
        exclusions.append([0, bottom+1, width-1, height-1])
    for l, t, r, b in exclusions:
        poly = [[l, t], [r, t], [r, b], [l, b]]
        if poly not in region.setdefault('exclude', []):
            region['exclude'].append(poly)


def _motion_edit(layer, track, stat, brief):
    issues = stat['issues']
    actions = []
    if stat['outside'] or stat['protected']:
        if 'path' in layer:
            points = _path(layer, brief['size'][0])
            keep = _inside(points, track['box'], brief['size'][0])
            for box in brief['protect']:
                keep &= ~_inside(points, box, brief['size'][0])
            if keep.sum() >= 2:
                _clip(layer, keep)
                actions.append('clip path')
        elif layer['kind'] == 'ripple':
            _trim(layer, track['box'], brief['protect'], brief['size'])
            actions.append('clip ripple')
    if 'reversed travel' in issues or stat.get('lamps', {}).get('backward', 0) >= .75:
        if 'path' in layer:
            layer['path'].reverse()
            actions.append('reverse path')
        elif 'strokes' in layer:
            stop = max(stroke[-1][0] for stroke in layer['strokes'])
            for stroke in layer['strokes']:
                stroke.reverse()
                for point in stroke:
                    point[0] = stop-point[0]
            actions.append('reverse strokes')
    if 'faint motion' in issues or 'faint lamps' in issues:
        if layer['kind'] == 'cycle' and len(set(map(tuple, layer['colors']))) == 1:
            return actions  # no temporal information to recover
        factor = 2.
    elif 'abrupt flash' in issues or 'harsh lamps' in issues:
        peak = max(stat.get('lamps', {}).get('prominence', [0]))
        factor = min(90 / max(1, stat['jump']), 48 / max(1, peak))
    else:
        return actions
    if layer['kind'] == 'cycle':
        alpha = layer.get('opacity', 1.)
        adjusted = min(1., round(max(.12 if factor > 1 else 0., factor*alpha), 5))
        if adjusted != alpha:
            layer['opacity'] = adjusted
            actions.append('adjust opacity')
    else:
        layer['delta'] = [min(255, round(v*factor)) for v in layer['delta']]
        actions.append('adjust contrast')
    return actions


def _propose(source, world, metrics, brief):
    drawing, spec = deepcopy((source, world))
    actions = []
    tracks = {t['id']: t for t in brief['tracks']}
    for layer in drawing['layers']:
        name = layer['id']
        stat = metrics['tracks'][name]
        if stat['issues']:
            actions.extend(_motion_edit(layer, tracks[name], stat, brief))
    if spec and metrics['cue']['issues']:
        expected = author_score.world(brief)
        timeline = spec['timeline']
        issues = metrics['cue']['issues']
        if 'cue onset or branch' in issues:
            timeline['events'] = expected['timeline']['events']
            actions.append('restore cue')
        for effect in spec['effects']:
            name = effect['region']
            m = metrics['cue'][name]
            if m['outside'] or m['protected']:
                _trim(spec['regions'][name], brief['cue'][name], brief['protect'], brief['size'])
                actions.append('clip light')
            if name+' binding' in issues:
                effect.update(signal=name, neutral=0, delta=m['delta'])
                actions.append('restore light')
            if m['level_error'] > .02:
                timeline['signals'][name] = expected['timeline']['signals'][name]
                actions.append('retime light')
    return drawing, spec, ', '.join(dict.fromkeys(actions))[:128]


def _progress(old, new):
    # A new violation always vetoes a revision. Allow incremental exposure
    # changes when the same weak track still needs another step.
    before, after = set(old['failures']), set(new['failures'])
    if (not new['metrics'] or
            new['metrics']['protected_pixels'] > old['metrics']['protected_pixels']):
        return False
    if after != before:
        return after < before
    gains = []
    for name, previous in old['metrics']['tracks'].items():
        current = new['metrics']['tracks'][name]
        for issue in previous['issues']:
            if issue == 'faint motion':
                gains.append(current['contrast'] - previous['contrast'])
            if issue == 'faint lamps':
                gains.append(min(current['lamps']['prominence']) - min(previous['lamps']['prominence']))
    return bool(gains) and min(gains) >= 0 and max(gains) > 0


def improve(source, world, engine, brief, *, max_passes=3):
    """Keep immutable snapshots only on improvement. Never feed an audit back to search."""
    if type(max_passes) is not int or not 0 <= max_passes <= 3:
        raise ValueError('Choose an integer repair budget from 0 to 3')
    revisions, attempts = [], []
    first = current = evaluate(engine, brief)
    for _ in range(max_passes):
        if current['passed'] or not current['metrics']:
            break
        drawing, spec, action = _propose(source, world, current['metrics'], brief)
        if drawing == source and spec == world:
            break
        try:
            candidate = pixel_corrections._compile(dict(source=drawing, world=spec), engine)
            checked = evaluate(candidate, brief)
            kept = _progress(current, checked)
        except ValueError as exc:
            checked = dict(passed=False, failures=[str(exc)], metrics={})
            kept = False
        attempts.append(dict(action=action, kept=kept, result=checked))
        if not kept:
            break
        source, world, engine, current = drawing, spec, candidate, checked
        revisions.append((source, world, action))
    audit = evaluate(engine, brief, audit=True)
    return revisions, dict(passed=current['passed'] and audit['passed'], first=first,
                           final=current, audit=audit, attempts=attempts)
