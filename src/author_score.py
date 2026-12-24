"""Turn registered material guides or a fixed-camera loop into editable v1 layers.

The reference camera supplies local motion only. The optional light history
comes from the same brief for either method. Nothing here changes the plate.
"""
from hashlib import sha256
from pathlib import Path
import zlib

import numpy as np
from PIL import Image

import pixel_world

FRAMES = 96
MAX_POINTS = 8000  # per layer, at most eight tracks in a validated brief


def _rectangle(box):
    l, t, r, b = box
    return [[l, t], [r, t], [r, b], [l, b]]


def _region(box, protect):
    region = dict(area=[_rectangle(box)])
    if protect:
        region['exclude'] = [_rectangle(b) for b in protect]
    return region


def _materials(engine, cue, regions):
    """Where the registered plate supports it, light matching painted hues only."""
    warm = cue['delta'][0]-cue['delta'][2]
    if abs(warm) < 12:
        return
    sign = 1 if warm > 0 else -1
    chroma = sign * (engine.palette[:, 0].astype(np.int16)-engine.palette[:, 2])
    for name, region in regions.items():
        area = engine.mask(dict(region, id=name))
        values = chroma[engine.indices[area]]
        matching = values[values >= 18]
        if len(matching) >= .1*len(values):
            lower = int(min(60, np.percentile(matching, 15)))
            limits = [lower, 255] if sign > 0 else [-255, -lower]
            region['select'] = {'red_minus_blue': limits}


def world(brief, engine=None):
    """Compile the two branches with a single event and a delayed second response."""
    cue = brief['cue']
    if cue is None:
        return None
    when, lag = cue['at_ms'], cue['lag_ms']
    peak = cue['rise_ms']
    fade = peak + cue['hold_ms']
    end = fade + cue['fade_ms']
    keys = [[0, 0], [peak, 1], [fade, 1], [end, 0]]
    signals = {
        'source': dict(op='curve', event='cue', idle=0, keys=keys),
        'spill': dict(op='curve', event='cue', idle=0,
                      keys=[[0, 0]] + [[age+lag, level] for age, level in keys]),
    }
    timeline = dict(duration_ms=cue['duration_ms'], branches=dict(active='Cue', quiet='Quiet'),
                    default_branch='active', axes=dict(daylight=.5, season=.5, weather=.5),
                    events=[dict(id='cue', at_ms=when, branches=['active'])], signals=signals)
    markers = {0: 'At rest', when: 'Cue', when+peak: 'Source peak',
               when+lag: 'Reflected light', when+lag+peak: 'Reflection peak',
               when+lag+end: 'Quiet again'}
    regions = {name: _region(cue[name], brief['protect']) for name in signals}
    if engine is not None:
        _materials(engine, cue, regions)
    effects = [dict(op='add', region=name, signal=name, neutral=0,
                    delta=[round(gain*v) for v in cue['delta']])
               for name, gain in [('source', 1), ('spill', .6)]]
    return dict(schema=pixel_world.SCHEMA, size=list(brief['size']), timeline=timeline,
                markers=[dict(at_ms=k, title=v) for k, v in sorted(markers.items())],
                regions=regions, effects=effects)


def _slice(box):
    x, y, r, b = box
    return slice(y, b+1), slice(x, r+1)


def lamps(engine, track):
    """Snap a horizontal chase to distinct bright components, else use a regular strip."""
    x0, y0, x1, y1 = track['box']
    count = track['count']
    # Measure highlights in palette space first so a large box costs one byte per pixel.
    light = engine.palette.max(axis=1).astype(np.uint8)[engine.indices[_slice(track['box'])]]
    step = (x1+1-x0)/count
    peak = int(light.max())
    floor = float(np.median(light))
    for fraction in (.97, .88, .70):
        if peak - floor < 12:
            break
        bright = light >= floor + (peak-floor)*fraction
        columns = np.flatnonzero(bright.any(axis=0))
        breaks = np.flatnonzero(np.diff(columns) > max(1, min(4, step//16))) + 1
        if len(breaks) != count-1:
            continue
        centres = []
        for xs in np.split(columns, breaks):
            ys = np.nonzero(bright[:, xs])[0]
            centres.append((x0+int((xs[0]+xs[-1])//2), y0+int((ys.min()+ys.max())//2)))
        if all(x-xp >= 5 for (xp, _), (x, _) in zip(centres, centres[1:])):
            return centres
    return [(x0+int((i+.5)*step), (y0+y1)//2) for i in range(count)]


def _chase(engine, track):
    """Sweep across each lens. About six consecutive lamps share one wave."""
    centres = lamps(engine, track)
    left, top, right, bottom = track['box']
    waves = max(1, round(len(centres)/6))
    sign = 1 if track['kind'] == 'chase-right' else -1
    # Ordered coverage feathers the rim without another layer or a blur pass.
    bayer = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]])
    points = []
    for i, (x, y) in enumerate(centres):
        gap = min(abs(x-u) for u, _ in centres if x != u)
        rx = min(16, int(gap*.44))
        ry = min(10, (bottom-top)//2, rx)
        yy, xx = np.mgrid[max(y-ry, top):min(y+ry, bottom)+1,
                          max(x-rx, left):min(x+rx, right)+1]
        radius = ((xx-x)/rx)**2 + ((yy-y)/ry)**2
        coverage = 1.24 - 1.35*np.sqrt(radius)
        keep = np.flatnonzero(coverage > (bayer[(yy-y) % 4, (xx-x) % 4]+.5)/16)
        if len(keep) > MAX_POINTS//len(centres):
            keep = keep[np.argsort(radius.ravel()[keep], kind='stable')[:MAX_POINTS//len(centres)]]
        xp, yp = xx.ravel()[keep], yy.ravel()[keep]
        phase = sign * (i + .4*(xp-x)/rx)*waves/len(centres)
        points.append(np.column_stack((xp, yp, phase)))
    return np.concatenate(points)


def _streams(track, seed, bins):
    """Stratify lanes independently of other layer order, with curved rising paths."""
    kind = track['kind']
    x0, y0, x1, y1 = track['box']
    w, h = x1-x0+1, y1-y0+1
    rng = np.random.default_rng(seed ^ zlib.crc32(track['id'].encode('ascii')))
    thickness = {'flow': 3, 'bubbles': 3, 'rain': 1, 'embers': 1}[kind]
    count = min(track['count'], w//(thickness+1), MAX_POINTS//(thickness*min(48, h)))
    limit = min(h, MAX_POINTS//(thickness*count))
    rising = kind in ('bubbles', 'embers')
    lanes = []
    for i in range(count):
        lo, hi = x0+w*i//count, x0+w*(i+1)//count
        length = limit if kind in ('flow', 'bubbles') else int(rng.integers(max(12, limit//3), limit+1))
        start = int(rng.integers(0, h-length+1))
        along = np.arange(length)
        y = y1-start-along if rising else y0+start+along
        centre = int(rng.integers(lo, hi-thickness+1))
        shift = rng.random()
        if rising:
            sway = min(4, (hi-lo-thickness)/2)
            centre = np.rint((lo+hi-thickness)/2+sway*np.sin(2*np.pi*(along/89+shift)))
        x = np.broadcast_to(centre, y.shape)
        for j in range(thickness):
            # A rounded crest on the centre column of each rising bubble.
            offset = abs(j-1) if kind == 'bubbles' else 0
            phase = shift + (along+offset)/bins
            lanes.append(np.column_stack((x+j, y, phase)))
    return np.concatenate(lanes)


def _order(phase, bins):
    """Map real-valued arrival phases into the v1 position-mod-palette encoding."""
    rank = np.argsort(phase % 1, kind='stable')
    slots = np.argsort(np.arange(len(phase)) % bins, kind='stable')
    result = np.empty_like(rank)
    result[slots] = rank
    return result


def _layout(engine, track, protected, protect, seed):
    kind = track['kind']
    name, cycles, opacity = track['id'], track['cycles'], track['opacity']
    if kind == 'ripple':
        if protected[_slice(track['box'])].all():
            raise ValueError(f'{name} lies entirely under protection')
        delta = [round(c*opacity) for c in track['color']]
        return dict(id=name, kind='ripple', cycles=cycles, delta=delta,
                    **_region(track['box'], protect))
    bins = FRAMES//cycles
    if kind.startswith('chase-'):
        points = _chase(engine, track)
        # Keep the painted lens visible even at the trough of a chase.
        opacity *= .44
    else:
        bins = min(bins, track['box'][3]-track['box'][1]+1)
        points = _streams(track, seed, bins)
    x, y = points[:, :2].astype(int).T
    keep = ~protected[y, x]
    if keep.sum() < 2:
        raise ValueError(f'{name} has no usable path outside protection')
    bins = min(bins, int(keep.sum()))
    path = points[keep, :2].astype(int)[_order(points[keep, 2], bins)]
    sample = engine.palette[engine.indices[y[keep], x[keep]]]
    ground = np.percentile(sample, 10 if kind.startswith('chase-') else 50, axis=0)
    # A softly eased head and trailing edge, with the trough near the painted ground.
    u = (np.arange(bins)/bins+.5) % 1 - .5
    width = {'rain': .19, 'bubbles': .11, 'flow': .39, 'embers': .24}.get(kind, .34)
    if kind in ('rain', 'embers'):
        width = np.where(u <= 0, width*1.35, width*.6)
    weight = .5 + .5*np.cos(np.pi*np.clip(u/np.maximum(width, 2/bins), -1, 1))
    colors = ground + weight[:, None]*(track['color']-ground)
    return dict(id=name, kind='cycle', path=path.tolist(), cycles=cycles,
                colors=colors.round().astype(int).tolist(), opacity=opacity)


def _frames(folder, size):
    """Use one unambiguous lexical order. Never follow links out of the selected folder."""
    root = Path(folder)
    if root.is_symlink() or not root.is_dir():
        raise ValueError('choose a regular folder of reference frames')
    files = []
    for path in root.iterdir():
        if path.suffix.lower() == '.png':
            if len(files) >= FRAMES or path.is_symlink() or not path.is_file():
                raise ValueError(f'expected exactly {FRAMES} regular PNG files')
            files.append(path)
    if len(files) != FRAMES:
        raise ValueError(f'expected exactly {FRAMES} regular PNG files')
    for path in sorted(files):
        if path.is_symlink() or not path.is_file():
            raise ValueError('expected a regular reference file')
        if path.stat().st_size > 48*1024*1024:
            raise ValueError('reference frame exceeds 48 MiB')
        with Image.open(path, formats=['PNG']) as frame:
            if (frame.format != 'PNG' or frame.is_animated or frame.size != size or
                    frame.mode not in ('P', 'RGB', 'RGBA') or 'transparency' in frame.info or
                    (frame.mode == 'RGBA' and frame.getextrema()[3] != (255, 255))):
                raise ValueError(f'{path.name} must be a single opaque PNG matching the plate')
            yield np.asarray(frame.convert('RGB'))


def _fit(track, xy, plate, frames):
    """Estimate speed and phase from observed pixels, then fit the actual discrete palette."""
    name = track['id']
    # Select the strongest colour channel. A red/blue transition can have constant luma.
    channel = int(frames.var(axis=0).sum(axis=0).argmax())
    spectrum = np.fft.rfft(frames[:, :, channel], axis=0)
    power = (np.abs(spectrum[1:])**2).sum(axis=1)
    cycles = int(np.argmax(power)) + 1
    if cycles*4 > FRAMES or power.max() < .08*power.sum():
        raise ValueError(f'{name} has no resolved travelling period')
    phase = -np.angle(spectrum[cycles])/(2*np.pi)
    bins = min(len(xy), FRAMES//cycles)
    order = _order(phase, bins)
    base = plate[order].astype(float)
    frames = frames[:, order]
    # The unchanging plate contribution is shared by all ticks. Estimate
    # its coefficient from spatial covariance, excluding the mean colour.
    centered = base - base.mean(axis=0)
    retain = (centered * frames.mean(axis=0)).sum()/max(1., (centered**2).sum())
    alpha = round(float(np.clip(1-retain, .05, 1)), 4)
    offsets = np.arange(FRAMES)*cycles*bins//FRAMES
    slot = (np.arange(len(xy))[None, :] - offsets[:, None]) % bins
    counts = np.bincount(slot.ravel(), minlength=bins)
    colors, error = [], 0.
    for c in range(3):
        background = (1-alpha)*base[:, c]
        observed = frames[:, :, c]
        total = np.bincount(slot.ravel(), (observed-background).ravel(), minlength=bins)
        palette = (total/(alpha*counts)).round().clip(0, 255).astype(int)
        colors.append(palette)
        predicted = np.rint(background + alpha*palette[slot])
        error += np.sum((observed-predicted)**2)
    layer = dict(id=name, kind='cycle', path=xy[order].tolist(), opacity=alpha,
                 colors=np.stack(colors, axis=1).tolist(), cycles=cycles)
    stats = dict(cycles=cycles, pixels=len(xy), bins=bins,
                 fundamental_energy=round(float(power.max()/power.sum()), 5),
                 rgb_rmse=round(float(np.sqrt(error/frames.size)), 3))
    return layer, stats


def _reference(engine, tracks, protected, folder):
    """Two passes bound peak memory to a few frames plus sparse samples.

    First verify registration against static witnesses and locate changing
    pixels. Then read just those addresses, verifying the same frames again.
    """
    cycles = [track for track in tracks if track['kind'] != 'ripple']
    if not cycles:
        raise ValueError('reference fitting needs at least one travelling track')
    controls = np.ones_like(protected)
    for track in tracks:
        controls[_slice(track['box'])] = False
    controls |= protected
    witness = np.flatnonzero(controls)
    if len(witness) < 8:
        raise ValueError('leave at least eight static pixels outside the tracks for registration')
    witness = witness[np.linspace(0, len(witness)-1, min(len(witness), 8192), dtype=int)]
    base = engine.palette[engine.indices.ravel()[witness]].astype(np.int16)
    size = (engine.width, engine.height)
    low = np.full((*protected.shape, 3), 255, np.uint8)
    high = np.zeros_like(low)
    digest = sha256()
    for i, frame in enumerate(_frames(folder, size)):
        sample = frame.reshape(-1, 3)[witness].astype(np.int16)
        if i == 0:
            anchor = sample
        if (np.mean(np.max(np.abs(sample-base), axis=1) > 12) > .02 or
                np.mean(np.max(np.abs(sample-anchor), axis=1) > 5) > .005):
            raise ValueError(f'reference registration failed on static pixels at frame {i}')
        np.minimum(low, frame, out=low)
        np.maximum(high, frame, out=high)
        digest.update(frame)
    spread = (high-low).max(axis=2)
    del high, low
    spread[protected] = 0
    points = {}
    for track in cycles:
        name, box = track['id'], track['box']
        active = spread[_slice(box)] >= 5
        count = np.count_nonzero(active)
        if count < 8:
            raise ValueError(f'{name} needs at least eight changing reference pixels')
        if count > MAX_POINTS:
            raise ValueError(f'{name} exceeds {MAX_POINTS} changing pixels, tighten its guide')
        yy, xx = np.where(active)
        points[name] = np.column_stack((box[0]+xx, box[1]+yy))
    xy = np.concatenate(list(points.values()))
    observations = np.empty((FRAMES, len(xy), 3), np.uint8)
    repeat = sha256()
    for i, frame in enumerate(_frames(folder, size)):
        repeat.update(frame)
        observations[i] = frame[xy[:, 1], xy[:, 0]]
    if digest.digest() != repeat.digest():
        raise ValueError('reference changed while fitting')
    fitted, stats, cursor = {}, {}, 0
    for track in cycles:
        name = track['id']
        xy = points[name]
        base = engine.palette[engine.indices[xy[:, 1], xy[:, 0]]]
        fitted[name], stats[name] = _fit(track, xy, base, observations[:, cursor:cursor+len(xy)])
        cursor += len(xy)
    return fitted, dict(rgb_sha256=digest.hexdigest(), frames=FRAMES,
                        static_samples=len(witness), fitted=stats)


def propose(source, engine, brief, *, reference=None):
    """Replace the local score and history from a validated, normalised brief."""
    if list(brief['size']) != [engine.width, engine.height] or source['size'] != list(brief['size']):
        raise ValueError('the drawing and brief must match the plate')
    protected = np.zeros((engine.height, engine.width), bool)
    for box in brief['protect']:
        protected[_slice(box)] = True
    tracks = brief['tracks']
    fitted, diagnostics = {}, {}
    if reference is not None:
        fitted, diagnostics = _reference(engine, tracks, protected, reference)
    layers = []
    diagnostics['layers'] = {}
    for track in tracks:
        layer = fitted.get(track['id'])
        if layer is None:
            layer = _layout(engine, track, protected, brief['protect'], source['seed'])
        layers.append(layer)
        if layer['kind'] == 'ripple':
            pixels = int((~protected[_slice(track['box'])]).sum())
        else:
            pixels = len(layer['path'])
        diagnostics['layers'][track['id']] = dict(kind=layer['kind'], cycles=layer['cycles'], pixels=pixels)
    drawing = dict(source, fps=24, frames=FRAMES, motion=brief['intent'], signals={}, layers=layers)
    return drawing, world(brief, engine), diagnostics
