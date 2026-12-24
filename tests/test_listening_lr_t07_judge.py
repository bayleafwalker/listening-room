"""Small indexed fixtures for the LR-T07 renderer-in-the-loop checks."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'experiments'), str(ROOT / 'src')]

from lr_t07 import judge  # noqa: E402
import pixel_catalogue  # noqa: E402
import pixel_scene  # noqa: E402
import pixel_world  # noqa: E402


def drawing():
    ramp = [25, 30, 48, 65, 75, 65, 48, 30]
    return dict(schema=pixel_catalogue.SCHEMA, id='study', title='Study', description='A travel test.',
                motion='Chasing lights.', revision=1, size=[120, 80], focal=[.2, .5], accent='#555566',
                fps=24, frames=96, seed=7, signals={}, layers=[dict(
                    id='motion', kind='cycle', cycles=6,
                    colors=[[v, v+20, v+24] for v in ramp],
                    path=[[x, y] for y in range(10, 14) for x in range(10, 58)])])


def make_scene(source):
    pixel_catalogue.validate(source, source['id'])
    indices = np.zeros((80, 120), np.uint8)
    palette = np.full((256, 3), 38, np.int16)
    return pixel_scene.Scene(source, indices, palette)


class RenderedMotion(unittest.TestCase):
    def test_signed_phase_comes_from_pixels(self):
        source = drawing()
        for flip in [False, True]:
            if flip:
                source['layers'][0]['path'].reverse()
            active, tracks = judge._motion(make_scene(source), [1, 0])
            self.assertEqual(active.sum(), 192)
            self.assertAlmostEqual(tracks[0]['direction'], (-1 if flip else 1) * np.sqrt(.5), places=5)
        source['layers'][0]['opacity'] = 0
        active, tracks = judge._motion(make_scene(source), [1, 0])
        self.assertFalse(active.any())
        self.assertEqual(tracks[0]['direction'], 0)


def box(x0, y0, x1, y1):
    return dict(area=[[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]])


class Judge(unittest.TestCase):
    def setUp(self):
        self.source = drawing()
        self.brief = dict(source=[80, 10, 99, 19], spill=[80, 30, 99, 39], direction=[1, 0],
                          delta=[80, 40, 10], material=[10, 10, 57, 13], protectedBox=[60, 0, 68, 70])
        self.plate = make_scene(self.source)
        self.plate.palette[1] = [190, 100, 45]  # red channel clips at peak
        for y in [10, 30]:
            self.plate.indices[y:y+10, 80:100] = 1
        self.world = dict(schema=pixel_world.SCHEMA, size=self.source['size'], markers=[],
                          timeline=dict(duration_ms=16000, default_branch='active',
                                        branches=dict(active='Lit', quiet='Unlit'),
                                        axes=dict(daylight=0, season=0, weather=0),
                                        events=[dict(id='cue', at_ms=4000, branches=['active'])],
                                        signals={}),
                          regions={}, effects=[])
        for name, gain in [('source', 1.), ('spill', .6)]:
            keys = [[0, 0], [1000, 1], [5000, 1], [7000, 0]]
            if name == 'spill':
                keys = [[0, 0]] + [[t+500, level] for t, level in keys]
            self.world['timeline']['signals'][name] = dict(op='curve', event='cue', idle=0, keys=keys)
            self.world['regions'][name] = box(*self.brief[name])
            self.world['effects'].append(dict(op='add', region=name, signal=name, neutral=0,
                                              delta=[round(gain*c) for c in self.brief['delta']]))

    def run_judge(self, budget=3):
        return judge.improve(self.source, self.world, self.plate, self.brief, max_passes=budget)

    def test_control_measures_renderer_and_exits_without_repair(self):
        history = self.run_judge()
        self.assertEqual(len(history), 1)
        m = history[0]['metrics']
        self.assertTrue(m['passed'], m)
        self.assertEqual(m['source']['gain_rgb_mae'], 0)
        self.assertEqual(m['spill']['shape_error'], 0)
        self.assertEqual(m['protected_pixels'], 0)
        self.assertAlmostEqual(m['seam_ratio'], 1)
        self.assertNotEqual(m['seam_rgb_mae'], 0)

    def test_combined_repairs_recompile_preserving_initial_proposal_and_undo(self):
        layer = self.source['layers'][0]
        layer['path'].reverse()
        layer['path'].append([64, 15])
        self.world['regions']['source'] = box(63, 10, 99, 19)
        curves = self.world['timeline']['signals']
        curves['spill'] = deepcopy(curves['source'])
        original = deepcopy((self.source, self.world))
        history = self.run_judge()
        self.assertEqual((self.source, self.world), original)
        self.assertEqual((history[0]['source'], history[0]['world']), original)
        self.assertIn('protected', history[0]['metrics']['failures'])
        self.assertIn('motion_direction', history[0]['metrics']['failures'])
        self.assertIn('spill_early', history[0]['metrics']['failures'])
        self.assertIn('source_precision', history[0]['metrics']['failures'])
        self.assertTrue(history[-1]['metrics']['passed'], history)
        self.assertEqual(history[-1]['metrics']['protected_pixels'], 0)
        self.assertTrue(all(h['kept'] for h in history))
        self.assertEqual(len(history), 2)
        self.assertEqual(len(self.run_judge(0)), 1)

    def test_branch_omission_is_detected_and_restored(self):
        self.world['timeline']['events'][0]['branches'] = ['quiet']
        history = self.run_judge()
        self.assertIn('cue', history[0]['metrics']['failures'])
        self.assertIn('quiet', history[0]['metrics']['failures'])
        self.assertTrue(history[-1]['metrics']['passed'])

    def test_audit_finds_intermediate_dip_and_never_participates_in_repair(self):
        self.world['timeline']['signals']['source']['keys'][2:2] = [[1500, 1], [2599, .65], [3000, 1]]
        controls = self.run_judge()
        self.assertTrue(controls[0]['metrics']['passed'])
        self.assertEqual(len(controls), 1)
        scene = judge._compile(self.source, self.world, self.plate)
        blind = judge.evaluate(scene, self.brief, audit=True)
        self.assertIn('source_envelope', blind['failures'])
        self.assertGreater(blind['history_samples'], controls[0]['metrics']['history_samples'])

    def test_repair_with_new_violation_is_retained_and_rejected(self):
        self.source['layers'][0]['path'].reverse()
        bad = deepcopy(self.world)
        bad['regions']['source'] = box(65, 10, 99, 19)
        with mock.patch.object(judge, '_propose', return_value=(drawing(), bad, 'unsafe replacement')):
            history = self.run_judge()
        self.assertEqual([h['kept'] for h in history], [True, False])
        self.assertIn('protected', history[-1]['metrics']['failures'])

    def test_missing_motion_abstains_instead_of_replacing_the_path(self):
        self.source['layers'][0]['colors'] = [[0, 0, 0]] * 8
        history = self.run_judge()
        self.assertEqual(len(history), 1)
        self.assertIn('motion_activity', history[0]['metrics']['failures'])
        self.assertFalse(history[0]['metrics']['passed'])
        with self.assertRaises(ValueError):
            self.run_judge(9)

    def test_intense_adjacent_frame_jump_gets_softened(self):
        layer = self.source['layers'][0]
        layer['colors'] = [[230, 245, 255]] + [[0, 0, 0]] * 7
        history = self.run_judge()
        self.assertIn('flash', history[0]['metrics']['failures'])
        self.assertTrue(history[-1]['metrics']['passed'])
        self.assertLessEqual(history[-1]['metrics']['jump_p99'], 90)


if __name__ == '__main__':
    unittest.main()
