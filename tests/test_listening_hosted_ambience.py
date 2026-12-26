import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

from src import hosted_ambience as hosted


class HostedAmbienceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.manifest = self.root / 'pilot.json'
        self.plan = hosted.create_plan(self.manifest)
        self.keys = {'elevenlabs': 'test-eleven-key', 'stability': 'test-stability-key'}
        self.wav = io.BytesIO()
        self.mp3 = io.BytesIO()
        noise = np.random.default_rng(42).normal(0, .05, 24000)
        sf.write(self.wav, noise, 24000, format='WAV', subtype='PCM_16')
        sf.write(self.mp3, noise, 24000, format='MP3', subtype='MPEG_LAYER_III')

    def run_batch(self, transport, **kwargs):
        return hosted.run_batch(self.manifest, execute=True, transport=transport,
                                credentials=self.keys, sleep=lambda _: None, **kwargs)

    def test_pilot_catalogue_and_dry_run(self):
        self.assertEqual(self.plan['plan']['totals'], {'elevenlabs': 1200, 'stability': 16, 'estimated_usd': '0.4000'})
        self.assertEqual([job['parameters'].get('duration', job['parameters'].get('duration_seconds'))
                          for job in self.plan['plan']['jobs']], [180, 360, 30])
        raw = self.manifest.read_bytes()
        with patch.object(hosted, 'credentials_for', side_effect=AssertionError('dry run reads credentials')), \
             patch.object(hosted.http.client, 'HTTPSConnection', side_effect=AssertionError('dry run opened connection')):
            self.assertEqual(hosted.run_batch(self.manifest), self.plan)
        self.assertEqual(self.manifest.read_bytes(), raw)
        self.assertFalse(hosted.artifact_directory(self.manifest).exists())
        self.assertFalse(self.manifest.with_name('pilot.json.lock').exists())
        catalogue = hosted.create_plan(self.root / 'catalogue.json', scope='catalogue')
        self.assertEqual(len(catalogue['plan']['jobs']), 60)
        self.assertEqual(catalogue['plan']['totals'], {'elevenlabs': 43200, 'stability': 192, 'estimated_usd': '10.5600'})
        self.assertEqual(len({job['catalogue_id'] for job in catalogue['plan']['jobs']}), 6)
        with self.assertRaises(hosted.BatchError):
            hosted.create_plan(self.root / 'over-cap.json', scope='catalogue', max_estimated_usd='10.00')
        self.assertFalse((self.root / 'over-cap.json').exists())

    def test_single_provider_plans_require_only_that_provider(self):
        stable = hosted.create_plan(self.root / 'stable.json', scope='catalogue', provider='stability',
                                    max_estimated_usd='1.92', max_eleven_credits=0)
        self.assertEqual(len(stable['plan']['jobs']), 24)
        self.assertEqual(stable['plan']['totals'], {'elevenlabs': 0, 'stability': 192, 'estimated_usd': '1.9200'})
        eleven = hosted.create_plan(self.root / 'eleven.json', provider='elevenlabs', max_estimated_usd='.24', max_stability_credits=0)
        self.assertEqual(len(eleven['plan']['jobs']), 1)
        self.assertEqual(eleven['plan']['totals'], {'elevenlabs': 1200, 'stability': 0, 'estimated_usd': '0.2400'})
        result = hosted.run_batch(self.root / 'eleven.json', execute=True, credentials={'elevenlabs': 'test-eleven-key'},
                                  transport=lambda *args: hosted.HttpResponse(200, {'Content-Type': 'audio/mpeg', 'character-cost': '1200'}, self.mp3.getvalue()))
        self.assertEqual(result['state']['rain-glass-short-1']['status'], 'complete')

    def test_extended_stability_catalogue(self):
        manifest = hosted.create_plan(self.root / 'extended.json', scope='catalogue', provider='stability',
                                       long_variants=12, long_duration=360, max_stability_credits=576,
                                       max_eleven_credits=0, max_estimated_usd='5.76')
        jobs = manifest['plan']['jobs']
        self.assertEqual(len(jobs), 72)
        self.assertEqual(len({job['parameters']['seed'] for job in jobs}), 72)
        self.assertTrue(all(job['parameters']['duration'] == 360 for job in jobs))
        self.assertEqual(manifest['plan']['totals'], {'elevenlabs': 0, 'stability': 576, 'estimated_usd': '5.7600'})
        self.assertEqual(hosted.run_batch(self.root / 'extended.json'), manifest)
        with self.assertRaises(hosted.BatchError):
            hosted.create_plan(self.root / 'invalid-pilot.json', long_variants=12)

    def test_pending_generation_is_resumed_once_and_raw_receipts_verified(self):
        calls = []
        first_id, second_id = 'a' * 64, 'b' * 64
        def initial(method, url, headers, body, timeout):
            calls.append(method)
            if method == 'POST':
                self.assertEqual(json.loads(self.manifest.read_text())['state']['rain-glass-long-1']['status'], 'submitting')
                self.assertIn(b'name="model"\r\n\r\nstable-audio-3', body)
                self.assertIn(b'name="seed"\r\n\r\n41001', body)
                return hosted.HttpResponse(202, {}, json.dumps({'id': first_id}).encode())
            self.assertTrue(url.endswith(first_id))
            return hosted.HttpResponse(202, {}, json.dumps({'id': first_id, 'status': 'in-progress'}).encode())
        pending = self.run_batch(initial, max_polls=1)
        self.assertEqual(calls, ['POST', 'GET'])
        self.assertEqual(pending['state']['rain-glass-long-1']['generation_id'], first_id)
        self.assertEqual(pending['state']['rain-glass-long-1']['status'], 'submitted')
        calls.clear()
        def resume(method, url, headers, body, timeout):
            calls.append(method)
            if method == 'GET':
                seed = '41001' if url.endswith(first_id) else '41002'
                return hosted.HttpResponse(200, {'Content-Type': 'audio/wav', 'seed': seed,
                                                 'finish-reason': 'SUCCESS'}, self.wav.getvalue())
            if 'stability.ai' in url:
                return hosted.HttpResponse(202, {}, json.dumps({'id': second_id}).encode())
            self.assertIn('output_format=mp3_44100_128', url)
            payload = json.loads(body)
            self.assertEqual(payload['model_id'], 'eleven_text_to_sound_v3')
            self.assertTrue(payload['loop'])
            self.assertNotIn('output_format', payload)
            return hosted.HttpResponse(200, {'Content-Type': 'audio/mpeg', 'character-cost': '1200'}, self.mp3.getvalue())
        complete = self.run_batch(resume, max_polls=1)
        self.assertEqual(calls, ['GET', 'POST', 'GET', 'POST'])
        self.assertTrue(all(state['status'] == 'complete' for state in complete['state'].values()))
        eleven = complete['state']['rain-glass-short-1']
        self.assertEqual(eleven['actual_credits'], 1200)
        self.assertEqual(eleven['artifact']['sha256'], hashlib.sha256(self.mp3.getvalue()).hexdigest())
        self.assertEqual(eleven['artifact']['codec'], 'mp3')
        self.assertIsNone(complete['state']['rain-glass-long-1']['actual_credits'])
        self.assertEqual(complete['state']['rain-glass-long-1']['artifact']['duration_seconds'], 1.0)
        calls.clear()
        self.assertEqual(self.run_batch(resume), complete)
        self.assertEqual(calls, [])

    def test_unknown_paid_post_never_replayed_and_errors_redacted(self):
        def lost(*args):
            raise TimeoutError('secret test-stability-key from provider')
        with self.assertRaisesRegex(hosted.BatchError, 'uncertain response'):
            self.run_batch(lost)
        raw = self.manifest.read_text()
        self.assertNotIn('test-stability-key', raw)
        self.assertEqual(json.loads(raw)['state']['rain-glass-long-1']['status'], 'ambiguous')
        with self.assertRaisesRegex(hosted.BatchError, 'earlier paid submission'):
            self.run_batch(lambda *args: self.fail('unexpected replay'))

    def test_tampered_receipt_refused_before_paid_request(self):
        plan = json.loads(self.manifest.read_text())
        plan['state']['rain-glass-long-1']['status'] = 'submitted'
        self.manifest.write_text(json.dumps(plan))
        with self.assertRaisesRegex(hosted.BatchError, 'receipt state has changed'):
            self.run_batch(lambda *args: self.fail('unexpected request'))


if __name__ == '__main__':
    unittest.main()
