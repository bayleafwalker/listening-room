"""Cross-feature checks through the public CLI and native renderer."""
from hashlib import sha256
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
import author_projects
import pixel_scene


class RegisteredRoom(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def cli(self, *args, ok=True):
        result = subprocess.run([sys.executable, SCRIPT, *args], cwd=self.work, text=True,
                                capture_output=True, timeout=60)
        self.assertNotIn('Traceback', result.stderr)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout.strip()

    def test_artwork_rollback_does_not_change_room_or_restore_access(self):
        original = ROOT / 'src/pixel_scenes/talvisatama'
        variant = self.work / 'winter'
        self.cli('artwork', 'build', original, variant)
        store = self.work / 'store'
        self.cli('artwork', 'install', original, store)
        self.cli('artwork', 'install', variant, store)
        pack = Path(self.cli('artwork', 'current', store))
        self.assertTrue((pack / 'artwork.json').is_file())
        db, grant, cache = (self.work / name for name in ('room.db', 'grant', 'snapshot'))
        self.cli('room', 'init', db, pack, '--origin-ms', '1000')
        room = ('room', 'grant', db, pack, 'crossing', grant)
        self.cli(*room, '--ttl-ms', '120000')
        change = self.work / 'weather.json'
        change.write_text(json.dumps(dict(op='sample', axis='season', at_ms=0, until_ms=200000, value=0)))
        write = ('room', 'append', db, pack, 'crossing', grant, change)
        self.cli(*write, '--expected', '0', '--key', 'winter')
        self.cli('room', 'sync', db, pack, 'crossing', cache)
        self.cli('room', 'revoke', db, pack, 'crossing', grant)
        sample = ('room', 'sample', cache, pack, '--utc-ms', '139000')
        proof = self.work / 'proof.png'
        first = json.loads(self.cli(*sample, '--png', proof))
        expected = pixel_scene.load(variant).rgba_at(138000, branch='crossing', season=0)
        self.assertNotEqual(expected, pixel_scene.load(original).rgba_at(138000, branch='crossing', season=0))
        self.assertEqual(first['frame_sha256'], sha256(expected).hexdigest())
        with Image.open(proof) as image:
            self.assertTrue(image.convert('RGBA').tobytes() == expected)
        self.cli('artwork', 'rollback', store)
        previous = Path(self.cli('artwork', 'current', store))
        self.assertFalse((previous / 'artwork.json').exists())
        self.cli('room', 'sample', cache, previous, '--utc-ms', '139000', ok=False)
        self.assertEqual(json.loads(self.cli(*sample)), first)
        self.cli(*write, '--expected', '1', '--key', 'stale', ok=False)

    def test_project_keeps_registered_backing(self):
        variant = self.work / 'cold'
        self.cli('artwork', 'build', ROOT / 'src/pixel_scenes/kipinakoski', variant)
        scene = pixel_scene.load(variant)
        brief = self.work / 'brief.json'
        brief.write_text(json.dumps(dict(schema='listening-room.author/v1', intent='Keep the falls',
                                         size=[scene.width, scene.height],
                                         tracks=[dict(id='fall', kind='flow', box=[10, 10, 52, 92])])))
        project = self.work / 'project'
        author_projects.create(project, variant, brief)
        reopened = pixel_scene.load(project / 'painting')
        self.assertEqual((variant / 'artwork.json').read_bytes(),
                         (project / 'painting/artwork.json').read_bytes())
        self.assertTrue(reopened.rgba_at(690000, branch='unattended') ==
                        scene.rgba_at(690000, branch='unattended'))


if __name__ == '__main__':
    unittest.main()
