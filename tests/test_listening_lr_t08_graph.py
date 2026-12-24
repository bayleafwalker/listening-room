"""Synthetic travelling waves only. The held-out briefs are never loaded."""
import json
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'experiments/lr_t08'))
import graph


def wave(kind='rain', reverse=False, cycles=4, color=(245, 153, 66), gain=1):
    chase = kind.startswith('chase-')
    if chase:
        centres = [(i * 13 + 4, 5) for i in range(7)]
        xy = [(x + dx, y) for x, y in centres for dx in (-1, 0, 1)]
        position = np.repeat(np.arange(len(centres)) / len(centres), 3)
    else:
        centres = []
        xy = [(2 + (y // 7 % 2 if kind in ('embers', 'bubbles') else 0), y)
              for y in range(64)]
        position = np.arange(len(xy)) / 24
    if (kind in ('chase-left', 'embers', 'bubbles')) != reverse:
        position *= -1
    t = np.arange(96)[:, None] * cycles / 96
    weight = .5 + .5 * np.cos(2 * np.pi * (t - position))
    base = np.full((len(xy), 3), 25, dtype=np.uint8)
    amplitude = (np.array(color) - 25) * .8 * gain * (.44 if chase else 1)
    rgb = np.rint(base + amplitude * weight[:, :, None]).astype(np.uint8)
    track = dict(kind=kind, cycles=4, opacity=.8, color=[245, 153, 66],
                 count=7 if chase else 3, box=[0, 0, 96, 63])
    return dict(track=track, xy=np.array(xy, np.int32), centres=centres, base=base, rgb=rgb)


class PhaseGraph(unittest.TestCase):
    def test_travel_both_directions(self):
        for kind in ('rain', 'flow', 'embers', 'bubbles', 'chase-left', 'chase-right'):
            with self.subTest(kind=kind):
                quality, info = graph.score(wave(kind))
                self.assertGreater(quality, graph.THRESHOLD)
                self.assertGreater(info['edges'], 0)
                self.assertLess(graph.score(wave(kind, reverse=True))[0], graph.THRESHOLD)
                json.dumps(info, allow_nan=False)

    def test_immutable_and_invariant_to_loop_start(self):
        obs = wave()
        obs['rgb'].flags.writeable = False
        obs['xy'].flags.writeable = False
        obs['base'].flags.writeable = False
        self.assertAlmostEqual(graph.score(obs)[0],
                               graph.score(dict(obs, rgb=np.roll(obs['rgb'], 11, axis=0)))[0],
                               places=5)

    def test_brief_and_shared_timing(self):
        for obs in (wave(cycles=3), wave(gain=.2), wave(color=(25, 45, 255))):
            self.assertLess(graph.score(obs)[0], graph.THRESHOLD)
        obs = wave()
        obs['rgb'][:, :20] = wave(cycles=3)['rgb'][:, :20]
        self.assertAlmostEqual(graph.score(obs)[1]['shared'], 44 / 64)

    def test_refinement_exposes_local_faults(self):
        obs = wave()
        clean, before = graph.score(obs)
        obs['rgb'][:, 19:28:2] = np.roll(obs['rgb'][:, 19:28:2], 5, axis=0)
        damaged, after = graph.score(obs)
        self.assertLess(damaged, clean)
        self.assertLess(after['continuity'], before['continuity'])
        self.assertGreater(after['drift'], before['drift'])
        self.assertEqual(after['rate'], before['rate'])

    def test_interrupted_cadence_with_correct_dominant_rate(self):
        obs = wave()
        clean, before = graph.score(obs)
        obs['rgb'][12:25] = obs['rgb'][7:20].copy()
        damaged, after = graph.score(obs)
        self.assertEqual(after['rate'], before['rate'])
        self.assertLess(after['cadence'], before['cadence'])
        self.assertLess(damaged, clean)

    def test_missing_lamp(self):
        obs = wave('chase-left')
        clean, _ = graph.score(obs)
        # A hole in the graph leaves both neighbours of the dark lens visible.
        for key in ('xy', 'rgb', 'base'):
            obs[key] = np.delete(obs[key], np.s_[9:12], axis=-2)
        damaged, info = graph.score(obs)
        self.assertEqual(info['nodes'], 7)
        self.assertAlmostEqual(info['support'], 6 / 7, places=5)
        self.assertLess(damaged, clean)
        self.assertLess(damaged, graph.THRESHOLD)

    def test_insufficient_evidence(self):
        obs = wave()
        obs['rgb'][:] = obs['rgb'][:, :1]
        self.assertLess(graph.score(obs)[0], graph.THRESHOLD)  # synchronous flash
        obs['xy'][:, 1] *= 5
        self.assertEqual(graph.score(obs)[0], 0.)
        obs['rgb'][:] = 25
        self.assertEqual(graph.score(obs)[0], 0.)


if __name__ == '__main__':
    unittest.main()
