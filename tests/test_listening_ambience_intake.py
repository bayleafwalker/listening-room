import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

from src import ambience_intake as intake


class AmbienceIntakeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.reference = self.root / 'authored.wav'
        self.candidate = self.root / 'download.wav'
        data = np.random.default_rng(42).normal(0, .05, 48000)
        sf.write(self.reference, data, 24000, subtype='PCM_16')
        sf.write(self.candidate, data * .5, 24000, subtype='PCM_16')
        self.output = self.root / 'intake'

    def ingest(self, **kwargs):
        args = dict(catalogue_id='rain-glass', source_surface='stable-audio-daw', prompt='Original soft rain texture.')
        args.update(kwargs)
        return intake.intake(self.candidate, self.reference, self.output, **args)

    def test_digest_bound_intake_preserves_exact_raw_and_prompt(self):
        candidate_bytes = self.candidate.read_bytes()
        reference_bytes = self.reference.read_bytes()
        prompt = self.root / 'prompt.txt'
        text = 'Original rain on old glass.\r\nKeep a stationary listener.\n'
        prompt.write_bytes(text.encode())
        manifest = self.ingest(prompt=None, prompt_file=prompt, model='Stable Audio 3', seed=41,
                               provider_artifact_id='job_41', license='Review provider terms', actual_credits='2.50')
        self.assertEqual(self.candidate.read_bytes(), candidate_bytes)
        self.assertEqual(self.reference.read_bytes(), reference_bytes)
        self.assertEqual((self.output / 'candidate.wav').read_bytes(), candidate_bytes)
        self.assertEqual(set(x.name for x in self.output.iterdir()), {'candidate.wav', 'comparison.json', 'manifest.json'})
        self.assertEqual(manifest['candidate']['sha256'], hashlib.sha256(candidate_bytes).hexdigest())
        self.assertEqual(manifest['reference']['sha256'], hashlib.sha256(reference_bytes).hexdigest())
        self.assertEqual(manifest['prompt']['text'], text)
        self.assertEqual(manifest['prompt']['sha256'], hashlib.sha256(prompt.read_bytes()).hexdigest())
        self.assertEqual(manifest['source']['surface'], 'stable-audio-daw')
        self.assertEqual(manifest['source']['provider'], 'stable-audio')
        self.assertEqual(manifest['source']['actual_credits'], '2.50')
        self.assertEqual(manifest['listening_review'], 'pending')
        self.assertEqual(manifest['publication'], 'unpublished')
        raw_report = (self.output / 'comparison.json').read_bytes()
        self.assertEqual(manifest['metrics']['sha256'], hashlib.sha256(raw_report).hexdigest())
        report = json.loads(raw_report)
        self.assertEqual(report['reference']['sha256'], manifest['reference']['sha256'])
        self.assertEqual(report['candidates'][0]['artifact']['sha256'], manifest['candidate']['sha256'])
        self.assertAlmostEqual(report['candidates'][0]['difference_from_reference']['rms_dbfs'], -6.02, delta=.01)
        receipt = json.loads((self.output / 'manifest.json').read_bytes())
        digest = receipt.pop('manifest_sha256')
        self.assertEqual(digest, intake.sha256(intake.canonical(receipt)))

    def test_fresh_output_and_unknown_metadata(self):
        manifest = self.ingest(source_surface='pika-mcp')
        self.assertEqual(manifest['source']['provider'], 'pika')
        for key in ('model', 'seed', 'license', 'provider_artifact_id', 'actual_credits'):
            self.assertNotIn(key, manifest['source'])
        original = (self.output / 'manifest.json').read_bytes()
        with self.assertRaises(ValueError):
            self.ingest()
        self.assertEqual((self.output / 'manifest.json').read_bytes(), original)

    def test_invalid_audio_or_metadata_never_leaves_output(self):
        with self.assertRaises(ValueError):
            self.ingest(actual_credits='NaN')
        self.assertFalse(self.output.exists())
        original = self.candidate.read_bytes()
        self.candidate.write_bytes(b'wrong format')
        with self.assertRaises(ValueError):
            self.ingest()
        self.assertEqual(self.candidate.read_bytes(), b'wrong format')
        self.assertFalse(self.output.exists())
        self.candidate.write_bytes(original)
        with patch.object(intake.audio_review, 'compare', side_effect=ValueError('comparison failed')):
            with self.assertRaises(ValueError):
                self.ingest()
        self.assertFalse(self.output.exists())
        self.assertFalse(list(self.root.glob('.ambience-intake-*')))

    def test_exclusive_publication_race_never_replaces_existing_directory(self):
        original = intake.publish
        def collision(stage, output, filenames):
            output.mkdir()
            (output / 'keep').write_text('existing')
            original(stage, output, filenames)
        with patch.object(intake, 'publish', side_effect=collision):
            with self.assertRaises(FileExistsError):
                self.ingest()
        self.assertEqual((self.output / 'keep').read_text(), 'existing')
        self.assertEqual([x.name for x in self.output.iterdir()], ['keep'])
        self.assertFalse(list(self.root.glob('.ambience-intake-*')))


if __name__ == '__main__':
    unittest.main()
