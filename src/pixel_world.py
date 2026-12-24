"""Compile a painting's optional world.json into bounded spatial effects.

The causal graph knows nothing of pixels. All addresses below come from the
original indexed plate, so a change of illumination cannot move a boundary.
"""
import json

import numpy as np

from pixel_catalogue import REGION, _keys, _number, _require, _rgb, _slug, _unique, validate_region
from pixel_timeline import AXES, Timeline

SCHEMA = 'listening-room.pixel-world/v1'
MAX_BYTES = 256 * 1024
MAX_SAMPLES = 4_000_000


def source(directory):
    path = directory / 'world.json'
    _require(not path.is_symlink(), 'expected a regular world.json')
    if not path.exists():
        return None
    _require(path.is_file(), 'expected a regular world.json')
    with path.open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    _require(len(raw) <= MAX_BYTES, 'world.json is too large')
    return raw


def encode(spec):
    """Use one representation for preflight and publication of an edited sidecar."""
    raw = (json.dumps(spec, ensure_ascii=False, allow_nan=False, separators=(',', ':')) + '\n').encode()
    _require(len(raw) <= MAX_BYTES, 'world.json is too large')
    return raw


def read(directory, scene):
    raw = source(directory)
    if raw is None:
        return None
    try:
        return World(json.loads(raw.decode('utf-8'), object_pairs_hook=_unique), scene)
    except RecursionError as exc:
        raise ValueError('world.json nesting too deep') from exc


def _colour(effect, at):
    """Build a tiny transfer table at sample time, even for a very large field."""
    op, signal = effect['op'], effect['signal']
    if op == 'add':
        delta, neutral = effect['delta'], effect['neutral']
        _require(isinstance(delta, list) and len(delta) == 3 and
                 all(_number(v, -255, 255, True) for v in delta) and _number(neutral, 0, 1),
                 'add needs signed RGB delta and neutral level')
        shift = np.array(delta)
    else:
        _require(_rgb(effect['color']) and _number(effect['strength'], 0, 1), 'invalid tint')
        shift = (np.array(effect['color']) - np.arange(256)[:, None]) * effect['strength']
        neutral = 0

    def apply(pixels, state):
        level = state.values[signal] - neutral
        if not level:
            return
        table = np.rint(np.arange(256)[:, None] + level * shift).clip(0, 255).astype(np.uint8)
        for channel in range(3):
            values = pixels[:, channel]
            values[at] = table[values[at], channel]
    return apply


def _patch(effect, at, scene):
    """Reveal registered backing pixels from a clean part of the same plate."""
    offset, rows = effect['offset'], effect['rows']
    w, h = scene.width, scene.height
    _require(isinstance(offset, list) and len(offset) == 2 and
             all(_number(v, 1-limit, limit-1, True) for v, limit in zip(offset, (w, h))) and
             isinstance(rows, list) and len(rows) == 2 and
             all(_number(v, 0, h-1, True) for v in rows) and rows[0] < rows[1], 'invalid patch geometry')
    dx, dy = offset
    y, x = np.divmod(at, w)
    _require(0 <= x.min()+dx and x.max()+dx < w and 0 <= y.min()+dy and y.max()+dy < h,
             'patch source outside plate')
    top, bottom = rows
    _require(top <= y.min() and y.max() <= bottom, 'region outside patch rows')
    # Adjacent materials can share the same reveal front with different sources.
    position = ((y-top) / (bottom-top)).astype(np.float32)
    backing = scene.base[at + dy*w + dx].view(np.uint8).reshape(-1, 4)[:, :3].astype(np.float32)
    signal = effect['signal']

    def apply(pixels, state):
        level = state.values[signal]
        if level == 0:
            return
        alpha = (level * 9 - position * 8).clip(0, 1)[:, None]
        rgb = pixels[at, :3]
        pixels[at, :3] = np.rint(rgb + (backing - rgb)*alpha)
    return apply


def _wave(effect, at, width, height):
    """A finite train of crests. Sort once, then touch only the active front."""
    origin, speed, depth = effect['origin'], effect['speed'], effect['depth_ms']
    _require(isinstance(origin, list) and len(origin) == 2 and
             all(_number(v, 0, limit-1, True) for v, limit in zip(origin, (width, height))) and
             _number(speed, -4096, 4096) and abs(speed) >= 1 and
             _number(depth, 0, 120000, True) and _rgb(effect['color']), 'invalid wave geometry or color')
    event, signal = effect['event'], effect['signal']
    y, x = np.divmod(at, width)
    z = np.clip((y - origin[1]) / max(1, height-origin[1]), 0, 1)
    grain = ((x * 193 + y * 971 + (x // 7) * 389) % 1021) / 1021
    delay = ((x-origin[0]) * (1000 / speed) + depth * (.7*z + .3*z*z) +
             170*np.sin(.07*y) + 330*(grain-.5)).round().astype(np.int32)
    order = np.argsort(delay)
    delay, at = delay[order], at[order]
    ink = ((.38 + .62 * grain[order, None]) * np.array(effect['color'])).astype(np.float32)
    t = np.arange(14001) / 1000
    profile = np.zeros_like(t)
    for k in range(6):
        d = (t - .55 - 1.42*k - .09*k*k) / (.24 + k*.035)
        profile += .79**k * (np.exp(-d*d) - .48*np.exp(-.54*(d-1.56)**2))
    profile = profile.astype(np.float32)

    def apply(pixels, state):
        age = state.ages.get(event)
        if age is None or age < delay[0] or age > int(delay[-1]) + 14000:
            return
        first, end = delay.searchsorted([age - 14000, age + 1])
        addresses = at[first:end]
        level = profile[age - delay[first:end]] * state.values[signal]
        rgb = pixels[addresses, :3] + ink[first:end] * level[:, None]
        pixels[addresses, :3] = np.rint(rgb).clip(0, 255)
        return addresses  # The active front is a small part of the full mask.
    return apply


class World(Timeline):
    def __init__(self, spec, scene, *, previous=None):
        # The input snapshot stays immutable. Reuse geometry only on this plate.
        self.spec = spec
        self._plate = scene.base
        if previous is not None and previous._plate is not scene.base:
            previous = None
        _keys(spec, {'schema', 'size', 'timeline', 'markers', 'regions', 'effects'}, 'world', {'snow_gain'})
        _require(spec['schema'] == SCHEMA and spec['size'] == scene.spec['size'] and
                 all(type(v) is int for v in spec['size']), 'invalid world schema or plate size')
        super().__init__(spec['timeline'])
        signals = self.signal_names.union(AXES)
        self.snow_gain = spec.get('snow_gain')
        if 'snow_gain' in spec:
            _require(_slug(self.snow_gain) and self.snow_gain in signals, 'unknown snow_gain')
        markers = spec['markers']
        _require(isinstance(markers, list) and len(markers) <= 64, 'invalid world markers')
        self.markers = {}
        for marker in markers:
            _keys(marker, {'at_ms', 'title'}, 'marker')
            time, title = marker['at_ms'], marker['title']
            _require(_number(time, 0, self.duration_ms-1, True) and time not in self.markers and
                     isinstance(title, str) and 1 <= len(title) <= 96 and title.isprintable() and title.strip(),
                     'invalid or duplicate world marker')
            self.markers[time] = title
        self.markers = dict(sorted(self.markers.items()))
        regions, effects = spec['regions'], spec['effects']
        _require(isinstance(regions, dict) and len(regions) <= 32 and
                 isinstance(effects, list) and len(effects) <= 64, 'invalid world regions or effects')
        masks = self._masks = {}
        remaining = MAX_SAMPLES
        for name, region in regions.items():
            _require(_slug(name), 'invalid region name')
            _keys(region, {'area'}, name, REGION)
            validate_region(region, name, spec['size'])
            if previous and region == previous.spec['regions'].get(name):
                masks[name] = previous._masks[name]
            else:
                masks[name] = np.flatnonzero(scene.mask(dict(region, id=name))).astype(np.int32)
            remaining -= len(masks[name])
            _require(remaining >= 0, 'too many world region pixels')
        fields = {'add': {'delta', 'neutral'}, 'tint': {'color', 'strength'},
                  'patch': {'offset', 'rows'}, 'wave': {'event', 'color', 'origin', 'speed', 'depth_ms'}}
        self._effects = []
        remaining = MAX_SAMPLES
        for index, effect in enumerate(effects):
            op = effect.get('op') if isinstance(effect, dict) else None
            _require(isinstance(op, str) and op in fields, 'unknown world effect')
            _keys(effect, {'op', 'signal', 'region'} | fields[op], op)
            name, signal = effect['region'], effect['signal']
            _require(_slug(name) and name in masks and _slug(signal) and signal in signals,
                     'unknown world region or signal')
            at = masks[name]
            remaining -= len(at)
            _require(remaining >= 0, 'too many world effect pixels')
            if op == 'wave':
                _require(_slug(effect['event']) and effect['event'] in self.event_ids, 'unknown wave event')
            if (previous and index < len(previous._effects) and at is previous._masks.get(name)
                    and encode(effect) == encode(previous.spec['effects'][index])):
                program = previous._effects[index]
            elif op == 'wave':
                program = _wave(effect, at, scene.width, scene.height)
            elif op == 'patch':
                program = _patch(effect, at, scene)
            else:
                program = _colour(effect, at)
            self._effects.append(program)

    def paint(self, out, state, trace=None):
        pixels = out.view(np.uint8).reshape(-1, 4)
        for index, effect in enumerate(self._effects):
            front = effect(pixels, state)
            if trace is not None:
                trace.effect(index, pixels, front)
