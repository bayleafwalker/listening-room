"""Cross-arm integrity checks for the matched LR-T07 study, without a display."""
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'experiments/lr_t07'), str(ROOT / 'src')]

import trial  # noqa: E402
import viewer  # noqa: E402


class Trial(unittest.TestCase):
    def test_matched_materials_and_balanced_anonymous_order(self):
        order = trial.read(trial.HERE / 'blind.json')
        self.assertEqual(set(order), set(trial.by_id('layouts')))
        self.assertEqual(len(set(trial.METHODS)), 3)
        for column in zip(*order.values()):
            self.assertCountEqual(column, trial.METHODS)
        for slug, methods in order.items():
            authored = trial.registration(slug)
            audit = trial.registration(slug, scoring=True)
            self.assertCountEqual(methods, trial.METHODS)
            self.assertEqual(authored['brief'], audit['brief'])
            for name in ('source', 'spill', 'material', 'protectedBox'):
                self.assertNotEqual(authored[name], audit[name])
        for branch in ('active', 'quiet'):
            self.assertEqual(tuple(s['elapsed_ms'] for s in trial.SAMPLES if s['branch'] == branch), trial.TIMES)

    def test_all_nine_arms_compile_reopen_and_match_their_clocks(self):
        with tempfile.TemporaryDirectory() as work:
            for slug in trial.by_id('layouts'):
                hashes = set()
                for method in trial.METHODS:
                    with self.subTest(slug=slug, method=method):
                        trial.propose(Path(work), slug, method)
                        root = Path(work) / (slug+'-'+method)
                        meta, folder, scene = trial.frozen(root)
                        hashes.add(meta['plate_sha256'])
                        self.assertEqual((scene.fps, scene.frames, scene.world.duration_ms), (24, 96, 16000))
                        self.assertEqual(scene.rgba_at(0), scene.rgba_at(16000))
                        self.assertEqual(scene.rgba_at(11500), scene.rgba_at(11500, branch='quiet'))
                        self.assertNotEqual(scene.rgba_at(7000), scene.rgba_at(7000, branch='quiet'))
                        encoded, _ = viewer.inspect(folder)
                        self.assertTrue(encoded)
                        with (folder / 'scene.json').open('ab') as stream:
                            stream.write(b' ')
                        with self.assertRaisesRegex(ValueError, 'proposal changed'):
                            trial.frozen(root)
                self.assertEqual(len(hashes), 1)

    def test_accounting_charges_failed_attempts_and_keeps_unknown_times_unknown(self):
        rows = [dict(method='direct', outcome=result, first_pass=False, attempts=1, retained=0,
                     proposal=dict(cpu_ms=10), review=dict(cpu_ms=2), audit_time=dict(cpu_ms=5))
                for result in ('accepted', 'rejected')]
        agg = trial.summary(rows)
        self.assertEqual(agg['direct']['cpu_ms_per_accept'], 34)
        self.assertIsNone(agg['direct']['human_ms'])
        self.assertIsNone(agg['direct']['currency_per_accept'])
        self.assertIsNone(agg['reference']['cpu_ms_per_accept'])

    def test_fresh_output_required(self):
        with tempfile.TemporaryDirectory() as work, self.assertRaisesRegex(ValueError, 'fresh'):
            trial.run(Path(work))


if __name__ == '__main__':
    unittest.main()
