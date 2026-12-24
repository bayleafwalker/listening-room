"""Small in-memory control scene. The full fifteen runs belong to challenge.py."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'experiments'), str(ROOT / 'src')]

from lr_t07 import challenge, trial  # noqa: E402
import pixel_scene  # noqa: E402
import pixel_world  # noqa: E402


def fixture():
    brief = dict(id='sample', title='Control', brief='A travelling light.', direction=[1, 0],
                 color=[0, 60, 110], delta=[60, 40, 20], protectedBox=[38, 0, 41, 12],
                 material=[1, 1, 32, 1], source=[44, 1, 55, 4], spill=[44, 9, 55, 12])
    track = dict(id='guide', kind='cycle', cycles=12, opacity=.6,
                 path=[[x, 1] for x in range(1, 33)],
                 colors=[[v, v+20, v+30] for v in [10, 20, 40, 55, 85, 55, 40, 20]])
    cue = [[0, 0], [1000, 1], [5000, 1], [7000, 0]]
    keys = dict(source=cue, spill=[[0, 0]] + [[t+500, v] for t, v in cue])
    program = dict(layers=[track], keys=keys, regions={}, at_ms=4000,
                   deltas=dict(source=brief['delta'], spill=[36, 24, 12]))
    for name in ('source', 'spill'):
        x0, y0, x1, y1 = brief[name]
        program['regions'][name] = dict(area=[[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]])
    source, world = trial.wrap(brief, program, 'direct')
    source['size'] = world['size'] = [64, 16]
    scene = pixel_scene.Scene(source, np.zeros((16, 64), np.uint8), np.array([[115, 64, 28]], np.int16))
    scene.world = pixel_world.World(world, scene)
    return scene, brief


class Controls(unittest.TestCase):
    def test_isolated_faults_and_exact_recovery(self):
        scene, brief = fixture()
        original = deepcopy((scene.spec, scene.world.spec))
        for fault in ('reverse', 'protected_pixel', 'premature_spill'):
            with self.subTest(fault=fault):
                case = challenge.exercise(scene, brief, fault)
                self.assertTrue(case['detected_in_review'] and case['recovered'])
                self.assertTrue(case['original_restored'] and case['expectation_met'])
                self.assertNotEqual(case['injected_sha256'], case['selected_sha256'])
                self.assertEqual(len(case['attempted']), 1)
                self.assertTrue(case['attempted'][0]['kept'])
                self.assertEqual((scene.spec, scene.world.spec), original)

    def test_abstention_and_audit_only_fault_are_never_accepted(self):
        scene, brief = fixture()
        flat = challenge.exercise(scene, brief, 'flat_motion')
        self.assertTrue(flat['abstained'] and flat['expectation_met'])
        self.assertFalse(flat['accepted'] or flat['audit_veto'])
        dip = challenge.exercise(scene, brief, 'off_grid_dip')
        self.assertTrue(dip['audit_veto'] and dip['expectation_met'])
        self.assertFalse(dip['detected_in_review'] or dip['accepted'])
        self.assertEqual(dip['attempted'], [])
        self.assertEqual(dip['before']['samples_per_branch'], 14)
        self.assertEqual(dip['audit']['samples_per_branch'], 25)

    def test_output_must_be_fresh_and_outside_packs(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            existing = path / 'comparison.json'
            existing.write_text('keep')
            with self.assertRaisesRegex(ValueError, 'fresh'):
                challenge.run(path, existing)
            self.assertEqual(existing.read_text(), 'keep')
            nested = path / 'packs'
            nested.mkdir()
            with self.assertRaisesRegex(ValueError, 'outside'):
                challenge.run(path, nested / 'new.json')


if __name__ == '__main__':
    unittest.main()
