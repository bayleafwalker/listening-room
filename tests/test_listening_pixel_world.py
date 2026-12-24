"""Exercise authored histories through the same load, edit and export boundary as the player."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_tree  # noqa: E402
source_tree.use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')
import pixel_catalogue as catalogue
import pixel_documents as documents
import pixel_scene

HARBOUR = catalogue.ROOT / 'talvisatama'
FALLS = catalogue.ROOT / 'kipinakoski'


def changed_pixels(scene, elapsed_ms, first, second):
    def pixels(branch):
        data = scene.rgba_at(elapsed_ms, branch=branch, snow=False)
        return np.frombuffer(data, np.uint32).reshape(scene.height, scene.width)
    return pixels(first) != pixels(second)


class ShippedWorlds(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.harbour = pixel_scene.load(HARBOUR)
        cls.falls = pixel_scene.load(FALLS)

    def test_histories_agree_before_their_fork_and_allow_seeking_in_either_direction(self):
        for scene, branch, alternative, event, start in (
                (self.harbour, 'crossing', 'cancelled', 'pass', 120000),
                (self.falls, 'tended', 'unattended', 'log', 450000)):
            with self.subTest(scene=scene.spec['id']):
                world = scene.world
                self.assertEqual(world.duration_ms, 960000)
                self.assertEqual(world.default_branch, branch)
                self.assertEqual(set(world.branches), {branch, alternative})
                self.assertNotIn(event, world.at(start - 1).ages)
                self.assertEqual(world.at(start).ages[event], 0)
                self.assertNotIn(event, world.at(690000, branch=alternative).ages)
                later = scene.rgba_at(690000)
                self.assertTrue(later != scene.rgba_at(690000, branch=alternative))
                self.assertTrue(scene.rgba_at(start - 1) == scene.rgba_at(start - 1, branch=alternative))
                self.assertTrue(later == scene.rgba_at(690000 - world.duration_ms, branch=branch))
                self.assertTrue(later == scene.rgba_at(690000 + world.duration_ms * 10000))
                self.assertTrue(scene.rgba_at(959999) == scene.rgba_at(959999, branch=alternative))
                self.assertTrue(scene.rgba_at(0) == scene.rgba_at(world.duration_ms))

    def test_ferry_reaches_water_and_later_changes_the_waiting_room(self):
        wake = changed_pixels(self.harbour, 138000, 'crossing', 'cancelled')
        tail = changed_pixels(self.harbour, 156000, 'crossing', 'cancelled')
        lights = changed_pixels(self.harbour, 690000, 'crossing', 'cancelled')
        masks = self.harbour.masks()
        self.assertFalse((wake | tail)[~masks['water']].any())
        self.assertLess(np.nonzero(wake)[1].mean(), np.nonzero(tail)[1].mean())
        self.assertFalse(changed_pixels(self.harbour, 200000, 'crossing', 'cancelled').any())
        self.assertTrue(lights[317:361, 1150:1400].any())
        self.assertTrue(lights[masks['windows']].any())

    def test_tending_the_fire_has_a_lasting_local_effect(self):
        changed = changed_pixels(self.falls, 690000, 'tended', 'unattended')
        masks = self.falls.masks()
        self.assertTrue(changed[masks['flame-bed']].any())
        self.assertTrue(changed[masks['firelight']].any())
        self.assertFalse(changed[masks['main-fall']].any())

    def test_each_axis_controls_pixels_without_mutating_the_default(self):
        for scene in (self.harbour, self.falls):
            before = scene.rgba_at(690000)
            for axis in ('daylight', 'season', 'weather'):
                with self.subTest(scene=scene.spec['id'], axis=axis):
                    self.assertTrue(scene.rgba_at(690000, **{axis: 0}) != scene.rgba_at(690000, **{axis: 1}))
            self.assertTrue(before == scene.rgba_at(690000, **scene.world.axes))
            self.assertTrue(before == scene.rgba_at(690000))

    def test_world_render_still_honours_snow_and_hidden_layers(self):
        at = self.harbour.rgba_at
        snow_ids = {l['id'] for l in self.harbour.spec['layers'] if l['kind'] == 'snow'}
        dry = at(138000, snow=False)
        self.assertTrue(dry != at(138000))
        self.assertTrue(dry == at(138000, hidden=snow_ids))
        self.assertTrue(dry != at(138000, hidden={'water'}, snow=False))


class PackBoundary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def legacy_pack(self):
        return shutil.copytree(HARBOUR, self.root / HARBOUR.name, ignore=shutil.ignore_patterns('world.json'))

    def small_world(self, pack):
        size = json.loads((pack / 'scene.json').read_bytes())['size']
        return dict(schema='listening-room.pixel-world/v1', size=size, markers=[], snow_gain='season',
                    timeline=dict(duration_ms=1000, default_branch='test', branches={'test': 'Test'},
                                  axes=dict(daylight=1, season=0, weather=1), events=[], signals={}),
                    regions=dict(corner=dict(area=[[[0, 0], [2, 0], [2, 2], [0, 2]]],
                                             exclude=[[[1, 1], [2, 1], [2, 2], [1, 2]]])),
                    effects=[dict(op='add', region='corner', signal='daylight', delta=[255, -255, 255], neutral=0),
                             dict(op='tint', region='corner', signal='weather', color=[1, 100, 21], strength=.5)])

    def test_mask_order_clipping_and_snow_gain_with_independent_clocks(self):
        pack = self.legacy_pack()
        (pack / 'world.json').write_text(json.dumps(self.small_world(pack)))
        scene = pixel_scene.load(pack)
        # The world restarts, while the underlying painting has advanced 24 ticks.
        original = scene.rgba(24, snow=False)
        self.assertTrue(original != scene.rgba(0, snow=False))
        self.assertTrue(original == scene.rgba_at(1000, daylight=0, weather=0))
        self.assertTrue(scene.rgba(24) == scene.rgba_at(1000, daylight=0, weather=0, season=1))
        expected = np.frombuffer(original, np.uint8).reshape(scene.height, scene.width, 4).copy()
        # Saturated magenta followed by a half tint. Only the L-shaped corner changes.
        expected[0, :3] = expected[:3, 0] = [128, 50, 138, 255]
        self.assertTrue(expected.tobytes() == scene.rgba_at(1000))

    def test_backing_comes_from_the_immutable_plate_and_cannot_wrap_edges(self):
        pack = self.legacy_pack()
        spec = self.small_world(pack)
        effect = dict(op='patch', signal='season', region='corner', offset=[700, 300], rows=[0, 2])
        spec['effects'].append(effect)
        path = pack / 'world.json'
        path.write_text(json.dumps(spec))
        scene = pixel_scene.load(pack)
        out = np.frombuffer(scene.rgba_at(0, season=1, snow=False), dtype='<u4')
        self.assertEqual(out[0], scene.base[300*scene.width + 700])
        self.assertEqual(out[2*scene.width], scene.base[302*scene.width + 700])
        for option in ({'offset': [-1, 0]}, {'offset': [0, scene.height-1]}, {'rows': [0, 1]}):
            spec['effects'][-1] = dict(effect, **option)
            path.write_text(json.dumps(spec))
            with self.assertRaisesRegex(ValueError, 'patch'):
                pixel_scene.load(pack)

    def test_missing_world_preserves_exact_v1_pixels_and_rejects_overrides(self):
        pack = self.legacy_pack()
        scene = pixel_scene.load(pack)
        bundled = pixel_scene.load(HARBOUR)
        self.assertIsNone(scene.world)
        for ms, options in [(-1, {}), (42, {'snow': False}), (690000, {'hidden': {'water'}})]:
            expected = bundled.rgba(bundled.frame_at(ms), **options)
            self.assertTrue(scene.rgba_at(ms, **options) == expected)
            self.assertTrue(scene.rgba(scene.frame_at(ms), **options) == expected)
        for option in ({'branch': 'crossing'}, {'daylight': 0}, {'season': 0}, {'weather': 0}):
            with self.subTest(option=option), self.assertRaises(ValueError):
                scene.rgba_at(0, **option)
        exported = documents.export_copy(pack, scene.spec, 'Old loop', self.root / 'out')
        self.assertFalse((exported / 'world.json').exists())

    def test_incremental_edit_matches_saved_and_exported_worlds(self):
        for directory, layer_id, branch in ((HARBOUR, 'water', 'cancelled'), (FALLS, 'pool', 'unattended')):
            with self.subTest(scene=directory.name):
                source, original = documents.open_scene(directory)
                edit = deepcopy(source)
                layer = next(layer for layer in edit['layers'] if layer['id'] == layer_id)
                layer['delta'] = [64, 34, 20]
                spec = documents.compile_spec(edit, source, original.spec)
                preview = pixel_scene.Scene(spec, original.indices, original.palette, previous=original)
                options = dict(branch=branch, season=.25, weather=.55, daylight=.75)
                expected = preview.rgba_at(690000, **options)
                self.assertTrue(expected != original.rgba_at(690000, **options))
                with mock.patch.dict(os.environ, XDG_DATA_HOME=str(self.root / 'data')):
                    saved = documents.save_copy(directory, edit, 'Saved ' + directory.name)
                exported = documents.export_copy(directory, edit, 'Export ' + directory.name, self.root / 'out')
                for pack in (saved, exported):
                    self.assertEqual((pack / 'world.json').read_bytes(), (directory / 'world.json').read_bytes())
                    _, reopened = documents.open_scene(pack)
                    self.assertTrue(reopened.rgba_at(690000, **options) == expected)

    def test_invalid_world_fails_closed_before_playback(self):
        pack = self.legacy_pack()
        path = pack / 'world.json'
        good = self.small_world(pack)
        effect = good['effects'][0]
        marker = dict(at_ms=0, title='Start')
        for invalid in [[], dict(good, typo=True), dict(good, schema='unknown'), dict(good, size=[1, 1]),
                        dict(good, markers=[marker, marker]), dict(good, snow_gain='missing'),
                        dict(good, effects=[dict(effect, neutral=float('nan'))]),
                        dict(good, timeline={}), dict(good, effects=[dict(effect, op='unknown')]),
                        dict(good, effects=[dict(effect, region='missing')]),
                        dict(good, effects=[dict(effect, signal='missing')])]:
            path.write_text(json.dumps(invalid))
            with self.assertRaises(ValueError):
                pixel_scene.load(pack)
        path.write_text('{"size":[1,1],' + json.dumps(good)[1:])
        with self.assertRaisesRegex(ValueError, 'duplicate JSON key'):
            pixel_scene.load(pack)

    def test_linked_or_dangling_world_cannot_be_loaded_or_published(self):
        pack = self.legacy_pack()
        source, _ = documents.open_scene(pack)
        path = pack / 'world.json'
        for target in (HARBOUR / 'world.json', self.root / 'missing'):
            path.symlink_to(target)
            with self.assertRaises(ValueError):
                pixel_scene.load(pack)
            with self.assertRaises(ValueError):
                documents.export_copy(pack, source, 'Broken', self.root / 'out')
            path.unlink()
        self.assertFalse(list((self.root / 'out').glob('*')))


if __name__ == '__main__':
    unittest.main()
