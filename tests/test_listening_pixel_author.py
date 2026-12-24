"""Round-trip a second, tiny scene through the headless authoring workflow."""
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


if __name__ == '__main__':
    unittest.main()
