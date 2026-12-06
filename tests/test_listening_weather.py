"""Weather in situ (room_weather.py): the implementation's own checks.

The outcome's acceptance oracles are test_listening_o20w_oracles.py; these pin the design's parts:
reproducible maps, depth layers, shared wind, sway, tumbling, local light, entries and gusts,
release maps, and the frame budget.
"""
import hashlib
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402

import room_hours  # noqa: E402
import room_weather  # noqa: E402

ROOMS = ('room-after-hours', 'room-atomic-lounge', 'room-finnish-discoveries', 'room-northern-quiet',
         'room-wizard-valley', 'scene-long-chant-ritual')


def plain_maps(depth=None, light=None, name='plain'):
    return room_weather.Maps(np.ones((200, 300), np.float32),
                             np.ones((8, 8), np.float32) if depth is None else depth, light, name=name)


class MapsTests(unittest.TestCase):
    def test_committed_maps_match_their_derivation(self):
        import weather_masks
        self.assertEqual(weather_masks.main(['--check']), 0)

    def test_every_room_with_open_air_has_maps_and_the_rest_have_none(self):
        for view in ROOMS:
            maps = room_weather.maps_for(view)
            self.assertIsNotNone(maps, view)
            self.assertTrue(.02 < float((maps.open > 0).mean()) < .8, view)
            self.assertIsNotNone(maps.light, view)
        for view in ('room-velvet-circuit', 'room-midnight-library', 'room-night-drive', 'moonlit-lake', None):
            self.assertIsNone(room_weather.maps_for(view), view)

    def test_layer_masks_never_reach_past_the_open_air(self):
        for view in ROOMS:
            maps = room_weather.maps_for(view)
            for index in range(len(room_weather.LAYERS)):
                mask = maps.layer_mask(index)
                self.assertFalse(((mask > 0) & (maps.open <= 0)).any(), (view, index))

    def test_far_layers_hide_behind_nearer_surfaces(self):
        # Northern quiet: the far shore's forest (depth about 0.8) hides the far layer but not the near ones.
        maps = room_weather.maps_for('room-northern-quiet')
        row, col = int(.38 * maps.height), int(.6 * maps.width)
        self.assertGreater(maps.open[row, col], 0)
        self.assertEqual(maps.layer_mask(0)[row, col], 0)
        self.assertGreater(maps.layer_mask(2)[row, col], .9)
        self.assertGreater(maps.layer_mask(0)[int(.1 * maps.height), col], .9)      # the sky is farther still

    def test_painting_box_places_a_painting_as_the_render_and_import_do(self):
        self.assertEqual(room_weather.painting_box(1440, 810, 1672 / 941), (0.0, 0.0, 1440.0, 810.0))
        x, y, w, h = room_weather.painting_box(1440, 810, 1915 / 821)
        self.assertAlmostEqual(w, 1440)
        self.assertAlmostEqual(h, 1440 / (1915 / 821))
        self.assertAlmostEqual(y, (810 - h) / 2)

    def test_a_scene_uses_its_release_maps_and_checks_listed_digests(self):
        size = (240, 100)
        envelope = np.zeros((100, 240), np.uint8)
        envelope[:40] = 255
        sky = np.zeros_like(envelope)
        sky[:20] = 255
        depth = np.tile(np.linspace(65535, 0, 100, dtype=np.uint16)[:, None], (1, 240))
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root) / 'demo'
            (directory / 'maps').mkdir(parents=True)
            Image.fromarray(envelope).save(directory / 'maps' / 'envelope.png')
            Image.fromarray(sky).save(directory / 'maps' / 'sky.png')
            Image.fromarray(depth).save(directory / 'maps' / 'depth.png')
            Image.new('RGB', (1440, 810), (90, 90, 120)).save(directory / 'still.png')
            (directory / 'provenance.json').write_text(json.dumps({'scene': 'demo'}))
            maps = room_weather.scene_maps(directory, 'scene-demo')
            self.assertEqual(maps.source, 'release')
            self.assertEqual((maps.width, maps.height), size)
            self.assertFalse((maps.open[60:] > 0).any())
            self.assertGreater(maps.depth[0].mean(), .95)
            self.assertLess(maps.depth[-1].mean(), .05)
            listed = {'maps': {'envelope': {'file': 'maps/envelope.png',
                                            'sha256': hashlib.sha256(b'something else').hexdigest()}}}
            (directory / 'provenance.json').write_text(json.dumps(listed))
            self.assertIsNone(room_weather.scene_maps(directory, 'scene-demo'))
            digest = hashlib.sha256((directory / 'maps' / 'envelope.png').read_bytes()).hexdigest()
            listed['maps']['envelope']['sha256'] = digest
            (directory / 'provenance.json').write_text(json.dumps(listed))
            self.assertIsNotNone(room_weather.scene_maps(directory, 'scene-demo'))

    def test_long_chant_falls_back_until_its_release_ships_maps(self):
        maps = room_weather.maps_for('scene-long-chant-ritual')
        directory = Path(room_weather.__file__).parent / 'bundled_scenes' / 'long-chant-ritual'
        has_maps = any((directory / sub / 'envelope.png').is_file() for sub in ('.', 'maps', 'maps/shared'))
        self.assertEqual(maps.source, 'release' if has_maps else 'fallback')


class MotionTests(unittest.TestCase):
    def test_at_least_three_depth_layers_scale_with_distance(self):
        layers = room_weather.LAYERS
        self.assertGreaterEqual(len(layers), 3)
        far_to_near = sorted(layers, key=lambda layer: -layer['depth'])
        for key in ('radius', 'speed', 'parallax'):
            values = [layer[key] for layer in far_to_near]
            self.assertEqual(values, sorted(values), key)
        self.assertLess(far_to_near[0]['alpha'], far_to_near[2]['alpha'])
        self.assertEqual(far_to_near[-1]['blur'], 2)                     # the nearest are out of focus

    def test_near_snow_is_motion_blurred_and_far_snow_is_not(self):
        weather = room_weather.Weather(plain_maps(), 'snow')
        records = dict(weather.records(10.0, (0, 0, 3440, 1440)))
        nearest = [key[0] for _, _, _, key in records[3]]
        self.assertGreater(sum(shape[0] == 'streak' for shape in nearest) / len(nearest), .8)
        # Streaks lie along the motion: the shared wind slants them all the same way.
        angles = [shape[1] for shape in nearest if shape[0] == 'streak']
        wind = weather.wind.speed(10.0)
        self.assertTrue(np.mean(np.sign(angles) == np.sign(wind)) > .6 or abs(wind) < .004)

    def test_wind_is_shared_and_sway_is_between_0_3_and_1_5_hz(self):
        weather = room_weather.Weather(plain_maps(), 'snow')
        for layer in weather.layers:
            self.assertTrue(((layer['frequency'] >= .3) & (layer['frequency'] <= 1.5)).all())
            self.assertGreater(np.std(layer['phase']), 1.5)                 # random phase
        speeds = [weather.wind.speed(t) for t in np.arange(0, 120, .5)]
        self.assertLess(max(abs(np.diff(speeds))) / .5, .02)               # gusts of seconds, not jitter
        self.assertGreater(max(speeds) - min(speeds), .01)                  # but varying
        # The shared drift moves every particle of a layer alike: their mean horizontal velocity is the wind's.
        layer = weather.layers[1]
        u, v, vx, vy, *_ = weather.positions(layer, 33.0)
        self.assertAlmostEqual(float(np.mean(vx)), weather.wind.speed(33.0), delta=.002)

    def test_wind_travel_is_the_integral_of_its_speed(self):
        wind = room_weather.Weather(plain_maps(), 'snow').wind
        for t in (5.0, 40.0, 200.0):
            ts = np.linspace(0, t, 20001)
            numeric = np.trapezoid([wind.speed(x) for x in ts], ts)
            self.assertAlmostEqual(wind.travel(t), numeric, delta=.002 * max(1, t / 40))

    def test_leaves_and_petals_tumble(self):
        for kind in ('leaves', 'petals'):
            weather = room_weather.Weather(plain_maps(), kind)
            layer = weather.layers[0]
            *_, a0, f0 = weather.positions(layer, 10.0)
            *_, a1, f1 = weather.positions(layer, 11.0)
            self.assertTrue((np.abs(a1 - a0) > .5).all(), kind)
            self.assertGreater(np.abs(f1 - f0).mean(), .1, kind)

    def test_no_rows_grid_or_repetition(self):
        weather = room_weather.Weather(plain_maps(), 'snow')
        layer = weather.layers[0]
        seen = []
        for t in (0.0, 30.0, 60.0, 90.0, 120.0):
            u, v, *_ = weather.positions(layer, t)
            # Rows would leave many empty and many crowded bins: far more spread than chance (chi-square,
            # 9 degrees of freedom; 27.9 is p = .001 for uniform particles).
            counts, _ = np.histogram(v, bins=10, range=(layer['span'][1], layer['span'][3]))
            self.assertLess(((counts - counts.mean()) ** 2 / counts.mean()).sum(), 27.9, (t, counts))
            seen.append(np.round(u * 400).astype(int))
        for a in range(len(seen)):
            for b in range(a + 1, len(seen)):
                self.assertLess(np.mean(seen[a] == seen[b]), .05)      # no instant repeats another

    def test_particles_enter_from_above_the_mask_and_gusts_fade_slowly(self):
        maps = room_weather.maps_for('room-atomic-lounge')
        weather = room_weather.Weather(maps, 'snow')
        step = .05
        for layer_number, layer in enumerate(weather.layers):
            box = maps.layer_box(layer['index'])
            previous = weather.positions(layer, 0.0)
            part = layer['slice']
            gusts, entries = weather._gust_fade(0.0)[part], weather._entry_fade(0.0, *weather._state(0.0)[:2])[part]
            for t in np.arange(step, 60, step):
                now = weather.positions(layer, t)
                wrapped = now[1] < previous[1] - .1
                # A fall restarts above the layer's mask, never inside it.
                self.assertTrue((now[1][wrapped] < box[1]).all(), (layer['index'], t))
                self.assertTrue((previous[1][wrapped] > box[3]).all(), (layer['index'], t))
                # Gusts thin and thicken the fall, and a particle coming into view mid-air fades in: neither
                # raises a visible particle's visibility faster than 0 to 1 in 0.5 s (out of view it is not drawn).
                shown = (weather._inside(layer_number, now[0], now[1])[0]
                         & weather._inside(layer_number, previous[0], previous[1])[0])
                part = layer['slice']
                gust, entry = weather._gust_fade(t)[part], weather._entry_fade(t, *weather._state(t)[:2])[part]
                for fade, before in ((gust, gusts), (entry, entries)):
                    self.assertLessEqual(float(np.max(fade - before, where=shown, initial=0)), step / .5 + 1e-6, t)
                gusts, entries = gust, entry
                previous = now


class LightTests(unittest.TestCase):
    def test_snow_takes_the_local_light(self):
        light = np.zeros((90, 160, 3), np.float32)
        light[:, :80] = .08                                   # shadow on the left
        light[:, 80:] = (.9, .8, .6)                          # a lamp's warm light on the right
        weather = room_weather.Weather(plain_maps(light=light), 'snow')
        lums, under = [], []
        for _, items in weather.records(20.0, (0, 0, 1600, 900)):
            for cx, cy, _side, key in items:
                _shape, r, g, b, _a, levels = key
                lums.append((.2126 * r + .7152 * g + .0722 * b) / levels)
                under.append(.2126 * .9 + .7152 * .8 + .0722 * .6 if cx >= 800 else .08)
        lums, under = np.array(lums), np.array(under)
        self.assertGreater(lums[under > .5].mean(), lums[under < .5].mean() + .3)
        self.assertGreater(np.corrcoef(lums, under)[0, 1], .9)

    def test_particles_take_the_hour_grade(self):
        # compose draws the weather first and the grade over it, as the window does.
        image = Image.new('RGB', (480, 270), (30, 30, 40))
        weather = room_weather.Weather(plain_maps(), 'snow')
        day = np.asarray(room_hours.compose(image, 'day', particles=weather, t=5), dtype=float)
        night = np.asarray(room_hours.compose(image, 'night', particles=weather, t=5), dtype=float)
        flakes = day.sum(axis=2) > 200
        self.assertTrue(flakes.any())
        self.assertLess(night[flakes].mean(), day[flakes].mean() * .9)


class BudgetTests(unittest.TestCase):
    def test_the_ceiling_follows_the_frame_budget(self):
        for kind in room_weather.KINDS:
            spent = room_weather.FRAME_OVERHEAD_US + room_weather.ceiling(kind) * room_weather.PARTICLE_COST_US[kind]
            self.assertLessEqual(spent, room_weather.FRAME_BUDGET_MS * 1000)
        self.assertGreater(room_weather.ceiling('snow'), 60)
        self.assertEqual(room_hours.MAX_PARTICLES, room_weather.MAX_PARTICLES)

    def test_every_room_stays_within_the_ceiling(self):
        for view in ROOMS:
            for kind in room_weather.KINDS:
                weather = room_hours.weather_for(view, kind)
                self.assertIsNotNone(weather, (view, kind))
                self.assertLessEqual(weather.count, room_weather.SIMULATED_LIMIT * room_weather.ceiling(kind))
                for t in np.linspace(0, 90, 19):
                    drawn = sum(len(items) for _, items in weather.records(t, (0, 0, 3440, 1440)))
                    self.assertLessEqual(drawn, room_weather.ceiling(kind), (view, kind, t))


if __name__ == '__main__':
    unittest.main()
