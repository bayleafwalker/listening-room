"""Fit registered synthetic motion observations into a small v1 scene program.

The simulation produces RGB measurements on a fixed plate. No labels,
source masks, paths, palette addresses or generator coefficients enter fit().
The contract is deliberately narrower than arbitrary video. It assumes
stationary registration, a single dominant travelling pulse train in a
quiet loop, and one isolated additive light with a spatially separated
reflection. Off-grid motion is quantised to the renderer's integer clocks.
"""
from dataclasses import dataclass
from hashlib import sha256
from time import perf_counter

import numpy as np


@dataclass(frozen=True)
class Observations:
    """Sparse fixed-camera samples. Unrecorded pixels always equal the plate.

    'quiet' spans one loop without the light event. The second exposure
    samples the history at one local phase, so the travelling pulse cancels
    when measuring the transient. Both arrays use the same scrambled set
    of addresses, including unchanged pixels.
    """
    size: tuple
    xy: np.ndarray
    plate: np.ndarray
    quiet: np.ndarray
    elapsed_ms: np.ndarray
    history: np.ndarray

    def frame(self, rgb, index, *, survey=False):
        """Decode one RGB sample for visual comparison on the original plate."""
        x, y = self.xy.T
        if rgb.shape != (*self.size[::-1], 3) or not np.array_equal(rgb[y, x], self.plate):
            raise ValueError('observations do not match this plate')
        sample = rgb.copy()
        sample[y, x] = (self.history if survey else self.quiet)[index]
        return sample


def _inside(xy, bounds):
    x0, y0, x1, y1 = bounds
    x, y = xy.T
    return (x >= x0) & (x <= x1) & (y >= y0) & (y <= y1)


def _paths(brief):
    """Reference choreography, independent of the motion proposal methods."""
    if 'tracks' in brief:
        return brief['tracks']
    if brief['id'] == 'sadevuoro':
        # Stagger small showers over open air. Each column has a different
        # start so droplets disappear into the distance before repeating.
        rng = np.random.default_rng(413)
        x0, y0, x1, y1 = brief['material']
        lines = []
        for x in rng.choice(np.arange(x0, x1+1), 188, replace=False):
            height = int(rng.choice([24, 48, 72], p=[.55, .35, .1]))
            y = int(rng.integers(y0, y1-height+2))
            lines.append([x, y, x, y+height-1])
        return lines
    if brief['id'] == 'lasisyvyys':
        # The column meanders past the painted, larger bubble rims.
        paths = [(638, 494, 72), (631, 480, 120), (644, 412, 96), (626, 388, 72),
                 (638, 336, 120), (630, 305, 96), (645, 272, 48), (623, 228, 96),
                 (636, 207, 72), (641, 151, 96), (620, 143, 96), (630, 111, 48)]
        return [[x+i, y, x+i, y-height+1] for x, y, height in paths for i in range(2)]
    if brief['id'] == 'varjokuu':
        # Three illuminated rows stay in phase across the recessed landing strip.
        return [[14, y, 1045, y] for y in range(512, 515)]
    raise ValueError('supply reference tracks for this painting')


def simulate(rgb, brief):
    """Two exposures of an independent continuous travelling pulse simulation.

    The motion pass is 4 s at 24 Hz. The light survey is 16 s at 4 Hz
    with local motion frozen. The lamp and lower reflection have
    different onset times. All warm-light selections occur here. Sample
    the surroundings too, so both fitting and exclusion can be measured.
    """
    height, width, channels = rgb.shape
    if channels != 3 or rgb.dtype != np.uint8:
        raise ValueError('the reference requires an 8-bit RGB plate')
    rng = np.random.default_rng(20261224)
    camera = np.zeros((height, width), dtype=bool)
    tracks = []
    for x0, y0, x1, y1 in _paths(brief):
        if not (0 <= x0 < width and 0 <= x1 < width and 0 <= y0 < height and 0 <= y1 < height):
            raise ValueError('track outside the reference plate')
        length = max(abs(x1-x0), abs(y1-y0)) + 1
        x, y = np.linspace([x0, y0], [x1, y1], length).round().astype(int).T
        camera[y, x] = True
        tracks.append((x, y))
    for label in ('source', 'spill'):
        x0, y0, x1, y1 = brief[label]
        if not (0 <= x0 < x1 < width and 0 <= y0 < y1 < height):
            raise ValueError('invalid illumination region')
        camera[y0:y1+1, x0:x1+1] = True
    camera[::9, ::11] = True
    xy = np.argwhere(camera)[:, ::-1].copy()
    rng.shuffle(xy)
    x, y = xy.T
    plate = rgb[y, x]
    index = np.empty((height, width), dtype=np.int32)
    index[y, x] = np.arange(len(xy))
    quiet = np.repeat(plate[None, :, :], 96, axis=0)
    # A pulse travels at 24 pixels per second. Vary initial phase on
    # each streamline, with a continuous highlight rather than palette bins.
    ink = np.asarray(brief['color'], dtype=np.float32)
    sky = np.median(np.concatenate([rgb[ty, tx] for tx, ty in tracks]), axis=0)
    material = brief.get('id')
    focus = {'lasisyvyys': 12., 'varjokuu': 7., 'sadevuoro': 5.}.get(material, 5.)
    for line, (tx, ty) in enumerate(tracks):
        points = index[ty, tx]
        d = np.hypot(tx - tx[0], ty - ty[0])
        if material == 'varjokuu':
            start = 0.
        elif material != 'lasisyvyys' or line % 2 == 0:
            start = rng.random()
        wave = (d - np.arange(96)[:, None]) / 24 + start
        shine = (.5 + .5*np.cos(2*np.pi*wave)) ** focus
        target = sky + shine[:, :, None] * (ink-sky)
        quiet[:, points] = np.rint(.68*plate[points] + .32*target).clip(0, 255)
    elapsed = np.arange(0, 16001, 250)
    history = np.repeat(quiet[:1], len(elapsed), axis=0)
    red, _, blue = plate.astype(np.int16).T
    warm = (red >= 90) & (red-blue >= 35)
    for label, delay, strength in [('source', 0, 1.), ('spill', 500, .6)]:
        lit = warm & _inside(xy, brief[label])
        gain = np.asarray(brief['delta']) * strength
        for i, t in enumerate(elapsed-delay):
            level = np.clip(min((t-4000)/1000, (11000-t)/2000), 0, 1)
            if level:
                history[i, lit] = np.rint(history[i, lit] + level*gain).clip(0, 255)
    return Observations((width, height), xy, plate, quiet, elapsed, history)


def _travel(size, xy, phase):
    # Signed local phase gradient, independent of global clip alignment.
    grid = np.full(size[::-1], np.nan, dtype=np.float32)
    x, y = xy.T
    grid[y, x] = phase
    delta, pairs = [], []
    for axis in (1, 0):
        gradient = np.diff(grid, axis=axis)
        samples = gradient[np.isfinite(gradient)]
        pairs.append(len(samples))
        delta.append(round(float(np.sin(2*np.pi*samples).mean()), 5) if len(samples) else 0.)
    axis = int(np.argmax(np.abs(delta)*pairs))
    direction = [0, 0]
    direction[axis] = int(np.sign(delta[axis]))
    return dict(phase_gradient_xy=delta, adjacent_pairs_xy=pairs, direction_xy=direction)


def _cycle(clip):
    # Average power *after* taking the spectrum of each address. Averaging
    # intensities first would cancel opposite phases, hiding the whole wave.
    luminance = clip.quiet.mean(axis=2, dtype=np.float32)
    active = np.ptp(luminance, axis=0) >= 5
    if active.sum() < 8:
        raise ValueError('insufficient moving material for a travelling highlight')
    spectrum = np.fft.rfft(luminance[:, active], axis=0)
    power = (np.abs(spectrum[1:]) ** 2).mean(axis=1)
    cycles = int(np.argmax(power)) + 1
    if cycles * 4 > len(luminance) or power.max() < .32 * power.sum():
        raise ValueError('unresolved or incoherent motion in reference loop')
    phase = (-np.angle(spectrum[cycles]) / (2*np.pi)) % 1
    xy = clip.xy[active]
    # The scene player consumes palette entries in path position order
    # modulo the palette length. Quantile bins balance unequal populations.
    # Sorting by phase also preserves the sign of the propagation.
    bins = min(32, len(xy), len(luminance) // cycles)
    rank = np.lexsort((xy[:, 0], xy[:, 1], phase))
    slots = np.arange(len(rank))
    order = np.empty_like(rank)
    order[np.argsort(slots % bins, kind='stable')] = rank
    # The renderer uses (1-opacity)*plate + opacity*palette[phase].
    # Each pixel's time average sees the same pulse. Estimate the plate
    # coefficient from spatial covariance, then fit a shared RGB palette
    # against the *quantised* slots and offsets the player will consume.
    frames = clip.quiet[:, active][:, order]
    base = clip.plate[active][order].astype(float)
    centered = base - base.mean(axis=0)
    means = frames.mean(axis=0, dtype=np.float32)
    retain = np.sum(centered * (means - means.mean(axis=0))) / max(1., np.sum(centered**2))
    alpha = round(float(np.clip(1 - retain, .05, 1)), 4)
    offsets = np.arange(len(frames)) * cycles * bins // len(frames)
    addresses = (slots[None, :] - offsets[:, None]) % bins
    counts = np.bincount(addresses.ravel(), minlength=bins)
    colors = []
    error = 0.
    for c in range(3):
        background = (1-alpha) * base[:, c]
        observed = frames[:, :, c]
        weights = (observed - background) / alpha
        fitted = np.bincount(addresses.ravel(), weights.ravel(), minlength=bins) / counts
        colors.append(fitted.round().clip(0, 255).astype(int))
        pred = colors[-1][addresses] * alpha + background
        error += np.sum((observed - pred.round()) ** 2)
    layer = dict(kind='cycle', id='motion', path=xy[order].tolist(), opacity=alpha,
                 colors=np.stack(colors, axis=1).tolist(), cycles=cycles)
    stats = dict(cycles=cycles, phase_bins=bins, active_pixels=len(xy),
                 fundamental_energy=round(float(power.max()/power.sum()), 5),
                 rgb_rmse=round(float(np.sqrt(error / frames.size)), 3),
                 **_travel(clip.size, xy, phase))
    return layer, stats


def _simplify(times, levels, tolerance=.018):
    """Retain the worst prediction error until linear interpolation suffices."""
    keep = [0, len(times)-1]
    while True:
        error = np.abs(levels - np.interp(times, times[keep], levels[keep]))
        worst = int(np.argmax(error))
        if error[worst] <= tolerance:
            return [[int(times[i]), round(float(levels[i]), 4)] for i in keep]
        keep = sorted(keep + [worst])


def _region(clip, points):
    """Learn a bounding box and a small set of channel cuts from observed light."""
    xy = clip.xy[points]
    x0, y0 = xy.min(axis=0).tolist()
    x1, y1 = xy.max(axis=0).tolist()
    region = dict(area=[[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]])
    candidates = _inside(clip.xy, (x0, y0, x1, y1))
    red, green, blue = clip.plate.astype(np.int16).T
    features = dict(red=red, green=green, blue=blue, red_minus_green=red-green, red_minus_blue=red-blue)
    # Use the tightest intervals containing every lit pixel, greedily
    # removing the most observed false positives per cut.
    while candidates.sum() > len(points):
        best = None
        removed = 0
        for name, channel in features.items():
            low, high = int(channel[points].min()), int(channel[points].max())
            drop = candidates & ((channel < low) | (channel > high))
            if drop.sum() > removed:
                removed = int(drop.sum())
                best = (name, [low, high], drop)
        if best is None:
            raise ValueError('light footprint cannot be expressed as a v1 region')
        name, bounds, drop = best
        candidates[drop] = False
        region.setdefault('select', {})[name] = bounds
    return region


def _illumination(clip):
    # First visible change separates the direct light and its delayed
    # reflection. These measurements require clean stationary footage.
    base = clip.history[0].astype(np.int16)
    peak = clip.history.max(axis=0) - base
    lit = np.flatnonzero(peak.max(axis=1) >= 3)
    onset = np.argmax((clip.history[:, lit] != base[lit]).any(axis=2), axis=0)
    starts = np.unique(onset)
    if len(starts) != 2 or starts[0] == 0:
        raise ValueError('need two distinguishable light onsets')
    when = int(clip.elapsed_ms[starts[0]-1])
    colors, regions, keys, residuals = {}, {}, {}, {}
    for name, first in zip(('source', 'spill'), starts):
        points = lit[onset == first]
        regions[name] = _region(clip, points)
        # Regress the envelope on unsaturated pixel channels only. Estimate
        # peak gain a second time from all usable samples, including partial
        # exposures of channels that clip at maximum light.
        baseline = base[points]
        amplitude = peak[points]
        weight = np.where(baseline+amplitude < 255, amplitude, 0).astype(np.float32)
        total = np.sum(weight**2, dtype=float)
        if total <= 0:
            raise ValueError('no unclipped lighting samples')
        rgb = clip.history[:, points]
        shifts = rgb - baseline
        levels = np.einsum('tpc,pc->t', shifts, weight, dtype=float) / total
        levels = levels.clip(0, 1)
        if levels[-1] > .01:
            raise ValueError('the reference must contain the entire light pulse')
        usable = (rgb < 255) * levels.astype(np.float32)[:, None, None]
        gain = np.sum(usable * shifts, axis=(0, 1), dtype=float)
        count = np.sum(usable**2, axis=(0, 1), dtype=float)
        # If a channel clipped on every nonzero sample, only a lower bound
        # on its peak is identifiable.
        delta = np.divide(gain, count, out=amplitude.max(axis=0).astype(float), where=count > 0)
        colors[name] = delta.round().clip(0, 255).astype(int).tolist()
        end = int(np.flatnonzero(levels > .01)[-1]) + 2
        span = slice(first-1, end)
        curve = _simplify(clip.elapsed_ms[span] - when, levels[span])
        if curve[0][0] > 0:
            curve.insert(0, [0, 0.])
        keys[name] = curve
        predicted = np.interp(clip.elapsed_ms-when, *zip(*curve))
        error = 0.
        for level, frame in zip(predicted, rgb):
            rendered = np.rint(baseline + level*np.asarray(colors[name])).clip(0, 255)
            error += np.sum((frame-rendered)**2)
        residuals[name] = round(float(np.sqrt(error/rgb.size)), 3)
    return dict(regions=regions, at_ms=when, keys=keys, deltas=colors), residuals


def fit(observations):
    """Estimate a program solely from fixed-camera measurements."""
    layer, diagnostics = _cycle(observations)
    program, residuals = _illumination(observations)
    program['layers'] = [layer]
    digest = sha256()
    digest.update(np.asarray(observations.size, '<i4').tobytes())
    for array in (observations.xy, observations.plate, observations.quiet,
                  observations.elapsed_ms, observations.history):
        digest.update(np.asarray(array.shape, '<i4').tobytes())
        digest.update(array.tobytes())
    diagnostics.update(observations_sha256=digest.hexdigest(), sampled_pixels=len(observations.xy),
                       local_samples=len(observations.quiet), transient_samples=len(observations.history),
                       onset_ms=program['at_ms'], light_rgb_rmse=residuals)
    return program, diagnostics


def propose(rgb, brief):
    start = perf_counter()
    observations = simulate(rgb, brief)
    captured = perf_counter()
    program, diagnostics = fit(observations)
    diagnostics.update(simulation_ms=round((captured-start)*1000, 3),
                       fit_ms=round((perf_counter()-captured)*1000, 3))
    return program, diagnostics
