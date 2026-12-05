"""Living light: the room's lamps follow the music, without a second decoder.

The music player is mpv with a private JSON-IPC socket. A labelled ``lavfi``
audio filter (``asetnsamples`` into ``astats``) publishes a per-frame RMS level
through ``af-metadata``; we read that property from the existing socket, on a
worker thread. Nothing is opened (no socket, no stream) and nothing is decoded
again.

This module is deliberately free of GTK: it computes the bounded envelope, the
zone masks and the overlay texture bytes, and the window asks it for those from
a worker. The public envelope is deterministic (time is passed in), so the
flash bound can be tested without a display.
"""
import collections
import json
import math
import os
from pathlib import Path
import tempfile
import threading
import time

DISSOLVE_SECONDS = 1.          # the scene dissolve, timed from its first drawn frame so a busy room change
                               # still shows 0.6 s or more of it
CROSSFADE_SECONDS = DISSOLVE_SECONDS  # the music crossover between two rooms' players matches the dissolve
START_FADE_SECONDS = .65       # music starting with nothing to cross over from fades in as it always has
SAMPLE_HZ = 20                 # level reads per second; the acceptance floor is 10
MAX_GAIN = .25                 # a zone's mean luminance rises at most 25%
GLOW_GAIN = .25                # target zone-mean gain at full opacity (the plan's ceiling)
LIGHT_CORE = .55               # draw a large zone's bright core, not its dim edges
CORE_MIN_SHARE = .008          # zones this small are already cheap and need every pixel
LIGHT_MAX_AREA = .012          # all painted tiles together stay about 1% of the frame
MAX_RISES_PER_SECOND = 3       # WCAG 2.3.1 general flash threshold, by construction
REFRACTORY_SECONDS = 1 / 2.9   # three rises in any one second, with room to spare
MAX_OPACITY_RATE = 2.0         # full overlay opacity per second upward
MAX_OPACITY_STEP = .08         # ...and never more than this in one update, even after a stall
MAX_RELEASE_OPACITY_RATE = 5.   # settling may be quicker, but still a smooth ramp
MAX_RELEASE_STEP = .12
SILENCE_LUFS = -70.
LEVEL_FLOOR_LUFS = -45.
LEVEL_CEIL_LUFS = -8.
FILTER_LABEL = 'living'
_MAX_STATUS_AGE = 3.0

LIGHT_KINDS = ('electrical', 'candle', 'fire', 'glint', 'shimmer')


def _clamp(value, low=0., high=1.):
    return max(low, min(high, value))


def normalize_level(momentary):
    """Map ebur128 momentary loudness (LUFS) to the 0-1 range used by the envelope."""
    try:
        value = float(momentary)
    except (TypeError, ValueError):
        return 0.
    if not math.isfinite(value) or value <= SILENCE_LUFS:
        return 0.
    return _clamp((value - LEVEL_FLOOR_LUFS) / (LEVEL_CEIL_LUFS - LEVEL_FLOOR_LUFS))


def metadata_level(metadata):
    """The momentary level from an ``af-metadata/<label>`` mapping (0 when absent or silent).

    The filter graph is ``asetnsamples`` into ``astats`` (reset per frame), so
    ``RMS_level`` is a ~46 ms measurement: fast enough to catch a click or an
    onset, slow enough not to follow the waveform. ``ebur128``'s momentary
    loudness is accepted too, for players whose filter graph predates this one.
    """
    if not isinstance(metadata, dict):
        return 0.
    overall = 'lavfi.astats.Overall.RMS_level'
    if overall in metadata:
        return normalize_level(metadata[overall])
    levels = [normalize_level(metadata[key]) for key in metadata
              if key.startswith('lavfi.astats.') and key.endswith('.RMS_level')]
    if levels:
        return max(levels)
    for key in ('lavfi.astats.Overall.Peak_level',):
        if key in metadata:
            return normalize_level(metadata[key])
    for key in ('lavfi.r128.M', 'lavfi.r128.m', 'lavfi.r128.S', 'lavfi.r128.s'):
        if key in metadata:
            return normalize_level(metadata[key])
    return 0.


def music_audible(layer):
    """Whether a music layer is actually playing something the listener can hear.

    A muted player, or one whose volume is turned down to zero, is silence as
    far as Living light is concerned (mpv still measures the signal after its
    volume, so the level alone would keep the lamps moving).
    """
    if not isinstance(layer, dict) or layer.get('status') != 'Playing':
        return False
    if bool(layer.get('muted')):
        return False
    volume = layer.get('volume')
    if isinstance(volume, (int, float)) and not isinstance(volume, bool) and volume <= 0:
        return False
    return True


def level_source(layer):
    """Whether audible music comes from the app's own mpv music player (the session names its socket),
    the only player whose level Living light can read: Music Assistant's players have no socket here."""
    return (music_audible(layer) and layer.get('kind') != 'music_assistant'
            and isinstance(layer.get('player'), str) and bool(layer.get('player')))


def player_identity(layer):
    """Which music player a level source is (its socket and source), or None. A new identity means a
    new player, as after a room change: the window starts a new sampler for it."""
    if not level_source(layer):
        return None
    return (layer['player'], layer.get('source_id'))


class Envelope:
    """Bounded, smooth light gain (0-1) from a level (0-1).

    Two independent limits are structural rather than lucky:

    * the output target may only rise once per ``REFRACTORY_SECONDS``, whatever
      the input does, so no more than three rises per second can begin;
    * the gain itself follows the target with an attack/release one-pole filter,
      so there is no single-frame jump; the overlay never adds more than
      ``MAX_GAIN`` of luminance.
    """

    def __init__(self, now=0.):
        self.reset(now)

    def reset(self, now=0.):
        self.now = float(now)
        self.input = 0.
        self.level = 0.
        self.target = 0.
        self.pulse = 0.
        self.opacity = 0.
        self.last_onset = float('-inf')
        self.last_rise = float('-inf')
        self.rises = 0

    def update(self, now, level, playing=True):
        """Advance to ``now`` with the latest ``level``; return the overlay opacity."""
        now = float(now)
        dt = _clamp(now - self.now, 0., .5)
        self.now = now
        level = _clamp(level) if playing else 0.

        rise = level - self.input
        self.input = level
        if playing and rise >= .16 and now - self.last_onset >= REFRACTORY_SECONDS:
            self.pulse = max(self.pulse, min(1., .55 + .45 * _clamp(rise)))
            self.last_onset = now
        self.pulse *= math.exp(-dt / .28)

        # A slow base follows loudness; the onset pulse adds a brief lift.
        tau = .22 if level > self.level else .12
        self.level += (level - self.level) * (1 - math.exp(-dt / tau))
        wanted = _clamp(.58 * self.level + .42 * self.pulse)

        if wanted <= self.target:
            self.target = wanted
        elif now - self.last_rise >= REFRACTORY_SECONDS:
            self.target = wanted
            self.last_rise = now
            self.rises += 1
        # Otherwise the target holds until the refractory period ends: a burst
        # of input cannot start another rise sooner than 1/3 s.

        tau = .12 if self.target > self.opacity else .30
        change = (self.target - self.opacity) * (1 - math.exp(-dt / tau))
        if change > 0:
            limit = min(MAX_OPACITY_STEP, MAX_OPACITY_RATE * dt)
        else:
            limit = min(MAX_RELEASE_STEP, MAX_RELEASE_OPACITY_RATE * dt)
        self.opacity += max(-limit, min(limit, change))
        return self.opacity


# ---- zones -----------------------------------------------------------------

def light_effects(scene):
    """The tuning effects that name a light source (and so may follow the music)."""
    return [effect for effect in (scene or {}).get('effects') or []
            if isinstance(effect, dict) and effect.get('kind') in LIGHT_KINDS]


def _scene_for_preset(preset):
    try:
        import visual_scenes
        return visual_scenes.SCENES.get(preset)
    except (ImportError, AttributeError):
        return None


def zone_count_for_preset(preset):
    """How many light zones a built-in scene's tuning names (0 for other scenes)."""
    return len(light_effects(_scene_for_preset(preset)))


def _effect_mask(effect, size):
    import motion_engine
    from PIL import Image, ImageChops
    rect = effect.get('rect')
    if not isinstance(rect, (list, tuple)) or len(rect) != 4:
        return None
    try:
        box = motion_engine.bounds(rect, size)
    except (TypeError, ValueError):
        return None
    if box[2] <= box[0] or box[3] <= box[1]:
        return None
    # The motion engine protects architecture from rain and flame displacement;
    # Living light is a soft glow over the whole authored light zone, which is
    # also how the zone is measured. Keeping the protect holes would leave most
    # of a lamp's zone dark and the mean barely moves.
    glowing = dict(effect)
    glowing.pop('protect', None)
    mask = motion_engine._mask(glowing, size, box)
    if effect.get('kind') == 'fire' and effect.get('spill'):
        spill = motion_engine._union_mask(effect['spill'], size, box,
                                          effect.get('spill_feather', .12))
        mask = ImageChops.lighter(mask, spill)
    full = Image.new('L', size)
    full.paste(mask, box[:2])
    return full


def _components(mask, minimum=2):
    """Count compact bright regions on the small mask (bounded, plain Python)."""
    width, height = mask.size
    pixels = list(mask.getdata())
    seen = bytearray(width * height)
    count = 0
    for start, value in enumerate(pixels):
        if not value or seen[start]:
            continue
        stack, size = [start], 0
        seen[start] = 1
        while stack:
            here = stack.pop()
            size += 1
            x, y = here % width, here // width
            for near in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                if 0 <= near[0] < width and 0 <= near[1] < height:
                    index = near[1] * width + near[0]
                    if pixels[index] and not seen[index]:
                        seen[index] = 1
                        stack.append(index)
        if size >= minimum:
            count += 1
    return count


def derive_mask(base, coverage=.06, maximum=.14):
    """The brightest compact regions of a still, feathered, never the whole frame."""
    from PIL import Image, ImageChops, ImageFilter
    width, height = base.size
    small_width = max(24, width // 16)
    small_height = max(14, height // 16)
    small = base.convert('L').resize((small_width, small_height), Image.Resampling.BILINEAR)
    histogram = small.histogram()
    total = small_width * small_height
    wanted = max(1, round(total * coverage))
    threshold, count = 255, 0
    for value in range(255, -1, -1):
        count += histogram[value]
        if count >= wanted:
            threshold = value
            break

    def build(value):
        mask = small.point(lambda pixel: 255 if pixel >= value else 0)
        return mask.filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.MinFilter(3))

    mask = build(threshold)
    while not mask.getbbox() and threshold > 0:
        threshold = max(0, threshold - 6)
        mask = build(threshold)
    def covered(image):
        return sum(image.histogram()[1:]) / total
    while covered(mask) > maximum and threshold < 250:
        threshold += 4
        mask = build(threshold)

    regions = max(1, _components(mask))
    grown = mask.resize((width, height), Image.Resampling.BILINEAR)
    radius = max(2, round(min(width, height) * .018))
    feathered = ImageChops.multiply(grown, grown.filter(ImageFilter.GaussianBlur(radius)))
    # The feather trims inward, but bilinear growth can add a faint fringe.
    # Drop the very faintest edge if the covered area is still above the cap.
    area = sum(feathered.histogram()[1:]) / (width * height)
    if area > maximum:
        cutoff, running = 255, 0
        for value in range(255, 0, -1):
            running += feathered.histogram()[value]
            if running >= maximum * width * height:
                cutoff = value
                break
        feathered = feathered.point(lambda pixel: 0 if pixel < cutoff else pixel)
    return feathered, regions


def _overlay(base, mask, gain=GLOW_GAIN):
    """Premultiplied RGBA bytes: a white glow over the mask.

    A white screen-blend always *adds* light (a multiply of a static still can
    darken a moving bright glint that is not painted into that still). The alpha
    is chosen from the base so the zone's mean luminance gains about
    ``gain`` at full opacity, and the blend can never exceed white.
    """
    from PIL import Image
    luma = base.convert('L')
    weights = list(mask.getdata())
    pixels = list(luma.getdata())
    total = sum(weights)
    if not total:
        return Image.merge('RGBA', [Image.new('L', mask.size)] * 4).tobytes()
    base_mean = sum(value * weight for value, weight in zip(pixels, weights)) / total
    headroom = sum((255 - value) * weight for value, weight in zip(pixels, weights)) / total
    alpha_max = 0 if headroom <= 0 else max(0., min(1., gain * base_mean / headroom))
    alpha = mask.point(lambda value: round(value * alpha_max))
    return Image.merge('RGBA', [alpha, alpha, alpha, alpha]).tobytes()


_ZONE_CACHE = collections.OrderedDict()
_ZONE_LOCK = threading.Lock()
_ZONE_LIMIT = 4
SCENE_SIZE = (1440, 810)       # the prepared scene and its reviewed loop


def _empty_zones(size=(0, 0), zones=0):
    return {'zones': zones, 'coverage': 0., 'size': size, 'tiles': [], 'scene': None}


def _same_aspect(size, target=SCENE_SIZE, tolerance=.01):
    if not size[1] or not target[1]:
        return False
    return abs(size[0] / size[1] - target[0] / target[1]) <= target[0] / target[1] * tolerance


def _plate_box(size, target=SCENE_SIZE):
    """Where the still sits inside the prepared scene (the render pads, never crops)."""
    width, height = size
    target_width, target_height = target
    if width / height >= target_width / target_height:
        scale = target_width / width
        drawn = (target_width, height * scale)
    else:
        scale = target_height / height
        drawn = (width * scale, target_height)
    left = (target_width - drawn[0]) / 2
    top = (target_height - drawn[1]) / 2
    return (round(left), round(top), round(left + drawn[0]), round(top + drawn[1]))


def _prepared(image):
    from PIL import Image, ImageOps
    return ImageOps.pad(image.convert('RGB'), SCENE_SIZE,
                        method=Image.Resampling.LANCZOS, color=(0, 0, 0))


def _tile(image, mask, core=LIGHT_CORE):
    """One small premultiplied overlay for a zone's bright core.

    The source masks feather inward over a whole lamp; the visible light is its
    core. Drawing that core keeps the software compositing cost proportional to
    the light actually seen, which is what makes the CPU budget reachable.
    """
    from PIL import Image
    box = mask.getbbox()
    if not box:
        return None
    cropped = mask.crop(box)
    width, height = cropped.size
    total = image.size[0] * image.size[1]
    factor = 1. if width * height <= total * CORE_MIN_SHARE else core
    core_w = max(1, round(width * factor))
    core_h = max(1, round(height * factor))
    core = cropped.resize((core_w, core_h), Image.Resampling.BILINEAR)
    left = box[0] + (width - core_w) // 2
    top = box[1] + (height - core_h) // 2
    core_box = (left, top, left + core_w, top + core_h)
    # Keep the *zone's* mean gain at the ceiling even though only its core is
    # painted: the criterion bounds the zone mean, and the core keeps the
    # composited area (and so the GTK cost) small.
    full_area = sum(cropped.getdata())
    core_area = sum(core.getdata())
    gain = GLOW_GAIN * full_area / core_area if core_area else GLOW_GAIN
    gain = max(GLOW_GAIN, min(1., gain))
    return {'rect': core_box, 'size': (core_w, core_h),
            'rgba': _overlay(image.crop(core_box), core, gain)}


def _tuned(image, effects):
    """(union mask, light-effect count, disjoint tiles) for a tuned scene.

    Later zones give up the pixels an earlier zone already owns, so overlapping
    zones are brightened once rather than stacked past the gain bound.
    """
    from PIL import Image, ImageChops, ImageOps
    union = Image.new('L', image.size)
    covered = Image.new('L', image.size)
    masks = []
    used = 0
    for effect in effects:
        mask = _effect_mask(effect, image.size)
        if mask is None or not mask.getbbox():
            continue
        used += 1
        union = ImageChops.lighter(union, mask)
        fresh = ImageChops.multiply(mask, ImageOps.invert(covered))
        covered = ImageChops.lighter(covered, mask)
        if fresh.getbbox():
            masks.append(fresh)
    total = image.size[0] * image.size[1]
    area = sum((fresh.getbbox()[2] - fresh.getbbox()[0]) *
               (fresh.getbbox()[3] - fresh.getbbox()[1]) for fresh in masks)
    factor = LIGHT_CORE
    painted = area * factor * factor
    if painted > total * LIGHT_MAX_AREA:
        factor *= (total * LIGHT_MAX_AREA / painted) ** .5
    tiles = [tile for tile in (_tile(image, fresh, factor) for fresh in masks) if tile is not None]
    return union, used, tiles


def _zones_record(image, union, regions, tiles=None, core=LIGHT_CORE):
    total = image.size[0] * image.size[1]
    coverage = sum(union.histogram()[1:]) / total if total else 0.
    if tiles is None:
        tile = _tile(image, union, core)
        tiles = [tile] if tile is not None else []
    return {'zones': regions, 'coverage': coverage, 'size': image.size, 'tiles': tiles, 'scene': None}


def _build_zones(assets):
    still = assets.get('still') or assets.get('poster')
    if not still or not Path(still).is_file():
        return _empty_zones()
    from PIL import Image, ImageOps
    try:
        image = ImageOps.exif_transpose(Image.open(still)).convert('RGB')
    except (OSError, ValueError):
        return _empty_zones()
    preset = assets.get('id')
    try:
        import visual_scenes
        scene = visual_scenes.SCENES.get(preset)
    except (ImportError, AttributeError):
        scene = None
    same = _same_aspect(image.size)
    if scene is not None:
        effects = light_effects(scene)
        if not effects:
            return _empty_zones(image.size)
        if same:
            union, regions, tiles = _tuned(image, effects)
            if not regions or not union.getbbox():
                return _empty_zones(image.size)
            return _zones_record(image, union, regions, tiles)
        # The tuning is authored against the 16:9 prepared scene (and so the
        # loop). Build that overlay, then map the same zones back onto the
        # raw plate for the still-art path.
        prepared = _prepared(image)
        union, regions, tiles = _tuned(prepared, effects)
        if not regions or not union.getbbox():
            return _empty_zones(image.size)
        still_union = union.crop(_plate_box(image.size)).resize(
            image.size, Image.Resampling.BILINEAR)
        record = _zones_record(image, still_union, regions)
        record['scene'] = _zones_record(prepared, union, regions, tiles)
        return record
    union, regions = derive_mask(image)
    if not union.getbbox():
        return _empty_zones(image.size)
    record = _zones_record(image, union, regions, core=1.)
    if not same:
        prepared = _prepared(image)
        scene_union, scene_regions = derive_mask(prepared)
        if scene_union.getbbox():
            record['scene'] = _zones_record(prepared, scene_union, scene_regions, core=1.)
    return record


def load_zones(assets):
    """Zone overlay for a scene's assets; the still is read once per cache entry."""
    still = assets.get('still') or assets.get('poster')
    key = (assets.get('id'), still)
    with _ZONE_LOCK:
        if key in _ZONE_CACHE:
            _ZONE_CACHE.move_to_end(key)
            return _ZONE_CACHE[key]
    built = _build_zones(dict(assets))
    with _ZONE_LOCK:
        _ZONE_CACHE[key] = built
        while len(_ZONE_CACHE) > _ZONE_LIMIT:
            _ZONE_CACHE.popitem(last=False)
    return built


# ---- reading the existing music player --------------------------------------

_FILTER_LOCK = threading.Lock()
_FILTER_USERS = {}


def _ipc_errors():
    import mpv_ipc
    return (OSError, ValueError, mpv_ipc.Rejected, mpv_ipc.Closed)


def _acquire_filter(socket_path):
    """Add the level filter to the player unless another sampler already holds it.

    The lock is held across the IPC call, so a sampler stopping on one thread
    can never remove the filter a sampler starting on another has just counted on.
    """
    import mpv_ipc
    key = str(socket_path)
    with _FILTER_LOCK:
        if not _FILTER_USERS.get(key):
            try:
                mpv_ipc.call(socket_path,
                             ['af', 'add', '@%s:lavfi=[asetnsamples=n=2048,astats=metadata=1:reset=1]'
                              % FILTER_LABEL], timeout=1)
            except _ipc_errors():
                return False
        _FILTER_USERS[key] = _FILTER_USERS.get(key, 0) + 1
    return True


def _release_filter(socket_path):
    import mpv_ipc
    key = str(socket_path)
    with _FILTER_LOCK:
        users = _FILTER_USERS.get(key, 0)
        if users > 1:
            _FILTER_USERS[key] = users - 1
            return
        _FILTER_USERS.pop(key, None)
        try:
            mpv_ipc.call(socket_path, ['af', 'remove', '@' + FILTER_LABEL], timeout=1)
        except _ipc_errors():
            pass


LEVELS = 32                    # the overlay is drawn at one of these opacities (a 0.8 % zone-gain step)
STATUS_SECONDS = 1.            # the sampler's heartbeat for inspect while active (stale after 3 s)
UNAVAILABLE_SECONDS = 10.      # mpv may have no level for a while (a seek, a file change, a load): zero, then give up


def quantize(opacity):
    """The drawn opacity level (0..LEVELS) for an envelope opacity."""
    return int(round(_clamp(opacity) * LEVELS))


def scaled_rgba(rgba, level):
    """Premultiplied RGBA bytes at `level`/LEVELS opacity (every channel scales the same)."""
    factor = _clamp(level / LEVELS)
    table = bytes(int(round(value * factor)) for value in range(256))
    return bytes(rgba).translate(table)


def screen_tiles(tiles, source_size, width, height, focal=(.5, .42)):
    """Glow tiles resampled to a cover-fitted picture of `width` x `height` pixels.

    `tiles` are (premultiplied white RGBA bytes, (w, h), rect in source pixels). Returns
    [(premultiplied white 4-byte pixels, (w, h), (left, top))] on whole pixels, inside the widget."""
    from PIL import Image
    source_w, source_h = source_size
    if not source_w or not source_h or not width or not height:
        return []
    ratio = source_w / source_h
    draw_w, draw_h = (width, width / ratio) if width / ratio >= height else (height * ratio, height)
    x0, y0 = -(draw_w - width) * focal[0], -(draw_h - height) * focal[1]
    scale = draw_w / source_w
    placed = []
    for rgba, (tile_w, tile_h), (left, top, right, bottom) in tiles:
        box = (round(x0 + left * scale), round(y0 + top * scale), round(x0 + right * scale), round(y0 + bottom * scale))
        if box[2] <= box[0] or box[3] <= box[1]:
            continue
        alpha = Image.frombytes('RGBA', (tile_w, tile_h), bytes(rgba)).getchannel('A')
        alpha = alpha.resize((box[2] - box[0], box[3] - box[1]), Image.Resampling.BILINEAR)
        # Clip to the widget: nothing is drawn outside the picture.
        inside = (max(0, box[0]), max(0, box[1]), min(width, box[2]), min(height, box[3]))
        if inside[2] <= inside[0] or inside[3] <= inside[1]:
            continue
        alpha = alpha.crop((inside[0] - box[0], inside[1] - box[1], inside[2] - box[0], inside[3] - box[1]))
        placed.append((Image.merge('RGBA', [alpha] * 4).tobytes(), alpha.size, inside[:2]))
    return placed


class LevelSampler:
    """Read the music player's level and run the light envelope, off the GTK thread.

    The worker reads ``af-metadata`` from the existing socket, advances the
    envelope, and calls ``on_level(level)`` only when the drawn opacity level
    changes, so the GTK thread does work only for a visible change. When the
    player pauses, goes idle or goes away, the light first settles to zero
    (``on_level(0)``), then the worker ends and calls ``on_end(reason)``.
    ``socket_path`` may be a callable that resolves the music socket on the
    worker. A sampler reads one player: when it goes away (a room change
    replaces it) the sampler ends, and the window starts one for the next
    player. While mpv answers but has no level (a seek, a file change), the
    level is zero for up to UNAVAILABLE_SECONDS. While running, the worker
    writes the inspect report set with ``report()`` once a second.
    """

    def __init__(self, socket_path, rate=SAMPLE_HZ, on_level=None, on_end=None):
        self.resolve = socket_path if callable(socket_path) else (lambda: socket_path)
        self.socket = None
        self.interval = 1. / max(1, rate)
        self.on_level, self.on_end = on_level, on_end
        self.stop_event = threading.Event()
        self.thread = None
        self.lock = threading.Lock()
        self.envelope = Envelope(time.monotonic())
        self.drawn = 0
        self._latest = {'level': 0., 'playing': False, 'ok': False, 'at': 0.}
        self._times = collections.deque()
        self._report = None
        self.error = ''
        self.healthy = False     # it has read a level from the player
        self.player = None       # which player the window started it for (living_light.player_identity)

    def start(self):
        if self.thread is not None and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run, name='living-light-level', daemon=True)
        self.thread.start()

    def stop(self):
        """Stop at once; after this returns the worker writes no further report."""
        with self.lock:
            self.stop_event.set()
            self._report = None

    def report(self, value):
        """The inspect record the worker refreshes while it runs (None: none)."""
        with self.lock:
            if not self.stop_event.is_set():
                self._report = dict(value) if value else None

    def latest(self):
        with self.lock:
            return dict(self._latest)

    def rate(self):
        now = time.monotonic()
        with self.lock:
            while self._times and now - self._times[0] > 2.:
                self._times.popleft()
            if len(self._times) < 2:
                return 0.
            span = self._times[-1] - self._times[0]
            return (len(self._times) - 1) / span if span > 0 else 0.

    def _publish(self, level, playing, ok):
        now = time.monotonic()
        with self.lock:
            self._latest = {'level': level, 'playing': playing, 'ok': ok, 'at': now}
            if ok and playing:
                self._times.append(now)

    def _advance(self, level, playing):
        drawn = quantize(self.envelope.update(time.monotonic(), level, playing))
        if drawn != self.drawn and not self.stop_event.is_set():
            self.drawn = drawn
            if self.on_level is not None:
                self.on_level(drawn)

    def _heartbeat(self, last):
        now = time.monotonic()
        if now - last < STATUS_SECONDS:
            return last
        rate = round(self.rate(), 1)
        with self.lock:
            if self._report is None or self.stop_event.is_set():
                return now
            value = dict(self._report, rate=rate, sample_rate=rate)
        # Already off the GTK thread: write it here rather than through another thread.
        _write_unless_stopped(value, self.stop_event)
        return now

    def _settle(self):
        """Ramp the light down to zero, reading nothing from the player: a smooth ramp at the
        release limits (under half a second from full), not the envelope's slower tail."""
        opacity = self.envelope.opacity
        while self.drawn and not self.stop_event.wait(self.interval):
            opacity = max(0., opacity - min(MAX_RELEASE_STEP, MAX_RELEASE_OPACITY_RATE * self.interval))
            drawn = quantize(opacity)
            if drawn != self.drawn and not self.stop_event.is_set():
                self.drawn = drawn
                if self.on_level is not None:
                    self.on_level(drawn)
        self.envelope.reset(time.monotonic())

    def _attach(self):
        """Resolve the music socket and take the level filter there; False when that fails."""
        try:
            path = self.resolve()
        except _ipc_errors():
            path = None
        if path is None:
            self.error = 'no music player'
            return False
        self.socket = Path(path)
        if not _acquire_filter(self.socket):
            self.error = 'the music player did not accept the level filter'
            self.socket = None
            return False
        return True

    def _detach(self):
        if self.socket is not None:
            _release_filter(self.socket)
            self.socket = None

    def _run(self):
        import mpv_ipc
        reason = 'stopped'
        try:
            if not self._attach():
                self._publish(0., False, False)
                reason = 'error'
                return
            with mpv_ipc.shared():
                checked = beat = float('-inf')
                unavailable = None       # since when mpv has had no level for us
                while not self.stop_event.is_set():
                    now = time.monotonic()
                    try:
                        # Pause and idle change slowly; the level is the hot path.
                        if now - checked >= .25:
                            pause = bool(mpv_ipc.call(self.socket, ['get_property', 'pause'], timeout=.3))
                            idle = bool(mpv_ipc.call(self.socket, ['get_property', 'idle-active'], timeout=.3))
                            checked = now
                            if pause or idle:
                                self._publish(0., False, True)
                                reason = 'paused'
                                break
                        metadata = mpv_ipc.call(
                            self.socket, ['get_property', 'af-metadata/' + FILTER_LABEL], timeout=.3)
                        unavailable, self.healthy = None, True
                    except mpv_ipc.Rejected as error:
                        # mpv answers but has no level now (a seek, a file change, a load): silence, for a while.
                        self.error = str(error) or type(error).__name__
                        unavailable = now if unavailable is None else unavailable
                        if now - unavailable > UNAVAILABLE_SECONDS:
                            self._publish(0., False, False)
                            reason = 'error'
                            break
                        metadata = None
                    except (OSError, ValueError, mpv_ipc.Closed) as error:
                        # The player is gone (replaced by a room change, or it exited).
                        self.error = str(error) or type(error).__name__
                        self._publish(0., False, False)
                        reason = 'error'
                        break
                    level = metadata_level(metadata)
                    self._publish(level, True, metadata is not None)
                    self._advance(level, True)
                    beat = self._heartbeat(beat)
                    self.stop_event.wait(self.interval)
                self._detach()
            self._settle()
        finally:
            self._detach()
            if not self.stop_event.is_set() and self.on_end is not None:
                self.on_end(reason)


# ---- inspect snapshot -------------------------------------------------------

def state_dir():
    return Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'listening-hub'


def status_path():
    return state_dir() / 'living-light.json'


def write_status(value):
    """Publish the window's runtime state for `listening-roomctl inspect` (atomic, quiet on failure)."""
    payload = dict(value)
    payload['updated'] = time.time()
    path = status_path()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(dir=path.parent, prefix='.living-light-')
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as output:
                json.dump(payload, output, sort_keys=True)
                output.write('\n')
            os.replace(name, path)
        finally:
            if os.path.exists(name):
                os.unlink(name)
    except OSError:
        pass


_status_lock = threading.Lock()
_write_lock = threading.Lock()   # one write at a time: the writer thread's and the sampler's heartbeat
_status_pending = None   # the newest report not yet written
_status_writer = None    # the thread writing it; it ends as soon as nothing is pending


def publish_status(value):
    """Queue inspect's report without touching the disk: a short-lived writer thread writes the newest
    value (reports from the GTK thread and the sampler keep their order; superseded ones are skipped)."""
    global _status_pending, _status_writer
    with _status_lock:
        _status_pending = dict(value)
        if _status_writer is None:
            _status_writer = threading.Thread(target=_write_pending, name='living-light-status', daemon=True)
            _status_writer.start()


def _write_pending():
    global _status_pending, _status_writer
    while True:
        with _status_lock:
            value, _status_pending = _status_pending, None
            if value is None:
                _status_writer = None
                return
        with _write_lock:
            write_status(value)


def _write_unless_stopped(value, stopped):
    """A sampler's heartbeat, written on its own thread. The check is made under the write lock, so a
    report the window queues after stopping the sampler is always written after any heartbeat."""
    with _write_lock:
        if not stopped.is_set():
            write_status(value)


def flush_status(timeout=2.):
    """Wait for queued reports to be written (tests and shutdown)."""
    with _status_lock:
        writer = _status_writer
    if writer is not None:
        writer.join(timeout)


def read_status(now=None):
    try:
        value = json.loads(status_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    updated = value.get('updated')
    if not isinstance(updated, (int, float)) or isinstance(updated, bool):
        value['stale'] = True
    else:
        value['stale'] = abs((time.time() if now is None else now) - updated) > _MAX_STATUS_AGE
    return value


_REASON_CODES = {'preference': 'preference', 'reduced motion': 'reduced_motion',
                 'no zones': 'no_zones', 'no level': 'no_level'}


def _record(state, reason, rate, zones):
    record = {'state': state, 'rate': float(rate), 'zones': int(zones),
              'sample_rate': float(rate), 'zone_count': int(zones)}
    if reason:
        record['reason'] = reason
        record['reason_code'] = _REASON_CODES.get(reason, reason.replace(' ', '_'))
    return record


def _off(reason, zones):
    return _record('off', reason, 0., zones)


def inspect_status(snapshot=None, now=None):
    """The `living_light` record for inspect, combining settings with the window's last report."""
    snapshot = snapshot or {}
    settings = snapshot.get('settings') or {}
    active = snapshot.get('active') or {}
    preset = ((active.get('picture') or {}).get('preset_id'))
    scene = _scene_for_preset(preset)
    zones = len(light_effects(scene))
    music = ((snapshot.get('layers') or {}).get('music') or {})
    playing = level_source(music)
    if not bool(settings.get('living_light', True)):
        return _off('preference', zones)
    if bool(settings.get('reduced_motion')):
        return _off('reduced motion', zones)
    if not playing:
        return _off('no level', zones)
    if scene is not None and zones <= 0:
        return _off('no zones', 0)
    status = read_status(now=now)
    # The window writes a state that is not active once, on the change; only "active" needs the heartbeat.
    if status is not None and (not status.get('stale') or status.get('state') in ('idle', 'off')):
        zone_count = status.get('zones')
        if not isinstance(zone_count, int) or isinstance(zone_count, bool):
            zone_count = zones
        state = status.get('state')
        if state not in ('active', 'idle', 'off'):
            state = 'idle'
        rate = status.get('rate')
        if not isinstance(rate, (int, float)) or isinstance(rate, bool):
            rate = 0.
        if not (isinstance(zone_count, int) and not isinstance(zone_count, bool)) or zone_count < 0:
            zone_count = zones
        reason = str(status['reason']) if status.get('reason') else None
        return _record(state, reason, rate, zone_count)
    if zones <= 0:
        return _off('no zones', 0)
    return _record('idle', 'waiting for level', 0., zones)
