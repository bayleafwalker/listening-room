"""Small, offline checks for training, anonymous scoring and the machine-readable result."""
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import sys
import unittest

import numpy as np

HERE = Path(__file__).resolve().parents[1] / 'experiments/lr_t08'
sys.path.insert(0, str(HERE))

import ballot
import boundaries
import compare
import critic
import diagnostics
import graph
import rank
import study
import train


def result(name):
    return ballot._load(HERE / 'results' / (name+'.json'))


class CriticTests(unittest.TestCase):
    def test_seed_group_replay_and_transfer_exclusions(self):
        data = train.family(0)
        np.testing.assert_array_equal(data, train.family(0))
        self.assertFalse(np.array_equal(data, train.family(6)))
        self.assertEqual(data.shape, (8, 69))
        self.assertFalse({'fracture', 'crosswind'} & set(train.CONTROLS))
        model = ballot._load(critic.MODEL)
        self.assertEqual(model['training']['controls'], list(train.CONTROLS))
        self.assertEqual(model['training']['train_groups'], train.TRAIN)
        self.assertEqual(model['training']['calibration_groups'], train.VALID)
        self.assertTrue(np.isfinite(critic.predict(model, data)).all())

    def test_optimizer_learns_and_is_repeatable(self):
        x = np.array([[-1., 1], [-2, 1], [1, 1], [2, 1]])
        y = x[:, 0] > 0
        fitted = train.fit(x, y, epochs=200)
        self.assertEqual(fitted, train.fit(x, y, epochs=200))
        scores = critic.predict(fitted, x)
        self.assertLess(float(scores[:2].max()), .1)
        self.assertGreater(float(scores[2:].min()), .9)
        self.assertEqual(train.calibrate(y, scores), .5)
        with self.assertRaises(ValueError):
            critic.predict(fitted, np.zeros(3))
        with self.assertRaises(ValueError):
            critic.predict(dict(fitted, scale=[1, 0]), x)

    def test_ledger_and_frozen_sources(self):
        ledger = result('cases')
        for file, digest in ledger['frozen'].items():
            self.assertEqual(sha256((HERE/file).read_bytes()).hexdigest(), digest, file)
        specs = study.cases()
        self.assertEqual(specs.keys(), ledger['cases'].keys())
        self.assertEqual(len({s[-1] for s in specs.values()}), 60)
        model = ballot._load(critic.MODEL)
        for q, row in ledger['cases'].items():
            name, _, condition, seed = specs[q]
            self.assertEqual((row['scene'], row['condition']), (name, condition))
            self.assertGreater(seed, train.SEED+train.TRAIN+train.VALID)
            self.assertEqual(len(set(row['render_sha256'].values())), 4)
            self.assertEqual(len(set(row['faults'].values())), 4)
            self.assertEqual(row['faults'].get(row['truth']), None if condition == 'absent' else 'clean')
            self.assertEqual('clean' in row['faults'].values(), condition != 'absent')
            self.assertEqual(row['picks'], rank.rank(row['scores'], model['threshold'], graph.THRESHOLD))
            if condition != 'absent':
                self.assertEqual(row['faults'][row['incoming']], condition)
            for verdict in row['gate'].values():
                self.assertEqual(verdict['protected'], 0)
        for meta in ledger['scenes'].values():
            self.assertTrue(meta['first'] and meta['final'])
            self.assertFalse(meta['protected_control']['passed'])
            self.assertEqual(meta['protected_control']['protected'], 1)

    def test_boundary_rows_are_local_and_phase_invariant(self):
        y = np.repeat(np.arange(72), 5)
        xy = np.column_stack((np.tile(np.arange(5), 72), y))
        target = dict(kind='rain', cycles=3, box=[0, 0, 8, 71])
        def scan(phase):
            u = np.arange(96)[:, None]/32-y/32-phase
            rgb = np.rint(125+90*np.cos(2*np.pi*u)).astype(np.uint8)
            return boundaries.breaks(dict(xy=xy, track=target, rgb=rgb[:, :, None]))
        self.assertEqual(scan(.39), dict(rows=[], supported=True))
        self.assertEqual(scan(.39+.34*((y > 17) & (y <= 43)))['rows'], [17, 43])
        self.assertEqual(scan(.39+.125*((y > 17) & (y <= 43)))['rows'], [])

    def test_in_guide_protected_pixel_alone_vetoes_a_clean_score(self):
        for name in study.NAMES:
            source, scene = study.authoring.documents.open_scene(self._plate(name))
            brief = study.authoring.read_brief(study.PLATES / (name+'.json'), source['size'])
            drawing, _, _ = study.author_score.propose(source, scene, brief)
            # Keep the cycle in its guide and isolate the protection predicate.
            track = brief['tracks'][0]
            x, y = drawing['layers'][0]['path'][0]
            brief = dict(brief, protect=[[x, y, x, y]], cue=None, tracks=[track])
            local = study.authoring.compile_scene(dict(drawing, layers=drawing['layers'][:1]), None, scene)
            result = study.author_critic.evaluate(local, brief, audit=True)
            self.assertEqual(result['failures'], [track['id']+': protected pixels'])
            self.assertEqual(result['metrics']['protected_pixels'], 1)
            self.assertFalse(result['passed'])

    def _plate(self, name):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pack = Path(tmp.name) / 'painting'
        study.authoring.new(pack, study.PLATES / (name+'.png'), name, 'Test plate')
        return pack

    def test_wrong_option_never_falls_through_to_runner_up(self):
        row = dict(gate={'A':dict(passed=False), 'B':dict(passed=True)})
        self.assertEqual(compare.resolve(row, 'A'), 'pass')
        self.assertEqual(compare.resolve(row, 'pass'), 'pass')
        self.assertEqual(compare.resolve(row, 'B'), 'B')
        self.assertEqual(rank.choose({'A':.1, 'B':.3}, .4), 'pass')

    def test_replay_votes_and_diagnostics(self):
        p, ledger, votes = map(result, ('packet', 'cases', 'blind'))
        report = compare.compare(p, ledger, votes)
        self.assertEqual(report, result('summary'))
        self.assertEqual(report['mode'], 'blind')
        self.assertNotIn('Jev-live', report['gated'])
        self.assertEqual(len(p['cards']), 60)
        self.assertEqual(diagnostics.diagnostic(ledger, ballot._load(critic.MODEL)['threshold']),
                         result('diagnostics'))
        changed = deepcopy(p)
        changed['cards'][0]['target']['cycles'] += 1
        with self.assertRaises(ValueError):
            compare.compare(changed, ledger, votes)
        changed = deepcopy(votes)
        changed['answers'].pop('q012')
        with self.assertRaises(ValueError):
            compare.compare(p, ledger, changed)


if __name__ == '__main__':
    unittest.main()
