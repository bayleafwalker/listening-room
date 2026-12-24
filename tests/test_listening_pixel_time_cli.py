"""Verify that the CLI examines and captures the same histories as the player."""
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/pixel-scene.py'
HARBOUR = ROOT / 'src/pixel_scenes/talvisatama'
FALLS = ROOT / 'src/pixel_scenes/kipinakoski'
sys.path.insert(0, str(ROOT / 'src'))
import pixel_scene  # noqa: E402


class SceneTimeCLI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)

    def cli(self, *args, ok=True):
        run = subprocess.run([sys.executable, SCRIPT, *args], cwd=self.work, text=True,
                             capture_output=True, timeout=60)
        self.assertEqual(run.returncode, 0 if ok else 2, run.stderr)
        self.assertNotIn('Traceback', run.stderr)
        return run.stdout if ok else run.stderr

    def test_check_and_state_explain_the_selected_world(self):
        scene = pixel_scene.load(HARBOUR)
        check = json.loads(self.cli('check', HARBOUR))
        summary = check['world']
        self.assertEqual(summary['duration_ms'], scene.world.duration_ms)
        self.assertEqual(summary['branches'], scene.world.branches)
        self.assertEqual(summary['markers'], {str(t): label for t, label in scene.world.markers.items()})
        start = json.loads(self.cli('state', HARBOUR))
        self.assertEqual(start['state'], scene.world.at(0).as_dict())
        data = json.loads(self.cli('state', HARBOUR, '--time-ms', '690000', '--branch', 'cancelled',
                                   '--season', '1', '--weather', '0', '--daylight', '0.2'))
        expected = scene.world.at(690000, branch='cancelled', season=1, weather=0, daylight=.2)
        self.assertEqual(data, {'id': 'talvisatama', **summary, 'state': expected.as_dict()})

    def test_both_paintings_render_the_requested_history_and_keep_the_original_loop(self):
        for folder, elapsed, branch in [(HARBOUR, 138000, 'crossing'), (FALLS, 690000, 'unattended')]:
            with self.subTest(scene=folder.name):
                scene = pixel_scene.load(folder)
                path = self.work / (folder.name + '.png')
                self.cli('preview', folder, path, '--time-ms', str(elapsed), '--branch', branch,
                         '--daylight', '0.25', '--season', '0.75', '--weather', '0.5', '--no-snow')
                expected = scene.rgba_at(elapsed, branch=branch, daylight=.25, season=.75, weather=.5, snow=False)
                with Image.open(path) as output:
                    self.assertTrue(output.tobytes() == expected)
                self.cli('preview', folder, path, '--time-ms', str(elapsed+1000), ok=False)
                with Image.open(path) as output:
                    self.assertTrue(output.tobytes() == expected)
                loop = self.work / (folder.name + '-loop.png')
                self.cli('preview', folder, loop, '--frame', '18')
                with Image.open(loop) as output:
                    self.assertTrue(output.tobytes() == scene.rgba(18))

    def test_export_is_silent_and_stops_after_the_request_even_over_the_wrap(self):
        self.cli('export', FALLS, 'clip.mp4', '--time-ms', '959900', '--duration-ms', '200',
                 '--branch', 'tended', '--weather', '0.4')
        info = subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json',
                                        self.work / 'clip.mp4'])
        stream, = json.loads(info)['streams']
        self.assertEqual((stream['codec_type'], stream['avg_frame_rate'], int(stream['nb_frames'])),
                         ('video', '24/1', 5))

    def test_export_samples_consecutive_ticks_without_rounding_drift(self):
        samples = runpy.run_path(str(SCRIPT))['samples']
        scene = SimpleNamespace(fps=24, rgba_at=lambda t, **kwargs: (t, kwargs))
        for start in [0, 41, 959900]:
            args = SimpleNamespace(time_ms=start, duration_ms=24000, no_snow=True)
            frames = list(samples(scene, args, {'branch': 'crossing'}))
            self.assertEqual(frames[0], (start, {'branch': 'crossing', 'snow': False}))
            tick = start * scene.fps // 1000
            self.assertEqual([t * scene.fps // 1000 for t, _ in frames], list(range(tick, tick + 576)))
            for i, (t, _) in enumerate(frames):
                self.assertLess(abs(t - start - i * 1000 / scene.fps), 1)

    def test_missing_world_and_ambiguous_or_invalid_requests_do_not_write(self):
        plain = self.work / 'talvisatama'
        plain.mkdir()
        for name in ('plate.png', 'scene.json'):
            shutil.copyfile(HARBOUR / name, plain / name)
        self.assertNotIn('world', json.loads(self.cli('check', plain)))
        self.assertIn('no world', self.cli('state', plain, ok=False))
        for options in [('--frame', '4', '--time-ms', '100'), ('--branch', 'crossing'),
                        ('--time-ms', '-1'), ('--time-ms', '0', '--branch', 'unknown'),
                        ('--time-ms', '0', '--weather', 'nan'), ('--time-ms', '0', '--season', '1.1')]:
            with self.subTest(options=options):
                self.cli('preview', HARBOUR, 'bad.png', *options, ok=False)
        for options in [('--duration-ms', '2'), ('--time-ms', '0'), ('--time-ms', '0', '--duration-ms', '0'),
                        ('--time-ms', '0', '--duration-ms', '960001')]:
            with self.subTest(options=options):
                self.cli('export', HARBOUR, 'bad.mp4', *options, ok=False)
        self.assertEqual(list(self.work.iterdir()), [plain])


if __name__ == '__main__':
    unittest.main()
