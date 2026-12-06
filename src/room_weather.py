"""Seasonal weather in situ: snow, leaves, petals and fireflies in the painting's own open air.

Every room has maps in its painting's coordinates (0..1 across and down the painting):

* open: where the painting shows open air (sky, windows, panes, the view beyond a railing);
  zero on interiors, frames, mullions, figures and foreground objects;
* depth: 0 near .. 1 far, the WorldWindow convention;
* light: the painting blurred, the light a particle takes from where it is.

The built-in rooms' open and depth maps are authored assets (src/weather, derived by
weather_masks.py from hand-shaped polygons and the painting itself). A WorldWindow scene uses its
release's own maps from its bundled or imported directory: sky.png (255 open air) is where the weather
falls, within envelope.png (where anything may move); depth.png orders the planes. The delivery's own
8-bit copies beside still.png read depth 255 = nearest; the kernel's maps/ layout, 0 = near. Until a
scene ships them an authored fallback stands in. A scene with neither has no weather.

Particles live in depth layers (far: small, slow, dim, soft; nearest: large, fast, defocused and
motion-blurred). A layer at depth d is hidden where the painted surface is nearer
(smoothstep(-s, s, depth - d), as in the kernel), so each layer is drawn through its own mask.
Motion is a closed-form function of time, so any instant can be rendered alone: a slowly varying
wind shared by the whole window, per-particle sway at 0.3-1.5 Hz with random phase, tumbling
leaves and petals, gusts that thin and thicken the fall over seconds. A particle becomes visible
only by crossing into its mask (falling past the top of a pane, out from behind a mullion) or by a
gust fading it in over seconds; it never appears in mid-air.

Both the window (next_hours.py, GSK) and the Pillow renderer (`render`, for tests and the contact
sheet) draw the same records from `Weather.records`: one sprite per particle, its colour already
lit, its rectangle in output pixels, masked per layer.
"""
import functools
import hashlib
import json
import math
import os
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
WEATHER_DIR = Path(os.environ.get('LISTENING_WEATHER_MAPS', HERE / 'weather'))

# The particle ceiling comes from a frame-time budget, not a fixed count: the weather layer may spend
# FRAME_BUDGET_MS of the GTK thread per frame at 3440x1440 (20 frames a second, so at most 8 % of one
# core). The cost is per particle and does not grow with the window (the GPU scales the sprites).
# PARTICLE_COST_US was measured with the real snapshot code (HoursLayer._weather into a Gtk.Snapshot,
# 3440x1440, after the sprite cache warmed) on the development host: snow 2.5-3.4 ms for 380-490 drawn
# of 780-1280 simulated, about 5-6 us per drawn particle over a fixed part of up to 1.2 ms (the
# simulation, the entry and gust fades); leaves and petals, whose tumbling makes more distinct sprites,
# about 13-15 us. Each cost below carries some headroom; the ceiling is what fits.
FRAME_BUDGET_MS = 4.0
FRAME_OVERHEAD_US = 1200.0
PARTICLE_COST_US = {'snow': 6.0, 'leaves': 14.0, 'petals': 14.0, 'fireflies': 6.0}


def ceiling(kind):
    """The most particles of a kind the frame budget allows."""
    return int((FRAME_BUDGET_MS * 1000 - FRAME_OVERHEAD_US) / PARTICLE_COST_US[kind])


MAX_PARTICLES = max(ceiling(kind) for kind in PARTICLE_COST_US)
LIMIT_SHARE = .9           # the expected drawn count stays at 90 % of the ceiling, so its spread stays under it
# A small opening still shows a fall, not a stray flake: at least this many at once, within the ceiling.
MIN_SHOWN = {'snow': 150, 'leaves': 70, 'petals': 70}
SIMULATED_LIMIT = 3        # particles behind masks cost about 0.5 us of arithmetic each; at most 3x the ceiling
EXPOSURE_S = 1 / 20                # motion blur: a streak covers one frame of travel
FIREFLY_MAX_HZ = 0.8
# A particle that comes into view below the top of the open air (from behind a mullion, a branch, the frame's
# side) fades in over this long instead of appearing at once (criterion 5), read from ENTRY_SAMPLES points of
# its path over that time.
ENTRY_FADE_S = 0.8
GUST_FADE_S = 1.0          # a particle the gusts bring or take fades in or out over this long
GUST_WINDOW_S = 2.0        # read back this far (twice the fade, so a fade under way is seen from its start)
GUST_SAMPLES = 40
GUST_DEPTH = .25           # the gusts thin the fall to 1 - GUST_DEPTH of its particles at the calmest
ENTRY_SAMPLES = 32
MIN_OPENING_RADII = 10     # a layer shows only in openings at least this many of its particle radii deep
REACH_SLOPE = 3            # px sideways per px down a falling particle may drift (wind and sway), map pixels

# Depth layers, far to near. radius and sway in painting heights, speed in painting heights per
# second, parallax scales the shared wind, share is the layer's part of the particles. The nearest
# layer is many smallish flakes: a few big ones turning over in a thin band of sky jolt the density.
LAYERS = (
    {'name': 'far', 'depth': .86, 'radius': .0011, 'speed': .021, 'alpha': .62, 'parallax': .30, 'blur': 1, 'share': .34},
    {'name': 'middle', 'depth': .62, 'radius': .0018, 'speed': .036, 'alpha': .80, 'parallax': .50, 'blur': 0, 'share': .30},
    {'name': 'near', 'depth': .36, 'radius': .0031, 'speed': .062, 'alpha': .95, 'parallax': .75, 'blur': 0, 'share': .20},
    {'name': 'nearest', 'depth': .12, 'radius': .0040, 'speed': .085, 'alpha': .85, 'parallax': 1.0, 'blur': 2, 'share': .16},
)
DEPTH_SOFTNESS = .04

# density: particles per unit of painting area (painting height squared) of a layer's extent.
KINDS = {
    'snow': {'density': 2600, 'size': 1.0, 'speed': 1.0, 'sway': .0035, 'wind': 1.0, 'layers': (0, 1, 2, 3)},
    'leaves': {'density': 420, 'size': 2.6, 'speed': 1.3, 'sway': .022, 'wind': 1.8, 'layers': (1, 2, 3)},
    'petals': {'density': 520, 'size': 2.3, 'speed': .72, 'sway': .016, 'wind': 1.6, 'layers': (1, 2, 3)},
    'fireflies': {'density': 120, 'size': 2.4, 'speed': 0.0, 'sway': 0.0, 'wind': .2, 'layers': (1, 2)},
}
LEAF_ALBEDO = ((.66, .28, .08), (.80, .50, .12), (.48, .27, .11), (.86, .68, .22), (.58, .18, .07))
PETAL_ALBEDO = ((1.0, .84, .89), (.99, .93, .95), (1.0, .76, .84))
FIREFLY_COLOUR = (1.0, .9, .46)


# -- maps -----------------------------------------------------------------------------------------

def _smoothstep(edge0, edge1, value):
    t = np.clip((value - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def _load_gray(path, size=None):
    from PIL import Image
    with Image.open(path) as image:
        if image.mode in ('I;16', 'I;16B', 'I'):
            array = np.asarray(image, dtype=np.float32)
            top = 65535.0 if array.max() > 255 else 255.0
            image = Image.fromarray(np.clip(array / top * 255, 0, 255).astype(np.uint8))
        else:
            image = image.convert('L')
        if size and image.size != size:
            image = image.resize(size, Image.Resampling.BILINEAR)
        return np.asarray(image, dtype=np.float32) / 255.0


class Maps:
    """A painting's weather maps. open is at full resolution (the occlusion edge); depth and light coarse."""

    def __init__(self, open_map, depth, light=None, source='room', name=''):
        self.open = np.clip(np.asarray(open_map, dtype=np.float32), 0, 1)
        self.height, self.width = self.open.shape
        self.aspect = self.width / self.height
        self.depth = np.clip(np.asarray(depth, dtype=np.float32), 0, 1)
        self.light = None if light is None else np.clip(np.asarray(light, dtype=np.float32), 0, 1)
        self.source = source
        self.name = name

    @functools.lru_cache(maxsize=8)
    def layer_mask(self, index, falling=True):
        """open x visible(layer depth), its edge pulled 1 px inside the open map and softened (never wider),
        kept only where a particle falling from the top of the open air can reach (reachable)."""
        from PIL import Image, ImageFilter
        depth = Image.fromarray((self.depth * 255).astype(np.uint8)).resize((self.width, self.height), Image.Resampling.BILINEAR)
        depth = np.asarray(depth, dtype=np.float32) / 255.0
        visible = _smoothstep(-DEPTH_SOFTNESS, DEPTH_SOFTNESS, depth - LAYERS[index]['depth'])
        mask = np.round(self.open * visible * 255).astype(np.uint8)
        edged = np.pad(mask, 1, mode='edge')
        h, w = mask.shape
        for dy in range(3):              # 3x3 erosion: one pixel inside every edge
            for dx in range(3):
                np.minimum(mask, edged[dy:dy + h, dx:dx + w], out=mask)
        mask = np.asarray(Image.fromarray(mask).filter(ImageFilter.BoxBlur(1)), dtype=np.float32) / 255.0
        if falling:                      # hovering fireflies are not cut by a slit as falling flakes are
            mask[~_deep_runs(mask > 0, MIN_OPENING_RADII * LAYERS[index]['radius'] * self.height)] = 0
        reach = Image.fromarray(reachable(mask > 0).astype(np.uint8) * 255).filter(ImageFilter.BoxBlur(1))
        return mask * (np.asarray(reach, dtype=np.float32) / 255.0)

    @functools.lru_cache(maxsize=8)
    def layer_presence(self, index, block=8, falling=True):
        """A coarse grid (block x block pixels per cell, grown by one cell): could anything of this layer show here?"""
        mask = self.layer_mask(index, falling) > 0
        h, w = mask.shape
        gh, gw = -(-h // block), -(-w // block)
        padded = np.zeros((gh * block, gw * block), bool)
        padded[:h, :w] = mask
        grid = padded.reshape(gh, block, gw, block).any(axis=(1, 3))
        grown = grid.copy()
        grown[1:] |= grid[:-1]
        grown[:-1] |= grid[1:]
        grown[:, 1:] |= grown[:, :-1].copy()
        grown[:, :-1] |= grown[:, 1:].copy()
        return grown

    @functools.lru_cache(maxsize=8)
    def layer_box(self, index, falling=True):
        """The layer's extent (x0, y0, x1, y1) in painting units (0..1), or None when it shows nowhere."""
        mask = self.layer_mask(index, falling) > 0
        rows, cols = np.flatnonzero(mask.any(axis=1)), np.flatnonzero(mask.any(axis=0))
        if not rows.size:
            return None
        return (float(cols[0] / self.width), float(rows[0] / self.height),
                float((cols[-1] + 1) / self.width), float((rows[-1] + 1) / self.height))

    def regions(self):
        """Bounding boxes of the open air (normalised painting units), for status and inspect."""
        boxes = [self.layer_box(i) for i in range(len(LAYERS))]
        boxes = [b for b in boxes if b]
        if not boxes:
            return []
        return [(min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))]

    def light_at(self, u, v, light=None):
        """The painting's blurred colour at painting units (u, v); mid grey without a painting.

        light: a blurred painting (light_from_image) to sample instead of the maps' own."""
        light = self.light if light is None else light
        if light is None:
            return np.full(np.shape(u) + (3,), .45, np.float32)
        h, w, _ = light.shape
        x = np.clip(np.asarray(u) * w - .5, 0, w - 1.001)
        y = np.clip(np.asarray(v) * h - .5, 0, h - 1.001)
        x0, y0 = x.astype(int), y.astype(int)
        fx, fy = (x - x0)[..., None], (y - y0)[..., None]
        top = light[y0, x0] * (1 - fx) + light[y0, x0 + 1] * fx
        bottom = light[y0 + 1, x0] * (1 - fx) + light[y0 + 1, x0 + 1] * fx
        return top * (1 - fy) + bottom * fy


def _deep_runs(open_air, least):
    """open_air without its vertical runs shorter than least pixels: a slit of sky shallower than a few
    particles shows only fragments of them cut at both edges."""
    h, w = open_air.shape
    padded = np.zeros((h + 2, w), np.int8)
    padded[1:-1] = open_air
    edges = np.diff(padded, axis=0)                     # +1 where a run starts, -1 just past its end
    keep = np.zeros_like(open_air)
    for column in np.flatnonzero(open_air.any(axis=0)):
        starts = np.flatnonzero(edges[:, column] == 1)
        ends = np.flatnonzero(edges[:, column] == -1)
        for start, end in zip(starts, ends):
            if end - start >= least:
                keep[start:end, column] = True
    return keep


def reachable(open_air, slope=REACH_SLOPE):
    """Where a particle falling from the top of the open air can be, staying in it: each column's first open
    run, and anything below an open pixel up to slope pixels to either side of it, row by row. A pocket
    below a rail, a transom or a branch is not reachable: nothing falls into it from nowhere (criterion 5)."""
    h, w = open_air.shape
    first = np.zeros_like(open_air)
    seen = np.zeros(w, bool)
    reach = np.zeros_like(open_air)
    for y in range(h):
        row = open_air[y]
        top_run = row & ~seen if y == 0 else row & (first[y - 1] | ~seen)
        first[y] = top_run
        seen |= row
        if y == 0:
            reach[y] = row
            continue
        above = reach[y - 1]
        grown = above.copy()
        for k in range(1, slope + 1):
            grown[k:] |= above[:-k]
            grown[:-k] |= above[k:]
        reach[y] = row & (grown | top_run)
    return reach


def light_from_image(image, width=160):
    """The painting blurred to its local light: about 2 % of the width."""
    from PIL import Image, ImageFilter
    image = image.convert('RGB')
    small = image.resize((width, max(1, round(width * image.height / image.width))), Image.Resampling.BOX)
    small = small.filter(ImageFilter.GaussianBlur(2.5))
    return np.asarray(small, dtype=np.float32) / 255.0


def painting_box(frame_w, frame_h, aspect):
    """Where a painting of this aspect sits in a frame (scaled to fit and centred, as the room render and
    the scene import compose it): x, y, w, h in frame units."""
    if abs(frame_w / frame_h - aspect) / aspect < .01:
        return 0.0, 0.0, float(frame_w), float(frame_h)
    if frame_w / frame_h > aspect:
        w = frame_h * aspect
        return (frame_w - w) / 2, 0.0, w, float(frame_h)
    h = frame_w / aspect
    return 0.0, (frame_h - h) / 2, float(frame_w), h


def _room_still(room):
    """The painting a built-in room shows: the installed still, else the source artwork (dev tree)."""
    try:
        import ambience
        still = ambience.ASSETS / ('room-%s-still.jpg' % room)
        if still.is_file():
            return still
    except Exception:   # noqa: BLE001 - weather is decoration
        pass
    try:
        import visual_scenes
        plate = HERE / 'artwork' / visual_scenes.SCENES['room-' + room]['plate']
        return plate if plate.is_file() else None
    except Exception:   # noqa: BLE001
        return None


def _without_rain(view_id, open_map):
    """A window that already shows rain gets no weather: the tuning's rain rectangles (in the 16:9 room frame)
    are taken out of the open air, with a margin."""
    try:
        import visual_scenes
        effects = visual_scenes.SCENES.get(view_id, {}).get('effects') or []
    except Exception:   # noqa: BLE001
        return open_map
    h, w = open_map.shape
    px, py, pw, ph = painting_box(16, 9, w / h)
    for effect in effects:
        if effect.get('kind') != 'rain':
            continue
        x0, y0, x1, y1 = effect['rect']
        u0, u1 = ((x0 * 16 - px) / pw - .02) * w, ((x1 * 16 - px) / pw + .02) * w
        v0, v1 = ((y0 * 9 - py) / ph - .02) * h, ((y1 * 9 - py) / ph + .02) * h
        open_map[max(0, int(v0)):max(0, math.ceil(v1)), max(0, int(u0)):max(0, math.ceil(u1))] = 0
    return open_map


def _authored(name, painting=None):
    """Authored open and depth maps from src/weather, with light from the painting (a path or image)."""
    open_path, depth_path = WEATHER_DIR / (name + '-open.png'), WEATHER_DIR / (name + '-depth.png')
    if not open_path.is_file():
        return None
    open_map = _without_rain(name if name.startswith('scene-') else 'room-' + name, _load_gray(open_path))
    depth = _load_gray(depth_path) if depth_path.is_file() else np.ones((8, 8), np.float32)
    light = None
    if painting is not None:
        from PIL import Image
        try:
            image = Image.open(painting) if isinstance(painting, (str, Path)) else painting
            light = light_from_image(image)
        except OSError:
            light = None
    return Maps(open_map, depth, light, 'room', name)


def _scene_dir(scene):
    try:
        import scene_import
        for root, _source in scene_import._scene_roots():
            directory = root / scene
            if (directory / scene_import.PROVENANCE).is_file():
                return directory
    except Exception:   # noqa: BLE001
        return None
    return None


def _scene_map(directory, name):
    # The delivery's own copy beside still.png, else the release's maps/ as the kernel lays them out.
    for relative in ('%s.png' % name, 'maps/%s.png' % name, 'maps/shared/%s.png' % name):
        path = directory / relative
        if path.is_file():
            return path
    return None


def _verified(directory, path):
    """A map the provenance lists with a digest must match it; one it does not list is taken as shipped."""
    try:
        listed = json.loads((directory / 'provenance.json').read_text()).get('maps') or {}
    except (OSError, ValueError, AttributeError):
        listed = {}
    relative = path.relative_to(directory).as_posix()
    for entry in (listed.values() if isinstance(listed, dict) else listed):
        if isinstance(entry, dict) and entry.get('file') in (relative, path.name) and entry.get('sha256'):
            return hashlib.sha256(path.read_bytes()).hexdigest() == entry['sha256'].lower()
    return True


def _painting_from_still(directory, aspect):
    from PIL import Image
    try:
        with Image.open(directory / 'still.png') as still:
            x, y, w, h = painting_box(still.width, still.height, aspect)
            return still.convert('RGB').crop((round(x), round(y), round(x + w), round(y + h)))
    except OSError:
        return None


def _nearest_bright(directory, path):
    """Depth conventions: the kernel's maps/ depth is 0 near .. 1 far; the delivery's own 8-bit depth.png
    beside still.png is 255 nearest. A provenance entry {"depth": {"near": 0 or 1}} overrides either."""
    try:
        entry = (json.loads((directory / 'provenance.json').read_text()).get('maps') or {}).get('depth')
    except (OSError, ValueError, AttributeError):
        entry = None
    if isinstance(entry, dict) and entry.get('near') in (0, 1):
        return entry['near'] == 1
    return path.parent == directory


def scene_maps(directory, name='', painting=None):
    """A WorldWindow scene's own maps (the weather falls in sky within envelope; depth orders the planes).

    painting: the scene's painting for its light (default: its still.png, cropped to the painting)."""
    directory = Path(directory)
    paths = {key: _scene_map(directory, key) for key in ('sky', 'envelope', 'depth')}
    # The weather falls in the open sky (sky 255 = open air), never past the envelope that bounds all motion.
    region = paths['sky'] or paths['envelope']
    if region is None or not all(_verified(directory, p) for p in paths.values() if p):
        return None
    from PIL import Image
    with Image.open(region) as image:
        size = image.size
    open_map = _load_gray(region)
    if paths['sky'] and paths['envelope']:
        open_map = np.minimum(open_map, _load_gray(paths['envelope'], size))
    sky = _load_gray(paths['sky'], size) if paths['sky'] else None
    if paths['depth']:
        depth = _load_gray(paths['depth'], (max(1, size[0] // 4), max(1, size[1] // 4)))
        if _nearest_bright(directory, paths['depth']):
            depth = 1 - depth
    else:
        # No depth: open sky is far, anything else mid-distance.
        depth = .55 + .45 * (sky if sky is not None else np.zeros_like(open_map))
    if painting is None:
        painting = _painting_from_still(directory, size[0] / size[1])
    light = light_from_image(painting) if painting is not None else None
    return Maps(open_map, depth, light, 'release', name)


@functools.lru_cache(maxsize=8)
def maps_for(view_id):
    """The weather maps for a view id ('room-after-hours', 'scene-long-chant-ritual'), or None."""
    view_id = view_id or ''
    try:
        if view_id.startswith('scene-'):
            scene = view_id.removeprefix('scene-')
            directory = _scene_dir(scene)
            if directory is not None:
                maps = scene_maps(directory, view_id)
                if maps is not None:
                    return maps
                painting = None
                fallback = WEATHER_DIR / (view_id + '-open.png')
                if fallback.is_file():
                    from PIL import Image
                    with Image.open(fallback) as image:
                        painting = _painting_from_still(directory, image.width / image.height)
                maps = _authored(view_id, painting)
                if maps is not None:
                    maps.source = 'fallback'
                return maps
            return None
        if view_id.startswith('room-'):
            room = view_id.removeprefix('room-')
            return _authored(room, _room_still(room))
    except Exception:   # noqa: BLE001 - weather is decoration; never fail a room for it
        return None
    return None


# -- motion ----------------------------------------------------------------------------------------

def _hash(a, b):
    value = np.sin(a * 12.9898 + b * 78.233) * 43758.5453
    return value - np.floor(value)


class Wind:
    """One wind for the whole window: a steady drift, slow swells, and gusts of a few seconds that push every
    particle alike (painting heights per second). The sway is each particle's own, faster than any of these.
    gust() is the slower swell of the fall's density (criterion 5: density changes slowly)."""
    TERMS = ((.004, 29.0), (.003, 13.0), (.006, 6.3), (.004, 9.1))
    GUSTS = ((.6, 47.0), (.4, 17.0))

    def __init__(self, rng):
        self.base = .012
        self.phases = rng.uniform(0, math.tau, len(self.TERMS))
        self.gust_phases = rng.uniform(0, math.tau, len(self.GUSTS))

    def gust(self, t):
        """0..1, slow: at most about 0.11 per second."""
        value = sum(a * np.sin(math.tau * t / p + f) for (a, p), f in zip(self.GUSTS, self.gust_phases))
        return float(np.clip(.5 + .5 * value, 0.0, 1.0)) if np.ndim(value) == 0 else np.clip(.5 + .5 * value, 0, 1)

    def speed(self, t):
        terms = sum(a * np.sin(math.tau * t / p + f) for (a, p), f in zip(self.TERMS, self.phases))
        return self.base + terms + .010 * self.gust(t)

    def travel(self, t):
        """The integral of speed from 0 to t (gust term integrated without its clamp, which it rarely meets)."""
        terms = sum(-a * p / math.tau * (np.cos(math.tau * t / p + f) - math.cos(f))
                    for (a, p), f in zip(self.TERMS, self.phases))
        gusts = sum(-a * p / math.tau * (np.cos(math.tau * t / p + f) - math.cos(f))
                    for (a, p), f in zip(self.GUSTS, self.gust_phases))
        return self.base * t + terms + .010 * (.5 * t + .5 * gusts)


class Weather:
    """The particles of one kind in one painting's maps. Positions are closed-form in t."""

    def __init__(self, maps, kind, seed=7, limit=None):
        self.maps, self.kind = maps, kind
        self.falling = kind != 'fireflies'          # fireflies hover: a slit of sky still shows them
        self.style = KINDS[kind]
        rng = np.random.default_rng(int(hashlib.sha256(('%s:%s:%d' % (maps.name, kind, seed)).encode()).hexdigest()[:8], 16))
        self.wind = Wind(rng)
        limit = ceiling(kind) if limit is None else limit
        aspect = maps.aspect
        # The budget is spent on what shows: a layer's expected drawn count is its density over the area
        # its mask leaves open; particles outside the mask cost only arithmetic and are never drawn.
        wanted = []
        for index in self.style['layers']:
            box = maps.layer_box(index, self.falling)
            if box is None:
                continue
            layer = LAYERS[index]
            reach = layer['radius'] * self.style['size'] * 4 + layer['speed'] * self.style['speed'] * EXPOSURE_S
            margin_x = reach / aspect + .01
            span = (box[0] - margin_x, box[1] - reach - .01, box[2] + margin_x, box[3] + reach + .01)
            per_area = self.style['density'] * layer['share']
            shown = per_area * float(maps.layer_presence(index, falling=self.falling).mean()) * aspect     # where it is drawn at all
            wanted.append((index, span, per_area * (span[2] - span[0]) * aspect * (span[3] - span[1]), shown))
        shown = sum(w[3] for w in wanted)
        # A small opening still shows a fall, not a stray flake: at least MIN_SHOWN at once, within the ceiling.
        least = min(MIN_SHOWN.get(kind, 0), LIMIT_SHARE * limit)
        scale = min(max(1.0, least / shown), LIMIT_SHARE * limit / shown) if shown else 0
        simulated = sum(w[2] for w in wanted) * scale
        if simulated > SIMULATED_LIMIT * limit:
            scale *= SIMULATED_LIMIT * limit / simulated
        self.layers = []
        self.expected = 0.0
        for index, span, want, show in wanted:
            count = int(want * scale)
            if count <= 0:
                continue
            self.layers.append(self._seed(index, span, count, rng))
            self.expected += show * scale
        self.count = sum(len(layer['x0']) for layer in self.layers)
        self._flatten()

    PER_PARTICLE = ('x0', 'y0', 'size', 'speed', 'alpha', 'frequency', 'phase', 'sway', 'rank', 'spin', 'flip',
                    'turn', 'tint', 'id')

    def _flatten(self):
        """Every layer's particles side by side (layer['slice'] is a layer's share), so a frame is worked out
        in one pass; and what each layer needs to know where a particle may appear (_prepare)."""
        self._last = None
        if not self.layers:
            self.f = None
            return
        names = self.PER_PARTICLE + (('rate', 'periods') if self.kind == 'fireflies' else ())
        f = {name: np.concatenate([layer[name] for layer in self.layers]) for name in names}
        start = 0
        for number, layer in enumerate(self.layers):
            count = len(layer['x0'])
            layer['slice'] = slice(start, start + count)
            start += count
        sizes = [len(layer['x0']) for layer in self.layers]
        f['layer'] = np.repeat(np.arange(len(self.layers)), sizes)
        for j, name in enumerate(('sx0', 'sy0', 'sx1', 'sy1')):
            f[name] = np.repeat([layer['span'][j] for layer in self.layers], sizes)
        f['blur'] = np.repeat([LAYERS[layer['index']]['blur'] for layer in self.layers], sizes)
        self.f = f
        prepared = [self._prepare(layer) for layer in self.layers]
        self._mask, self._top, self._clearance = (np.stack(part) for part in zip(*prepared))
        self._presence = np.stack([self.maps.layer_presence(layer['index'], falling=self.falling) for layer in self.layers])
        wind = self.wind.base + sum(a for a, _ in self.wind.TERMS) + .010
        f['reach'] = ENTRY_FADE_S * (f['speed'] * 1.3 + self.style['wind'] * wind
                                     + f['sway'] * math.tau * f['frequency'] * 1.3)

    def _prepare(self, layer):
        """A layer's mask, the top of its open air over each column (the highest open pixel within 3 % of the
        width either side), and its clearance: how far (painting heights, in 8 px cells) each cell lies from
        what could hide a particle that then appears mid-air (the rails, mullions and branches below that
        top, and the painting's sides). A particle farther in than it can travel in ENTRY_FADE_S cannot have
        just come into view."""
        mask = self.maps.layer_mask(layer['index'], self.falling) >= .5
        h, w = mask.shape
        top = np.where(mask.any(axis=0), np.argmax(mask, axis=0), h).astype(np.float32) / h
        reach = max(1, int(.03 * w))
        top = np.lib.stride_tricks.sliding_window_view(np.pad(top, reach, mode='edge'), 2 * reach + 1).min(axis=1)
        block = 8
        gh, gw = -(-h // block), -(-w // block)
        hides = ~mask & (np.arange(h)[:, None] > top[None, :] * h)
        padded = np.zeros((gh * block, gw * block), bool)
        padded[:h, :w] = hides
        covered = padded.reshape(gh, block, gw, block).any(axis=(1, 3))
        covered[:, 0] = covered[:, -1] = True
        clearance = np.where(covered, 0, -1)
        steps = 0
        while (clearance < 0).any() and steps < 64:
            steps += 1
            grown = covered.copy()
            grown[1:] |= covered[:-1]
            grown[:-1] |= covered[1:]
            grown[:, 1:] |= grown[:, :-1].copy()
            grown[:, :-1] |= grown[:, 1:].copy()
            clearance[(clearance < 0) & grown] = steps
            covered = grown
        clearance[clearance < 0] = steps + 1
        return mask, top, (clearance - 1).clip(0) * block / h

    def _seed(self, index, span, count, rng):
        layer, style = LAYERS[index], self.style
        frequency = rng.uniform(.3, 1.5, count)
        seeds = {
            'index': index, 'span': span,
            'x0': rng.random(count), 'y0': rng.random(count),
            'size': rng.uniform(.7, 1.3, count) * layer['radius'] * style['size'],
            'speed': rng.uniform(.8, 1.2, count) * layer['speed'] * style['speed'],
            'alpha': rng.uniform(.75, 1.0, count) * layer['alpha'],
            'frequency': frequency, 'phase': rng.uniform(0, math.tau, count),
            # Lower sways swing wider, as a slow flutter does.
            'sway': style['sway'] * layer['parallax'] * rng.uniform(.6, 1.2, count) * np.sqrt(.5 / frequency),
            'rank': rng.random(count),
            'spin': rng.uniform(.8, 2.6, count) * rng.choice((-1, 1), count),
            'flip': rng.uniform(.4, 1.4, count), 'turn': rng.uniform(0, math.tau, count),
            'tint': rng.integers(0, 64, count),
            'id': np.arange(count) + 1000 * index,
        }
        if self.kind == 'fireflies':
            # They hover mostly low, near what grows, some up among the treetops.
            seeds['y0'] = .2 + .8 * seeds['y0'] ** .7
            seeds['rate'] = rng.uniform(.15, FIREFLY_MAX_HZ, count)
            seeds['periods'] = rng.uniform(7, 15, (count, 4))
        return seeds

    def _place(self, idx, t, fallen, travel=None):
        """u, v and sway phase of particles idx at times t (arrays that broadcast), fallen = distance fallen."""
        f = self.f
        x0, y0 = f['sx0'][idx], f['sy0'][idx]
        span_y = f['sy1'][idx] - y0
        cycle = np.floor(fallen / span_y)
        phase = math.tau * f['frequency'][idx] * t + f['phase'][idx]
        v = y0 + (fallen - cycle * span_y)
        sway = f['sway'][idx]
        if self.style.get('sway') and self.kind != 'snow':
            v = v + .25 * sway * np.sin(2 * phase)     # a falling leaf dips at the middle of each swing
        # A new place across at each fall, so nothing repeats; one shared wind moves every layer alike on
        # screen (depth shows in size, fall and sway).
        across = (f['x0'][idx] + _hash(f['id'][idx], cycle)) % 1
        span_x = (f['sx1'][idx] - x0) * self.maps.aspect
        drift = self.style['wind'] * (self.wind.travel(t) if travel is None else travel)
        u = x0 + ((across * span_x + drift + sway * np.sin(phase)) % span_x) / self.maps.aspect
        return u, v, phase

    def _inside(self, layer, u, v):
        """Whether (u, v) shows in the layer's mask (layer: indices into self.layers), and its column, row."""
        _, h, w = self._mask.shape
        col = np.clip((u * w).astype(int), 0, w - 1)
        row = np.clip((v * h).astype(int), 0, h - 1)
        return (u >= 0) & (u < 1) & (v >= 0) & (v < 1) & self._mask[layer, row, col], col, row

    def _entry_fade(self, t, u, v):
        """A particle that came into view below the top of the open air within the last ENTRY_FADE_S (from
        behind a mullion, a branch, the frame's side) fades in from that moment instead of appearing at once.
        Read from its own path over that last stretch, so it stays a function of t alone."""
        f = self.f
        fade = np.ones(len(u))
        inside, col, row = self._inside(f['layer'], u, v)
        _, gh, gw = self._clearance.shape
        cell = self._clearance[f['layer'], np.minimum(row // 8, gh - 1), np.minimum(col // 8, gw - 1)]
        near = cell <= f['reach']
        # Out of view where it could come back mid-air: nothing to show yet (also at the mask's soft edge).
        hidden = np.flatnonzero(near & ~inside)
        if hidden.size:
            low = v[hidden] - self._top[f['layer'][hidden], col[hidden]] > .03 + 3 * f['size'][hidden]
            fade[hidden[low]] = 0.0
        idx = np.flatnonzero(near & inside)
        if not idx.size:
            return fade
        back = t - ENTRY_FADE_S * np.arange(1, ENTRY_SAMPLES + 1) / ENTRY_SAMPLES       # most recent first
        column = idx[:, None]
        fallen = (f['y0'][column] * (f['sy1'][column] - f['sy0'][column])) + f['speed'][column] * back[None, :]
        pu, pv, _ = self._place(column, back[None, :], fallen, self.wind.travel(back)[None, :])
        was, _, _ = self._inside(f['layer'][column], pu, pv)
        out = ~was
        came = np.flatnonzero(out.any(axis=1))
        if not came.size:
            return fade
        first_in = np.argmax(out[came], axis=1) - 1     # the sample after the latest one out of view (-1: now)
        at = np.maximum(first_in, 0)
        now = first_in < 0
        eu = np.where(now, u[idx[came]], pu[came, at])
        ev = np.where(now, v[idx[came]], pv[came, at])
        # It came in between its last sample out of view and the next one: halfway, on average.
        since = t - .5 * (back[first_in + 1] + np.where(now, t, back[at]))
        _, ecol, _ = self._inside(f['layer'][idx[came]], eu, ev)
        midair = ev - self._top[f['layer'][idx[came]], ecol] > .03 + 3 * f['size'][idx[came]]
        fade[idx[came[midair]]] = np.clip(since[midair] / ENTRY_FADE_S, 0, 1)
        return fade

    def _gust_fade(self, t):
        """The gusts thin and thicken the fall: a particle shows while its rank is under the gust's level, and
        when the level crosses it, it fades in (or out) over GUST_FADE_S, read from the level over that time."""
        samples = np.arange(GUST_SAMPLES + 1)
        level = 1 - GUST_DEPTH + GUST_DEPTH * self.wind.gust(t - GUST_WINDOW_S * samples / GUST_SAMPLES)
        above = level[None, :] > self.f['rank'][:, None]                  # now first, then back in time
        visible = above[:, 0].astype(float)
        moving = np.flatnonzero((above != above[:, :1]).any(axis=1))
        if moving.size:
            # Follow the level from the oldest sample on, at most 1/GUST_FADE_S per second either way.
            step = GUST_WINDOW_S / GUST_SAMPLES / GUST_FADE_S
            state = above[moving, -1].astype(float)
            for k in range(GUST_SAMPLES - 1, -1, -1):
                state += np.clip(above[moving, k] - state, -step, step)
            visible[moving] = state
        return visible

    def _state(self, t):
        """Every particle at t: u, v (painting units), vx, vy (painting heights/s), visibility, angle, flip."""
        if self._last is not None and self._last[0] == t:
            return self._last[1]
        f = self.f
        if self.kind == 'fireflies':
            # They glow on and off anyway: the gust's level fades them smoothly, never adding a flicker.
            visible = _smoothstep(0.0, .12, .6 + .4 * self.wind.gust(t) - f['rank'])
        else:
            visible = self._gust_fade(t)
        if self.kind == 'fireflies':
            x0, y0, x1, y1 = f['sx0'], f['sy0'], f['sx1'], f['sy1']
            p = f['periods']
            u = x0 + (x1 - x0) * ((f['x0'] + .035 * np.sin(math.tau * t / p[:, 0] + f['phase'])
                                   + .02 * np.sin(math.tau * t / p[:, 1] + 2 * f['phase'])) % 1)
            v = y0 + (y1 - y0) * np.clip(f['y0'] + .03 * np.sin(math.tau * t / p[:, 2] + f['turn'])
                                         + .015 * np.sin(math.tau * t / p[:, 3]), 0, 1)
            glow = (.5 - .5 * np.cos(math.tau * f['rate'] * t + f['phase'])) ** 2
            zero = np.zeros_like(u)
            state = (u, v, zero, zero, visible * glow, zero, np.ones_like(u))
        else:
            fallen = f['y0'] * (f['sy1'] - f['sy0']) + f['speed'] * t
            u, v, phase = self._place(slice(None), t, fallen)
            visible = visible * self._entry_fade(t, u, v)
            vx = self.style['wind'] * self.wind.speed(t) + f['sway'] * math.tau * f['frequency'] * np.cos(phase)
            angle = f['turn'] + f['spin'] * t
            flip = np.abs(np.cos(math.tau * f['flip'] * t * .5 + f['turn']))
            state = (u, v, vx, f['speed'], visible, angle, flip)
        self._last = (t, state)
        return state

    def positions(self, layer, t):
        """One layer's particles at t: (u, v) in painting units, velocity (painting heights/s), visibility
        (gust and entry fades, firefly glow), angle, flip."""
        return tuple(part[layer['slice']] for part in self._state(t))

    def records(self, t, box, light=None):
        """What to draw at time t for a painting drawn at box = (x, y, w, h) output pixels, far to near.

        light: the painting as drawn, blurred (light_from_image), when it differs from the maps' own.

        A list of (layer index, [(cx, cy, side, sprite key), ...]): a square of side px centred on (cx, cy)
        showing the sprite; a key is (shape, r, g, b, a, levels): colour quantised to levels, alpha to
        ALPHA_LEVELS (see sprite_rgba)."""
        if self.f is None:
            return []
        bx, by, bw, bh = box
        f = self.f
        u, v, vx, vy, visible, angle, flip = self._state(t)
        alpha = f['alpha'] * visible
        _, gh, gw = self._presence.shape
        gx = np.clip((u * self.maps.width / 8).astype(int), 0, gw - 1)
        gy = np.clip((v * self.maps.height / 8).astype(int), 0, gh - 1)
        keep = (u >= 0) & (u < 1) & (v >= 0) & (v < 1) & self._presence[f['layer'], gy, gx] & (alpha > .02)
        idx = np.flatnonzero(keep)
        if not idx.size:
            return []
        u, v, alpha = u[idx], v[idx], alpha[idx]
        radius = f['size'][idx] * bh
        # Smaller than a pixel: keep the light, not the size (dim, never aliased).
        small = radius < .6
        alpha = np.where(small, alpha * (radius / .6) ** 2, alpha)
        radius = np.maximum(radius, .6)
        colour = self._colour(idx, u, v, light)
        levels = COLOUR_LEVELS
        rgb = np.rint(colour * levels).astype(int).tolist()
        steps = ALPHA_LEVELS if self.kind == 'snow' else ALPHA_LEVELS // 2
        alphas = (np.maximum(1, np.rint(alpha * steps)).astype(int) * (ALPHA_LEVELS // steps)).tolist()
        if self.kind == 'snow':
            vxx = np.broadcast_to(vx, f['x0'].shape)[idx]
            fall = f['speed'][idx]
            length = np.hypot(vxx, fall) * bh * EXPOSURE_S
            streak = length > .7 * radius
            theta = np.clip(np.rint(np.degrees(np.arctan2(vxx, fall)) / 8) * 8, -48, 48).astype(int).tolist()
            stretch = ASPECTS[np.searchsorted(ASPECT_EDGES, (length + 2 * radius) / (2 * radius))].tolist()
            side = np.where(streak, (length + 2 * radius) * 32 / 26, 2 * radius * 32 / 22)
            shapes = [('streak', a, b, blur) if s else ('dot', blur)
                      for s, a, b, blur in zip(streak.tolist(), theta, stretch, f['blur'][idx].tolist())]
        elif self.kind in ('leaves', 'petals'):
            name = 'leaf' if self.kind == 'leaves' else 'petal'
            turn = np.rint((np.degrees(angle[idx]) % (180 if name == 'leaf' else 360)) / 20).astype(int) * 20 % 360
            width = np.array(FLIPS)[np.minimum(3, (flip[idx] * 4).astype(int))]
            shapes = [(name, a, b) for a, b in zip(turn.tolist(), width.tolist())]
            side = 2 * radius * 32 / 26
        else:
            shapes = [('glow',)] * len(idx)
            side = 2 * radius * 32 / 12
        cx, cy = bx + u * bw, by + v * bh
        items = list(zip(cx.tolist(), cy.tolist(), side.tolist(),
                         [(shape, c[0], c[1], c[2], a, levels) for shape, c, a in zip(shapes, rgb, alphas)]))
        bounds = np.searchsorted(idx, [layer['slice'].start for layer in self.layers] + [len(f['x0'])]).tolist()
        return [(layer['index'], items[bounds[n]:bounds[n + 1]]) for n, layer in enumerate(self.layers)
                if bounds[n + 1] > bounds[n]]

    def _colour(self, idx, u, v, light=None):
        """Lit colour: the painting's local light, so a particle is bright near a lamp and dark in shadow."""
        light = self.maps.light_at(u, v, light)
        lum = light @ np.array([.2126, .7152, .0722], np.float32)
        if self.kind == 'snow':
            target = np.clip(.28 + 1.35 * lum, 0, 1)
            hue = light / np.maximum(lum, 1e-3)[:, None]
            colour = .55 * hue * target[:, None] + .45 * target[:, None]
        elif self.kind in ('leaves', 'petals'):
            albedo = np.array(LEAF_ALBEDO if self.kind == 'leaves' else PETAL_ALBEDO, np.float32)
            base = albedo[self.f['tint'][idx] % len(albedo)]
            # Lit by the local light's brightness (in 24 steps), keeping their own hue: a leaf is brown in any light.
            level = np.rint((lum * (1.15 if self.kind == 'leaves' else 1.2) + .03) * 24) / 24
            colour = base * level[:, None]
        else:
            colour = np.broadcast_to(np.array(FIREFLY_COLOUR, np.float32), light.shape)
        return np.clip(colour, 0, 1)


ASPECTS = np.array((1.4, 2.0, 2.8, 4.0, 5.5))
ASPECT_EDGES = ASPECTS[:-1] * 1.18
FLIPS = (.18, .45, .72, 1.0)
COLOUR_LEVELS = 15
ALPHA_LEVELS = 12


# -- sprites ---------------------------------------------------------------------------------------

SPRITE = 32


@functools.lru_cache(maxsize=512)
def sprite_shape(shape):
    """A 32x32 coverage map (float32 0..1) for a shape key."""
    n = SPRITE
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    x, y = xx - (n - 1) / 2, yy - (n - 1) / 2
    kind = shape[0]
    if kind == 'dot':
        r = np.hypot(x, y) / 11.0                               # radius 11 px of 32
        if shape[1] == 2:                                       # defocused: a soft, flat disc
            return _smoothstep(1.1, .45, r) * .9
        sigma = .5 if shape[1] == 0 else .62
        return np.exp(-(r / sigma) ** 2 / 2) * _smoothstep(1.45, 1.1, r)
    if kind == 'streak':
        _, angle, aspect, blur = shape
        a = math.radians(angle)
        along = x * math.sin(a) + y * math.cos(a)               # along the motion (angle from vertical)
        across = x * math.cos(a) - y * math.sin(a)
        half = 13.0
        width = half / aspect
        core = np.clip(np.abs(along) - (half - width), 0, None)
        r = np.hypot(core, across) / width
        sigma = .55 if blur == 0 else .7
        trail = .55 + .45 * _smoothstep(-half, half, along)     # brighter at the head
        return np.exp(-(r / sigma) ** 2 / 2) * trail * _smoothstep(1.5, 1.1, r)
    if kind in ('leaf', 'petal'):
        # Seen at an angle (spin) and turned edge-on by the flip; edges measured in sprite pixels, so a
        # leaf turned almost edge-on still has a soft one-pixel edge instead of a jagged one.
        _, angle, flip = shape
        a = math.radians(angle)
        along = x * math.cos(a) + y * math.sin(a)
        across = np.abs(-x * math.sin(a) + y * math.cos(a))
        if kind == 'leaf':
            half = 12.5
            t = np.clip(along / half, -1, 1)
            width = 5.4 * np.sqrt(1 - t * t) * (1 - .25 * t) * (1 + .08 * np.sin(9 * t)) * flip
            inside = _smoothstep(.75, -.75, across - np.maximum(width, .5)) * _smoothstep(.75, -.75, np.abs(along) - half)
            rib = 1 - .28 * _smoothstep(1.2, 0.0, across) * (flip > .3)          # a darker midrib
            return np.clip(inside * rib, 0, 1)
        half = 10.0
        t = np.clip((along + 2) / half, -1, 1)
        width = 6.5 * np.sqrt(1 - t * t) * (.65 + .35 * np.clip(t + .2, 0, 1.2)) * flip
        inside = _smoothstep(.75, -.75, across - np.maximum(width, .5)) * _smoothstep(.75, -.75, np.abs(along + 2) - half)
        return np.clip(inside, 0, 1) * .95
    if kind == 'glow':
        r = np.hypot(x, y)
        return np.clip(np.exp(-(r / 1.8) ** 2) + .55 * np.exp(-(r / 6.5) ** 2), 0, 1)
    raise ValueError(shape)


@functools.lru_cache(maxsize=1024)
def sprite_rgba(key):
    """Premultiplied RGBA8 bytes (32x32) for a sprite key (shape, r, g, b, a, colour levels)."""
    shape, r, g, b, a, q = key
    coverage = sprite_shape(shape) * (a / ALPHA_LEVELS)
    rgba = np.empty((SPRITE, SPRITE, 4), np.float32)
    rgba[..., 0] = coverage * (r / q)
    rgba[..., 1] = coverage * (g / q)
    rgba[..., 2] = coverage * (b / q)
    rgba[..., 3] = coverage
    return np.round(np.clip(rgba, 0, 1) * 255).astype(np.uint8).tobytes()


# -- the Pillow rendition --------------------------------------------------------------------------

def render_layer(weather, t, size, box=None, light=None):
    """The weather alone as premultiplied float RGBA (h, w, 4) at output size (w, h): every layer masked.

    box is where the painting lies in the output (x, y, w, h); default: the whole output.
    light: the painting's local light (light_from_image of the painting drawn); default: the maps' own."""
    from PIL import Image
    w, h = size
    box = box or (0, 0, w, h)
    out = np.zeros((h, w, 4), np.float32)
    bx, by, bw, bh = box
    for index, items in weather.records(t, box, light):
        layer = np.zeros((h, w, 4), np.float32)
        for cx, cy, side, key in items:
            s = max(1, int(round(side)))
            # Placed at its exact sub-pixel position, as the window draws it: a flake drifts smoothly, never
            # in whole-pixel steps.
            fx, fy = cx - s / 2, cy - s / 2
            x0, y0 = math.floor(fx), math.floor(fy)
            fx, fy = fx - x0, fy - y0
            if x0 >= w or y0 >= h or x0 + s + 1 <= 0 or y0 + s + 1 <= 0:
                continue
            base = _scaled_sprite(key, s)
            sprite = np.zeros((s + 1, s + 1, 4), np.float32)
            sprite[:s, :s] += (1 - fx) * (1 - fy) * base
            sprite[:s, 1:] += fx * (1 - fy) * base
            sprite[1:, :s] += (1 - fx) * fy * base
            sprite[1:, 1:] += fx * fy * base
            s += 1
            sx0, sy0 = max(0, -x0), max(0, -y0)
            sx1, sy1 = min(s, w - x0), min(s, h - y0)
            patch = sprite[sy0:sy1, sx0:sx1]
            region = layer[y0 + sy0:y0 + sy1, x0 + sx0:x0 + sx1]
            region *= (1 - patch[..., 3:4])
            region += patch
        mask = Image.fromarray(np.round(weather.maps.layer_mask(index, weather.falling) * 255).astype(np.uint8))
        full = np.zeros((h, w), np.float32)
        left, top = int(round(bx)), int(round(by))
        mw, mh = max(1, int(round(bw))), max(1, int(round(bh)))
        scaled = np.asarray(mask.resize((mw, mh), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
        ys0, xs0 = max(0, -top), max(0, -left)
        ys1, xs1 = min(mh, h - top), min(mw, w - left)
        if ys1 > ys0 and xs1 > xs0:
            full[top + ys0:top + ys1, left + xs0:left + xs1] = scaled[ys0:ys1, xs0:xs1]
        layer *= full[..., None]
        out = out * (1 - layer[..., 3:4]) + layer
    return out


@functools.lru_cache(maxsize=4096)
def _scaled_sprite(key, side):
    from PIL import Image
    data = np.frombuffer(sprite_rgba(key), np.uint8).reshape(SPRITE, SPRITE, 4)
    image = Image.fromarray(data, 'RGBA')
    resample = Image.Resampling.BOX if side < SPRITE else Image.Resampling.BILINEAR
    return np.asarray(image.resize((side, side), resample), dtype=np.float32) / 255.0


def composite(image, layer):
    """image (PIL RGB) with a premultiplied weather layer over it."""
    from PIL import Image
    base = np.asarray(image.convert('RGB'), dtype=np.float32) / 255.0
    out = base * (1 - layer[..., 3:4]) + layer[..., :3]
    return Image.fromarray(np.round(np.clip(out, 0, 1) * 255).astype(np.uint8))
