"""Small indexed control for the post-hoc runway test, separate from LR-T07."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'experiments'), str(ROOT / 'src')]

from lr_t07 import lamps, trial  # noqa: E402
import pixel_corrections  # noqa: E402
import pixel_scene  # noqa: E402
import pixel_world  # noqa: E402


def fixture():
    brief = dict(id='varjokuu', title='Runway', brief='A runway chase.', direction=[1, 0],
                 color=[161, 246, 255], delta=[80, 40, 20], material=[0, 0, 689, 23],
                 protectedBox=[690, 0, 699, 23], source=[704, 1, 719, 9], spill=[704, 14, 719, 22])
    pixels = np.zeros((24, 720), np.uint8)
    for x in range(20, 690, 36):
        pixels[8:17, x-4:x+5] = 1
        pixels[10:15, x-2:x+3] = 2
    pixels[:, 700:] = 3
    palette = np.zeros((256, 3), np.int16)
    palette[:4] = [[26, 68, 103], [14, 244, 250], [250, 250, 250], [152, 84, 36]]
    cue = [[0, 0], [1000, 1], [5000, 1], [7000, 0]]
    keys = dict(source=cue, spill=[[0, 0]] + [[t+500, v] for t, v in cue])
    # A thin strip has the right pixel direction, yet leaves all lamps still.
    track = dict(id='guide', kind='cycle', cycles=12, path=[[x, 0] for x in range(690)],
                 colors=[[v, v+20, v+30] for v in [10, 20, 40, 55, 85, 55, 40, 20]])
    program = dict(layers=[track], keys=keys, regions={}, at_ms=4000,
                   deltas=dict(source=brief['delta'], spill=[48, 24, 12]))
    for name in ('source', 'spill'):
        x0, y0, x1, y1 = brief[name]
        program['regions'][name] = dict(area=[[[x0, y0], [x1, y0], [x1, y1], [x0, y1]]])
    source, world = trial.wrap(brief, program, 'direct')
    source['size'] = world['size'] = [720, 24]
    scene = pixel_scene.Scene(source, pixels, palette)
    scene.world = pixel_world.World(world, scene)
    return scene, brief


class LampCritic(unittest.TestCase):
    def test_fold_finds_seam_crossing_and_rejects_dim_reverse_and_synchronous(self):
        ticks = np.arange(96)[:, None]
        offsets = 8*np.arange(19)
        wave = np.cos(2*np.pi*(ticks-offsets-45)/48)
        baseline = np.linspace(45, 136, 19)
        good = lamps.score(baseline + 16*wave)
        self.assertTrue(good['passed'])
        self.assertEqual(good['period_frames'], 48)
        self.assertEqual(good['delays'], [8]*18)
        self.assertEqual(good['east_pairs'], 18)
        self.assertEqual(good['coherence'], 1.)
        self.assertEqual(good['prominence'], [16.]*19)
        self.assertEqual(lamps.score(baseline + 16*wave[:, ::-1])['east_pairs'], 0)
        self.assertEqual(lamps.score(baseline + 16*wave[:, :1])['east_pairs'], 0)
        self.assertIn('min_prominence', lamps.score(baseline + wave)['failures'])
        self.assertIn('max_prominence', lamps.score(baseline + 45*wave)['failures'])
        wave[:, 1::2] = np.roll(wave[:, 1::2], 7, axis=0)
        self.assertIn('coherence', lamps.score(baseline + 16*wave)['failures'])

    def test_registration_excludes_white_and_fails_closed_on_missing_glass(self):
        scene, brief = fixture()
        bulbs = lamps.register(scene, brief)
        self.assertEqual(len(bulbs), 19)
        self.assertEqual(bulbs[0][0], (20, 12))
        for _, at in bulbs:
            self.assertFalse((scene.indices.ravel()[at] == 2).any())
        scene.indices[:, :40] = 0
        with self.assertRaisesRegex(ValueError, '19 distinct'):
            lamps.register(scene, brief)

    def test_two_cycles_stay_on_lamps_and_reopen_as_verified_import_even_on_noop(self):
        scene, brief = fixture()
        self.assertTrue(lamps.judge.evaluate(scene, brief)['passed'])
        self.assertFalse(lamps.measure(scene, lamps.register(scene, brief))['passed'])
        source, world = deepcopy((scene.spec, scene.world.spec))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'plates').mkdir()
            plate = root / 'plates' / 'varjokuu.png'
            art = Image.fromarray(scene.indices)
            art.putpalette(scene.palette.astype(np.uint8).tobytes())
            art.save(plate)
            key = scene.spec['id']
            with mock.patch.object(trial, 'HERE', root), mock.patch.object(trial, 'registration', return_value=brief):
                for i in range(2):
                    folder = root / str(i) / key
                    _, original = trial.pack(folder / 'final', scene.spec, scene.world.spec, plate)
                    capture = pixel_corrections.Capture(scene.spec, scene.world.spec, method='direct', imported=True)
                    capture.write(folder, original, samples=trial.SAMPLES).rename(folder / 'review.json')
                    output = root / f'out-{i}'
                    result = lamps.process(folder.parent, output, 'direct')
                    record = pixel_corrections.verify(output / (key+'.json'), original)
                    self.assertIsNone(pixel_corrections.human_elapsed_ms(record))
                    self.assertEqual(record['method'], 'lamp-critic')
                    self.assertEqual([p['request'] for p in record['proofs']], trial.SAMPLES)
                    self.assertEqual(result['retained'], i == 0)
                    self.assertEqual(result['outcome'], 'accepted')
                    self.assertEqual(bool(record['edits']), i == 0)
                    self.assertTrue(result['review']['passed'] and result['audit']['passed'])
                    self.assertTrue(result['after']['passed'])
                    scene = pixel_scene.load(output / key)
                    self.assertEqual(scene.world.spec, world)
                    self.assertEqual(scene.spec['layers'][:-2], source['layers'])
                    self.assertEqual(scene.spec, record['final']['source'])
                    if i:
                        self.assertEqual(result['attempts'], [])
                        self.assertEqual(record['proposal'], record['final'])
            allowed = np.concatenate([at for _, at in lamps.register(scene, brief)])
            x, y = np.array([xy for layer in scene.spec['layers'][-2:] for xy in layer['path']]).T
            self.assertTrue(np.isin(y*scene.width+x, allowed).all())
            self.assertTrue((scene.indices[y, x] == 0).all())
            self.assertEqual(len(x), len(set(zip(x, y))))

    def test_audit_veto_rolls_back_without_tuning_and_budget_is_bounded(self):
        scene, brief = fixture()
        original = deepcopy((scene.spec, scene.world.spec))
        capture = pixel_corrections.Capture(*original, method='lamp-critic', imported=True)
        with mock.patch.object(lamps.judge, 'evaluate', side_effect=[dict(passed=True), dict(passed=False)]) as check:
            proposed, result = lamps.improve(scene, brief, capture)
        self.assertEqual(check.call_count, 2)
        self.assertEqual(result['reason'], 'audit veto')
        self.assertFalse(result['retained'])
        self.assertEqual(proposed, scene.spec)
        self.assertEqual((scene.spec, scene.world.spec), original)
        with tempfile.TemporaryDirectory() as temp:
            path = capture.write(temp, scene, outcome='rejected', samples=trial.SAMPLES)
            record = pixel_corrections.verify(path, scene)
            self.assertEqual(record['proposal'], record['final'])
            self.assertTrue(record['edits'])
        with mock.patch.object(lamps, 'measure', return_value=dict(passed=False, score=0, failures=['min_prominence'])):
            proposed, result = lamps.improve(scene, brief, capture)
        self.assertEqual(proposed, scene.spec)
        self.assertEqual(len(result['attempts']), 3)
        self.assertFalse(result['retained'])

    def test_output_must_be_fresh_and_outside_trial(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaisesRegex(ValueError, 'fresh'):
                lamps.run(root, root)
            with self.assertRaisesRegex(ValueError, 'outside'):
                lamps.run(root, root / 'audit')


if __name__ == '__main__':
    unittest.main()
