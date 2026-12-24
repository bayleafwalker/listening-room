"""Corpus partitions follow plate content even across unrelated copy names."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/pixel-scene.py'
HARBOUR = ROOT / 'src/pixel_scenes/talvisatama'
FALLS = ROOT / 'src/pixel_scenes/kipinakoski'
sys.path.insert(0, str(ROOT / 'src'))
import pixel_corpus as corpus  # noqa: E402
import pixel_corrections as log  # noqa: E402
import pixel_documents as documents  # noqa: E402


class CorpusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)

    def review(self, pack, outcome='accepted', method='manual', imported=False):
        source, engine = documents.open_scene(pack)
        session = log.Capture(source, engine.world.spec, method=method, brief='Private brief', imported=imported)
        edited = deepcopy(engine.world.spec)
        edited['timeline']['axes']['daylight'] = .75
        session.record(source, edited, 'Adjust daylight')
        return session.write(self.work, engine, samples=[dict(elapsed_ms=690000, season=0)],
                             outcome=outcome, note=str(self.work))

    def test_cli_is_order_independent_and_aliases_follow_their_plate(self):
        source, _ = documents.open_scene(HARBOUR)
        alias = documents.export_copy(HARBOUR, source, 'Alias', self.work)
        pairs = [(HARBOUR, self.review(HARBOUR)), (alias, self.review(alias, 'rejected', 'gtk-fixture')),
                 (FALLS, self.review(FALLS, imported=True))]
        destination = self.work / 'corpus'
        args = [sys.executable, SCRIPT, 'correction-corpus', destination, '--holdout', alias]
        for pack, path in pairs + pairs[:1]:
            args.extend(['--pair', pack, path])
        report = json.loads(subprocess.check_output(args, timeout=60))
        metrics = log.summary([p for _, p in pairs])['methods']
        self.assertEqual(metrics['manual']['timed'], 1)
        self.assertEqual(metrics['gtk-fixture']['timed'], 0)
        self.assertEqual(metrics['gtk-fixture']['elapsed_ms'], 0)
        self.assertEqual(report['records'], 3)
        self.assertEqual(report['samples'], {'train-accepted': 1, 'train-rejected': 0,
                                             'holdout-accepted': 1, 'holdout-rejected': 1})
        other = self.work / 'second'
        manifest = corpus.export(other, pairs[::-1], [HARBOUR])
        for path in destination.rglob('*'):
            if path.is_file():
                self.assertEqual(path.read_bytes(), (other / path.relative_to(destination)).read_bytes())
                self.assertNotIn(str(self.work), path.read_text())
                self.assertNotIn('Private brief', path.read_text())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        for pack, path in pairs:
            record = log.read(path)
            key = record['sha256']
            entry = manifest['records'][key]
            self.assertEqual(entry['split'], 'train' if pack == FALLS else 'holdout')
            self.assertEqual(entry['human_elapsed_ms'] is None, pack != HARBOUR)
            program = json.loads((destination / 'records' / (key + '.json')).read_bytes())
            self.assertEqual(log.revision(program), record['final'])
            self.assertEqual(program['proposal'], record['proposal'])
            sample = destination / (entry['split'] + '-' + entry['outcome'] + '.jsonl')
            row = json.loads(sample.read_bytes())
            self.assertEqual(row['record_sha256'], key)
            for field, value in record['proofs'][0].items():
                self.assertEqual(row[field], value)

    def test_registered_art_binds_proofs_but_shares_the_holdout(self):
        import scene_artwork
        ice = scene_artwork.build(HARBOUR, self.work / 'ice')
        pairs = [(pack, self.review(pack)) for pack in (HARBOUR, ice)]
        with self.assertRaisesRegex(ValueError, 'another plate'):
            log.verify(pairs[1][1], documents.open_scene(HARBOUR)[1])
        for i, holdout in enumerate((HARBOUR, ice)):
            result = corpus.export(self.work / f'group-{i}', pairs, [holdout])
            self.assertEqual(result['samples']['holdout-accepted'], 2)
            self.assertEqual(result['samples']['train-accepted'], 0)

    def test_invalid_export_never_publishes_or_overwrites(self):
        review = self.review(HARBOUR)
        destination = self.work / 'failed'
        pairs = [(HARBOUR, review)]
        with self.assertRaisesRegex(ValueError, 'holdout'):
            corpus.export(destination, pairs, [FALLS])
        with self.assertRaisesRegex(ValueError, 'another plate'):
            corpus.export(destination, pairs + [(FALLS, review)])
        with self.assertRaisesRegex(ValueError, 'outside'):
            corpus.export(HARBOUR / 'bad', pairs)
        with self.assertRaisesRegex(ValueError, 'absolute paths'):
            corpus.export(destination, [(HARBOUR, self.review(HARBOUR, method='/tmp/private'))])
        self.assertFalse(destination.exists())
        destination.mkdir()
        with self.assertRaisesRegex(ValueError, 'fresh'):
            corpus.export(destination, pairs)
        self.assertFalse(list(destination.iterdir()))


if __name__ == '__main__':
    unittest.main()
