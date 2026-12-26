import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import numpy as np
import soundfile as sf

from src.audio_review import compare, main, measure


class AudioReviewTests(unittest.TestCase):
    def test_gain_and_stereo_seam_measurements(self):
        rate = 24000
        tone = 0.2 * np.sin(2 * np.pi * 440 * np.arange(rate * 4) / rate)
        stereo = np.column_stack((tone, tone))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            reference, quiet, defective = [root / name for name in ("reference.wav", "quiet.wav", "defective.wav")]
            sf.write(reference, stereo, rate, subtype="FLOAT")
            sf.write(quiet, stereo * 0.5, rate, subtype="FLOAT")
            stereo[:, 1] += np.linspace(0, 0.4, len(tone))
            sf.write(defective, stereo, rate, subtype="FLOAT")
            report = compare(reference, [quiet, defective])
            self.assertEqual(report["reference"]["duration_seconds"], 4)
            self.assertAlmostEqual(report["candidates"][0]["difference_from_reference"]["integrated_lufs"], -6.02, delta=0.15)
            self.assertAlmostEqual(report["candidates"][0]["difference_from_reference"]["rms_dbfs"], -6.02, delta=0.01)
            seams = report["candidates"][1]["artifact"]["channel_metrics"]
            self.assertLess(seams[0]["seam_curvature_over_interior_rms"], 2)
            self.assertGreater(seams[1]["seam_curvature_over_interior_rms"], 100)
            self.assertGreater(seams[1]["seam_step_over_interior_rms"], 15)
            self.assertEqual(report["listening_review"], "pending")

    def test_raw_mp3_measurement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wav, mp3 = root / "fixture.wav", root / "candidate.mp3"
            sf.write(wav, np.random.default_rng(41).normal(0, .05, 48000), 24000)
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(wav), "-c:a", "libmp3lame", str(mp3)], check=True)
            result = measure(mp3)
            self.assertAlmostEqual(result["duration_seconds"], 2, delta=.1)
            self.assertIsNotNone(result["integrated_lufs"])

    def test_invalid_multichannel_is_rejected_without_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bad = root / "surround.wav"
            sf.write(bad, np.zeros((2400, 3)), 24000)
            output = root / "report.json"
            with self.assertRaises(ValueError):
                main([str(bad), str(bad), "--out", str(output)])
            self.assertFalse(output.exists())

    def test_short_silence_and_no_output_replacement(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            silence = root / "silence.wav"
            sf.write(silence, np.zeros(2400), 24000)
            measured = measure(silence)
            self.assertIsNone(measured["integrated_lufs"])
            self.assertIsNone(measured["rms_dbfs"])
            self.assertIsNone(measured["channel_metrics"][0]["seam_step_over_interior_rms"])
            output = root / "report.json"
            self.assertEqual(main([str(silence), str(silence), "--out", str(output)]), 0)
            self.assertEqual(json.loads(output.read_text())["schema_version"], 1)
            with self.assertRaises(SystemExit):
                main([str(silence), str(silence), "--out", str(output)])


if __name__ == "__main__":
    unittest.main()
