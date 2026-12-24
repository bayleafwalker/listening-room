"""Explain the real renderer's ordered writes, including absent causes."""
import json
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_tree  # noqa: E402
source_tree.use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')
import pixel_catalogue
import pixel_scene
from pixel_trace import explain


class TraceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.harbour = pixel_scene.load(pixel_catalogue.ROOT / 'talvisatama')
        cls.falls = pixel_scene.load(pixel_catalogue.ROOT / 'kipinakoski')

    def check_sample(self, engine, x, y, ms, **kwargs):
        trace = explain(engine, x, y, ms, **kwargs)
        self.assertEqual(json.loads(json.dumps(trace, allow_nan=False)), trace)
        self.assertEqual(trace['frame'], engine.frame_at(ms))
        self.assertEqual(trace['plate'], engine.palette[engine.indices[y, x]].tolist())
        original = engine.rgba_at(ms, **kwargs)
        offset = (y * engine.width + x) * 4
        self.assertEqual(trace['rgb'], list(original[offset:offset+3]))
        previous = trace['plate']
        for step in trace['steps']:
            self.assertEqual(step['before'], previous)
            self.assertEqual(step['changed'], previous != step['after'])
            previous = step['after']
        self.assertEqual(previous, trace['rgb'])
        return trace

    def test_arrival_exclusion_and_order_at_the_same_harbour_pixel(self):
        for ms, branch, status in (
                (119999, 'crossing', 'scheduled'), (120000, 'crossing', 'outside-front'),
                (138000, 'crossing', 'active'), (138000, 'cancelled', 'excluded')):
            with self.subTest(ms=ms, branch=branch):
                result = self.check_sample(self.harbour, 500, 456, ms, branch=branch, snow=False)
                steps = result['steps']
                self.assertEqual([s['key'] for s in steps[:2]], ['water', 'sunset'])
                wave = next(s for s in steps if s['op'] == 'wave')
                self.assertEqual((wave['region'], wave['event'], wave['signal']), ('harbour', 'pass', 'wake'))
                self.assertEqual(wave['status'], status)
                self.assertEqual(wave['changed'], status == 'active')
                self.assertEqual(result['signals']['wake']['inputs'], ['lit', 'clear'])
                self.assertEqual(result['events']['pass']['age_ms'],
                                 ms-120000 if branch == 'crossing' and ms >= 120000 else None)
                if ms == 138000:
                    self.assertEqual(result['marker']['at_ms'], ms)

    def test_a_held_signal_still_explains_the_windows(self):
        closed = self.check_sample(self.harbour, 1158, 342, 690000+960000)
        open_ = self.check_sample(self.harbour, 1158, 342, 690000, branch='cancelled')
        self.assertNotEqual(closed['rgb'], open_['rgb'])
        self.assertEqual(closed['episode_ms'], open_['episode_ms'])
        self.assertEqual(closed['signals']['dark']['inputs'], ['lit'])
        self.assertEqual(closed['events']['departure']['age_ms'], 90000)
        self.assertEqual(open_['events']['departure']['status'], 'excluded')
        self.assertEqual(open_['events']['last-watch']['status'], 'scheduled')
        self.assertNotIn('pass', closed['events'])

    def test_fire_height_and_kettle_light_share_a_cause(self):
        cold = self.check_sample(self.falls, 1280, 479, 690000, branch='unattended')
        warm = self.check_sample(self.falls, 1430, 521, 690000, weather=0)
        self.assertEqual(cold['events']['log']['status'], 'excluded')
        self.assertTrue(cold['signals']['boost']['idle'])
        self.assertEqual(warm['events']['log']['age_ms'], 240000)
        self.assertEqual(warm['axes']['weather'], 0)
        self.assertLess(warm['signals']['cold']['value'], cold['signals']['cold']['value'])
        self.assertEqual(warm['signals']['cold']['inputs'], cold['signals']['cold']['inputs'])
        patch = next(s for s in cold['steps'] if s['op'] == 'patch')
        self.assertEqual(patch['source'], [890, 525])
        self.assertTrue(patch['changed'])
        self.assertIn('hearth', [s.get('region') for s in warm['steps']])

    def test_hidden_local_signal_and_an_actual_flake(self):
        muted = self.check_sample(self.harbour, 795, 279, 3100, hidden={'beacon-lens'})
        lens = muted['steps'][0]
        self.assertEqual(lens['loop_signal'], 'beacon')
        self.assertEqual(lens['status'], 'hidden')
        self.assertFalse(lens['changed'])
        wet = self.harbour.rgba_at(41000)
        dry = self.harbour.rgba_at(41000, snow=False)
        index = np.flatnonzero(np.frombuffer(wet, '<u4') != np.frombuffer(dry, '<u4'))[0]
        y, x = divmod(int(index), self.harbour.width)
        report = self.check_sample(self.harbour, x, y, 41000)
        flakes = [s for s in report['steps'] if s['op'] == 'snow' and s['changed']]
        self.assertTrue(flakes)
        self.assertTrue(all(s['status'] == 'active' and s['signal'] == 'weather' for s in flakes))

    def test_legacy_painting_and_invalid_requests(self):
        base = self.harbour
        scene = pixel_scene.Scene(base.spec, base.indices, base.palette)
        result = self.check_sample(scene, 795, 279, -1000)
        self.assertIsNone(result['episode_ms'])
        self.assertEqual(result['signals'], {})
        self.assertEqual(result['events'], {})
        for x, y in ((-1, 0), (0, scene.height), (scene.width, 8), (False, 1), (10.5, 0)):
            with self.assertRaises(ValueError):
                explain(scene, x, y, 0)
        with self.assertRaises(ValueError):
            explain(scene, 0, 0, 0, weather=1)


if __name__ == '__main__':
    unittest.main()
