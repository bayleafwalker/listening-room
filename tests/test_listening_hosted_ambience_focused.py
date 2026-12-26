import json
import io

import numpy as np
import soundfile as sf
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src import hosted_ambience as hosted


class FocusedPlanTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def test_single_stable_fireplace_and_seed_stability(self):
        path = self.root / 'fireplace.json'
        manifest = hosted.create_plan(path, scope='focused', provider='stability', catalogue_ids=['fireplace'],
                                     long_variants=1, long_duration=180, max_estimated_usd='.08',
                                     max_stability_credits=8, max_eleven_credits=0)
        plan = manifest['plan']
        self.assertEqual(len(plan['jobs']), 1)
        job = plan['jobs'][0]
        self.assertEqual(job['id'], 'fireplace-long-1')
        self.assertEqual(job['parameters']['duration'], 180)
        self.assertEqual(job['parameters']['seed'], 41101)
        self.assertEqual(plan['totals'], {'elevenlabs': 0, 'stability': 8, 'estimated_usd': '0.0800'})
        with patch.object(hosted, 'credentials_for', side_effect=AssertionError('dry run reads credentials')), \
             patch.object(hosted.http.client, 'HTTPSConnection', side_effect=AssertionError('dry run opens connection')):
            self.assertEqual(hosted.run_batch(path), manifest)
        wider = hosted.plan_for('focused', '1', 0, 100, 'stability', catalogue_ids=['forest-wind', 'fireplace'])
        self.assertEqual([job['catalogue_id'] for job in wider['jobs']], ['forest-wind', 'fireplace'])
        self.assertEqual(wider['jobs'][1]['parameters']['seed'], 41101)

    def test_selected_eleven_details_and_duration_cost(self):
        path = self.root / 'details.json'
        manifest = hosted.create_plan(path, scope='focused', provider='elevenlabs',
                                     catalogue_ids=['distant-thunder', 'fireplace', 'forest-wind'],
                                     short_variants=1, short_duration=20, max_estimated_usd='.48',
                                     max_eleven_credits=2400, max_stability_credits=0)
        jobs = manifest['plan']['jobs']
        self.assertEqual([job['catalogue_id'] for job in jobs], ['distant-thunder', 'fireplace', 'forest-wind'])
        self.assertTrue(all(job['parameters']['duration_seconds'] == 20 and not job['parameters']['loop']
                            and 'seed' not in job['parameters'] and job['estimated_credits'] == 800 for job in jobs))
        self.assertEqual(manifest['plan']['totals'], {'elevenlabs': 2400, 'stability': 0, 'estimated_usd': '0.4800'})
        self.assertEqual(hosted.run_batch(path), manifest)
        with self.assertRaises(hosted.BatchError):
            hosted.create_plan(self.root / 'too-expensive.json', scope='focused', provider='elevenlabs',
                               catalogue_ids=['forest-wind'], short_duration=20, max_estimated_usd='.15')

    def test_stable_missing_finish_header_resumes_existing_id(self):
        path = self.root / 'one.json'
        manifest = hosted.create_plan(path, scope='focused', provider='stability', catalogue_ids=['fireplace'])
        job = manifest['plan']['jobs'][0]
        key = {'stability': 'test-stable-key'}
        generation = '6' * 64
        buffer = io.BytesIO()
        sf.write(buffer, np.random.default_rng(42).normal(0, .05, 24000), 24000, format='WAV', subtype='PCM_16')
        calls = []
        def submit_then_pending(method, url, headers, body, timeout):
            calls.append(method)
            if method == 'POST':
                return hosted.HttpResponse(202, {}, json.dumps({'id': generation}).encode())
            return hosted.HttpResponse(202, {}, json.dumps({'id': generation, 'status': 'in-progress'}).encode())
        pending = hosted.run_batch(path, execute=True, transport=submit_then_pending, credentials=key, max_polls=1)
        self.assertEqual(pending['state'][job['id']]['generation_id'], generation)
        self.assertEqual(calls, ['POST', 'GET'])
        calls.clear()
        def wrong_finish(method, url, headers, body, timeout):
            calls.append(method)
            return hosted.HttpResponse(200, {'Content-Type': 'audio/wav', 'seed': '41101', 'finish-reason': 'CONTENT_FILTERED'}, buffer.getvalue())
        with self.assertRaisesRegex(hosted.BatchError, 'unsuccessful finish'):
            hosted.run_batch(path, execute=True, transport=wrong_finish, credentials=key, max_polls=1)
        self.assertEqual(calls, ['GET'])
        self.assertEqual(hosted.run_batch(path)['state'][job['id']]['status'], 'submitted')
        calls.clear()
        def observed_contract(method, url, headers, body, timeout):
            calls.append(method)
            self.assertTrue(url.endswith(generation))
            return hosted.HttpResponse(200, {'Content-Type': 'audio/wav', 'seed': '41101'}, buffer.getvalue())
        completed = hosted.run_batch(path, execute=True, transport=observed_contract, credentials=key, max_polls=1)
        self.assertEqual(calls, ['GET'])
        receipt = completed['state'][job['id']]
        self.assertIsNone(receipt['finish_reason'])
        self.assertEqual(receipt['completion_basis'], 'http-200-exact-seed-decoded-codec')
        self.assertEqual(receipt['status'], 'complete')
        self.assertEqual((hosted.artifact_directory(path) / receipt['artifact']['filename']).read_bytes(), buffer.getvalue())
        self.assertEqual(hosted.run_batch(path), completed)
        calls.clear()
        hosted.run_batch(path, execute=True, transport=observed_contract, credentials=key, max_polls=1)
        self.assertEqual(calls, [])

    def test_invalid_focused_selections_are_rejected(self):
        for options in ({'catalogue_ids': []}, {'catalogue_ids': ['fireplace', 'fireplace']},
                        {'catalogue_ids': ['unknown']}, {'catalogue_ids': ['fireplace'], 'short_duration': 31},
                        {'catalogue_ids': ['fireplace'], 'short_variants': 7},
                        {'catalogue_ids': ['fireplace'], 'long_duration': 120}):
            with self.assertRaises(hosted.BatchError):
                hosted.create_plan(self.root / 'invalid.json', scope='focused', **options)
            self.assertFalse((self.root / 'invalid.json').exists())
        with self.assertRaises(hosted.BatchError):
            hosted.create_plan(self.root / 'pilot-invalid.json', catalogue_ids=['fireplace'])

    def test_focused_fields_are_bound_to_plan(self):
        path = self.root / 'focused.json'
        manifest = hosted.create_plan(path, scope='focused', provider='stability', catalogue_ids=['fireplace'])
        manifest['plan']['catalogue_ids'] = ['forest-wind']
        manifest['plan_sha256'] = hosted.digest(hosted.canonical(manifest['plan']))
        manifest['state_sha256'] = hosted.digest(hosted.canonical({'plan_sha256': manifest['plan_sha256'], 'state': manifest['state']}))
        path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(hosted.BatchError, 'plan has changed or is invalid'):
            hosted.run_batch(path)


if __name__ == '__main__':
    unittest.main()
