"""The reference arm fits RGB changes, including clips unlike its default simulation."""
from dataclasses import replace
import json
from pathlib import Path
import sys
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from experiments.lr_t07 import reference  # noqa: E402
import pixel_catalogue  # noqa: E402
import pixel_scene  # noqa: E402
import pixel_world  # noqa: E402


class ReferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.palette = np.array([[10, 23, 42], [64, 86, 102], [114, 75, 38], [235, 82, 49],
                                [237, 175, 231]], dtype=np.int16)
        cls.indices = np.random.default_rng(42).integers(0, 2, (80, 112), dtype=np.uint8)
        cls.indices[13:23, 73:90] = 2
        cls.indices[13:23, 80:86] = 3  # clips in one channel
        cls.indices[42:56, 70:100] = 2
        cls.indices[45:48, 73:86] = 4  # interior different-coloured material
        cls.rgb = cls.palette[cls.indices].astype(np.uint8)
        cls.brief = dict(source=[67, 10, 98, 25], spill=[66, 40, 101, 57],
                         tracks=[[x, 65, x, 18] for x in range(10, 56, 4)],
                         color=[140, 180, 236], delta=[80, 50, 20])
        cls.clip = reference.simulate(cls.rgb, cls.brief)

    def engine(self, program):
        spec = dict(schema=pixel_catalogue.SCHEMA, id='study', size=[112, 80],
                    title='Study', description='A test', motion='Pulses', accent='#888888',
                    revision=1, focal=[.5, .5], seed=2, fps=24, frames=96, signals={},
                    layers=program['layers'])
        pixel_catalogue.validate(spec, 'study')
        scene = pixel_scene.Scene(spec, self.indices, self.palette)
        timeline = dict(duration_ms=16000, axes=dict(daylight=0., weather=0., season=0.),
                        branches={'light': 'Light'}, default_branch='light',
                        events=[dict(id='flash', at_ms=program['at_ms'])],
                        signals={name: dict(op='curve', event='flash', idle=0., keys=keys)
                                 for name, keys in program['keys'].items()})
        world = dict(schema=pixel_world.SCHEMA, size=spec['size'], markers=[], timeline=timeline,
                     regions=program['regions'],
                     effects=[dict(op='add', signal=name, region=name, delta=delta, neutral=0.)
                              for name, delta in program['deltas'].items()])
        pixel_world.encode(world)
        scene.world = pixel_world.World(world, scene)
        return scene

    def test_fit_renders_the_observed_support_and_delayed_light(self):
        program, stats = reference.fit(self.clip)
        scene = self.engine(program)
        self.assertEqual(stats['direction_xy'], [0, -1])
        self.assertEqual(stats['cycles'], 4)
        self.assertEqual(stats['active_pixels'], 12*48)
        self.assertEqual(program['at_ms'], 4000)
        self.assertEqual(program['deltas'], {'source': [80, 50, 20], 'spill': [48, 30, 12]})
        self.assertLess(stats['rgb_rmse'], 3)
        mask = scene.mask(scene.spec['layers'][0])
        squared = 0.
        for tick in range(scene.frames):
            played = np.frombuffer(scene.rgba(tick), np.uint8).reshape(80, 112, 4)[:, :, :3]
            reference_rgb = self.clip.frame(self.rgb, tick)
            np.testing.assert_array_equal(played[~mask], reference_rgb[~mask])
            squared += np.sum((played[mask].astype(float) - reference_rgb[mask])**2)
        self.assertEqual(round(float(np.sqrt(squared / (scene.frames*mask.sum()*3))), 3), stats['rgb_rmse'])
        for i, t in enumerate(self.clip.elapsed_ms):
            observed = self.clip.frame(self.rgb, i, survey=True)
            played = np.frombuffer(scene.rgba_at(int(t)), np.uint8).reshape(80, 112, 4)[:, :, :3]
            np.testing.assert_array_equal(played[~mask], observed[~mask])

    def test_changed_observations_drive_direction_speed_onset_and_delay(self):
        # Reverse and double the measured playback speed. Delay the main light
        # by 750 ms and the second by 1500 ms without rerunning the simulation.
        history = np.roll(self.clip.history, 3, axis=0)
        lower = self.clip.xy[:, 1] >= 40
        history[:, lower] = np.roll(self.clip.history[:, lower], 6, axis=0)
        reversed_ticks = -2 * np.arange(len(self.clip.quiet)) % len(self.clip.quiet)
        measured = replace(self.clip, quiet=self.clip.quiet[reversed_ticks], history=history)
        program, stats = reference.fit(measured)
        self.assertEqual(stats['direction_xy'], [0, 1])
        self.assertEqual(program['layers'][0]['cycles'], 8)
        self.assertEqual(program['at_ms'], 4750)
        self.assertEqual(program['keys']['spill'][1], [1250, 0])
        self.engine(program)

    def test_sampling_is_reproducible_without_assuming_the_palette(self):
        first, stats = reference.fit(self.clip)
        again = reference.simulate(self.rgb, self.brief)
        self.assertEqual((first, stats), reference.fit(again))
        recolored = replace(self.clip, quiet=self.clip.quiet[:, :, ::-1],
                            plate=self.clip.plate[:, ::-1], history=self.clip.history[:, :, ::-1])
        program, other = reference.fit(recolored)
        self.assertNotEqual(stats['observations_sha256'], other['observations_sha256'])
        self.assertEqual(program['layers'][0]['colors'], [c[::-1] for c in first['layers'][0]['colors']])
        self.assertEqual(program['deltas']['spill'], first['deltas']['spill'][::-1])
        json.dumps((first, stats), allow_nan=False)

    def test_ambiguous_evidence_is_rejected(self):
        with self.assertRaisesRegex(ValueError, 'moving material'):
            reference.fit(replace(self.clip, quiet=np.zeros_like(self.clip.quiet)))
        with self.assertRaisesRegex(ValueError, 'light onsets'):
            reference.fit(replace(self.clip, history=np.zeros_like(self.clip.history)))
        with self.assertRaisesRegex(ValueError, 'entire light pulse'):
            reference.fit(replace(self.clip, history=self.clip.history[:30],
                                  elapsed_ms=self.clip.elapsed_ms[:30]))
        with self.assertRaisesRegex(ValueError, 'plate'):
            self.clip.frame(np.zeros_like(self.rgb), 0)


if __name__ == '__main__':
    unittest.main()
