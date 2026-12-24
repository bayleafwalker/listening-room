"""Finite paths, reproducible sampling and the shipped paintings' boundaries."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
import weakref

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_tree  # noqa: E402
source_tree.use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')
import pixel_catalogue as catalogue
import pixel_scene

HARBOUR = catalogue.ROOT / 'talvisatama'


class SmallPainting(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / 'jetty'
        self.directory.mkdir()
        self.path = [[0, 0], [1, 0], [1, 1], [1, 2], [2, 2]]
        self.spec = dict(schema=catalogue.SCHEMA, id='jetty', title='Jetty', description='A jetty.',
                         revision=1, motion='A light follows the bend.', accent='#ffa244',
                         size=[3, 3], focal=[.5, .5], seed=2, fps=5, frames=5, signals={},
                         layers=[dict(kind='cycle', id='chase', path=self.path,
                                      colors=[[255]*3] + [[0]*3]*4, cycles=1)])
        self.png = self.directory / 'plate.png'
        self.plate = Image.new('P', (3, 3))
        self.plate.putpalette([0, 0, 0])
        self.plate.save(self.png)
        self.manifest = self.directory / 'scene.json'
        self.manifest.write_text(json.dumps(self.spec))

    def test_one_lit_pixel_follows_the_path_and_wraps(self):
        scene = pixel_scene.load(self.directory)
        for t in (0, 1, 2, 3, 4, 5, 76, -1):
            frame = np.frombuffer(scene.rgba(t), np.uint8).reshape(3, 3, 4)
            x, y = self.path[t % 5]
            self.assertEqual(frame[y, x].tolist(), [255]*4)
            self.assertEqual(frame[:, :, :3].sum(), 3*255)
            self.assertTrue(np.all(frame[:, :, 3] == 255))
        self.assertEqual([scene.frame_at(ms) for ms in (0, 199, 200, 999, 1000)], [0, 0, 1, 4, 0])

    def test_bad_programs_fail_before_rendering(self):
        layer, = self.spec['layers']
        for values in [
            {'schema': 'other'}, {'id': 'elsewhere'}, {'fps': True}, {'frames': 4},
            {'layers': [layer, layer]}, {'layers': [dict(layer, typo=4)]},
            {'layers': [dict(layer, path=[[0, 1], [0, 1]])]},
            {'layers': [dict(layer, path=[[0, 0], [3, 1]])]},
            {'signals': {'pulse': dict(cycles=1, keys=[[0, 0], [1, 1]])}},
            {'signals': {'pulse': dict(cycles=1, keys=[[0, 0], [.5, 1], [.4, 1], [1, 0]])}},
            {'layers': [dict(kind='light', id='lens', signal='unknown', dim=[0]*3, strength=1,
                             area=[[[0, 0], [1, 0], [1, 1]]])]},
        ]:
            with self.subTest(values=values), self.assertRaises(ValueError):
                catalogue.validate(dict(self.spec, **values), 'jetty')
        self.manifest.write_text('{"id":"jetty","id":"other"}')
        with self.assertRaisesRegex(ValueError, 'duplicate JSON key'):
            pixel_scene.load(self.directory)

    def test_bad_plates_and_empty_masks_fail_closed(self):
        for image in (self.plate.convert('RGB'), self.plate.resize((2, 2))):
            image.save(self.png)
            with self.assertRaisesRegex(ValueError, 'indexed PNG'):
                pixel_scene.load(self.directory)
        self.plate.save(self.png, transparency=0)
        with self.assertRaisesRegex(ValueError, 'indexed PNG'):
            pixel_scene.load(self.directory)
        self.plate.save(self.png)
        layer = dict(kind='ripple', id='water', area=[[[0, 0], [2, 0], [1, 2]]],
                     cycles=1, delta=[1]*3, select={'red_minus_green': [1, 255]})
        self.manifest.write_text(json.dumps(dict(self.spec, layers=[layer])))
        with self.assertRaisesRegex(ValueError, 'water selects no pixels'):
            pixel_scene.load(self.directory)

    def test_only_bundled_plates_qualify_and_one_bad_pack_does_not_hide_the_rest(self):
        self.assertIsNone(catalogue.focal(str(self.png)))
        other = self.directory.parent / 'other'
        other.mkdir()
        (other / 'scene.json').write_text('{}')
        with mock.patch.object(catalogue, 'ROOT', self.directory.parent):
            catalogue._catalogue.cache_clear()
            self.addCleanup(catalogue._catalogue.cache_clear)
            with self.assertLogs('pixel_catalogue', level='WARNING'):
                preset, = catalogue.presets()
            self.assertEqual(preset['id'], 'pixel-jetty')
            self.assertEqual(catalogue.focal(str(self.png)), (.5, .5))
            preset['name'] = 'edited'
            self.assertEqual(catalogue.presets()[0]['name'], 'Jetty')


class Harbour(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene = pixel_scene.load(HARBOUR)

    def test_every_shipped_scene_compiles_and_releases_its_arrays(self):
        for directory in catalogue.ROOT.iterdir():
            if directory.is_dir():
                with self.subTest(directory=directory):
                    scene = pixel_scene.load(directory)
                    self.assertTrue(catalogue.for_picture({'preset_id': 'pixel-' + directory.name}))
                    self.assertEqual(len(scene.rgba(0)), scene.width * scene.height * 4)
                    reference = weakref.ref(scene)
                    del scene
                    self.assertIsNone(reference())

    def test_random_access_after_a_gap_and_across_wrap(self):
        scene = self.scene
        self.assertEqual((scene.frames, scene.fps), (576, 24))
        self.assertEqual(scene.frame_at(23999), 575)
        self.assertEqual(scene.frame_at(24000), 0)
        first = scene.rgba(0)
        last = scene.rgba(-1)
        self.assertTrue(last == scene.rgba(575))
        self.assertTrue(first == scene.rgba(576))
        self.assertTrue(first != last)
        fresh = pixel_scene.load(HARBOUR)
        self.assertTrue(fresh.rgba(369) == scene.rgba(scene.frame_at(15375 + 24000*10000)))
        self.assertTrue(first != fresh.rgba(0, snow=False))

    def test_beacon_and_reflection_dim_together_and_quiet_pixels_stay_put(self):
        scene = self.scene
        masks = scene.masks()
        moving = np.logical_or.reduce([masks[l['id']] for l in scene.spec['layers'] if l['kind'] != 'snow'])
        for x, y in [(1483, 408), (1157, 329), (447, 620), (807, 424), (137, 650)]:
            self.assertFalse(moving[y, x])
        def dry(tick):
            return np.frombuffer(scene.rgba(tick, snow=False), np.uint8).reshape(scene.height, scene.width, 4)
        lit, dim, next_pulse = map(dry, (0, 90, 144))
        base = scene.base.view(np.uint8).reshape(lit.shape)
        for frame in (lit, dim, next_pulse):
            self.assertTrue(np.array_equal(frame[~moving], base[~moving]))
        for name in ('beacon-lens', 'beacon-trail'):
            red = [frame[masks[name], 0].mean() for frame in (lit, dim, next_pulse)]
            self.assertLess(red[1], min(red[0], red[2]))
        self.assertTrue(np.any(lit[masks['water']] != dim[masks['water']]))

    def test_other_layers_do_not_change_the_snow_tracks(self):
        scene = self.scene
        spec = deepcopy(scene.spec)
        spec['layers'] = [layer for layer in spec['layers'] if layer['kind'] == 'snow']
        snow = pixel_scene.Scene(spec, scene.indices, scene.palette)
        spec['layers'].insert(0, dict(kind='cycle', id='new', cycles=1,
                                      path=[[0, 0], [1, 1]], colors=[[0]*3, [255]*3], opacity=0))
        another = pixel_scene.Scene(spec, scene.indices, scene.palette)
        self.assertTrue(another.rgba(23) == snow.rgba(23))


class ForestPool(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scene = pixel_scene.load(catalogue.ROOT / 'kipinakoski')

    def frame(self, tick):
        return np.frombuffer(self.scene.rgba(tick), np.uint8).reshape(self.scene.height, self.scene.width, 4)

    def test_v1_painting_needs_only_the_shipped_pair(self):
        directory = catalogue.ROOT / 'kipinakoski'
        self.assertEqual(self.scene.spec['schema'], 'listening-room.pixel-scene/v1')
        self.assertEqual({layer['kind'] for layer in self.scene.spec['layers']}, {'cycle', 'light', 'ripple'})
        self.assertEqual(self.scene.frame_at(23999), 575)
        self.assertEqual(self.scene.frame_at(24000), 0)
        with tempfile.TemporaryDirectory() as temp:
            pack = Path(temp) / directory.name
            pack.mkdir()
            for item in ('scene.json', 'plate.png'):
                (pack / item).write_bytes((directory / item).read_bytes())
            another = pixel_scene.load(pack)
            for t in (0, 91, 575):
                self.assertTrue(self.scene.rgba(t) == another.rgba(t + another.frames))

    def test_water_descends_while_flames_and_sparks_rise(self):
        # Remove the fixed painting, then follow the moving highlights from one
        # frame to the next. Test the final composite on both sides of the wrap.
        boxes = [('fall', 552, 240, 610, 407, 1, 10),
                 ('flame', 1234, 437, 1324, 519, 1, -3),
                 ('sparks', 1260, 310, 1363, 392, 0, -2)]
        traces = {name: [] for name, *_ in boxes}
        for tick in range(-16, 16):
            image = self.frame(tick)
            for name, x0, y0, x1, y1, channel, _ in boxes:
                traces[name].append(image[y0:y1, x0:x1, channel].copy())
        for name, *_, shift in boxes:
            with self.subTest(name=name):
                a = np.array(traces[name], dtype=np.float32)
                a -= a.mean(axis=0)
                offset = abs(shift)
                down = (a[:-1, :-offset] * a[1:, offset:]).mean()
                up = (a[:-1, offset:] * a[1:, :-offset]).mean()
                expected, reversed_ = (down, up) if shift > 0 else (up, down)
                self.assertGreater(expected, 0)
                self.assertGreater(expected, reversed_ * 1.1)

    def test_the_kettle_and_flame_share_the_hearth_without_lighting_the_sky(self):
        scene = self.scene
        pulse = scene.signals['hearth']
        bright, dim = self.frame(int(pulse.argmax())), self.frame(int(pulse.argmin()))
        for x, y in ((1418, 534), (1073, 659), (1286, 499)):
            self.assertGreater(int(bright[y, x, 1]), int(dim[y, x, 1]) + 8)
        base = scene.base.view(np.uint8).reshape(bright.shape)
        moving = np.logical_or.reduce(list(scene.masks().values()))
        for x, y in ((1068, 189), (887, 200), (1575, 442), (304, 332)):
            self.assertFalse(moving[y, x])
        self.assertTrue(np.array_equal(bright[~moving], base[~moving]))
        self.assertTrue(np.array_equal(dim[~moving], base[~moving]))
        self.assertTrue(np.any(bright[480:560, 530:699] != dim[480:560, 530:699]))


if __name__ == '__main__':
    unittest.main()
