"""Private study tooling, artificial clocks only. No human evidence."""
from collections import Counter
import itertools
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1] / 'experiments/lr_t07/human'
sys.path.insert(0, str(HERE))
import commission as c
import collect


class Study(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.tasks = c.design(random.Random(99))

    def test_orders_and_exposure(self):
        self.assertNotEqual(self.tasks, c.design(random.Random(12)))
        for slot in collect.SLOTS:
            tasks = [r for r in self.tasks.values() if r['slot'] == slot]
            self.assertCountEqual([r['plate'] for r in tasks], c.PLATES)
            if slot.startswith('e'):
                self.assertEqual(Counter(t['arms'][0] for t in tasks), dict.fromkeys(c.ARMS, 2))
        for plate in c.PLATES:
            arms = [tuple(t['arms']) for t in self.tasks.values() if t['plate'] == plate]
            self.assertCountEqual(arms, list(itertools.permutations(c.ARMS))+[(a,) for a in c.ARMS])

    def test_timing(self):
        capture = dict(origin='editor', method='token', sha256='first', elapsed_ms=1200,
                       outcome='rejected', edits=[{}], final={})
        accepted = dict(capture, sha256='last', outcome='accepted')
        result = collect.timing([(capture, 500), (accepted, 300)])
        self.assertEqual((result['active_ms'], result['idle_ms'], result['to_accept_ms'],
                          result['retries'], result['rejected_attempts']), (1600, 800, 2400, 1, 1))
        self.assertIsNone(collect.timing([(capture, 0)])['to_accept_ms'])
        for bad in ([(capture, 1201)], [(capture, True)], [(dict(capture, method='fixture'), 0)],
                    [(dict(capture, origin='import'), 0)], [(capture, 0)]*2, [(accepted, 0), (capture, 0)]):
            with self.assertRaises(ValueError):
                collect.timing(bad)

    def test_rejection_cost_and_missingness(self):
        base = dict(origin='editor', method='task', elapsed_ms=12, sha256='a', edits=[], final={})
        hit, miss = [collect.timing([(dict(base, outcome=o), 2)]) for o in ('accepted', 'rejected')]
        bill = dict(cost_eur_micros=51, attempts=2, input_tokens=90, output_tokens=None)
        stats = collect.aggregate([hit, miss], [bill, bill])
        self.assertEqual(stats['cost_per_accept_eur_micros'], 102)
        self.assertEqual(stats['effort']['elapsed_ms'], 24)
        self.assertIsNone(stats['generation']['output_tokens'])
        for rows, costs in [([hit], [bill, bill]), ([miss], [bill]),
                            ([hit], [dict(bill, cost_eur_micros=None)])]:
            self.assertIsNone(collect.aggregate(rows, costs)['cost_per_accept_eur_micros'])
        with self.assertRaises(ValueError):
            c.accounting(dict.fromkeys(c.ARMS, dict(bill, cost_eur_micros=-1)))

    def test_rehearsal_lockout(self):
        c.projects._signed(self.root / 'key.json', dict(schema=c.SCHEMA, rehearsal=True))
        with self.assertRaisesRegex(ValueError, 'Rehearsal'):
            collect.report(self.root)

    def test_votes_withdrawal_and_duplicate(self):
        generation = dict(cost_eur_micros=None, attempts=1, input_tokens=None, output_tokens=None)
        case = dict(runs=dict.fromkeys(c.ARMS, dict(generation=generation)))
        c.projects._signed(self.root / 'key.json', dict(schema=c.SCHEMA, rehearsal=False,
                                                       tasks=self.tasks, cases=dict.fromkeys(c.PLATES, case)))
        (self.root / 'responses').mkdir()
        answers = {k: 'B' for k, t in self.tasks.items() if t['slot'] == 'v1'}
        c.author.write_json(self.root / 'responses.json', answers)
        with self.assertRaises(ValueError):
            collect.collect(self.root, 'v1', self.root, False, 'no')
        collect.collect(self.root, 'v1', self.root, True, 'no')
        with self.assertRaises(ValueError):
            collect.collect(self.root, 'v1', self.root, True, 'no')
        report = collect.report(self.root)
        self.assertFalse(report['complete'])
        self.assertEqual(report['overall']['preview']['missing'], 30)
        for token in answers:
            task = self.tasks[token]
            self.assertEqual(report['painting'][task['plate']]['preview']['votes'], {task['arms'][1]: 1})
        (self.root / 'responses/v1.withdrawn').touch()
        self.assertEqual(collect.report(self.root)['overall']['preview']['missing'], 36)

    def test_late_bills(self):
        run = dict(generation=dict(cost_eur_micros=None), run='proposal')
        c.projects._signed(self.root / 'key.json', dict(schema=c.SCHEMA, rehearsal=False,
                             cases={'quarry-1': dict(runs=dict(layout=run))}))
        (self.root / 'responses').mkdir()
        key = collect.block(self.root)
        collect.settle(self.root, 'quarry-1', 'layout', 0)
        self.assertEqual(collect.generation_cost(self.root, key, 'quarry-1', 'layout')['cost_eur_micros'], 0)
        self.assertEqual(key, collect.block(self.root))
        with self.assertRaises(FileExistsError):
            collect.settle(self.root, 'quarry-1', 'layout', 1)
        key['sha256'] = 'another-block'
        with self.assertRaises(ValueError):
            collect.generation_cost(self.root, key, 'quarry-1', 'layout')

    def test_native_bound_review(self):
        inputs = self.root / 'inputs'
        c.initialise(inputs)
        project = inputs / 'greenhouse-1'
        c.projects.build(project, 'layout')
        data, baseline, scene, _ = c.projects._verified(project, 'layout')
        token = 'task'
        with patch('pixel_corrections.time.monotonic_ns', side_effect=[0, 900000000]):
            capture = c.reviews.Capture(**baseline, method=token)
            path = capture.write(self.root, scene, outcome='rejected')
        path.rename(self.root / 'task-1.json')
        key = dict(cases={'greenhouse-1': dict(runs=dict(layout=dict(run=data['sha256'])))},
                   tasks={str(i): dict(slot='e1') for i in range(5)})
        key['tasks'][token] = dict(slot='e1', plate='greenhouse-1', arms=['layout'])
        replies = dict.fromkeys(key['tasks'])
        replies[token] = [100]
        row = collect.evaluate(inputs, key, 'e1', self.root, replies)[token]
        self.assertEqual(row['active_ms'], 800)
        self.assertFalse(row['accepted'])
        key['tasks']['wrong'] = key['tasks'].pop(token)
        replies['wrong'] = replies.pop(token)
        (self.root / 'task-1.json').rename(self.root / 'wrong-1.json')
        with self.assertRaisesRegex(ValueError, 'Wrong task'):
            collect.evaluate(inputs, key, 'e1', self.root, replies)

    def test_frozen_simulation(self):
        result = json.loads((HERE / 'rehearsal.json').read_text())
        self.assertEqual(result['participants'], 0)
        self.assertIsNone(result['human_ms'])
        self.assertEqual(len({r['preview'] for p in result['plates'].values() for r in p.values()}), 18)
        for plate in ('observatory-1', 'observatory-2'):
            for arm in c.ARMS:
                self.assertEqual(result['plates'][plate][arm]['lamp']['east_pairs'], 18)


if __name__ == '__main__':
    unittest.main()
