"""Renderer-level checks of the material recipes and a real directory of camera frames."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import author_score
import authoring
import pixel_catalogue
import pixel_scene


class ScoreTests(unittest.TestCase):
    def setUp(self):
        palette = np.zeros((256, 3), dtype=np.int16)
        palette[:4] = [[14, 29, 47], [228, 172, 119], [169, 78, 64], [21, 28, 30]]
        indices = np.zeros((120, 144), dtype=np.uint8)
        indices[5:16, 110:121] = 2
        indices[28:42, 110:121] = 2
        self.centres = [(6, 79), (37, 76), (67, 82), (119, 77)]
        for x, y in self.centres:
            indices[y-2:y+3, x-2:x+3] = 1
        self.source = dict(schema=pixel_catalogue.SCHEMA, id='quiet', revision=3, title='Pond',
                           description='Still', motion='Old score', accent='#10849a', size=[144, 120],
                           focal=[.25, .6], fps=12, frames=48, seed=912, signals={},
                           layers=[dict(kind='cycle', id='old', colors=palette[:2].tolist(),
                                        cycles=2, path=[[0, 0], [1, 0]])])
        self.engine = pixel_scene.Scene(self.source, indices, palette)
        self.rain = dict(id='rain', kind='rain', cycles=3, box=[0, 0, 23, 58])
        self.cue = dict(source=[101, 2, 130, 18], spill=[102, 24, 132, 45],
                        at_ms=1250, lag_ms=630, rise_ms=625, hold_ms=500, fade_ms=320, duration_ms=5000)

    def brief(self, *tracks, **kw):
        raw = dict(schema=authoring.SCHEMA, intent='A new loop', size=self.source['size'],
                   tracks=list(tracks), **kw)
        return authoring.validate(raw, self.source['size'])

    def propose(self, brief, **kw):
        drawing, world, stats = author_score.propose(self.source, self.engine, brief, **kw)
        json.dumps((drawing, world, stats), allow_nan=False)
        return authoring.compile_scene(drawing, world, self.engine), stats

    def test_all_materials_are_independent_bounded_and_respect_protection(self):
        tracks = [self.rain, dict(id='up', kind='bubbles', box=[24, 0, 47, 58]),
                  dict(id='falls', kind='flow', box=[48, 0, 71, 58]),
                  dict(id='sparks', kind='embers', box=[72, 0, 95, 58]),
                  dict(id='rail', kind='chase-left', box=[0, 67, 143, 89], count=4),
                  dict(id='other', kind='chase-right', box=[0, 90, 143, 101]),
                  dict(id='pool', kind='ripple', box=[0, 102, 143, 119])]
        protect = [[0, 19, 143, 22], [15, 70, 19, 119], [113, 1, 116, 52]]
        brief = self.brief(*tracks, protect=protect, cue=self.cue)
        old = deepcopy((brief, self.source))
        scene, stats = self.propose(brief)
        self.assertEqual(old, (brief, self.source))
        self.assertEqual((scene.frames, scene.fps), (96, 24))
        self.assertEqual(scene.spec['motion'], brief['intent'])
        self.assertEqual(scene.spec['id'], self.source['id'])
        self.assertEqual(list(stats['layers']), [t['id'] for t in tracks])
        self.assertEqual(author_score.lamps(self.engine, brief['tracks'][4]), self.centres)
        self.assertEqual(scene.rgba(96), scene.rgba(0))
        self.assertNotEqual(scene.rgba(32), scene.rgba(0))
        reverse, _ = self.propose(self.brief(*reversed(tracks), protect=protect))
        self.assertEqual(scene.spec['layers'], reverse.spec['layers'][::-1])
        self.assertIsNone(reverse.world)
        for name, mask in scene.masks().items():
            self.assertEqual(stats['layers'][name]['pixels'], int(mask.sum()))
            for x0, y0, x1, y1 in protect:
                self.assertFalse(mask[y0:y1+1, x0:x1+1].any())
        for tick in (0, 1, 31, 56, 95):
            frame = np.frombuffer(scene.rgba_at(1900+tick), '<u4').reshape(scene.indices.shape)
            for x0, y0, x1, y1 in protect:
                window = np.s_[y0:y1+1, x0:x1+1]
                np.testing.assert_array_equal(frame[window], scene.base.reshape(frame.shape)[window])

    def test_seed_uses_the_edit_instead_of_the_previous_compilation(self):
        changed = dict(self.source, seed=self.source['seed']+1)
        brief = self.brief(self.rain)
        current, _, _ = author_score.propose(self.source, self.engine, brief)
        first = author_score.propose(changed, self.engine, brief)
        self.assertNotEqual(first[0]['layers'], current['layers'])
        self.assertEqual(first, author_score.propose(changed, self.engine, brief))

    def test_history_channels_follow_material_and_custom_clock(self):
        scene, _ = self.propose(self.brief(self.rain, cue=self.cue))
        self.assertIn('select', scene.world.spec['regions']['source'])
        self.assertEqual(scene.world.at(1875).values['source'], 1)
        self.assertEqual(scene.world.at(1875).values['spill'], 0)
        self.assertEqual(scene.world.at(2505).values['spill'], 1)
        self.assertEqual(scene.world.at(2505, 'quiet').values['spill'], 0)
        self.assertEqual(scene.world.at(4999).values['spill'], 0)
        def diff(ms):
            def frame(branch):
                raw = scene.rgba_at(ms, branch=branch)
                return np.frombuffer(raw, np.uint8).reshape(120, 144, 4).astype(int)
            return frame('active')-frame('quiet')
        np.testing.assert_array_equal(diff(1875)[8, 111], [78, 42, 14, 0])
        np.testing.assert_array_equal(diff(1875)[8, 105], np.zeros(4))
        np.testing.assert_array_equal(diff(2505)[30, 111], [47, 25, 8, 0])
        coincident = dict(self.cue, lag_ms=self.cue['rise_ms'])
        other, _ = self.propose(self.brief(self.rain, cue=coincident))
        self.assertIn(1875, other.world.markers)

    def test_smallest_boxes_and_dense_guides_remain_legal(self):
        for kind in authoring.KINDS:
            for w, h in ((32, 16), (144, 120)):
                with self.subTest(kind=kind, w=w):
                    track = dict(kind=kind, id='one', count=64, box=[0, 0, w-1, h-1])
                    scene, _ = self.propose(self.brief(track))
                    layer = scene.spec['layers'][0]
                    self.assertLessEqual(len(layer.get('path', [])), author_score.MAX_POINTS)
                    self.assertEqual(scene.rgba(2), scene.rgba(98))
            with self.assertRaises(ValueError):
                self.propose(self.brief(track, protect=[track['box']]))

    def camera(self, folder, sign=1):
        """Independent chromatic pulse, two cycles. No recipe, no luminance change."""
        rgb = self.engine.palette[self.engine.indices].astype(np.uint8)
        for i in range(96):
            levels = np.rint(60*np.cos(2*np.pi*(np.arange(48)-sign*i)/48)).astype(int)
            rgb[:48, 4, 0] = 100+levels
            rgb[:48, 4, 2] = 100-levels
            Image.fromarray(rgb).save(folder / f'{i:03}.png')

    def test_motion_comes_from_pixels_even_when_the_guide_requests_other_speed(self):
        ripple = dict(kind='ripple', id='pool', box=[67, 105, 94, 118])
        brief = self.brief(self.rain, ripple, cue=self.cue)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            digests = []
            for sign in (-1, 1):
                self.camera(folder, sign)
                scene, stats = self.propose(brief, reference=folder)
                details = stats['fitted']['rain']
                self.assertEqual((details['cycles'], details['pixels']), (2, 48))
                self.assertLess(details['rgb_rmse'], 1)
                self.assertEqual(scene.spec['layers'][1]['kind'], 'ripple')
                self.assertIsNotNone(scene.world)
                for i in (0, 3, 29, 88):
                    with Image.open(folder/f'{i:03}.png') as frame:
                        expected = np.asarray(frame)[:48, 4, :]
                    actual = np.frombuffer(scene.rgba(i), np.uint8).reshape(120, 144, 4)[:48, 4, :3]
                    np.testing.assert_allclose(actual, expected, atol=1)
                digests.append(stats['rgb_sha256'])
            self.assertNotEqual(*digests)

    def test_bad_frame_set_or_drift_cannot_supply_a_reference(self):
        brief = self.brief(self.rain)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            with self.assertRaisesRegex(ValueError, '96'):
                self.propose(brief, reference=folder)
            self.camera(folder)
            bad = folder / '024.png'
            Image.new('RGB', (144, 120), 'white').save(bad)
            with self.assertRaisesRegex(ValueError, 'registration'):
                self.propose(brief, reference=folder)
            for image in [Image.new('RGBA', (144, 120)), Image.new('RGB', (143, 120))]:
                image.save(bad)
                with self.assertRaisesRegex(ValueError, 'opaque'):
                    self.propose(brief, reference=folder)
            bad.unlink()
            bad.symlink_to(folder/'028.png')
            with self.assertRaisesRegex(ValueError, 'regular'):
                self.propose(brief, reference=folder)

    def test_refuse_unmeasurable_or_changing_evidence(self):
        brief = self.brief(self.rain)
        rgb = self.engine.palette[self.engine.indices].astype(np.uint8)
        with patch.object(author_score, '_frames', return_value=[rgb]*96):
            with self.assertRaisesRegex(ValueError, 'changing reference pixels'):
                self.propose(brief, reference='unused')
            with self.assertRaisesRegex(ValueError, 'static'):
                self.propose(self.brief(dict(self.rain, box=[0, 0, 143, 119])), reference='unused')
            with self.assertRaisesRegex(ValueError, 'travelling'):
                self.propose(self.brief(dict(self.rain, kind='ripple')), reference='unused')
        changed = rgb.copy()
        changed[:30, 6, 0] = 120
        with patch.object(author_score, '_frames', side_effect=[[rgb, changed]*48, [changed, rgb]*48]):
            with self.assertRaisesRegex(ValueError, 'changed while fitting'):
                self.propose(brief, reference='unused')
        with patch.object(author_score, '_frames', return_value=[rgb, changed]*48):
            with self.assertRaisesRegex(ValueError, 'resolved travelling period'):
                self.propose(brief, reference='unused')


if __name__ == '__main__':
    unittest.main()
