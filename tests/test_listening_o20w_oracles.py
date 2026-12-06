"""Independent acceptance oracles for O20W (weather in situ), criteria 1-8 of the O20W section of
docs/plans/listening-room-feedback-2026-12-06.md.

Owned by the O20W acceptance author, written from the criteria and the paintings alone, not from the
implementation. The operator found the 2.9.2 snowfall over Long chant "not particularly realistic or in-situ".
Two kinds of test live here:

* ORACLES: pure functions that judge a *rig* (something that renders a frame of a room's plate with the weather
  on and off at a given season, hour and time) and return (ok, detail). The same functions judge the Pillow
  rendition (``room_hours.compose``) here and the real window's layer in tests/probes/listening-o20w-acceptance.py.
  Each oracle has NEGATIVE CONTROLS (a synthetic rig that violates it, and one that complies), so the oracles
  are tested before the feature exists and the tests below cannot be passed by an oracle that cannot fail.
* PRODUCT checks (``O20W*Tests``): the oracles applied to ``room_hours.compose``. These FAIL on main.

Everything is measured, never read from the implementation's own tables:
* Particle pixels = |frame with weather - frame without| over the same plate, season, hour and room, at any t.
* The open-air masks are REFERENCE masks drawn here by hand from the paintings (src/artwork, the Long chant
  still) as normalised polygons: ``air`` is every defensible open-air pixel (sky, haze, water, distant
  trees, but no tower, island, branch, trunk, frame, wall, rail, figure or foreground object), ``sky`` is the
  part that is unmistakably open sky. The implementer's tables are never read.
* Depth layers, sway, rows, pop-in and gusts are measured by detecting flakes (connected components of the
  particle pixels), tracking them frame to frame (Hungarian matching) and analysing the tracks.

ORACLE CONTRACT (the only surface assumed beyond what main has; recorded in the plan under
"### O20W acceptance revisions"):
  OC1  room_hours.compose(image, phase, season=None, room_id=None, t=0.0) renders what Now draws, weather
       included, as a pure, deterministic function of its arguments and t (no wall clock, no frame counter,
       no random state kept between calls); season=None is weather off with the hour grade unchanged. Any
       image size; masks, depth layers, wind and light follow the image. The ``regions`` argument is not used.
       Long chant's image is the painting without letterbox bars (about 2.33:1).
  OC2  room_hours.MAX_PARTICLES (the ceiling at 3440x1440) and room_hours.FRAME_BUDGET_MS (the stated
       weather draw budget at 3440x1440 that set it) exist; the module docstring or code states the reasoning.
  OC3  src/bundled_scenes/long-chant-ritual/{sky,envelope,depth}.png are the release's maps (8-bit
       grayscale, native painting size, sky 255 = open air, depth 255 = nearest) and the weather follows them.
  OC4  Local light is sampled from the plate image given to compose (blurred), not from a precomputed map.
  (Window probe only) HoursLayer.started is the monotonic origin of the weather clock, do_snapshot(snapshot)
       draws the weather at monotonic() - started, and _weather(snapshot, width, height) draws one frame.

Author-set numbers (the criteria say "slowly", "convincing", "at most 1 px"; each is named where used):
  AA_PX 1 + 0.4 % of the width    the masks are hand-drawn: 1 px antialiasing plus a drawing tolerance
  THRESHOLD 8                      a pixel belongs to a particle when any channel moved by more than 8/255
  FPS 20                           the window's frame clock (FRAME_MS = 50)
  SWAY_BAND 0.25-1.6 Hz            the criterion's 0.3-1.5 Hz with a tolerance for a short FFT
  DENSITY 100 flakes at once       "convincing density" on Long chant at 1915 px, reading the old 60 as too few
  POP_ALLOWED 3 % of tracks        tracking noise (merging and separating flakes) is not a pop-in
"""
import hashlib
import math
from pathlib import Path
import sys
import unittest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / 'src'
sys.path.insert(0, str(SRC))

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
from scipy import ndimage  # noqa: E402
from scipy.optimize import linear_sum_assignment  # noqa: E402
from scipy.spatial.distance import cdist  # noqa: E402
from scipy.stats import spearmanr  # noqa: E402

import room_hours  # noqa: E402

THRESHOLD = 8
FPS = 20
SWAY_BAND = (0.25, 1.6)
DENSITY = 100
POP_ALLOWED = 0.03
TRACK_SECONDS = 12
LONG_CHANT = 'scene-long-chant-ritual'
CHANT_DIR = SRC / 'bundled_scenes' / 'long-chant-ritual'
PAINTED = ('room-northern-quiet', 'room-after-hours')
RAIN_ROOMS = ('room-midnight-library', 'room-night-drive')


# -- reference masks, drawn by hand from the paintings ----------------------------------------------------------

def rect(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


# Coordinates are fractions of the painting (Long chant: the painting without its letterbox bars; the still is
# 1440x810 with the painting on rows 96-713). Drawn by viewing each painting under a 5 % grid.
REFERENCE = {
    LONG_CHANT: {
        # Dark storm sky and haze between the castle (left), the great tower (x 0.25-0.405), the middle tower, the
        # floating island (x 0.61-0.745, from y 0.05) and the right tower (from y 0.22). Valley floor and everything
        # below the horizon silhouette is excluded.
        'air': [rect(0.0, 0.0, 0.153, 0.012),
                [(0.153, 0.0), (0.248, 0.0), (0.248, 0.222), (0.19, 0.222), (0.19, 0.178), (0.175, 0.178),
                 (0.173, 0.24), (0.158, 0.24), (0.153, 0.085)],
                rect(0.408, 0.0, 0.485, 0.25), rect(0.485, 0.0, 0.545, 0.11), rect(0.545, 0.0, 0.612, 0.24),
                rect(0.612, 0.0, 0.745, 0.05), rect(0.745, 0.0, 0.865, 0.28), rect(0.865, 0.0, 1.0, 0.22)],
        'sky': [rect(0.20, 0.0, 0.24, 0.15), rect(0.42, 0.0, 0.47, 0.12), rect(0.56, 0.0, 0.60, 0.10),
                rect(0.75, 0.0, 0.85, 0.12), rect(0.955, 0.0, 1.0, 0.10)],
    },
    'room-northern-quiet': {
        # Open sky right of the great pine's branches (tips at x 0.49) and left of the spruce group (from x 0.69),
        # the far forest and the mist over it, and the lake. The pine, its needles, the right spruces, moss, rocks,
        # reeds and the small pine on the right are excluded.
        'air': [rect(0.50, 0.0, 0.69, 0.47), rect(0.69, 0.0, 0.72, 0.29), rect(0.72, 0.0, 0.84, 0.18),
                rect(0.84, 0.0, 0.96, 0.04), rect(0.20, 0.31, 0.50, 0.47), rect(0.18, 0.47, 0.69, 0.62),
                rect(0.69, 0.47, 0.86, 0.60)],
        'sky': [rect(0.52, 0.0, 0.68, 0.25)],
    },
    'room-after-hours': {
        # Everything right of the building and above the railing's top rail: sky, moon, the skyline and the air in
        # front of it. The building with its window, the roof overhang, the rail, posts and floor are excluded.
        'air': [[(0.215, 0.0), (1.0, 0.0), (1.0, 0.625), (0.76, 0.575), (0.215, 0.585)]],
        'sky': [rect(0.30, 0.0, 0.90, 0.28)],
    },
}


def raster(shapes, width, height):
    image = Image.new('L', (width, height), 0)
    draw = ImageDraw.Draw(image)
    for polygon in shapes:
        draw.polygon([(x * width, y * height) for x, y in polygon], fill=255)
    return np.asarray(image) > 127


def reference_mask(room, kind, width, height):
    shapes = REFERENCE.get(room, {}).get(kind, [])
    return raster(shapes, width, height) if shapes else np.zeros((height, width), bool)


def tolerance_px(width):
    return 1 + round(0.004 * width)


def dilate(mask, radius):
    return ndimage.maximum_filter(mask, size=2 * radius + 1) if radius else mask


# -- plates and rigs --------------------------------------------------------------------------------------------

def painting(room):
    if room == LONG_CHANT:
        return Image.open(CHANT_DIR / 'still.png').convert('RGB').crop((0, 96, 1440, 714))
    name = room.removeprefix('room-')
    for suffix in ('.jpg', '.png'):
        path = SRC / 'artwork' / (name + suffix)
        if path.exists():
            return Image.open(path).convert('RGB')
    raise FileNotFoundError(room)


def fit_width(image, width):
    return image.resize((width, round(width * image.height / image.width)), Image.LANCZOS)


def luminance(array):
    return (np.asarray(array, dtype=float)[..., :3] / 255.0) @ [0.2126, 0.7152, 0.0722]


def ramp_plate(width, height):
    """A plate with no content at all: luminance rising 0.05 to 0.9 from left to right, warm."""
    x = np.linspace(0.05, 0.9, width)[None, :, None] * np.ones((height, 1, 3))
    return Image.fromarray((x * np.array([255, 240, 215])).clip(0, 255).astype(np.uint8))


class PillowRig:
    """Frames from room_hours.compose: ``render(season, phase, t) -> (on, off)`` as uint8 RGB arrays."""
    kind = 'pillow'

    def __init__(self, room, width=960, plate=None, tag=None):
        self.room = room
        self.image = plate if plate is not None else fit_width(painting(room), width)
        self.width, self.height = self.image.size
        self.size = self.image.size
        self.plate = np.asarray(self.image)
        self.air = reference_mask(room, 'air', self.width, self.height)
        self.sky = reference_mask(room, 'sky', self.width, self.height)
        self.key = (room, self.width, self.height, tag or 'painting')
        self._off = {}

    def off(self, phase):
        if phase not in self._off:
            self._off[phase] = np.asarray(room_hours.compose(self.image, phase, None, room_id=self.room, t=0.0))
        return self._off[phase]

    def render(self, season, phase, t):
        on = np.asarray(room_hours.compose(self.image, phase, season, room_id=self.room, t=float(t)))
        return on, self.off(phase)


class SyntheticRig:
    """A weather renderer of our own, for the oracles' negative controls: ``particles(t)`` returns dicts with x, y
    (pixels), r (radius), a (alpha 0-1), blur (extra radius), colour (0-1 RGB)."""
    kind = 'synthetic'

    def __init__(self, particles, width=480, height=240, air=None, plate_value=60):
        self.particles = particles
        self.width, self.height, self.size = width, height, (width, height)
        self.plate = np.full((height, width, 3), plate_value, np.uint8)
        self.air = np.ones((height, width), bool) if air is None else air
        self.sky = self.air
        self.key = ('synthetic', id(self))

    def render(self, season, phase, t):
        off = self.plate
        on = off.astype(float)
        for p in self.particles(t):
            if p['a'] <= 0:
                continue
            blur = p.get('blur', 0.0)
            stretch = p.get('stretch', 1.0)
            radius = p['r'] + blur
            reach = int(radius * stretch) + 3
            x0, x1 = max(0, int(p['x']) - reach), min(self.width, int(p['x']) + reach + 1)
            y0, y1 = max(0, int(p['y']) - reach), min(self.height, int(p['y']) + reach + 1)
            if x1 <= x0 or y1 <= y0:
                continue
            yy, xx = np.mgrid[y0:y1, x0:x1]
            d = np.hypot(xx - p['x'], (yy - p['y']) / stretch)
            cover = np.clip((radius + 0.5 - d) / (1.0 + blur), 0, 1) * p['a']
            colour = np.array(p.get('colour', (1, 1, 1))) * 255
            on[y0:y1, x0:x1] = on[y0:y1, x0:x1] * (1 - cover[..., None]) + colour * cover[..., None]
        return on.clip(0, 255).astype(np.uint8), off


# -- measurement: flakes, tracks ---------------------------------------------------------------------------------

def difference(on, off):
    return np.abs(on.astype(np.int16) - off.astype(np.int16)).max(axis=2)


def detect(on, off, plate_lum=None):
    """Flakes in one frame: arrays x, y (centroid), area, energy, peak, soft, aspect, lum, r, b, offlum."""
    d = difference(on, off)
    mask = d > THRESHOLD
    label, count = ndimage.label(mask, np.ones((3, 3)))
    empty = {k: np.zeros(0) for k in ('x', 'y', 'area', 'energy', 'peak', 'soft', 'aspect', 'lum', 'red', 'blue',
                                       'offlum')}
    if not count:
        return empty
    index = np.arange(1, count + 1)
    yy, xx = np.mgrid[0:d.shape[0], 0:d.shape[1]]
    w = d.astype(float)
    energy = ndimage.sum(w, label, index)
    cx = ndimage.sum(w * xx, label, index) / energy
    cy = ndimage.sum(w * yy, label, index) / energy
    sxx = ndimage.sum(w * xx * xx, label, index) / energy - cx ** 2
    syy = ndimage.sum(w * yy * yy, label, index) / energy - cy ** 2
    sxy = ndimage.sum(w * xx * yy, label, index) / energy - cx * cy
    trace, det = sxx + syy, sxx * syy - sxy ** 2
    gap = np.sqrt(np.maximum(trace ** 2 / 4 - det, 0))
    major, minor = trace / 2 + gap + 1e-6, np.maximum(trace / 2 - gap, 0) + 1e-3
    peak = ndimage.maximum(d, label, index)
    area = ndimage.sum(mask, label, index)
    soft = ndimage.sum(mask & (d < 0.7 * peak[np.maximum(label - 1, 0)]), label, index) / area
    lum = luminance(on)
    offl = luminance(off) if plate_lum is None else plate_lum
    return {'x': cx, 'y': cy, 'area': area, 'energy': energy, 'peak': peak, 'soft': soft,
            'aspect': np.sqrt(major / minor), 'lum': ndimage.maximum(lum, label, index),
            'red': ndimage.sum(w * on[..., 0], label, index) / energy / 255,
            'blue': ndimage.sum(w * on[..., 2], label, index) / energy / 255,
            'offlum': offl[np.clip(cy.astype(int), 0, d.shape[0] - 1), np.clip(cx.astype(int), 0, d.shape[1] - 1)]}


_CACHE = {}
FEATURES = ('area', 'energy', 'peak', 'soft', 'aspect', 'lum', 'red', 'blue', 'offlum')


def series(rig, season, phase, t0, seconds, fps=FPS):
    """Detections for frames t0, t0+1/fps, ... (cached per rig and arguments)."""
    key = ('series', rig.key, season, phase, round(t0, 3), seconds, fps)
    if key not in _CACHE:
        frames, energy = [], []
        union = np.zeros(rig.size[::-1], bool)
        for k in range(int(seconds * fps)):
            on, off = rig.render(season, phase, t0 + k / fps)
            moved = difference(on, off)
            union |= moved > THRESHOLD
            frames.append(detect(on, off))
            energy.append(float(moved.sum()))
        _CACHE[key] = (frames, np.array(energy), union)
    return _CACHE[key]


def track(frames, gate):
    """Link flakes across frames: Hungarian matching on distance (gate px), predicted by the last step."""
    done, active = [], []
    for k, frame in enumerate(frames):
        pts = np.c_[frame['x'], frame['y']]
        used = set()
        if active and len(pts):
            pred = np.array([[t['x'][-1] + t['vx'], t['y'][-1] + t['vy']] for t in active])
            cost = cdist(pred, pts)
            rows, cols = linear_sum_assignment(np.where(cost > gate, 1e6, cost))
            alive = []
            matched = set()
            for r, c in zip(rows, cols):
                if cost[r, c] > gate:
                    continue
                t = active[r]
                t['vx'], t['vy'] = pts[c][0] - t['x'][-1], pts[c][1] - t['y'][-1]
                t['frames'].append(k)
                for name in FEATURES:
                    t[name].append(frame[name][c])
                t['x'].append(pts[c][0])
                t['y'].append(pts[c][1])
                matched.add(r)
                used.add(c)
                alive.append(t)
            done.extend(t for r, t in enumerate(active) if r not in matched)
            active = alive
        else:
            done.extend(active)
            active = []
        for c in range(len(pts)):
            if c in used:
                continue
            t = {'frames': [k], 'x': [pts[c][0]], 'y': [pts[c][1]], 'vx': 0.0, 'vy': 0.0}
            for name in FEATURES:
                t[name] = [frame[name][c]]
            active.append(t)
    done.extend(active)
    for t in done:
        t['f0'] = t['frames'][0]
        for name in ('x', 'y') + FEATURES:
            t[name] = np.array(t[name], float)
    return done


def tracks_for(rig, season, phase, t0=0.0, seconds=TRACK_SECONDS):
    key = ('tracks', rig.key, season, phase, round(t0, 3), seconds)
    if key not in _CACHE:
        frames = series(rig, season, phase, t0, seconds)[0]
        _CACHE[key] = track(frames, gate=max(5.0, 0.014 * rig.height))
    return _CACHE[key]


# -- the oracles ------------------------------------------------------------------------------------------------

def sample_times(count, span=45.0):
    return [span * (k + 0.37) / count for k in range(count)]


def oracle_mask(rig, season, phase, times=None, need_sky=True):
    """Criterion 1: no particle pixel outside the reference air mask (1 px antialiasing plus the drawing
    tolerance), and the weather is really there (it covers part of the unmistakable sky)."""
    allowed = dilate(rig.air, tolerance_px(rig.width))
    outside = covered = 0
    touched = np.zeros(rig.size[::-1], bool)
    peak_pixels = 0
    for t in times or sample_times(10):
        on, off = rig.render(season, phase, t)
        moved = difference(on, off) > THRESHOLD
        outside += int((moved & ~allowed).sum())
        touched |= moved & rig.sky
        covered += int((moved & rig.sky).sum())
        peak_pixels = max(peak_pixels, int(moved.sum()))
    sky = int(rig.sky.sum())
    share = covered / max(1, sky) / len(times or sample_times(10))
    ok = outside == 0 and (not need_sky or (sky > 0 and share >= 0.0005 and peak_pixels > 0))
    return ok, 'particle pixels outside the open-air mask %d (must be 0); %d particle pixels at most per frame; ' \
        'mean share of the unmistakable sky covered per frame %.4f (needs 0.0005)' % (outside, peak_pixels, share)


def oracle_nothing(rig, season, phase, times=None):
    """A window that already shows rain (or a room with no open air) gets no weather at all."""
    most = 0
    for t in times or sample_times(6):
        on, off = rig.render(season, phase, t)
        most = max(most, int((difference(on, off) > THRESHOLD).sum()))
    return most == 0, '%d particle pixels at most in a frame (must be 0)' % most


def usable(tracks, minimum_frames):
    return [t for t in tracks if len(t['frames']) >= minimum_frames and
            np.all(np.diff(t['frames']) == 1)]


def oracle_depth(rig, season, phase, seconds=TRACK_SECONDS):
    """Criterion 2: at least three distance layers; far flakes small, slow, dim and sharp, near flakes large, fast,
    bright and blurred. Measured per tracked flake; compared across terciles of the size."""
    tracks = usable(tracks_for(rig, season, phase, seconds=seconds), 30)
    if len(tracks) < 12:
        return False, 'only %d flakes could be tracked for 1.5 s or more (needs 12)' % len(tracks)
    size = np.array([2 * math.sqrt(np.median(t['area']) / math.pi) for t in tracks])
    speed = np.array([abs(np.polyfit(np.arange(len(t['y'])), t['y'], 1)[0]) * FPS for t in tracks])
    alpha = np.array([np.median(t['peak'] / np.maximum(30.0, 255.0 * 0.7 - 255.0 * t['offlum'] * 0.7))
                      for t in tracks])
    soft = np.array([np.median(t['soft']) for t in tracks])
    aspect = np.array([np.median(t['aspect']) for t in tracks])
    order = np.argsort(size)
    third = len(order) // 3
    low, mid, high = order[:third], order[third:2 * third], order[-third:]
    med = lambda values, part: float(np.median(values[part]))   # noqa: E731
    layers = med(size, mid) / max(med(size, low), 1e-6) > 1.12 and med(size, high) / max(med(size, mid), 1e-6) > 1.12
    rho_speed = spearmanr(size, speed).statistic
    rho_alpha = spearmanr(size, alpha).statistic
    near_vs_far_size = med(size, high) / max(med(size, low), 1e-6)
    near_vs_far_speed = med(speed, high) / max(med(speed, low), 1e-6)
    near_vs_far_alpha = med(alpha, high) / max(med(alpha, low), 1e-6)
    blur = (med(soft, high) >= med(soft, low) + 0.05) or (med(aspect, high) >= 1.2 * med(aspect, low))
    ok = (layers and near_vs_far_size >= 1.6 and near_vs_far_speed >= 1.4 and near_vs_far_alpha >= 1.15
          and rho_speed >= 0.4 and rho_alpha >= 0.3 and blur)
    return bool(ok), ('%d flakes; size terciles %.1f/%.1f/%.1f px (3 distinct layers: %s; near/far >= 1.6: %.2f); '
                      'speed near/far >= 1.4: %.2f; opacity near/far >= 1.15: %.2f; rank corr size-speed %.2f '
                      '(>= 0.4), size-opacity %.2f (>= 0.3); blur near soft %.2f vs far %.2f or elongation %.2f vs '
                      '%.2f: %s' % (len(tracks), med(size, low), med(size, mid), med(size, high), layers,
                                    near_vs_far_size, near_vs_far_speed, near_vs_far_alpha, rho_speed, rho_alpha,
                                    med(soft, high), med(soft, low), med(aspect, high), med(aspect, low), blur))


def oracle_depth_map(rig, season, phase, depth, seconds=TRACK_SECONDS):
    """Criterion 2, last sentence: layers come from the room's depth map (255 nearest, same frame as the plate).
    Flakes over nearer parts of the map are larger. Only judged when the map varies where the weather falls."""
    tracks = usable(tracks_for(rig, season, phase, seconds=seconds), 30)
    if len(tracks) < 12:
        return False, 'only %d flakes tracked (needs 12)' % len(tracks)
    scaled = np.asarray(Image.fromarray(depth).resize(rig.size, Image.BILINEAR), float)
    under = np.array([scaled[int(np.clip(np.mean(t['y']), 0, rig.height - 1)),
                             int(np.clip(np.mean(t['x']), 0, rig.width - 1))] for t in tracks])
    size = np.array([np.median(t['area']) for t in tracks])
    if under.std() < 6.0:
        return True, 'the depth map is flat under the weather (std %.1f < 6 levels): nothing to follow' % under.std()
    rho = spearmanr(under, size).statistic
    return rho >= 0.25, 'rank correlation of depth under a flake and its size %.2f (needs 0.25; std of depth %.1f)' % (
        rho, under.std())


def oracle_sway(rig, season, phase, seconds=TRACK_SECONDS):
    """Criterion 3 (motion): shared slowly varying wind; per-flake sway at 0.3-1.5 Hz with random phase."""
    tracks = usable(tracks_for(rig, season, phase, seconds=seconds), 60)
    if len(tracks) < 8:
        return False, 'only %d flakes tracked for 3 s or more (needs 8)' % len(tracks)
    horizon = max(t['f0'] + len(t['x']) for t in tracks)
    steps = [[] for _ in range(horizon)]
    for t in tracks:
        for i, dx in enumerate(np.diff(t['x'])):
            steps[t['f0'] + i + 1].append(dx)
    wind = np.array([np.median(s) if len(s) >= 4 else 0.0 for s in steps])
    cumulative = np.cumsum(wind)
    freqs, phases, amps = [], [], []
    for t in tracks:
        n = len(t['x'])
        k = np.arange(n)
        residual = (t['x'] - t['x'][0]) - (cumulative[t['f0']:t['f0'] + n] - cumulative[t['f0']])
        residual = residual - np.polyval(np.polyfit(k, residual, 1), k)
        amps.append(float(residual.std()))
        spectrum = np.abs(np.fft.rfft(residual * np.hanning(n), 2048))
        grid = np.fft.rfftfreq(2048, 1.0 / FPS)
        band = (grid >= 0.1) & (grid <= 4.0)
        f = grid[band][np.argmax(spectrum[band])]
        times = (t['f0'] + k) / FPS
        basis = np.c_[np.cos(2 * np.pi * f * times), np.sin(2 * np.pi * f * times), np.ones(n)]
        a, b, _c = np.linalg.lstsq(basis, residual, rcond=None)[0]
        freqs.append(f)
        phases.append(math.atan2(b, a))
    freqs, phases, amps = np.array(freqs), np.array(phases), np.array(amps)
    seen = amps >= 0.12
    if seen.mean() < 0.5:
        return False, 'sway not measurable: only %.0f %% of %d flakes move sideways by 0.12 px or more' % (
            100 * seen.mean(), len(tracks))
    f, p = freqs[seen], phases[seen]
    inside = np.mean((f >= SWAY_BAND[0]) & (f <= SWAY_BAND[1]))
    spread = np.percentile(f, 90) - np.percentile(f, 10)
    resultant = abs(np.mean(np.exp(1j * p)))
    low = wind_lowpass_share(wind)
    ok = inside >= 0.8 and 0.4 <= np.median(f) <= 1.2 and spread >= 0.15 and resultant <= 0.5 and low >= 0.5
    return bool(ok), ('%d flakes, %d with measurable sway; %.0f %% sway inside 0.25-1.6 Hz (needs 80); median %.2f Hz '
                      '(0.4-1.2); 10-90 %% spread %.2f Hz (>= 0.15); phase concentration %.2f (<= 0.5 is random); '
                      'wind power below 0.3 Hz %.0f %% (needs 50)' % (len(tracks), int(seen.sum()), 100 * inside,
                                                                      np.median(f), spread, resultant, 100 * low))


def wind_lowpass_share(wind):
    if len(wind) < 40 or np.allclose(wind, wind.mean()):
        return 0.0
    spectrum = np.abs(np.fft.rfft(wind - wind.mean() * 0 - np.polyval(np.polyfit(np.arange(len(wind)), wind, 1),
                                                                      np.arange(len(wind))))) ** 2
    grid = np.fft.rfftfreq(len(wind), 1.0 / FPS)
    total = spectrum[grid > 0.02].sum()
    return float(spectrum[(grid > 0.02) & (grid <= 0.3)].sum() / total) if total else 0.0


def oracle_tumble(rig, season, phase, seconds=6):
    """Criterion 3: petals and leaves tumble (their outline's orientation or aspect changes along the fall)."""
    tracks = usable(tracks_for(rig, season, phase, seconds=seconds), 40)
    if len(tracks) < 8:
        return False, 'only %d tracked (needs 8)' % len(tracks)
    changing = [np.ptp(np.log(t['aspect'])) for t in tracks]
    share = float(np.mean(np.array(changing) >= 0.35))
    return share >= 0.6, '%.0f %% of %d tracked pieces change aspect by 40 %% or more while falling (needs 60)' % (
        100 * share, len(tracks))


def point_sets(rig, season, phase, count=8, span=24.0):
    sets = []
    for t in sample_times(count, span):
        on, off = rig.render(season, phase, t)
        d = detect(on, off)
        sets.append(np.c_[d['x'], d['y']])
    return sets


def rayleigh_rows(points, axis, length):
    """Strongest periodicity of the coordinates along an axis: |mean exp(2 pi i p / lambda)| over wavelengths
    from 3 px to a sixth of the extent."""
    p = points[:, axis]
    lo, hi = p.min(), p.max()
    best = 0.0
    for wavelength in np.geomspace(3.0, max(4.0, (hi - lo) / 6), 140):
        best = max(best, abs(np.mean(np.exp(2j * np.pi * p / wavelength))))
    return best


def lattice_peak(points, shape, cell=3):
    """Strongest off-origin peak of the points' autocorrelation relative to its origin (1 = perfect lattice or
    copy, near 0 = random). Lags nearer than the typical spacing are skipped."""
    h, w = shape[0] // cell + 1, shape[1] // cell + 1
    image = np.zeros((h, w))
    ix, iy = (points[:, 0] // cell).astype(int), (points[:, 1] // cell).astype(int)
    np.add.at(image, (np.clip(iy, 0, h - 1), np.clip(ix, 0, w - 1)), 1.0)
    spectrum = np.fft.rfft2(image, s=(2 * h, 2 * w))
    corr = np.fft.fftshift(np.fft.irfft2(np.abs(spectrum) ** 2, s=(2 * h, 2 * w)))
    cy, cx = h, w
    origin = corr[cy, cx]
    tree = np.sort(cdist(points, points) + np.eye(len(points)) * 1e9, axis=1)[:, 0]
    skip = max(2, int(np.median(tree) / cell))
    yy, xx = np.mgrid[0:2 * h, 0:2 * w]
    far = (yy - cy) ** 2 + (xx - cx) ** 2 > skip ** 2
    return float(corr[far].max() / origin)


def oracle_lattice(rig, season, phase):
    """Criterion 3: no rows, grid or repetition, in any of eight frames over 24 s."""
    worst_rows = worst_lattice = 0.0
    smallest = 10 ** 9
    for points in point_sets(rig, season, phase):
        smallest = min(smallest, len(points))
        if len(points) < 30:
            continue
        worst_rows = max(worst_rows, rayleigh_rows(points, 1, rig.height), rayleigh_rows(points, 0, rig.width))
        worst_lattice = max(worst_lattice, lattice_peak(points, rig.size[::-1]))
    ok = smallest >= 30 and worst_rows <= 0.5 and worst_lattice <= 0.25
    return ok, ('fewest flakes in a frame %d (needs 30 to judge); strongest row/column periodicity %.2f (<= 0.5); '
                'strongest autocorrelation peak off the origin %.2f (<= 0.25)' % (smallest, worst_rows, worst_lattice))


def oracle_grade(rig, season):
    """Criterion 4: particles take the hour grade. Night flakes are darker than day flakes, golden-evening flakes
    are warmer."""
    result = {}
    for phase in ('day', 'night', 'golden-evening'):
        values = []
        for t in sample_times(4, 20.0):
            on, off = rig.render(season, phase, t)
            d = detect(on, off)
            keep = d['peak'] > 40
            values.append((d['lum'][keep], d['red'][keep] / np.maximum(d['blue'][keep], 1e-3)))
        result[phase] = (np.concatenate([v[0] for v in values]), np.concatenate([v[1] for v in values]))
    if min(len(v[0]) for v in result.values()) < 10:
        return False, 'too few flakes to judge (%s)' % {k: len(v[0]) for k, v in result.items()}
    day, night, golden = (float(np.median(result[p][0])) for p in ('day', 'night', 'golden-evening'))
    warm_day, warm_golden = float(np.median(result['day'][1])), float(np.median(result['golden-evening'][1]))
    ok = night <= 0.88 * day and warm_golden >= warm_day + 0.04
    return ok, ('median flake peak luminance day %.2f, night %.2f (needs <= 0.88 of day), golden evening %.2f; red/'
                'blue day %.3f, golden evening %.3f (needs +0.04)' % (day, night, golden, warm_day, warm_golden))


def oracle_local_light(room, season, width=960):
    """Criterion 4: particles brighten near lamps and darken in shadow: over a plate that rises from near-black to
    bright, flake luminance tracks the plate's blurred luminance under it, and shadow flakes are visibly darker than
    lit ones (which alpha-blending white flakes over the plate does not do)."""
    rig = PillowRig(room, width, plate=ramp_plate(width, round(width * painting(room).height / painting(room).width)),
                    tag='ramp')
    blurred = ndimage.gaussian_filter(luminance(rig.plate), 0.03 * rig.width)
    lum, under = [], []
    for t in sample_times(10, 30.0):
        on, off = rig.render(season, 'day', t)
        d = detect(on, off)
        keep = d['peak'] > 40
        xs, ys = d['x'][keep].astype(int), d['y'][keep].astype(int)
        lum.extend(d['lum'][keep])
        under.extend(blurred[np.clip(ys, 0, rig.height - 1), np.clip(xs, 0, rig.width - 1)])
    lum, under = np.array(lum), np.array(under)
    if len(lum) < 30 or np.ptp(under) < 0.2:
        return False, 'too few flakes (%d) or too little light range under them (%.2f) to judge' % (
            len(lum), np.ptp(under) if len(under) else 0)
    rho = spearmanr(lum, under).statistic
    lo, hi = np.quantile(under, 0.25), np.quantile(under, 0.75)
    ratio = np.median(lum[under <= lo]) / max(np.median(lum[under >= hi]), 1e-6)
    return rho >= 0.5 and ratio <= 0.65, (
        '%d flakes; rank correlation of flake luminance with the plate\'s blurred luminance under it %.2f (needs 0.5); '
        'shadow-quartile over lit-quartile flake luminance %.2f (needs <= 0.65)' % (len(lum), rho, ratio))


def oracle_popin(rig, season, phase, seconds=TRACK_SECONDS):
    """Criterion 5: a flake appears at the upper edge of where the weather falls, or fades in over 0.5 s or more;
    none appears mid-air. The upper edge is read from the weather itself (the union of its pixels), so the
    implementer's own mask decides where that is."""
    frames, _energy, union = series(rig, season, phase, 0.0, seconds)
    tracks = tracks_for(rig, season, phase, seconds=seconds)
    union = ndimage.binary_closing(union, np.ones((3, 3)), iterations=3)
    window = max(3, int(0.03 * rig.width))
    top = np.full(rig.width, rig.height, float)
    has = union.any(axis=0)
    first = np.argmax(union, axis=0)
    top[has] = first[has]
    top = ndimage.minimum_filter1d(top, 2 * window + 1)
    near = max(8.0, 0.03 * rig.height)
    gate = max(5.0, 0.014 * rig.height)
    pops = []
    born = 0
    for t in tracks:
        if t['f0'] == 0 or len(t['frames']) < 5:
            continue
        born += 1
        x, y = int(np.clip(t['x'][0], 0, rig.width - 1)), t['y'][0]
        if y - top[x] <= near + math.sqrt(t['area'][0]):
            continue
        before = frames[t['f0'] - 1]
        if len(before['x']) and np.min(np.hypot(before['x'] - t['x'][0], before['y'] - t['y'][0])) <= 2 * gate:
            continue    # a flake split off, or came out from behind another: the tracker's seam, not a new flake
        steady = np.median(t['energy'])
        ramp = np.nonzero(t['energy'] >= 0.8 * steady)[0]
        if t['energy'][0] <= 0.5 * steady and len(ramp) and ramp[0] >= 0.5 * FPS - 1:
            continue
        pops.append((round(float(x)), round(float(y)), t['f0'] / FPS))
    total = max(1, len([t for t in tracks if len(t['frames']) >= 5]))
    rate = len(pops) / total
    return rate <= POP_ALLOWED, '%d of %d tracked flakes that appeared after the start popped into view mid-air ' \
        '(allowed %.0f %% of tracks = %.1f); first: %s' % (len(pops), born, 100 * POP_ALLOWED, POP_ALLOWED * total,
                                                         pops[:4])


def oracle_gusts(rig, season, phase, seconds=60):
    """Criterion 5: density changes slowly, in gusts: it varies, but never by more than 30 % of its mean in a second."""
    key = ('gusts', rig.key, season, phase, seconds)
    if key not in _CACHE:
        _CACHE[key] = np.array([float((difference(*rig.render(season, phase, k * 0.5)) > THRESHOLD).sum())
                                for k in range(seconds * 2)])
    count = _CACHE[key]
    mean = count.mean()
    if mean == 0:
        return False, 'no weather at all'
    cv = count.std() / mean
    step = np.abs(count[2:] - count[:-2]).max() / mean
    return 0.05 <= cv and step <= 0.30, 'density varies by %.0f %% (needs >= 5, gusts); the largest change in a ' \
        'second is %.0f %% of the mean (needs <= 30)' % (100 * cv, 100 * step)


def oracle_density(rig, season, phase):
    """Criterion 7: convincing density within the ceiling. The most flakes seen at once is at least DENSITY."""
    most = 0
    for t in sample_times(12, 40.0):
        on, off = rig.render(season, phase, t)
        most = max(most, len(detect(on, off)['x']))
    return most >= DENSITY, 'at most %d flakes seen at once (needs %d; the old ceiling was 60)' % (most, DENSITY)


def oracle_follows_map(rig, season, phase, sky_map, times=None):
    """Criterion 6: the weather stays inside the release's own sky map."""
    allowed = dilate(np.asarray(Image.fromarray(sky_map).resize(rig.size, Image.BILINEAR)) > 127,
                     tolerance_px(rig.width))
    outside = 0
    for t in times or sample_times(10):
        on, off = rig.render(season, phase, t)
        outside += int(((difference(on, off) > THRESHOLD) & ~allowed).sum())
    return outside == 0, '%d particle pixels outside the release sky map (must be 0)' % outside


# -- negative controls: synthetic renderers that violate or satisfy the oracles ----------------------------------

def drifting(count, seed, layered=True, sway=0.8, entry=True, wind=7.0, lateral=0.0, mid_air=0.0,
             flat_size=None, grid=False, height=240, width=480):
    rng = np.random.default_rng(seed)
    base = []
    for i in range(count):
        layer = rng.integers(0, 3) if layered else 1
        r = flat_size if flat_size else (1.0, 1.8, 3.0)[layer]
        base.append({'x': rng.uniform(5, width - 5), 'y': rng.uniform(0, height), 'r': r,
                     'a': (0.4, 0.7, 0.95)[layer] if layered else 0.8,
                     'v': (6.0, 12.0, 24.0)[layer] if layered else 12.0, 'f': rng.uniform(0.3, 1.5),
                     'phase': rng.uniform(0, 2 * np.pi), 'amp': 0.6 + 0.8 * layer,
                     'blur': (0.0, 0.0, 1.0)[layer] if layered else 0.0, 'born': rng.uniform(0, 20)})
    if grid:
        for i, p in enumerate(base):
            p['x'], p['y'], p['v'] = 20 + (i % 20) * 22, 20 + (i // 20) * 22, 0.0

    def particles(t):
        out = []
        for p in base:
            if p['v'] == 0.0:
                y = p['y']
            else:
                y = (p['y'] + p['v'] * t) % (height + 10) - 5
            x = p['x'] + p['amp'] * sway * np.sin(2 * np.pi * p['f'] * t + p['phase']) + wind * np.sin(2 * np.pi * 0.07 * t + 1.0)
            a = p['a']
            if entry:
                a *= min(1.0, max(0.0, y / 10.0))
            if mid_air and ((int(t * 2) + int(p['born'])) % 7 == 0) and p['born'] % 1 < mid_air:
                a = 0.0 if int(t * 4) % 2 else a
            out.append({'x': x, 'y': y, 'r': p['r'], 'a': a, 'blur': p['blur'], 'stretch': 1.0 + p['blur']})
        return out
    return particles


class OracleControls(unittest.TestCase):
    """The oracles reject what they exist to reject and accept what they should. These pass without the feature."""

    def rig(self, **kw):
        return SyntheticRig(drifting(kw.pop('count', 90), 5, **kw))

    def test_mask_control(self):
        air = np.zeros((240, 480), bool)
        air[:, 240:] = True
        inside = SyntheticRig(lambda t: [{'x': 300 + 20 * math.sin(t + i), 'y': 40 + 10 * i, 'r': 2, 'a': 0.9}
                                         for i in range(6)], air=air)
        spill = SyntheticRig(lambda t: [{'x': 100 + 20 * math.sin(t + i), 'y': 40 + 10 * i, 'r': 2, 'a': 0.9}
                                        for i in range(6)], air=air)
        self.assertTrue(oracle_mask(inside, 'winter', 'day', [1.0, 2.0])[0])
        self.assertFalse(oracle_mask(spill, 'winter', 'day', [1.0, 2.0])[0])
        self.assertFalse(oracle_nothing(inside, 'winter', 'day')[0])

    def test_depth_control(self):
        good = oracle_depth(self.rig(), 'winter', 'day', seconds=12)
        self.assertTrue(good[0], good[1])
        flat = oracle_depth(self.rig(layered=False, flat_size=2.0), 'winter', 'day', seconds=12)
        self.assertFalse(flat[0], flat[1])

    def test_sway_control(self):
        good = oracle_sway(self.rig(), 'winter', 'day', seconds=12)
        self.assertTrue(good[0], good[1])
        still = oracle_sway(self.rig(sway=0.0), 'winter', 'day', seconds=12)
        self.assertFalse(still[0], still[1])
        calm = oracle_sway(self.rig(wind=0.0), 'winter', 'day', seconds=12)
        self.assertFalse(calm[0], calm[1])               # no shared wind at all
        fast = oracle_sway(SyntheticRig(self.fast()), 'winter', 'day', seconds=12)
        self.assertFalse(fast[0], fast[1])

    @staticmethod
    def fast():
        base = drifting(60, 9, sway=0.0)

        def particles(t):
            return [dict(p, x=p['x'] + 1.4 * math.sin(2 * math.pi * 3.5 * t + i)) for i, p in enumerate(base(t))]
        return particles

    def test_lattice_control(self):
        poisson = oracle_lattice(self.rig(count=150), 'winter', 'day')
        self.assertTrue(poisson[0], poisson[1])
        lattice = oracle_lattice(self.rig(count=150, grid=True), 'winter', 'day')
        self.assertFalse(lattice[0], lattice[1])

    def test_popin_control(self):
        good = oracle_popin(self.rig(count=60), 'winter', 'day', seconds=12)
        self.assertTrue(good[0], good[1])
        bad = oracle_popin(self.rig(entry=False, mid_air=0.6, count=120), 'winter', 'day', seconds=12)
        self.assertFalse(bad[0], bad[1])

    def test_gust_and_density_controls(self):
        steady = lambda t: [{'x': 20 + 4 * i, 'y': 30 + (i * 7) % 150, 'r': 2, 'a': 0.9} for i in range(100)]  # noqa
        rig = SyntheticRig(steady)
        self.assertFalse(oracle_gusts(rig, 'winter', 'day', seconds=30)[0])      # no gusts at all
        flicker = SyntheticRig(lambda t: [{'x': 20 + 4 * i, 'y': 30 + (i * 7) % 150, 'r': 2,
                                           'a': 0.9 if (i + int(t * 3)) % 2 else 0.0} for i in range(100)])
        self.assertFalse(oracle_gusts(flicker, 'winter', 'day', seconds=30)[0])  # changes far too fast
        gusty = SyntheticRig(lambda t: [{'x': 20 + 4 * i, 'y': 30 + (i * 7) % 150, 'r': 2,
                                         'a': 0.9 if i < 60 + 35 * math.sin(t / 7.0) ** 2 * 1.0 else 0.0}
                                        for i in range(100)])
        self.assertTrue(oracle_gusts(gusty, 'winter', 'day', seconds=30)[0], oracle_gusts(gusty, 'winter', 'day', 30))
        self.assertFalse(oracle_density(SyntheticRig(lambda t: [{'x': 30 + 6 * i, 'y': 80, 'r': 2, 'a': 0.9}
                                                                for i in range(40)]), 'winter', 'day')[0])
        self.assertTrue(oracle_density(SyntheticRig(lambda t: [{'x': 20 + 4 * (i % 100), 'y': 30 + 6 * (i // 100),
                                                                'r': 1.5, 'a': 0.9} for i in range(120)]),
                                       'winter', 'day')[0])

    def test_reference_masks_are_well_formed(self):
        for room, kinds in REFERENCE.items():
            air = reference_mask(room, 'air', 400, 200)
            sky = reference_mask(room, 'sky', 400, 200)
            self.assertTrue(sky.any() and air.any(), room)
            self.assertFalse((sky & ~air).any(), room + ': the unmistakable sky is open air')
            self.assertLess(air.mean(), 0.75, room + ': the mask excludes the solid parts')


# -- product tests on room_hours.compose ------------------------------------------------------------------------

def need(test, name):
    if not hasattr(room_hours, name):
        test.fail('oracle contract: room_hours.%s is missing' % name)


def verdict(test, result):
    test.assertTrue(result[0], result[1])


class O20WWeatherTests(unittest.TestCase):
    """Criteria 1-5 and 7 on the Pillow rendition of Now (room_hours.compose)."""

    @classmethod
    def setUpClass(cls):
        cls.chant = PillowRig(LONG_CHANT, 958)
        cls.chant_full = PillowRig(LONG_CHANT, 1915)
        cls.rooms = {room: PillowRig(room, 960) for room in PAINTED}

    # criterion 1
    def test_1_long_chant_weather_stays_in_the_open_air_all_seasons(self):
        for season, phase in (('winter', 'day'), ('autumn', 'day'), ('spring', 'day'), ('summer', 'night')):
            with self.subTest(season=season):
                verdict(self, oracle_mask(self.chant, season, phase))

    def test_1_long_chant_at_the_delivery_resolution(self):
        verdict(self, oracle_mask(self.chant_full, 'winter', 'day', sample_times(6)))

    def test_1_painted_rooms_weather_stays_in_their_open_air(self):
        for room, rig in self.rooms.items():
            for season, phase in (('winter', 'day'), ('autumn', 'day'), ('spring', 'day'),
                                  ('summer', 'night')):
                with self.subTest(room=room, season=season, phase=phase):
                    verdict(self, oracle_mask(rig, season, phase, sample_times(8)))

    def test_1_rain_windows_get_none(self):       # also criterion 7: a window that already shows rain gets none
        for room in RAIN_ROOMS:
            rig = PillowRig(room, 640)
            for season, phase in (('winter', 'night'), ('autumn', 'day'), ('spring', 'day'), ('summer', 'night')):
                with self.subTest(room=room, season=season):
                    verdict(self, oracle_nothing(rig, season, phase))

    # criterion 2
    def test_2_depth_layers_long_chant(self):
        verdict(self, oracle_depth(self.chant, 'winter', 'day'))

    def test_2_depth_layers_painted_rooms(self):
        for room, rig in self.rooms.items():
            with self.subTest(room=room):
                verdict(self, oracle_depth(rig, 'winter', 'day'))

    def test_2_long_chant_layers_follow_its_depth_map(self):
        path = CHANT_DIR / 'depth.png'
        self.assertTrue(path.exists(), 'oracle contract OC3: %s missing' % path)
        verdict(self, oracle_depth_map(self.chant, 'winter', 'day', np.asarray(Image.open(path).convert('L'))))

    # criterion 3
    def test_3_sway_and_wind_long_chant(self):
        verdict(self, oracle_sway(self.chant, 'winter', 'day'))

    def test_3_sway_and_wind_painted_rooms(self):
        for room, rig in self.rooms.items():
            with self.subTest(room=room):
                verdict(self, oracle_sway(rig, 'winter', 'day'))

    def test_3_leaves_and_petals_tumble(self):
        rig = PillowRig(LONG_CHANT, 1915)
        for season in ('autumn', 'spring'):
            with self.subTest(season=season):
                verdict(self, oracle_tumble(rig, season, 'day'))

    def test_3_no_rows_grid_or_repetition(self):
        for season in ('winter', 'autumn', 'spring'):
            with self.subTest(season=season):
                verdict(self, oracle_lattice(self.chant, season, 'day'))
        for room, rig in self.rooms.items():
            with self.subTest(room=room):
                verdict(self, oracle_lattice(rig, 'winter', 'day'))

    # criterion 4
    def test_4_particles_take_the_hour_grade(self):
        verdict(self, oracle_grade(self.chant, 'winter'))
        verdict(self, oracle_grade(self.rooms['room-after-hours'], 'winter'))

    def test_4_particles_track_the_plates_local_light(self):
        verdict(self, oracle_local_light(LONG_CHANT, 'winter'))
        verdict(self, oracle_local_light('room-after-hours', 'winter'))

    # criterion 5
    def test_5_nothing_pops_in_mid_air(self):
        for season, phase in (('winter', 'day'), ('autumn', 'day')):
            with self.subTest(season=season):
                verdict(self, oracle_popin(self.chant, season, phase))
        verdict(self, oracle_popin(self.rooms['room-after-hours'], 'winter', 'day'))

    def test_5_density_changes_slowly_in_gusts(self):
        verdict(self, oracle_gusts(self.chant, 'winter', 'day'))

    # criterion 7
    def test_7_ceiling_is_set_by_a_stated_frame_time_budget(self):
        for name in ('MAX_PARTICLES', 'FRAME_BUDGET_MS'):
            need(self, name)
        budget = room_hours.FRAME_BUDGET_MS
        self.assertTrue(0 < budget <= 16.7, 'the weather draw budget at 3440x1440 is stated in ms and fits a frame: %r' % budget)
        self.assertIsInstance(room_hours.MAX_PARTICLES, int)
        self.assertIn('3440', (room_hours.__doc__ or '') + Path(room_hours.__file__).read_text(),
                      'the reasoning for the ceiling (3440x1440) is stated in room_hours')

    def test_7_convincing_density_within_the_ceiling(self):
        need(self, 'MAX_PARTICLES')
        verdict(self, oracle_density(self.chant_full, 'winter', 'day'))
        most = max(len(detect(*self.chant_full.render('winter', 'day', t))['x']) for t in sample_times(8, 30.0))
        self.assertLessEqual(most, room_hours.MAX_PARTICLES, 'flakes seen at once never exceed the ceiling')

    def test_7_the_hour_grade_is_unchanged(self):
        """Pinned on main (2.9.2): the grade-only render of a fixed image, per hour, is byte-identical."""
        x = np.linspace(0, 255, 160)[None, :, None] * np.ones((90, 1, 3))
        image = Image.fromarray((x * np.array([1.0, 0.9, 0.8])).astype(np.uint8))
        digests = {phase: hashlib.sha256(np.asarray(room_hours.compose(image, phase)).tobytes()).hexdigest()[:16]
                   for phase in room_hours.PHASES}
        self.assertEqual(digests, GRADE_DIGESTS)

    # criterion 6
    def test_6_long_chant_uses_the_releases_own_maps(self):
        for name in ('sky', 'envelope', 'depth'):
            path = CHANT_DIR / (name + '.png')
            self.assertTrue(path.exists(), 'oracle contract OC3: %s is not in the bundled scene' % path)
            image = Image.open(path)
            self.assertGreaterEqual(image.width, 1915, name)
            self.assertAlmostEqual(image.width / image.height, 1915 / 821, delta=0.03, msg=name)
        sky = np.asarray(Image.open(CHANT_DIR / 'sky.png').convert('L'))
        height, width = sky.shape
        mine = reference_mask(LONG_CHANT, 'sky', width, height)
        air = dilate(reference_mask(LONG_CHANT, 'air', width, height), tolerance_px(width))
        self.assertGreaterEqual((sky[mine] > 127).mean(), 0.95, 'the release sky map contains the unmistakable sky')
        self.assertLessEqual(((sky > 127) & ~air).sum() / max(1, (sky > 127).sum()), 0.03,
                             'the release sky map claims little that the painting shows as solid')

    def test_6_long_chant_weather_stays_inside_the_release_sky_map(self):
        path = CHANT_DIR / 'sky.png'
        self.assertTrue(path.exists(), 'oracle contract OC3: %s missing' % path)
        sky = np.asarray(Image.open(path).convert('L'))
        for season, phase in (('winter', 'day'), ('autumn', 'day'), ('summer', 'night')):
            with self.subTest(season=season):
                verdict(self, oracle_follows_map(self.chant, season, phase, sky))


# Grade-only compose() digests of the fixed ramp image, taken on main at 2.9.2 (criterion 7: grade unchanged).
GRADE_DIGESTS = {'night': 'dc3091b7cff02255', 'dawn': '57dd5f22c922626d', 'golden-morning': '9f2aa1473638ca3c',
                 'day': 'dae40cbc20409287', 'golden-evening': '48e473646fc10929', 'dusk': 'c95aa14651efa73c'}


class O20WContactSheet(unittest.TestCase):
    """Criterion 8: the contact sheet generator runs and covers every room, season and the two hours."""

    def test_8_the_contact_sheet_is_produced_for_every_room_season_and_hour(self):
        import importlib.util
        import tempfile
        path = REPO / 'tests' / 'probes' / 'o20w_contact_sheet.py'
        self.assertTrue(path.exists())
        spec = importlib.util.spec_from_file_location('o20w_contact_sheet', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as out:
            made = module.make(Path(out), width=160, rooms=module.rooms()[:2])
            self.assertEqual(sorted(p.name for p in made if p.name.startswith('o20w-sheet-')),
                             ['o20w-sheet-autumn.png', 'o20w-sheet-spring.png', 'o20w-sheet-summer.png',
                              'o20w-sheet-winter.png'])
            self.assertTrue(all(p.stat().st_size > 1000 for p in made))
        self.assertEqual(len(module.rooms()), 9, 'every room: the eight painted rooms and Long chant')



if __name__ == '__main__':
    unittest.main()
