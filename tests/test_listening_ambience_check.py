"""Known-good and deliberately broken stereo signals for the catalogue check."""
from pathlib import Path
import sys
import unittest

import numpy as np


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from ambience_check import failures, texture


class AmbienceCheckTests(unittest.TestCase):
    def setUp(self):
        self.rate = 24000
        # Identical energy in every 10 ms block makes the expected contrast exact.
        self.x = np.tile([.01, -.01], self.rate)[:, None].repeat(2, axis=1)

    def test_constant_level_and_mono_cancellation(self):
        clean = texture(self.x, self.rate)
        self.assertAlmostEqual(clean['burst_db'], 0)
        self.assertAlmostEqual(clean['mono_change_db'], 0)
        self.x[:, 1] *= -1
        self.assertLess(texture(self.x, self.rate)['mono_change_db'], -40)

    def test_one_ear_burst_straddling_join(self):
        hop = self.rate // 100
        self.x[:hop, 1] *= 10
        self.x[-hop:, 1] *= 10
        result = texture(self.x, self.rate)
        self.assertAlmostEqual(result['burst_db'], 20, places=5)
        self.assertAlmostEqual(result['burst_seconds'], 1.99)

    def test_true_peak_and_failed_channel_are_independent_of_sample_peak(self):
        channel = dict(rms_dbfs=-30, seam_step_over_interior_rms=.1, seam_curvature_over_interior_rms=.1)
        report = dict(texture(self.x, self.rate), true_peak_dbtp=-3, channel_metrics=[channel, channel.copy()])
        self.assertEqual(failures(report), [])
        report['true_peak_dbtp'] = 1.5
        report['ac_rms_dbfs'][1] = None
        self.assertCountEqual(failures(report), ['signal', 'headroom'])
        report['channel_metrics'][0]['seam_step_over_interior_rms'] = 10
        self.assertIn('seam', failures(report))

    def test_nonzero_dc_is_not_an_audible_channel(self):
        self.x[:, 0] = .125
        self.assertIsNone(texture(self.x, self.rate)['ac_rms_dbfs'][0])

    def test_peak_occupancy(self):
        self.x[:960, 0] = .65
        self.assertAlmostEqual(texture(self.x, self.rate)['near_ceiling_ppm'], 10000)


if __name__ == '__main__':
    unittest.main()
