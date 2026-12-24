"""Portable correction history, explicit opt-in and reproducible pixel proofs."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/pixel-scene.py'
HARBOUR = ROOT / 'src/pixel_scenes/talvisatama'
FALLS = ROOT / 'src/pixel_scenes/kipinakoski'
sys.path.insert(0, str(ROOT / 'src'))
import pixel_corrections as log  # noqa: E402
import pixel_documents as documents  # noqa: E402
from pixel_edit import Document  # noqa: E402


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.winter = documents.open_scene(HARBOUR)
        cls.summer = documents.open_scene(FALLS)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)

    def test_both_proposals_replay_through_undo_redo_and_saved_fork(self):
        for folder, (source, engine), other in ((HARBOUR, self.winter, 'cancelled'),
                                                (FALLS, self.summer, 'unattended')):
            with self.subTest(scene=folder.name):
                original = engine.world.spec
                capture = log.Capture(source, original, method='layout-first', brief='Keep the water moving')
                doc = Document(source, original, on_edit=capture.record)
                doc.select(source['layers'][-1]['id'])
                doc.hidden.add(doc.active)
                capture.record(source, original, 'No change')
                self.assertEqual(len(capture), 0)
                fork = deepcopy(original)
                fork['timeline']['default_branch'] = other
                doc.set_world(fork, 'Change default')
                doc.undo()
                doc.redo()
                doc.replace(dict(source, accent='#abc123'))
                self.assertEqual(len(capture), 4)
                self.assertFalse(list(self.work.glob('*.json')))
                samples = [dict(elapsed_ms=690000), dict(elapsed_ms=690000, branch=other, weather=0)]
                path = capture.write(self.work / 'evidence', engine, note='Compare at closing', samples=samples)
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertNotIn(str(ROOT), path.read_text())
                record = log.verify(path, engine)
                self.assertEqual(log.revision(record, 0), {'source': source, 'world': original})
                self.assertEqual(log.revision(record, 2), record['proposal'])
                self.assertEqual(log.revision(record, 3)['world'], fork)
                self.assertEqual(log.revision(record), record['final'])
                self.assertEqual([e['action'] for e in record['edits']][1:3], ['Undo', 'Redo'])
                self.assertEqual(record['edits'][0]['changes'][0]['path'], ['world', 'timeline', 'default_branch'])
                changed, locked = record['proofs']
                self.assertGreater(changed['changed_pixels'], 0)
                self.assertEqual(locked['changed_pixels'], 0)
                self.assertIsNone(locked['changed_bounds'])
                self.assertEqual(len(changed['changed_bounds']), 4)
                meta, pixels = log.render(log.revision(record, 2), engine, changed['request'])
                self.assertEqual(meta, changed['proposal'])
                self.assertTrue(pixels == engine.rgba_at(690000))
                self.assertEqual(locked['proposal']['axes']['weather'], 0)
                replayed = log.replay(folder, path, self.work, title=folder.name + ' study')
                drawing, reopened = documents.open_scene(replayed)
                self.assertEqual(drawing['accent'], '#abc123')
                self.assertEqual(drawing['layers'], source['layers'])
                self.assertEqual(reopened.world.spec, fork)
                self.assertEqual(sha256(reopened.rgba_at(690000)).hexdigest(), changed['final']['rgba_sha256'])

    def test_record_rejection_without_edits_and_report_authored_time(self):
        source, engine = self.winter
        with patch.object(log.time, 'monotonic_ns', side_effect=[1000, 10_000_001_000]):
            session = log.Capture(source, engine.world.spec)
            path = session.write(self.work, engine, outcome='rejected', note='Too much snow',
                                 samples=[dict(elapsed_ms=0)])
        data = log.read(path)
        self.assertEqual(data['edits'], [])
        self.assertEqual(data['proposal'], data['final'])
        self.assertEqual(data['elapsed_ms'], 10000)
        self.assertEqual(data['outcome'], 'rejected')
        self.assertEqual(log.summary([path, path])['records'], 1)
        self.assertEqual(log.summary([path])['methods']['manual']['timed'], 1)

    def test_new_branch_records_each_actual_branch_and_never_overwrites(self):
        source, engine = self.winter
        world = deepcopy(engine.world.spec)
        world['timeline']['branches']['extra'] = 'Delayed'
        session = log.Capture(source, engine.world.spec)
        session.record(source, world, 'Add a branch')
        samples = [dict(elapsed_ms=1000, branch='extra')]
        path = session.write(self.work, engine, samples=samples)
        original = path.read_bytes()
        decision = log.read(path)['proofs'][0]
        self.assertEqual(decision['proposal']['branch'], 'crossing')
        self.assertEqual(decision['final']['branch'], 'extra')
        session.record(source, engine.world.spec, 'Remove branch')
        another = session.write(self.work, engine, samples=[dict(elapsed_ms=0)])
        self.assertNotEqual(path, another)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(log.revision(log.read(another), 1)['world'], world)

    def test_worldless_capture_and_later_introduction_of_a_world(self):
        source, engine = self.summer
        session = log.Capture(source, None)
        session.record(source, engine.world.spec, 'Introduce history')
        path = session.write(self.work, engine, samples=[dict(elapsed_ms=690000, branch='unattended')])
        data = log.verify(path, engine)
        self.assertIsNone(data['proofs'][0]['proposal']['branch'])
        result = log.replay(FALLS, path, self.work, step=0)
        self.assertFalse((result / 'world.json').exists())
        self.assertIsNone(documents.open_scene(result)[1].world)

    def test_changed_ledger_and_altered_proof_are_detected_before_publication(self):
        source, engine = self.winter
        session = log.Capture(source, engine.world.spec)
        session.record(dict(source, revision=2), engine.world.spec, 'Adjust drawing')
        path = session.write(self.work, engine, samples=[dict(elapsed_ms=0)])
        data = log.read(path)
        with self.assertRaisesRegex(ValueError, 'another plate'):
            log.verify(path, self.summer[1])
        for mutation, message in [('checksum', 'checksum'), ('before', 'baseline'),
                                  ('path', 'path'), ('proof', 'proof mismatch')]:
            invalid = deepcopy(data)
            change = invalid['edits'][0]['changes'][0]
            if mutation == 'checksum':
                invalid['note'] = 'New verdict'
            elif mutation == 'before':
                change['before'] = 999
            elif mutation == 'path':
                change['path'] = ['source', 'layers', -1]
            else:
                invalid['proofs'][0]['changed_pixels'] += 1
            if mutation != 'checksum':
                del invalid['sha256']
                invalid['sha256'] = log._digest(invalid)
            corrupt = self.work / 'bad.json'
            corrupt.write_text(json.dumps(invalid))
            with self.subTest(mutation=mutation), self.assertRaisesRegex(ValueError, message):
                log.replay(HARBOUR, corrupt, self.work / 'new')
            self.assertFalse((self.work / 'new').exists())

    def test_invalid_inputs_never_publish(self):
        source, engine = self.winter
        with self.assertRaises(ValueError):
            log.Capture(source, engine.world.spec, brief='x' * 2001)
        session = log.Capture(source, engine.world.spec)
        for kwargs in (dict(outcome='maybe'), dict(samples=[]), dict(samples=[dict(elapsed_ms=2, weather=2)]),
                       dict(samples=[dict(elapsed_ms=0)] * 33)):
            with self.assertRaises(ValueError):
                session.write(self.work, engine, **kwargs)
        self.assertFalse(list(self.work.iterdir()))
        bad = self.work / 'bad.json'
        bad.write_text('{"schema":"one","schema":"two"}')
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            log.read(bad)
        link = self.work / 'symlink'
        link.symlink_to(bad)
        with self.assertRaisesRegex(ValueError, 'regular'):
            log.read(link)
        with patch.object(log, 'MAX_BYTES', 8), self.assertRaisesRegex(ValueError, 'exceeds'):
            log.read(bad)

    def cli(self, *args, ok=True):
        cmd = subprocess.run([sys.executable, SCRIPT, *args], cwd=self.work, text=True,
                             capture_output=True, timeout=60)
        self.assertEqual(cmd.returncode, 0 if ok else 2, cmd.stderr)
        self.assertNotIn('Traceback', cmd.stderr)
        return cmd.stdout.strip() if ok else cmd.stderr

    def test_offline_endpoint_import_and_cli_recovery(self):
        source, engine = self.summer
        world = deepcopy(engine.world.spec)
        world['timeline']['signals']['boost']['keys'][3][1] = .25
        reviewed = documents.export_copy(FALLS, source, 'Different fire', self.work, world=world)
        path = self.cli('capture-correction', FALLS, reviewed, self.work, '--method', 'one-shot', '--note', 'Try again')
        result = json.loads(self.cli('verify-correction', FALLS, path))
        self.assertEqual(result['origin'], 'import')
        self.assertTrue(any(p['changed_pixels'] > 0 for p in result['proofs']))
        summary = json.loads(self.cli('correction-summary', path))
        self.assertEqual(summary['methods']['one-shot']['timed'], 0)
        self.assertEqual(summary['methods']['one-shot']['plates'], 1)
        self.assertEqual(summary['methods']['one-shot']['targets']['world.timeline.signals'], 1)
        with self.assertRaisesRegex(ValueError, 'outside'):
            log.compare(FALLS, reviewed, reviewed / 'reviews')
        self.assertNotIn('Try again', json.dumps(summary))
        restored = self.cli('replay-correction', FALLS, path, self.work, '--step', '0', '--title', 'Restored')
        self.assertEqual(documents.open_scene(restored)[1].world.spec, engine.world.spec)
        self.assertIn('another plate', self.cli('verify-correction', HARBOUR, path, ok=False))
        self.assertIn('different plate', self.cli('capture-correction', HARBOUR, FALLS, self.work, ok=False))


if __name__ == '__main__':
    unittest.main()
