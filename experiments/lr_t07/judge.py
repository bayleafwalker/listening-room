"""Offline LR-T07 checks on the actual indexed renderer, with bounded local repairs.

The judge receives geometry and timing from the brief. It sees neither the
proposal method nor any reference video. A pass means the measured constraints
were met on this plate. A separate observer still needs to judge the result.
"""
from copy import deepcopy

import numpy as np

import pixel_documents
import pixel_scene
import pixel_world


def _words(raw):
    return np.frombuffer(raw, '<u4')


def _rgb(words):
    return words.view(np.uint8).reshape(-1, 4)[:, :3]


def _ratio(n, d):
    return round(float(n) / float(d), 6) if d else 0.


def _direction(samples, at, shape, direction, cycles):
    """Signed phase advance between neighbours in the requested direction.

    Use the first temporal harmonic of each output channel. The dot product
    of neighbouring coefficients cancels the choice of first frame. Constant
    colours, including the underlying plate, have no vote. Never infer travel
    from the order the author happened to store the path in.
    """
    if len(samples) < 3 or len(at) < 2:
        return 0., 0
    h, w = shape
    dx, dy = direction
    if (abs(dx), abs(dy)) not in ((1, 0), (0, 1)):
        raise ValueError('the benchmark requires an axis-aligned unit vector')
    phase = np.exp(2j * np.pi * np.arange(len(samples)) * cycles / len(samples))
    response = np.einsum('t,tpc->pc', phase, samples - samples[0].astype(np.int16))
    # Index the sparse sampled pixels without wrapping horizontally at an edge.
    grid = np.full((h, w), -1, np.int32)
    grid.ravel()[at] = np.arange(len(at))
    y, x = np.divmod(at, w)
    along = np.where((x + dx >= 0) & (x + dx < w) & (y + dy >= 0) & (y + dy < h))[0]
    target = grid[y[along] + dy, x[along] + dx]
    valid = target >= 0
    a, b = response[along[valid]], response[target[valid]]
    cross = a.conj() * b
    return _ratio(cross.imag.sum(), np.abs(cross).sum()), int(valid.sum())


def _rebalance(path, keep, phases):
    """Clip paths while retaining their phase as closely as v1 permits.

    Removing a single address shifts every subsequent palette lookup. Instead
    sort the retained addresses by their old phase and redistribute across
    the available phase slots, just like the editor's ribbon rasteriser.
    """
    kept = [i for i, ok in enumerate(keep) if ok]
    kept.sort(key=lambda i: i % phases)
    slots = sorted(range(len(kept)), key=lambda i: i % phases)
    result = [None] * len(kept)
    for i, slot in zip(kept, slots):
        result[slot] = path[i]
    return result


def _loop(scene):
    """Render one complete loop once. Cache only the sparse path colours."""
    if scene.frames > 96:
        raise ValueError('unsupported benchmark clock')
    paths = []
    for layer in scene.spec['layers']:
        if layer['kind'] != 'cycle':
            raise ValueError('the LR-T07 protocol requires cycle paths')
        paths.append(np.asarray(layer['path']) @ [1, scene.width])
    at = np.unique(np.concatenate(paths))
    if len(at) > 100_000:
        raise ValueError('too many track pixels for the sparse judge')
    samples = np.empty((scene.frames, len(at), 3), dtype=np.uint8)
    for tick in range(scene.frames):
        samples[tick] = _rgb(_words(scene.rgba(tick)))[at]
    return at, samples, paths


def _motion(scene, direction, loop=None):
    """Every sample is a complete composite, including any overlapping layers."""
    points, samples, paths = loop if loop is not None else _loop(scene)
    amplitudes = np.ptp(samples, axis=0).max(axis=-1)
    active = np.zeros_like(scene.base, dtype=bool)
    active[points[amplitudes >= 5]] = True
    tracks = []
    for layer, at in zip(scene.spec['layers'], paths):
        visible = at[active[at]]
        sampled = samples[:, np.searchsorted(points, visible)]
        score, pairs = _direction(sampled, visible, scene.indices.shape, direction, layer['cycles'])
        amplitude = amplitudes[np.searchsorted(points, at)]
        tracks.append(dict(id=layer['id'], direction=score, pairs=pairs, visible=len(visible),
                           amplitude_p95=round(float(np.percentile(amplitude, 95)), 2)))
    return active, tracks


def _seam(loop):
    """Compare the real last→first step with every interior palette transition.

    Held frames have zero cost. Exclude them from the interior reference to
    avoid inflating the ratio.
    """
    _, samples, _ = loop
    costs = []
    jumps = []
    for i, current in enumerate(samples):
        change = abs(current.astype(np.int16) - samples[i-1])
        costs.append(float(change.mean()))
        jumps.append(float(np.percentile(change.max(axis=1), 99)))
    jump = costs[0]
    typical = float(np.percentile([c for c in costs[1:] if c] or [0.], 95))
    return dict(seam_rgb_mae=round(jump, 4), interior_p95=round(typical, 4),
                seam_ratio=_ratio(jump, max(1., typical)), jump_p99=round(max(jumps), 3))


def _box(scene, box):
    x0, y0, x1, y1 = box
    if not (0 <= x0 <= x1 < scene.width and 0 <= y0 <= y1 < scene.height):
        raise ValueError('invalid registered rectangle')
    mask = np.zeros_like(scene.indices, dtype=bool)
    mask[y0:y1+1, x0:x1+1] = True
    return mask.ravel()


def _targets(scene, brief):
    r, _, b = scene.palette.astype(np.int16).T
    warm = ((r >= 90) & (r - b >= 35))[scene.indices.ravel()]
    return {name: _box(scene, brief[name]) & warm for name in ('source', 'spill')}


def _overlap(painted, target):
    matched = np.count_nonzero(target & painted)
    return dict(pixels=int(painted.sum()), target=int(target.sum()), matched=int(matched),
                precision=_ratio(matched, painted.sum()), recall=_ratio(matched, target.sum()))


def _envelope(ms, name):
    """The brief calls for a 1 s attack, 4 s hold, 2 s fade and a 500 ms echo."""
    age = ms - (4000 if name == 'source' else 4500)
    return max(0., min(age/1000, 1., (7000-age)/2000))


def _key_jumps(scene, names):
    """Measure adjacent frame discontinuities on both sides of curve corners.

    On the linear attack, hold and decay, the largest one-frame change can
    already be sampled at a segment boundary. Include the history seam.
    """
    timeline = scene.world.spec['timeline']
    starts = {event['id']: event['at_ms'] for event in timeline['events']}
    ticks = {0}
    for curve in timeline['signals'].values():
        if curve['op'] == 'curve':
            for age, _ in curve['keys']:
                ms = starts[curve['event']] + age
                tick = (ms*scene.fps + 999)//1000
                ticks.update((tick, tick+1))
    if len(ticks) > 96:
        raise ValueError('too many key transitions for this benchmark')
    jumps = dict.fromkeys(names, 0.)
    for tick in sorted(ticks):
        a = _rgb(_words(scene.rgba_at(((tick-1)*1000+scene.fps-1)//scene.fps, branch='active')))
        b = _rgb(_words(scene.rgba_at((tick*1000+scene.fps-1)//scene.fps, branch='active')))
        for name in names:
            at = scene.world._masks[name]
            changes = abs(b[at].astype(np.int16) - a[at]).max(axis=1)
            jumps[name] = max(jumps[name], round(float(np.percentile(changes, 99)), 3))
    return jumps


def _event(scene, brief, audit, failures, protected):
    world = scene.world
    targets = _targets(scene, brief)
    names = ('source', 'spill')
    effects = {e['region']: e for e in world.spec['effects']}
    if (len(world.spec['effects']) != 2 or set(effects) != set(names) or
            any(e['op'] != 'add' for e in effects.values())):
        raise ValueError('expected one additive emitter and one additive spill')
    if set(world.branches) != {'active', 'quiet'}:
        raise ValueError('expected active and quiet histories')
    events = world.spec['timeline']['events']
    if (len(events) != 1 or events[0]['id'] != 'cue' or events[0]['at_ms'] != 4000 or
            events[0].get('branches') != ['active']):
        failures.append('cue')
    if world.duration_ms != 16000 or scene.frames != 96 or scene.fps != 24:
        failures.append('clock')
    times = [0, 3999, 4000, 4500, 5000, 5500, 7000, 9000, 9500, 10000, 11000, 11500, 12000, 15999]
    if audit:
        times.extend([1517, 4127, 4479, 4637, 5213, 6599, 8873, 9719, 10583, 11237, 13531])
    allowed, scope, deltas = {}, {}, {}
    samples = {name: [] for name in names}
    gain_errors = {}
    report = {}
    addressed = np.zeros_like(protected)
    for name in names:
        allowed[name] = np.zeros_like(protected)
        allowed[name][world._masks[name]] = True
        addressed |= allowed[name]
        scope[name] = np.flatnonzero(allowed[name] & targets[name])
        deltas[name] = np.array(effects[name]['delta'])
        if effects[name]['signal'] != name or effects[name]['neutral'] != 0:
            failures.append(name+'_binding')

    quiet_errors = reunion_errors = delay_errors = 0
    peak = np.zeros_like(protected)
    exposed = np.zeros_like(protected)
    for ms in sorted(times):
        active = _words(scene.rgba_at(ms, branch='active'))
        quiet = _words(scene.rgba_at(ms, branch='quiet'))
        local = _words(scene.rgba(scene.frame_at(ms)))
        exposed |= (active != scene.base) | (quiet != scene.base)
        quiet_errors += int(np.any(quiet != local))
        difference = active != quiet
        if ms <= 4000 or ms >= 11500:
            reunion_errors += int(difference.any())
        if 4000 < ms <= 4500:
            delay_errors += int(np.count_nonzero(difference & allowed['spill']))
        if ms == 7000:
            peak = difference
        for name in names:
            at = scope[name]
            if not len(at):
                continue
            before = _rgb(quiet)[at].astype(np.int16)
            observed = _rgb(active)[at] - before
            # A bright source can already be clipped on one or two channels.
            # Compare the realised change with the available channel headroom.
            level = _envelope(ms, name)
            maximum = np.minimum(deltas[name], 255 - before)
            expected = np.rint(before + deltas[name]*level).clip(0, 255) - before
            error = _ratio(abs(observed - expected).sum(), max(1, abs(maximum).sum()))
            gain = float(observed.max(axis=1).mean())
            samples[name].append((ms, error, gain))
            if ms == 7000:
                ideal = np.asarray(brief['delta']) * (1 if name == 'source' else .6)
                realised = np.rint(before + ideal).clip(0, 255) - before
                gain_errors[name] = round(float(abs(observed - realised).mean()), 4)
    if quiet_errors:
        failures.append('quiet')
    if reunion_errors:
        failures.append('prefix_or_reunion')
    if delay_errors:
        failures.append('spill_early')
    report.update(quiet_errors=quiet_errors, reunion_errors=reunion_errors,
                  premature_spill_pixels=delay_errors, history_samples=len(times))

    jumps = _key_jumps(scene, names)
    for name in names:
        result = _overlap(peak & allowed[name], targets[name])
        if result['precision'] < .70:
            failures.append(name+'_precision')
        if result['recall'] < .50:
            failures.append(name+'_recall')
        result['gain'] = round(next((g for t, _, g in samples[name] if t == 7000), 0.), 3)
        result['gain_rgb_mae'] = gain_errors.get(name)
        result['jump_p99'] = jumps[name]
        result['shape_error'] = max((err for _, err, _ in samples[name]), default=1.)
        if result['gain'] < 4:
            failures.append(name+'_gain')
        if result['shape_error'] > .18:
            failures.append(name+'_envelope')
        if result['jump_p99'] > 90:
            failures.append(name+'_flash')
        report[name] = result
    return report, addressed, exposed


def evaluate(scene, brief, audit=False):
    """Measure a compiled candidate. The repair loop never requests audit samples."""
    if scene.world is None:
        raise ValueError('missing world')
    failures = []
    loop = _loop(scene)
    active, tracks = _motion(scene, brief['direction'], loop)
    seam = _seam(loop)
    protected = _box(scene, brief['protectedBox'])
    material = _box(scene, brief['material'])
    motion = _overlap(active, material)
    # A sparse travelling light should traverse its corridor, not fill its area.
    axis = 0 if brief['direction'][0] else 1
    lo = brief['material'][axis]
    length = brief['material'][axis+2] - lo + 1
    coordinate = np.divmod(np.flatnonzero(active & material), scene.width)[1-axis]
    bands = min(16, length)
    motion['span_recall'] = _ratio(len(np.unique((coordinate-lo)*bands//length)), bands)
    motion['tracks'] = tracks
    motion['direction'] = min(track['direction'] for track in tracks)
    if motion['matched'] < 24:
        failures.append('motion_activity')
    if motion['precision'] < .90:
        failures.append('motion_precision')
    if motion['span_recall'] < .50:
        failures.append('motion_span')
    if any(t['pairs'] < 8 or t['direction'] <= .05 for t in tracks):
        failures.append('motion_direction')
    if seam['seam_ratio'] > 2:
        failures.append('seam')
    if seam['jump_p99'] > 90:
        failures.append('flash')
    events, addressed, exposed = _event(scene, brief, audit, failures, protected)
    for layer in scene.spec['layers']:
        x, y = np.asarray(layer['path']).T
        addressed[y*scene.width + x] = True
    # Conservatively disallow even a currently invisible write to protected art.
    protected_count = int((addressed & protected).sum())
    if protected_count or np.any(exposed & protected):
        failures.append('protected')
    if (scene.rgba(0) != scene.rgba(scene.frames) or
            any(scene.rgba_at(ms, branch=branch) != scene.rgba_at(ms - 16000, branch=branch)
                for ms in (0, 6839) for branch in ('quiet', 'active'))):
        failures.append('wrap')
    return dict(passed=not failures, failures=failures, audit=audit, motion=motion,
                protected_pixels=protected_count, visible_protected_pixels=int((exposed & protected).sum()),
                **events, **seam)


def _retime(keys, expected_start):
    """Shift the existing ramp to its specified onset. Keep the artist's shape."""
    positive = next((i for i, (_, level) in enumerate(keys) if level > 0), None)
    if positive is None:
        return keys
    start = max(0, positive - 1)
    shift = expected_start - keys[start][0]
    shifted = [[t+shift, v] for t, v in keys[start:]]
    if shifted[0][0] > 0:
        shifted.insert(0, [0, 0])
    return shifted if shifted[-1][0] <= 12000 else keys


def _repair_region(scene, name, region, brief, report, protected):
    """Use a warm filter, bounded translation/scale, or a protected cut-out.

    Only adjust existing geometry. The judge cannot draw a missing region.
    """
    before = deepcopy(region)
    failures = report['failures']
    if name+'_precision' in failures or name+'_recall' in failures:
        # The warm-material hint is also available to each proposal method.
        warm = dict(red=[90, 255], red_minus_blue=[35, 255])
        region['select'] = warm
        try:
            mask = scene.mask(dict(region, id=name)).ravel()
        except ValueError:
            mask = None
        if mask is not None:
            target = _targets(scene, brief)[name]
            stats = _overlap(mask, target)
        if mask is not None and stats['matched'] and (stats['precision'] < .70 or stats['recall'] < .50):
            # Keep the outline and move only part of the measured centre error.
            # Do not replace it with an annotation or grow through an occluder.
            cells = np.flatnonzero(mask)
            y, x = np.divmod(cells, scene.width)
            ty, tx = np.divmod(np.flatnonzero(target), scene.width)
            centre = np.array([x.mean(), y.mean()])
            limit = np.maximum(1., np.array([np.ptp(x), np.ptp(y)]) * .25)
            shift = np.clip(np.array([tx.mean(), ty.mean()]) - centre, -limit, limit)
            scale = .87 if stats['precision'] < .70 else 1.15
            for i, polygon in enumerate(region['area']):
                points = (np.array(polygon) - centre)*scale + centre + shift
                bounds = np.array([scene.width - 1, scene.height - 1])
                region['area'][i] = np.clip(points.round(), 0, bounds).astype(int).tolist()
    try:
        if np.any(scene.mask(dict(region, id=name)).ravel() & protected):
            x0, y0, x1, y1 = brief['protectedBox']
            region.setdefault('exclude', []).append([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
            scene.mask(dict(region, id=name))
    except ValueError:
        # An empty region cannot compile. Leave it for an artist to relocate.
        region.clear()
        region.update(before)
    return before != region


def _propose(source, world, scene, brief, metrics):
    source, world = deepcopy(source), deepcopy(world)
    errors = set(metrics['failures'])
    protected = _box(scene, brief['protectedBox'])
    allowed = _box(scene, brief['material']) & ~protected
    actions = []
    for layer, track in zip(source['layers'], metrics['motion']['tracks']):
        if 'path' not in layer:
            continue
        path = layer['path']
        x, y = np.asarray(path).T
        positions = y*scene.width + x
        keep = (allowed if 'motion_precision' in errors else ~protected)[positions]
        if not keep.all() and keep.sum() >= 2:
            path = layer['path'] = _rebalance(path, keep, len(layer['colors']))
            actions.append('clip motion')
        if track['direction'] < -.05:
            path.reverse()
            actions.append('reverse motion')
        if track['amplitude_p95'] < 5 and layer.get('opacity', 1.) < 1:
            layer['opacity'] = min(1., max(.18, layer['opacity'] * 2))
            actions.append('raise opacity')
        elif 'flash' in errors:
            layer['opacity'] = round(layer.get('opacity', 1.) * 80/metrics['jump_p99'], 5)
            actions.append('soften pulse')
    timeline = world['timeline']
    if 'cue' in errors:
        for event in timeline['events']:
            if event['id'] == 'cue':
                event.update(at_ms=4000, branches=['active'])
                actions.append('restore event membership and onset')

    for effect in world['effects']:
        name = effect['region']
        if _repair_region(scene, name, world['regions'][name], brief, metrics, protected):
            actions.append('adjust '+name+' mask')
        if name+'_binding' in errors and name in timeline['signals']:
            effect.update(signal=name, neutral=0)
            actions.append('relink '+name)
        if name+'_gain' in errors:
            gain = 1 if name == 'source' else .6
            effect['delta'] = [round(gain*v) for v in brief['delta']]
            actions.append('restore '+name+' gain')
        curve = timeline['signals'].get(name, {})
        if curve.get('op') == 'curve' and (name+'_envelope' in errors or
                                           (name == 'spill' and 'spill_early' in errors)):
            curve['idle'] = 0
            curve['keys'] = _retime(curve['keys'], 500 if name == 'spill' else 0)
            actions.append('retime '+name)
    return source, world, ', '.join(dict.fromkeys(actions))


def _compile(source, world, plate):
    scene = pixel_scene.Scene(pixel_documents.compile_spec(source), plate.indices, plate.palette)
    pixel_world.encode(world)
    scene.world = pixel_world.World(world, scene)
    return scene


def _loss(metrics):
    # Break ties if failure sets are identical. A new violation always vetoes
    # a candidate, even if its other scores would substantially improve.
    return (metrics['protected_pixels'] + metrics['premature_spill_pixels'] +
            sum((1 - metrics[name]['precision']) + (1 - metrics[name]['recall'])
                + metrics[name]['shape_error'] for name in ('source', 'spill'))
            + 1 - metrics['motion']['precision'] + 1 - metrics['motion']['span_recall']
            + max(0, .05 - metrics['motion']['direction']))


def improve(source, world, engine, brief, max_passes=3):
    """Record all attempts. Only a strictly better candidate can become current.

    The caller supplies an already compilable proposal. Unsolved defects and a
    stalled search return a failed verdict for human review, never a silent pass.
    """
    if type(max_passes) is not int or not 0 <= max_passes <= 8:
        raise ValueError('repair budget must be an integer from 0 to 8')
    source, world = deepcopy(source), deepcopy(world)
    scene = _compile(source, world, engine)
    metrics = evaluate(scene, brief)
    history = [dict(source=source, world=world, metrics=metrics, action='proposal', kept=True)]
    for _ in range(max_passes):
        if metrics['passed']:
            break
        drawing, spec, action = _propose(source, world, scene, brief, metrics)
        if source == drawing and world == spec:
            break
        try:
            revised = _compile(drawing, spec, engine)
            checked = evaluate(revised, brief)
        except ValueError as error:
            checked = dict(passed=False, failures=['invalid'], error=str(error))
            history.append(dict(source=drawing, world=spec, metrics=checked, action=action, kept=False))
            break
        previous, candidate = set(metrics['failures']), set(checked['failures'])
        kept = candidate < previous or (candidate == previous and _loss(checked) < _loss(metrics))
        history.append(dict(source=drawing, world=spec, metrics=checked, action=action, kept=kept))
        if not kept:
            break
        source, world, scene, metrics = drawing, spec, revised, checked
    return history
