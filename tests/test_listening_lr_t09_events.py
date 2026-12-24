"""Independent guard rails for the offline temporal study."""
from hashlib import sha256
import json
from math import log
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1] / 'experiments' / 'lr_t09'
sys.path.insert(0, str(ROOT))
from predict import generate, calibrate, score, encode
from restraint import judge
from replay import compile_events, revision
from run import compare


class Events(unittest.TestCase):
    def test_censoring(self):
        timer = ('timer', {}, .1)
        self.assertAlmostEqual(score(timer, [[0]*3])['gap'], -log(.9)/3)
        self.assertEqual(score(timer, [[0], [0, 0]])['gap'], 0)
        self.assertTrue(judge(encode([0]*60))['passed'])

    def test_forks(self):
        model, _ = calibrate('tokens')
        original = generate(model, 1)
        self.assertEqual(generate(model, 1, horizon=30), original[:30])
        self.assertEqual(generate(model, 1, original[:30]), original)
        fork = generate(model, 9, original[:30])
        self.assertEqual(fork[:30], original[:30])
        self.assertNotEqual(fork[30:], original[30:])
        self.assertEqual(generate(model, 1), original)
        with self.assertRaises(ValueError):
            generate(model, 1, [1])

    def test_judge(self):
        for event in ([1, 'RISE', 'sky', 1], [4, 'RISE', 'pool', 1],
                      [4, 'FALL', 'sky', 1], [4, 'RISE', 'sky', 2],
                      [4, 'RISE', 'sky', True]):
            with self.assertRaises(ValueError):
                judge([event, [60-event[0], 'END']])
        with self.assertRaises(ValueError):
            judge([[59, 'END']])
        dense = encode(([0, 0, 1, 0, 0, -1]*10))
        self.assertFalse(judge(dense)['passed'])
        with self.assertRaises(ValueError):
            compile_events(revision('talvisatama', dense))

    def test_binding(self):
        record = revision('kipinakoski', [[60, 'END']])
        self.assertEqual(len(compile_events(record)), 1)
        for edit in (dict(branch='unattended'), dict(digest='stale')):
            with self.assertRaises(ValueError):
                compile_events(dict(record, **edit))

    def test_archive(self):
        data, events = compare()
        archive = ROOT / 'events'
        self.assertEqual(json.loads(json.dumps(data)), json.loads((archive/'scores.json').read_bytes()))
        raw = (archive/'events.json').read_bytes()
        self.assertEqual(events, json.loads(raw))
        proof = json.loads((archive/'replay.json').read_bytes())
        self.assertEqual(sha256(raw).hexdigest(), proof['frozen_sha256'])
        self.assertEqual(set(proof['proofs']), set(events))
        self.assertEqual(len(events), 6)


if __name__ == '__main__':
    unittest.main()
