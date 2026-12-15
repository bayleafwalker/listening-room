"""Independent acceptance oracles for O14L (Living light and continuous room changes).

Owned by the O14L acceptance author, written from docs/plans/listening-room-living-light.md (criteria 1-11) alone,
without the implementation. Two kinds of test live here:

* The ORACLES: pure functions that judge measurements (zone masks from the scene tuning, pixel confinement, the
  loud/quiet response, settling, flash rate / gain / attack, the dissolve, the music crossover, the size of derived
  zones). The GUI probe tests/probes/listening-o14l-acceptance.py feeds them real frames and mpv readings. Each
  oracle has NEGATIVE CONTROLS below: a synthetic violation it must reject (flashing 5/s, modulation outside the zones,
  a single-frame jump, a black frame in the dissolve, a cut, a silent gap, ...) next to a compliant input it must
  accept. These pass before the feature exists: they test the oracles, not the product.
* PRODUCT checks reachable without a window: criterion 7's `living_light` key in what `listening-roomctl inspect`
  prints (roomctl's own code path, with a session test double in a subprocess), and criterion 11's documentation.
  These FAIL until the feature exists.

Criteria 1-6, 8 and 9 in the running window (pixels, the music mpv's IPC traffic, Preferences, timing, CPU) are the
probe's; criterion 10 is the integration owner's full suite and probe run (this author adds no check for it beyond the
probe's own off paths and the existing suites).

Author-set numbers (the plan says "about" or leaves a measurement open; each is named where it is used):
  GAIN_LIMIT 0.25 with GAIN_TOLERANCE 0.03     "at most about 25 %" over rest, measured on a zone's mean luminance
  RISES_PER_S 3                                 WCAG 2.3.1 general flash threshold, from the plan
  JUMP_FRACTION 0.85                            a rise is a "single-frame jump" when one capture interval holds
                                                85 % or more of it (a one-frame step lands whole in one interval)
  SETTLE_S 1.5                                  from the plan
  DISSOLVE_S (0.6, 1.5)                         from the plan
  DERIVED_FRACTION 0.15                         "at most about 15 %" of the frame
  FADE_MATCH max(0.3 s, 30 %)                   "the fade length matches the dissolve"
  FULL 0.9                                      "both at full level" = both players at 90 % or more of their level
"""
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
TUNING = SOURCE / 'scene_tuning'
PLAN = ROOT / 'docs/plans/listening-room-living-light.md'

LIGHT_KINDS = ('electrical', 'candle', 'fire', 'glint', 'shimmer')      # the plan's list of light zones
GAIN_LIMIT, GAIN_TOLERANCE = .25, .03
RISES_PER_S = 3
JUMP_FRACTION = .85
SETTLE_S = 1.5
DISSOLVE_S = (.6, 1.5)
DERIVED_FRACTION = .15
FULL = .9
STATES = ('active', 'idle', 'off')
REASONS = ('preference', 'reduced motion', 'no zones', 'no level')


# --------------------------------------------------------------------------------------------- zones (criteria 2, 4)

def tuning(room_id):
    path = TUNING / (room_id + '.json')
    return json.loads(path.read_text()) if path.is_file() else None


def light_zones(tuning_data):
    """The light zones a tuning names: [{'polygon': [(x, y), ...] normalised to the painting, 'feather': f}].
    A light effect without a polygon covers its rect; a fire's spill polygons count with their own feather."""
    zones = []
    for effect in (tuning_data or {}).get('effects', []):
        if effect.get('kind') not in LIGHT_KINDS:
            continue
        feather = float(effect.get('feather', .08))
        polygon = effect.get('polygon')
        if not polygon and effect.get('rect'):
            x0, y0, x1, y1 = effect['rect']
            polygon = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        if polygon:
            zones.append({'polygon': [tuple(p) for p in polygon], 'feather': feather, 'kind': effect['kind']})
        for spill in effect.get('spill') or []:
            zones.append({'polygon': [tuple(p) for p in spill], 'feather': float(effect.get('spill_feather', .12)),
                          'kind': effect['kind'] + '-spill'})
    return zones


def tuned_rooms():
    """(rooms whose tuning has light zones, tuned rooms without any), from the tuning files."""
    lit, unlit = [], []
    for path in sorted(TUNING.glob('*.json')):
        (lit if light_zones(json.loads(path.read_text())) else unlit).append(path.stem)
    return lit, unlit


def cover_layout(box_w, box_h, aspect, focal=(.5, .42)):
    """Where a cover-fitted painting of `aspect` lands in a box: (draw_w, draw_h, x0, y0)."""
    draw_w, draw_h = (box_w, box_w / aspect) if box_w / aspect >= box_h else (box_h * aspect, box_h)
    return draw_w, draw_h, -(draw_w - box_w) * focal[0], -(draw_h - box_h) * focal[1]


def fit_layout(frame, still, box_w, box_h):
    """The cover layout that best aligns `still` (a 2-D luminance array of the painting) with `frame` (the captured
    box): the painting is cover-fitted, so only the offset along the cropped axis is unknown. Searched, not assumed."""
    from PIL import Image
    aspect = still.shape[1] / still.shape[0]
    draw_w, draw_h, _, _ = cover_layout(box_w, box_h, aspect)
    scale = 160. / box_w
    small = np.asarray(Image.fromarray(frame.astype(np.uint8)).resize((160, max(1, round(box_h * scale)))), float)
    big = np.asarray(Image.fromarray(still.astype(np.uint8)).resize((max(1, round(draw_w * scale)), max(1, round(draw_h * scale)))), float)
    best = None
    for dx in range(0, big.shape[1] - small.shape[1] + 1):
        for dy in range(0, big.shape[0] - small.shape[0] + 1):
            crop = big[dy:dy + small.shape[0], dx:dx + small.shape[1]]
            if crop.shape != small.shape:
                continue
            error = float(np.mean(np.abs(crop - small)))
            if best is None or error < best[0]:
                best = (error, dx, dy)
    error, dx, dy = best
    return draw_w, draw_h, -dx / scale, -dy / scale, error


def zone_mask(zones, box_w, box_h, layout, sigmas=3., extra_px=3):
    """Boolean (box_h, box_w) mask of the zones with their feather: each polygon dilated by `sigmas` x feather x the
    painting's short side (the motion engine's feather is a Gaussian of that radius) plus `extra_px` for resampling."""
    from PIL import Image, ImageDraw, ImageFilter
    draw_w, draw_h, x0, y0 = layout[:4]
    union = np.zeros((box_h, box_w), bool)
    for zone in zones:
        image = Image.new('L', (box_w, box_h))
        ImageDraw.Draw(image).polygon([(x0 + x * draw_w, y0 + y * draw_h) for x, y in zone['polygon']], fill=255)
        radius = int(round(sigmas * zone['feather'] * min(draw_w, draw_h) + extra_px))
        while radius > 0:              # MaxFilter sizes are odd and small; dilate in steps
            step = min(radius, 12)
            image = image.filter(ImageFilter.MaxFilter(2 * step + 1))
            radius -= step
        union |= np.asarray(image) > 0
    return union


def inner_mask(zones, box_w, box_h, layout):
    """The zones themselves, without feather, for measuring the zone mean."""
    return zone_mask(zones, box_w, box_h, layout, sigmas=0., extra_px=0)


def luma(rgb):
    rgb = np.asarray(rgb, float)
    return rgb[..., 0] * .2126 + rgb[..., 1] * .7152 + rgb[..., 2] * .0722


# ------------------------------------------------------------------------------------ confinement (criterion 2)

def block_view(array, block):
    h, w = array.shape[0] // block * block, array.shape[1] // block * block
    return array[:h, :w].reshape(h // block, block, w // block, block)


def confinement(pairs, zone, motion, block=8, static_limit=2., moving_limit=6., moving_share=.01):
    """Whether modulation stays inside `zone` (a boolean mask with feather).

    `pairs` is a list of (on_mean, off_mean) time-averaged luminance images, each an independent on/off comparison
    (living light active vs settled). `motion` is the per-pixel temporal standard deviation of the scene at rest.
    A block outside the zone is flagged when EVERY pair moves it the same way by more than the limit: static blocks
    (all pixels' rest std <= 1.5) by `static_limit` levels, moving blocks (the scene's own rain or loop) by
    `moving_limit`. Passes with no flagged static block and at most `moving_share` of moving blocks flagged.
    """
    outside = ~block_view(zone, block).any(axis=(1, 3))
    static = block_view(motion <= 1.5, block).all(axis=(1, 3))
    deltas = [block_view(on - off, block).mean(axis=(1, 3)) for on, off in pairs]
    same_sign = np.all([np.sign(d) == np.sign(deltas[0]) for d in deltas], axis=0)
    magnitude = np.min([np.abs(d) for d in deltas], axis=0)
    flagged_static = outside & static & same_sign & (magnitude > static_limit)
    moving = outside & ~static
    flagged_moving = moving & same_sign & (magnitude > moving_limit)
    share = float(flagged_moving.sum()) / max(1, int(moving.sum()))
    ok = not flagged_static.any() and share <= moving_share and outside.any()
    return ok, {'outside_blocks': int(outside.sum()), 'static_flagged': int(flagged_static.sum()),
                'moving_flagged_share': round(share, 4), 'worst_static_delta': round(float(
                    (magnitude * (outside & static & same_sign)).max()) if outside.any() else 0., 2)}


def changed_fraction(pairs, block=16, limit=3.):
    """Share of the frame whose luminance rises with the music in every pair by more than `limit` levels (criterion 4)."""
    deltas = [block_view(on - off, block).mean(axis=(1, 3)) for on, off in pairs]
    changed = np.all([d > limit for d in deltas], axis=0)
    return float(changed.mean()), changed


# ------------------------------------------------------------------------------------- response (criterion 2, 3)

def relative(series, rest):
    return [value / rest - 1. for value in series]


def loud_brighter(loud, quiet, noise):
    """Louder passages give a brighter zone mean: mean(loud) exceeds mean(quiet) by max(2 %, 3 x noise) of rest."""
    if not loud or not quiet:
        return False, {'loud': len(loud), 'quiet': len(quiet)}
    margin = max(.02, 3 * noise)
    a, b = float(np.mean(loud)), float(np.mean(quiet))
    return a - b >= margin, {'loud': round(a, 4), 'quiet': round(b, 4), 'margin': round(margin, 4)}


def settle_time(times, rel, start, tolerance):
    """Seconds from `start` until the relative zone level stays within `tolerance` of rest for the rest of the
    capture (None if it never does, or if the capture ends less than 0.5 s after it settles)."""
    after = [(t, v) for t, v in zip(times, rel) if t >= start]
    if not after:
        return None
    settled = None
    for t, v in after:
        if abs(v) > tolerance:
            settled = None
        elif settled is None:
            settled = t
    if settled is None or after[-1][0] - settled < .5:
        return None
    return max(0., settled - start)


def rises(times, rel, threshold):
    """Rises with hysteresis: a rise is counted when the level climbs `threshold` above the lowest point since the
    previous peak, and the next one only after it has fallen `threshold` from its highest point. Returns
    [(time of the trough, time the rise was counted, amplitude trough->peak, largest single-interval step in it)]."""
    found, armed = [], True
    low_i = high_i = 0
    for i in range(1, len(rel)):
        if armed:
            if rel[i] < rel[low_i]:
                low_i = i
            if rel[i] - rel[low_i] >= threshold:
                found.append([low_i, i])
                armed, high_i = False, i
        else:
            if rel[i] > rel[high_i]:
                high_i = i
                found[-1].append(i)
            if rel[high_i] - rel[i] >= threshold:
                armed, low_i = True, i
    result = []
    for item in found:
        low, counted, peak = item[0], item[1], item[-1] if len(item) > 2 else item[1]
        amplitude = rel[peak] - rel[low]
        step = max(rel[j + 1] - rel[j] for j in range(low, peak)) if peak > low else 0.
        result.append((times[low], times[counted], amplitude, step))
    return result


def flash_report(times, rel, threshold):
    """Criterion 3 on a zone's relative level: the most rises in any 1 s window, the highest gain, and the largest
    share of any clear rise (>= 3 x threshold) that landed in one capture interval."""
    found = rises(times, rel, threshold)
    counted = [r[1] for r in found]
    per_second = max((sum(1 for c in counted if s <= c < s + 1.) for s in counted), default=0)
    clear = [r for r in found if r[2] >= 3 * threshold]
    jump = max((r[3] / r[2] for r in clear), default=0.)
    intervals = np.diff(times) if len(times) > 1 else np.array([0.])
    return {'rises_per_s': per_second, 'gain': round(max(rel, default=0.), 4), 'jump_fraction': round(jump, 3),
            'rises': len(found), 'clear_rises': len(clear), 'interval_ms': round(1000 * float(np.median(intervals)), 1)}


def flash_ok(report):
    return (report['rises_per_s'] <= RISES_PER_S and report['gain'] <= GAIN_LIMIT + GAIN_TOLERANCE
            and report['jump_fraction'] < JUMP_FRACTION)


# --------------------------------------------------------------------------------------- dissolve (criterion 8)

def frame_stats(gray):
    return float(gray.mean()), float(gray.std())


def dissolve_report(times, frames, before, after, noise):
    """Judge a room change from small luminance frames.

    `before`/`after` are reference images of the two scenes (time-averaged), `noise` the typical distance of a frame
    of one scene from its own reference (its loop's own motion). Every frame is fitted as a*before + (1-a)*after.
    A frame is BLANK when it is black (mean < 12 or under half the darker scene's mean), uniform (std < 4) or fits
    no blend of the two scenes (residual over max(3 x noise, 4) levels). The dissolve runs from the first frame that
    left the before scene (a < 0.97) to the first that reached the after scene (a <= 0.03)."""
    span = (after - before).ravel()
    norm = float(span @ span) or 1.
    dark = min(float(before.mean()), float(after.mean()))
    leave = reach = None
    blanks, mixes = [], 0
    for t, frame in zip(times, frames):
        a = float(np.clip(((after - frame).ravel() @ span) / norm, 0., 1.))
        residual = float(np.sqrt(np.mean((frame - (a * before + (1 - a) * after)) ** 2)))
        mean, std = frame_stats(frame)
        blank = mean < 12 or mean < .5 * dark or std < 4 or residual > max(3 * noise, 4.)
        if blank:
            blanks.append((round(t, 3), round(mean, 1), round(std, 1), round(residual, 1)))
        if leave is None and a < .97:
            leave = t
        if leave is not None and reach is None and a <= .03:
            reach = t
        if .03 < a < .97 and not blank:
            mixes += 1
    duration = None if leave is None or reach is None else reach - leave
    return {'duration': None if duration is None else round(duration, 3), 'blank': blanks, 'mixes': mixes,
            'left': leave, 'reached': reach}


def dissolve_ok(report):
    return (report['duration'] is not None and DISSOLVE_S[0] <= report['duration'] <= DISSOLVE_S[1]
            and not report['blank'] and report['mixes'] >= 3)


def immediate_ok(report, interval):
    """Reduced motion: the change is immediate: no blended frame and no frame between the scenes beyond one capture
    interval (plus 50 ms), and no blank frame."""
    return (report['duration'] is not None and report['duration'] <= interval + .05 and report['mixes'] == 0
            and not report['blank'])


# ------------------------------------------------------------------------------------- crossover (criterion 9)

def crossover_report(samples, old, new, enter_at, levels, new_started_at):
    """Judge a music change from mpv readings.

    `samples` is [(t, {player: level or None})] where level is the player's effective level 0..1 (volume x not muted x
    playing and advancing; None when the player is gone). `levels` gives each player's full level. `new_started_at`
    is when the new player's own playback began (its clock advancing, whatever its volume): the stream's start-up is
    that minus `enter_at`. Returns the longest silence after `enter_at`, that start-up, whether both were ever at
    full level together, and the old and new fade lengths (98 % -> 2 % of full, and back)."""
    def audible(level, full):
        return level is not None and full and level > .02 * full
    silence, run_start, both_full = 0., None, False
    for t, reading in samples:
        if t < enter_at:
            continue
        a, b = reading.get(old), reading.get(new)
        if a is not None and b is not None and a >= FULL * levels[old] and b >= FULL * levels[new]:
            both_full = True
        if audible(a, levels[old]) or audible(b, levels[new]):
            if run_start is not None:
                silence = max(silence, t - run_start)
            run_start = None
        elif run_start is None:
            run_start = t
    if run_start is not None and samples:
        silence = max(silence, samples[-1][0] - run_start)

    def ramp(player, down):
        full = levels[player]
        top = [t for t, r in samples if r.get(player) is not None and r[player] >= .98 * full]
        bottom = [t for t, r in samples if r.get(player) is None or r[player] <= .02 * full]
        if down:
            start = max((t for t in top if t <= max(bottom or [0])), default=None)
            end = min((t for t in bottom if start is not None and t > start), default=None)
        else:
            end = min(top, default=None)
            start = max((t for t in bottom if end is not None and t < end), default=None)
        if start is None or end is None:
            return None
        steps = sum(1 for t, r in samples if start < t < end and r.get(player) is not None
                    and .02 * full < r[player] < .98 * full)
        return {'length': round(end - start, 3), 'intermediate': steps}
    return {'silence': round(silence, 3), 'startup': None if new_started_at is None else round(new_started_at - enter_at, 3),
            'both_full': both_full, 'fade_out': ramp(old, True), 'fade_in': ramp(new, False)}


def crossover_ok(report):
    return (report['startup'] is not None and report['silence'] <= report['startup'] + .1 and not report['both_full'])


def fade_matches(fade, dissolve):
    return (fade is not None and dissolve is not None and fade['intermediate'] >= 2
            and abs(fade['length'] - dissolve) <= max(.3, .3 * dissolve))


# --------------------------------------------------------------------------------------- inspect (criterion 7)

def words(value):
    return re.sub(r'[\s_\-]+', ' ', str(value or '')).strip().casefold()


def living_light_report(snapshot):
    """Read `living_light` from an inspect document: (state, reason, rate, zones, problems)."""
    problems = []
    report = snapshot.get('living_light') if isinstance(snapshot, dict) else None
    if not isinstance(report, dict):
        return None, None, None, None, ['inspect has no `living_light` object: %r' % (type(report).__name__,)]
    state = words(report.get('state'))
    if state not in STATES:
        problems.append('state %r is not one of %s' % (report.get('state'), STATES))
    reason = words(report.get('reason'))
    if state == 'off' and reason not in REASONS:
        problems.append('off without one of the reasons %s: %r' % (REASONS, report.get('reason')))
    rate_keys = [k for k in report if re.search(r'rate|hz', k, re.I)]
    zone_keys = [k for k in report if re.search(r'zone', k, re.I)]
    if not rate_keys:
        problems.append('no sample-rate key (a key naming rate or hz)')
    if not zone_keys:
        problems.append('no zone-count key (a key naming zone)')
    rate = report.get(rate_keys[0]) if rate_keys else None
    zones = report.get(zone_keys[0]) if zone_keys else None
    if isinstance(zones, list):
        zones = len(zones)
    return state, reason, rate, zones, problems


# ============================================================================================ negative controls

def synthetic_series(rate_hz, seconds=4., fps=30, amplitude=.2, attack_frames=4):
    """A zone level that rises `rate_hz` times a second by `amplitude` with an attack of `attack_frames` frames."""
    times = [i / fps for i in range(int(seconds * fps))]
    rel = []
    for t in times:
        phase = (t * rate_hz) % 1.
        frames_in = phase * fps / rate_hz
        rel.append(amplitude * min(1., frames_in / attack_frames) if phase < .5 else 0.)
    return times, rel


class FlashOracle(unittest.TestCase):
    def test_accepts_two_smooth_rises_a_second(self):
        report = flash_report(*synthetic_series(2), threshold=.03)
        self.assertTrue(flash_ok(report), report)

    def test_rejects_five_flashes_a_second(self):
        report = flash_report(*synthetic_series(5, attack_frames=2), threshold=.03)
        self.assertGreater(report['rises_per_s'], RISES_PER_S, report)
        self.assertFalse(flash_ok(report), report)

    def test_rejects_twenty_hz_click_following(self):
        report = flash_report(*synthetic_series(15, fps=60, attack_frames=1, amplitude=.1), threshold=.03)
        self.assertFalse(flash_ok(report), report)

    def test_rejects_gain_over_the_bound(self):
        report = flash_report(*synthetic_series(1, amplitude=.4), threshold=.03)
        self.assertFalse(flash_ok(report), report)

    def test_rejects_a_single_frame_jump(self):
        report = flash_report(*synthetic_series(1, attack_frames=1), threshold=.03)
        self.assertGreaterEqual(report['jump_fraction'], JUMP_FRACTION, report)
        self.assertFalse(flash_ok(report), report)

    def test_noise_below_threshold_is_not_a_rise(self):
        rng = np.random.default_rng(1)
        times = [i / 30 for i in range(120)]
        report = flash_report(times, list(rng.normal(0, .005, 120)), threshold=.03)
        self.assertEqual(report['rises'], 0, report)


class SettleOracle(unittest.TestCase):
    def series(self, decay_s):
        times = [i / 30 for i in range(150)]
        return times, [.15 * max(0., 1 - (t - 1) / decay_s) if t >= 1 else .15 for t in times]

    def test_settling_in_one_second_passes(self):
        t, rel = self.series(1.)
        self.assertLessEqual(settle_time(t, rel, 1., .01), SETTLE_S)

    def test_settling_in_three_seconds_fails(self):
        t, rel = self.series(3.)
        value = settle_time(t, rel, 1., .01)
        self.assertTrue(value is None or value > SETTLE_S, value)

    def test_a_level_that_never_returns_fails(self):
        times = [i / 30 for i in range(150)]
        self.assertIsNone(settle_time(times, [.05] * 150, 1., .01))


class LoudnessOracle(unittest.TestCase):
    def test_brighter_when_loud(self):
        self.assertTrue(loud_brighter([.12, .14, .13], [.02, .01, .03], .005)[0])

    def test_no_difference_fails(self):
        self.assertFalse(loud_brighter([.05, .06], [.05, .06], .005)[0])

    def test_inverted_fails(self):
        self.assertFalse(loud_brighter([.01], [.1], .005)[0])

    def test_no_samples_fails(self):
        self.assertFalse(loud_brighter([], [.1], .005)[0])


class ConfinementOracle(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(7)
        self.rest = rng.uniform(30, 120, (96, 160))
        self.zone = np.zeros((96, 160), bool)
        self.zone[20:40, 30:60] = True
        self.motion = np.zeros((96, 160))
        self.motion[60:90, 100:150] = 6.          # the scene's own rain, outside the zone
        self.noise = lambda: rng.normal(0, .4, (96, 160))
        self.rng = rng

    def pair(self, inside=0., outside=0., moving=0.):
        on = self.rest + self.noise()
        on[self.zone] *= 1 + inside
        on[~self.zone] += outside
        on[60:90, 100:150] += self.rng.normal(0, 6, (30, 50)) + moving
        off = self.rest + self.noise()
        off[60:90, 100:150] += self.rng.normal(0, 6, (30, 50))
        return on, off

    def test_inside_only_passes(self):
        ok, detail = confinement([self.pair(inside=.2), self.pair(inside=.2)], self.zone, self.motion)
        self.assertTrue(ok, detail)

    def test_global_brightening_fails(self):
        ok, detail = confinement([self.pair(inside=.2, outside=3.), self.pair(inside=.2, outside=3.)], self.zone, self.motion)
        self.assertFalse(ok, detail)

    def test_a_leak_into_one_static_corner_fails(self):
        pairs = []
        for _ in range(2):
            on, off = self.pair(inside=.2)
            on[0:16, 0:16] += 5.
            pairs.append((on, off))
        ok, detail = confinement(pairs, self.zone, self.motion)
        self.assertFalse(ok, detail)

    def test_modulating_the_moving_rain_fails(self):
        ok, detail = confinement([self.pair(moving=12.), self.pair(moving=12.)], self.zone, self.motion)
        self.assertFalse(ok, detail)

    def test_zone_mask_from_a_real_tuning_is_small_and_nonempty(self):
        lit, _ = tuned_rooms()
        zones = light_zones(tuning(lit[0]))
        mask = zone_mask(zones, 320, 180, cover_layout(320, 180, 16 / 9))
        self.assertTrue(0 < mask.mean() < .5, mask.mean())


class DerivedZoneOracle(unittest.TestCase):
    def test_small_region_passes_and_whole_frame_fails(self):
        rest = np.full((90, 160), 60.)
        small = rest.copy()
        small[10:30, 10:40] += 20
        fraction, _ = changed_fraction([(small, rest), (small, rest)])
        self.assertTrue(0 < fraction <= DERIVED_FRACTION, fraction)
        whole = rest + 10
        fraction, _ = changed_fraction([(whole, rest), (whole, rest)])
        self.assertGreater(fraction, DERIVED_FRACTION)


class DissolveOracle(unittest.TestCase):
    def setUp(self):
        rng = np.random.default_rng(3)
        self.a = rng.uniform(40, 200, (36, 64))
        self.b = rng.uniform(40, 200, (36, 64))
        self.fps = 25

    def run_frames(self, alpha_of_t, seconds=3., override=None):
        times, frames = [], []
        for i in range(int(seconds * self.fps)):
            t = i / self.fps
            a = alpha_of_t(t)
            frame = a * self.a + (1 - a) * self.b
            if override:
                frame = override(t, frame)
            times.append(t)
            frames.append(frame)
        return dissolve_report(times, frames, self.a, self.b, noise=1.)

    @staticmethod
    def linear(start, length):
        return lambda t: 1. if t < start else 0. if t > start + length else 1 - (t - start) / length

    def test_a_one_second_dissolve_passes(self):
        report = self.run_frames(self.linear(1., 1.))
        self.assertTrue(dissolve_ok(report), report)

    def test_a_cut_fails(self):
        report = self.run_frames(lambda t: 1. if t < 1. else 0.)
        self.assertFalse(dissolve_ok(report), report)
        self.assertTrue(immediate_ok(report, 1 / self.fps), report)

    def test_too_long_fails(self):
        self.assertFalse(dissolve_ok(self.run_frames(self.linear(.5, 2.2), seconds=4.)))

    def test_a_black_frame_fails(self):
        report = self.run_frames(self.linear(1., 1.), override=lambda t, f: f * 0 + 2 if abs(t - 1.4) < .02 else f)
        self.assertTrue(report['blank'], report)
        self.assertFalse(dissolve_ok(report), report)

    def test_a_dip_through_the_window_background_fails(self):
        background = np.full((36, 64), 36.)

        def through(t, frame):
            if 1. <= t <= 2.:
                w = 1 - abs(t - 1.5) * 2
                return (1 - w) * frame + w * background
            return frame
        report = self.run_frames(self.linear(1., 1.), override=through)
        self.assertFalse(dissolve_ok(report), report)

    def test_a_dissolve_is_not_immediate(self):
        self.assertFalse(immediate_ok(self.run_frames(self.linear(1., 1.)), 1 / self.fps))


class CrossoverOracle(unittest.TestCase):
    levels = {'old': 1., 'new': 1.}

    def samples(self, old_of_t, new_of_t, seconds=4.):
        return [(i / 20, {'old': old_of_t(i / 20), 'new': new_of_t(i / 20)}) for i in range(int(seconds * 20))]

    def test_a_crossfade_passes(self):
        report = crossover_report(self.samples(lambda t: max(0., min(1., 2 - t)), lambda t: max(0., min(1., t - 1.))),
                                  'old', 'new', 1., self.levels, 1.2)
        self.assertTrue(crossover_ok(report), report)
        self.assertTrue(fade_matches(report['fade_out'], 1.), report)
        self.assertTrue(fade_matches(report['fade_in'], 1.), report)

    def test_a_cut_is_not_a_fade(self):
        report = crossover_report(self.samples(lambda t: 1. if t < 1.5 else None, lambda t: 0. if t < 1.5 else 1.),
                                  'old', 'new', 1., self.levels, 1.4)
        self.assertFalse(fade_matches(report['fade_out'], 1.), report)

    def test_a_silent_gap_longer_than_startup_fails(self):
        # the old music stops at once; the new stream plays after 0.3 s but is only turned up 2.5 s later
        report = crossover_report(self.samples(lambda t: 1. if t < 1 else None, lambda t: 0. if t < 3.5 else 1., seconds=5.),
                                  'old', 'new', 1., self.levels, 1.3)
        self.assertFalse(crossover_ok(report), report)

    def test_both_at_full_is_caught(self):
        report = crossover_report(self.samples(lambda t: 1., lambda t: 1. if t > 1.2 else 0.), 'old', 'new', 1., self.levels, 1.1)
        self.assertTrue(report['both_full'])
        self.assertFalse(crossover_ok(report), report)

    def test_a_fade_of_the_wrong_length_does_not_match(self):
        report = crossover_report(self.samples(lambda t: max(0., min(1., (3.5 - t) / 2.5)), lambda t: 0., seconds=5.),
                                  'old', 'new', 1., self.levels, 1.)
        self.assertFalse(fade_matches(report['fade_out'], .8), report)


class InspectOracle(unittest.TestCase):
    def test_reads_a_conforming_report(self):
        state, reason, rate, zones, problems = living_light_report(
            {'living_light': {'state': 'off', 'reason': 'reduced_motion', 'sample_rate_hz': 0, 'zones': 3}})
        self.assertEqual((state, reason, zones, problems), ('off', 'reduced motion', 3, []))

    def test_rejects_missing_and_unknown(self):
        self.assertTrue(living_light_report({})[4])
        self.assertTrue(living_light_report({'living_light': {'state': 'glowing'}})[4])
        self.assertTrue(living_light_report({'living_light': {'state': 'off', 'rate': 1, 'zones': 1}})[4])


# ============================================================================================ product checks

INSPECT_CHILD = r'''
import contextlib, io, json, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
from test_listening_session import FakeBackend
import room_session, session_service, session_client
controller = room_session.Controller(FakeBackend(), Path(tempfile.mkdtemp()) / 'controller')
service = session_service.Service(controller)
session_client.request = lambda action, arguments=None, *a, **k: service.execute(action, arguments or {})
import roomctl
sys.argv = ['listening-roomctl', 'inspect']
out = io.StringIO()
with contextlib.redirect_stdout(out):
    code = roomctl.main()
controller.close()
print('CODE', code)
print('JSON', out.getvalue().strip().splitlines()[-1] if out.getvalue().strip() else '')
'''


class InspectProduct(unittest.TestCase):
    """Criterion 7, without a window: `listening-roomctl inspect` (roomctl's own code, a session test double in a
    child process with its own HOME and runtime dir) reports `living_light` with a valid state, a reason when off,
    a sample-rate key and a zone-count key. With no window and nothing on Now it must not claim `active`."""

    def test_inspect_reports_living_light(self):
        with tempfile.TemporaryDirectory(prefix='o14l-inspect-') as home:
            runtime = Path(home) / 'run'
            runtime.mkdir(mode=0o700)
            environment = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=str(runtime), XDG_STATE_HOME=home + '/state',
                               XDG_CONFIG_HOME=home + '/config', XDG_CACHE_HOME=home + '/cache',
                               XDG_DATA_HOME=home + '/data', LISTENING_HUB_CATALOG=str(SOURCE / 'catalogue.json'))
            result = subprocess.run([sys.executable, '-c', INSPECT_CHILD, str(SOURCE), str(ROOT / 'tests')],
                                    env=environment, capture_output=True, text=True, timeout=120)
        line = next((l[5:] for l in result.stdout.splitlines() if l.startswith('JSON ')), '')
        self.assertTrue(line, 'roomctl inspect printed nothing: %s %s' % (result.stdout[-400:], result.stderr[-800:]))
        snapshot = json.loads(line)
        state, reason, rate, zones, problems = living_light_report(snapshot)
        self.assertEqual(problems, [], 'living_light in inspect: %s' % problems)
        self.assertIn(state, ('idle', 'off'), 'no window and nothing on Now, yet living_light is %r' % state)


class Documentation(unittest.TestCase):
    """Criterion 11: README (the tour and the preferences), CHANGELOG [Unreleased] (or [2.9.0]) and the visuals plan."""

    def test_readme(self):
        text = (ROOT / 'README.md').read_text()
        self.assertGreaterEqual(text.count('Living light'), 2,
                                'README names Living light in the tour and in the preferences (twice or more)')
        self.assertRegex(text, r'(?i)dissolv', 'README describes the room-change dissolve')

    def test_changelog_unreleased(self):
        # Revision at release (2026-12-05): before the release the entry is under [Unreleased]; from 2.9.0 on, under
        # the release that shipped it. One section must carry both words; no other section counts.
        text = (ROOT / 'CHANGELOG.md').read_text()
        sections = [m.group(1) for heading in (r'Unreleased', r'2\.9\.0')
                    for m in [re.search(r'## \[' + heading + r'\][^\n]*(.*?)(?=\n## \[|\Z)', text, re.S)] if m]
        self.assertTrue(any('Living light' in s and re.search(r'(?i)dissolv', s) for s in sections),
                        'CHANGELOG [Unreleased] or [2.9.0] describes Living light and the dissolve')

    def test_visuals_plan_note(self):
        self.assertTrue('Living light' in (ROOT / 'docs/plans/listening-room-visuals.md').read_text(),
                        'docs/plans/listening-room-visuals.md has a note on Living light')


class Fixtures(unittest.TestCase):
    """The probe's premises, from the product's own data: seven year-round tuned rooms and every seasonal room have
    light zones, Finnish discoveries has none (the built-in "no usable zones" case), and Long chant has no tuning (criterion 4's derived case)."""

    def test_premises(self):
        lit, unlit = tuned_rooms()
        # Revision 2026-12-11 (XMAS escalation E4): the list was the seven year-round lit rooms exactly. Each seasonal
        # room (a recipe with a 'season', XMAS criterion 17) must have light zones too: the same bar, more rooms.
        import room_catalogue
        seasonal = [recipe['id'] for recipe in room_catalogue.RECIPES if 'season' in recipe]
        self.assertEqual(sorted(lit), sorted(['after-hours', 'atomic-lounge', 'midnight-library', 'night-drive',
                                              'northern-quiet', 'velvet-circuit', 'wizard-valley'] + seasonal))
        self.assertEqual(unlit, ['finnish-discoveries'])
        self.assertIsNone(tuning('long-chant'))
        self.assertIsNone(tuning('long-chant-ritual'))


if __name__ == '__main__':
    unittest.main()
