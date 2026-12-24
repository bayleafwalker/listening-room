"""Round-trip small fixtures and check the bundled stroke drawings."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/pixel-scene.py'
sys.path.insert(0, str(ROOT / 'src'))
import pixel_scene  # noqa: E402


class AuthorTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.work = self.root / 'new-bay'
        self.plate = self.root / 'bay.png'
        image = Image.new('P', (96, 72))
        image.putpalette([7, 22, 32, 41, 52, 61])
        image.save(self.plate)
        self.args = (self.plate, '--title', 'New bay', '--description', 'A dark bay in winter.')

    def cli(self, command, *args, ok=True):
        result = subprocess.run([sys.executable, SCRIPT, command, self.work, *args],
                                text=True, capture_output=True, timeout=60, cwd=self.root)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout

    def test_shipped_drawings_match_their_compiled_paths(self):
        drawings = sorted((ROOT / 'src/pixel_scenes').glob('*/strokes.json'))
        self.assertIn('kipinakoski', [item.parent.name for item in drawings])
        for drawing in drawings:
            with self.subTest(drawing=drawing):
                subprocess.run([sys.executable, SCRIPT, 'trace', drawing.parent, '--check'],
                               check=True, timeout=60, cwd=self.root)

    def test_round_trip(self):
        self.cli('new', *self.args)
        self.assertEqual(self.plate.read_bytes(), (self.work / 'plate.png').read_bytes())
        scene = pixel_scene.load(self.work)
        check = json.loads(self.cli('check', '--at', '20', '14'))
        self.assertEqual(check['sample']['rgb'], [7, 22, 32])
        self.assertEqual(check['id'], self.work.name)
        self.cli('masks', 'proof')
        for n, (name, mask) in enumerate(scene.masks().items(), 1):
            with Image.open(self.root / 'proof' / f'{n:02d}-{name}.png') as proof:
                self.assertEqual(proof.tobytes(), Image.fromarray(mask).tobytes())
        self.cli('preview', 'sample.png', '--frame', '13')
        with Image.open(self.root / 'sample.png') as frame:
            self.assertEqual(frame.tobytes(), scene.rgba(13))
        self.cli('preview', 'still.png', '--frame', '13', '--no-snow')
        with Image.open(self.root / 'still.png') as still:
            self.assertEqual(still.tobytes(), scene.rgba(13, snow=False))
            self.assertNotEqual(still.tobytes(), scene.rgba(13))
        self.cli('export', 'scene.mp4', '--scale', '2')
        result = subprocess.check_output(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json',
                                          str(self.root / 'scene.mp4')])
        stream, = json.loads(result)['streams']
        self.assertEqual((stream['codec_type'], stream['width'], stream['height']), ('video', 192, 144))
        self.assertEqual(int(stream['nb_frames']), scene.frames)

    def test_invalid_input_and_existing_work_are_safe(self):
        self.cli('new', *self.args, '--title', '', ok=False)
        self.assertFalse(self.work.exists())
        self.cli('new', *self.args)
        self.cli('new', *self.args, ok=False)
        self.cli('preview', 'invalid.png', '--frame', '-1', ok=False)
        self.assertFalse((self.root / 'invalid.png').exists())
        self.cli('preview', self.plate, ok=False)
        self.assertEqual(self.plate.read_bytes(), (self.work / 'plate.png').read_bytes())

    def drawing(self):
        self.cli('new', *self.args)
        manifest = self.work / 'scene.json'
        spec = json.loads(manifest.read_text())
        manifest.unlink()
        spec.update(fps=3, frames=3, layers=[{
            'kind': 'cycle', 'id': 'ribbons', 'cycles': 1,
            'colors': [[255, 255, 255], [0, 0, 0], [0, 0, 0]],
            'strokes': [[[-3, 10, 4, 1], [-1, 12, 6, 1]],
                        [[0, 20, 6, 1], [1, 20, 5, 1], [2, 20, 4, 1]]],
        }])
        return spec

    def test_trace_balances_up_and_down_strokes_and_preserves_the_original(self):
        spec = self.drawing()
        source = self.work / 'strokes.json'
        source.write_text(json.dumps(spec))
        target = self.work / 'scene.json'
        self.cli('trace', target)
        self.cli('trace', '--check')
        self.cli('trace', target, ok=False)
        self.assertEqual(json.loads(source.read_text()), spec)
        scene = pixel_scene.load(self.work)
        self.assertEqual(scene.spec['layers'][0]['path'],
                         [[10, 4], [11, 5], [20, 4], [20, 6], [20, 5], [12, 6]])
        for tick in range(3):
            image = Image.frombytes('RGBA', (scene.width, scene.height), scene.rgba(tick))
            for step in range(3):
                for xy in [(10+step, 4+step), (20, 6-step)]:
                    self.assertEqual(image.getpixel(xy)[0], 255 if step == tick else 0)
        spec['title'] = 'Changed'
        source.write_text(json.dumps(spec))
        self.cli('trace', '--check', ok=False)

    def test_trace_interpolates_width_and_resolves_crossings(self):
        spec = self.drawing()
        spec['layers'][0]['strokes'] = [[[0, 5, 0, 1], [2, 6, 2, 3]],
                                        [[2, 6, 1, 1], [3, 6, 2, 1]]]
        (self.work / 'strokes.json').write_text(json.dumps(spec))
        target = self.work / 'scene.json'
        self.cli('trace', target)
        # Row widths 1, 2, 3. Two pixels re-traced in the second stroke
        # take its later phases and each appears only once.
        path = pixel_scene.load(self.work).spec['layers'][0]['path']
        self.assertEqual(path, [[5, 0], [5, 1], [5, 2], [6, 2], [6, 1], [7, 2]])

    def test_trace_rejects_bad_points_and_duplicate_keys_without_writing(self):
        spec = self.drawing()
        source = self.work / 'strokes.json'
        target = self.work / 'scene.json'
        source.write_text('{"id":"other",' + json.dumps(spec)[1:])
        self.cli('trace', target, ok=False)
        for points in [
                [[0, 1, 1, 1], [1, 1, 1, 1]], [[0, 2, 2, 1], [1, 2, 3, 1], [2, 2, 1, 1]],
                [[1, 1, 1, 1], [0, 1, 2, 1]], [[0, 1, 1, 1], [1, 1, 72, 1]],
                [[0, 95, 1, 2], [1, 2, 2, 1]], [[0, 1, 1, True], [1, 1, 2, 1]],
                [[0, 1, 1, 0], [1, 1, 2, 1]]]:
            with self.subTest(points=points):
                spec['layers'][0]['strokes'] = [points]
                source.write_text(json.dumps(spec))
                self.cli('trace', target, ok=False)
                self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
