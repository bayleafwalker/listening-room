"""Compile a fixed indexed painting and a score of pixel changes into random-access frames.

No player state, clock reads, GUI or network. A timestamp selects an integral tick.
Only the changing pixels need a program. Each ripple pixel stores *one* address
into an animated palette shared by many strokes. No frame cache or video decoder.
"""
import math
from pathlib import Path
import zlib

import numpy as np
from PIL import Image, ImageDraw

import pixel_catalogue
import pixel_world
import scene_artwork

# A little-endian word lets us scatter a whole colour with one array assignment.
WORD = np.dtype('<u4')


def _packed(rgb):
    rgba = np.empty((*rgb.shape[:-1], 4), dtype=np.uint8)
    rgba[..., :3] = np.rint(rgb).clip(0, 255)
    rgba[..., 3] = 255
    return rgba.view(WORD)[..., 0]


def _region(spec, indices, palette):
    h, w = indices.shape
    if spec.get('kind') == 'cycle':
        mask = np.zeros((h, w), dtype=bool)
        x, y = np.array(spec['path']).T
        mask[y, x] = True
        return mask
    canvas = Image.new('1', (w, h), int('area' not in spec))
    pen = ImageDraw.Draw(canvas)
    for field, fill in [('area', 1), ('exclude', 0)]:
        for points in spec.get(field, []):
            pen.polygon(list(map(tuple, points)), fill=fill)
    mask = np.asarray(canvas)
    if spec.get('select'):
        r, g, b = palette.T
        channels = {'red': r, 'green': g, 'blue': b, 'red_minus_green': r-g, 'red_minus_blue': r-b}
        accepted = np.ones(len(r), dtype=bool)
        for channel, (low, high) in spec['select'].items():
            accepted &= (channels[channel] >= low) & (channels[channel] <= high)
        mask = mask & accepted[indices]
    if not mask.any():
        raise ValueError(spec['id'] + ' selects no pixels')
    return mask


def _signal(spec, frames):
    # The endpoints are identical. Cubic easing leaves each key at zero speed.
    x, y = np.array(spec['keys']).T
    t = np.arange(frames) * spec['cycles'] % frames / frames
    i = np.searchsorted(x, t, side='right') - 1
    u = (t - x[i]) / (x[i+1] - x[i])
    return y[i] + (y[i+1] - y[i]) * u*u*(3 - 2*u)


def _cycle(layer, scene, rng):
    frames = scene.frames
    x, y = np.array(layer['path']).T
    at = y * scene.width + x
    colors = np.array(layer['colors'])
    alpha = layer.get('opacity', 1)
    original = scene.palette[scene.indices[y, x]]
    positions = np.arange(len(at))

    def apply(out, tick):
        offset = tick * layer['cycles'] * len(colors) // frames
        out[at] = _packed(original * (1-alpha) + colors[(positions-offset) % len(colors)] * alpha)
    return apply


def _light(layer, scene, rng):
    at = np.flatnonzero(scene.mask(layer))
    indices = scene.indices.ravel()[at]
    original = scene.palette
    pulse = scene.signals[layer['signal']]
    dim = np.array(layer['dim'])

    def apply(out, tick):
        fraction = (1-pulse[tick])*layer['strength']
        palette = _packed(original * (1-fraction) + dim * fraction)
        out[at] = palette[indices]
    return apply


def _ripple(layer, scene, rng):
    # Horizontal runs have a coherent phase, with two sets of shorter
    # crossing waves. A phase bucket and base index address a virtual palette.
    at = np.flatnonzero(scene.mask(layer))
    y, x = np.divmod(at, scene.width)
    row = rng.random(scene.height)
    offset = rng.integers(0, 17, scene.height)
    groups = (scene.width + 33) // 17
    band = rng.random((scene.height, groups))
    d = band[y, (x + offset[y]) // 17]
    phase = y*.062 + x*.0067 + np.sin(x*.028+y*.08)*.1 + d*.18 + row[y]*.14
    buckets = 128
    p = (np.floor(phase*buckets).astype(np.int32) % buckets)
    speed = np.floor((x/140 + y/15 + d*.2) % 4).astype(np.int32)
    address = (p + buckets*speed)*256 + scene.indices.ravel()[at]
    a = np.arange(buckets*4)
    phases = a % buckets / buckets
    cycles = layer['cycles'] + a // buckets
    # Store only 64 possible shades per colour. Larger plates use the same table.
    levels = (np.linspace(-1, 1, 64)[:, None, None] * np.array(layer['delta'])) + scene.palette
    static = _packed(levels)
    signal = scene.signals.get(layer.get('signal'))
    frames = scene.frames

    def apply(out, tick):
        u = tick / frames
        weight = (.64 * np.sin(math.tau*(phases-u*cycles)) +
                  .36 * np.cos(math.tau*(phases*3+u*(cycles+5))))
        shade = np.rint((weight+1)*31.5).astype(np.intp)
        table = static
        if signal is not None:
            v = signal[tick]
            table = _packed(levels*v + np.array(layer['dim'])*(1-v))
        out[at] = table[shade].ravel()[address]
    return apply


def _snow(layer, scene, rng):
    # Plan a family of finite paths once. Repeating the normalized phase
    # avoids integrating elapsed time or storing a dense particle movie.
    count = layer['count']
    mask = scene.mask(layer).ravel() if any(k in layer for k in pixel_catalogue.REGION) else None
    origins = rng.random((2, count))
    start, bend = rng.random((2, count))
    amplitude = layer['opacity'] * rng.uniform(.56, 1, count)
    fall = layer['fall'] * rng.uniform(.78, 1.22, count)
    drift = layer['drift'] * rng.uniform(.54, 1.46, count)
    shape = [(0, 0, 1), (0, -1, .67), (1, 0, .82), (1, -1, .52),
             (0, 1, .61), (-1, 0, .62), (1, 1, .22)]
    dx, dy, gain = np.array(shape[:(1, 2, 4, 7)[layer['size']-1]]).T
    ink = np.array(layer['color'])
    w, h = scene.width, scene.height
    frames = scene.frames

    def apply(out, tick, intensity=1):
        u = tick / frames
        p = (u*layer['cycles'] + start) % 1
        wind = .32*np.sin(math.tau*(p*3+bend)) + .2*np.sin(math.tau*u*2)
        x = origins[0]*w + drift*p + wind*layer['size']*4
        y = origins[1]*h + fall*p
        # Wrap by axis, with fade-in/out hiding both ends of each path.
        columns = np.rint(x[:, None] + dx).astype(np.int32) % w
        rows = np.rint(y[:, None] + dy).astype(np.int32) % h
        at = (rows*w + columns).ravel()
        strength = amplitude * np.minimum(1, np.minimum(p, 1-p)*12)
        alpha = (strength[:, None]*intensity*gain).reshape(-1, 1)
        if mask is not None:
            keep = mask[at]
            at, alpha = at[keep], alpha[keep]
        pixels = out[at].view(np.uint8).reshape(-1, 4)[:, :3]
        out[at] = _packed(pixels*(1-alpha) + ink*alpha)
        return at  # Actual flake locations, used only by the pixel inspector.
    return apply


_COMPILE = {'cycle': _cycle, 'light': _light, 'ripple': _ripple, 'snow': _snow}


class Scene:
    def __init__(self, spec, indices, palette, *, previous=None):
        """Compile a validated score. An edit can share the previous immutable plate and unchanged programs."""
        self.spec = spec
        self.width, self.height = spec['size']
        self.fps, self.frames = spec['fps'], spec['frames']
        self.indices, self.palette = indices, palette
        if indices.shape != (self.height, self.width):
            raise ValueError('The drawing and the plate must have the same size')
        self.world = None
        self.artwork = None
        reuse = {}
        if previous is not None and previous.indices is indices and previous.palette is palette:
            self.base = previous.base
            self.world = previous.world
            if previous.artwork is not None:
                self.artwork = previous.artwork.rebind(self)
            if self.frames == previous.frames and spec['seed'] == previous.spec['seed']:
                for layer, program in zip(previous.spec['layers'], previous.layers):
                    link = layer.get('signal')
                    if not link or spec['signals'].get(link) == previous.spec['signals'][link]:
                        reuse[layer['id']] = (layer, program)
        else:
            self.base = _packed(palette)[indices.ravel()]
        self.signals = {name: _signal(data, self.frames) for name, data in spec['signals'].items()}
        self.layers = []
        for layer in spec['layers']:
            old = reuse.get(layer['id'])
            if old and old[0] == layer:
                self.layers.append(old[1])
                continue
            # Editing a different layer must not reroll this one's strokes.
            seed = spec['seed'] ^ zlib.crc32(layer['id'].encode('ascii'))
            rng = np.random.Generator(np.random.PCG64(seed))
            self.layers.append((layer['kind'], _COMPILE[layer['kind']](layer, self, rng)))

    def mask(self, layer):
        return _region(layer, self.indices, self.palette)

    def masks(self):
        return {layer['id']: self.mask(layer) for layer in self.spec['layers']}

    def frame_at(self, time_ms):
        return (time_ms * self.fps // 1000) % self.frames

    def rgba(self, frame_index, *, snow=True, hidden=()):
        return self._render(frame_index % self.frames, snow, hidden)

    def rgba_at(self, elapsed_ms, *, branch=None, daylight=None, season=None, weather=None,
                snow=True, hidden=(), trace=None):
        """Select a local frame and an independent world state at one integer timestamp."""
        if type(elapsed_ms) is not int:
            raise ValueError('elapsed_ms must be an integer')
        state = None
        if self.world is not None:
            state = self.world.at(elapsed_ms, branch, daylight, season, weather)
        elif any(v is not None for v in (branch, daylight, season, weather)):
            raise ValueError('This painting has no world')
        return self._render(self.frame_at(elapsed_ms), snow, hidden, state, trace)

    def _paint_world(self, out, state, trace):
        self.world.paint(out, state, trace)
        if self.artwork is not None:
            self.artwork.paint(out, state, trace)

    def _render(self, tick, snow, hidden, state=None, trace=None):
        out = self.base.copy()
        if trace is not None:
            trace.begin(tick, state)
        # Keep foreground flakes above surface lighting. Interleaved snow
        # continues to respect the artist's original stacking order.
        split = len(self.layers)
        intensity = 1
        if state is not None:
            while split and self.layers[split - 1][0] == 'snow':
                split -= 1
            if self.world.snow_gain:
                intensity = state.values[self.world.snow_gain]
        for i, (layer, (kind, apply)) in enumerate(zip(self.spec['layers'], self.layers)):
            if state is not None and i == split:
                self._paint_world(out, state, trace)
            muted = layer['id'] in hidden
            flakes = None
            if not muted:
                if kind != 'snow':
                    apply(out, tick)
                elif snow and intensity:
                    flakes = apply(out, tick, intensity)
            if trace is not None:
                trace.layer(layer, out, muted, flakes)
        if state is not None and split == len(self.layers):
            self._paint_world(out, state, trace)
        return out.tobytes()


def load(directory):
    directory = Path(directory)
    spec = pixel_catalogue.read(directory)
    with Image.open(directory / 'plate.png') as plate:
        if (plate.format != 'PNG' or plate.mode != 'P' or 'transparency' in plate.info
                or plate.is_animated or list(plate.size) != spec['size']):
            raise ValueError('plate.png must be one opaque indexed PNG matching the declared size')
        indices = np.asarray(plate)
        palette = np.zeros((256, 3), dtype=np.int16)
        colors = np.array(plate.getpalette(), dtype=np.int16).reshape(-1, 3)
        if indices.max() >= len(colors):
            raise ValueError('plate contains an undefined colour')
        palette[:len(colors)] = colors
    scene = Scene(spec, indices, palette)
    scene.world = pixel_world.read(directory, scene)
    scene.artwork = scene_artwork.read(directory, scene)
    return scene
