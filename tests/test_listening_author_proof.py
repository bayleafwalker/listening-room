"""Portable replay uses real rendered colour classes with no author or reviewer notes."""
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zlib

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import author_projects as projects
import author_proof as proof
import authoring
import pixel_scene


def unpack(data):
    return zlib.decompress(base64.b64decode(data))


class BrowserProof(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.root = self.folder / 'example'
        self.out = self.folder / 'proof.html'
        plate = self.folder / 'test.png'
        Image.new('RGB', (88, 52), (20, 45, 80)).save(plate)
        tracks = [dict(id='rain', kind='rain', box=[0, 0, 47, 31]),
                  dict(id='pool', kind='ripple', box=[0, 30, 47, 51])]
        brief = dict(schema=authoring.SCHEMA, intent='Private instructions', size=[88, 52],
                     tracks=tracks, cue=dict(source=[60, 2, 79, 14], spill=[60, 28, 79, 46]))
        src = authoring.save_brief(self.folder/'brief.json', brief)
        projects.create(self.root, plate, src, title='Still </script> A')
        projects.build(self.root, 'try')

    def test_exact_native_cycles_ripples_and_overlapping_addresses(self):
        data = proof._build(self.root, 'try')
        self.assertEqual(len(data['motions']), 1)
        self.assertEqual(set(data['choices']), {'first', 'final'})
        item = data['motions'][0]
        scene = pixel_scene.load(self.root/'runs/try/final/painting')
        bank = np.frombuffer(unpack(item['bank']), np.uint8).reshape(3, -1, 96)
        ids = np.frombuffer(unpack(item['ids']), '<u4')
        addresses = np.frombuffer(unpack(item['address']), '<u4').cumsum()
        decoded = scene.base.copy().view(np.uint8).reshape(-1, 4)
        for t in range(96):
            decoded[addresses, :3] = bank[:, ids, t].T
            self.assertEqual(decoded.tobytes(), scene.rgba(t))
        self.assertEqual(len(data['choices']['final']['effects']), 2)
        self.assertTrue(data['choices']['final']['checks'])

    def test_escape_title_keep_notes_private_and_never_overwrite(self):
        projects.decide(self.root, 'try', 'rejected', note='Private opinion')
        self.assertEqual(proof.export(self.root, 'try', self.out), self.out)
        html = self.out.read_text()
        self.assertNotIn('Private opinion', html)
        self.assertNotIn('Private instructions', html)
        self.assertNotIn('Still </script>', html)
        self.assertNotIn('/*DATA*/null', html)
        self.assertIn("default-src 'none'", html)
        with self.assertRaises(FileExistsError):
            proof.export(self.root, 'try', self.out)
        with self.assertRaises(ValueError):
            proof.export(self.root, 'try', self.root/'view.html')

    def test_changed_run_cannot_be_exported(self):
        path = self.root/'runs/try/first/painting/scene.json'
        scene = json.loads(path.read_text())
        scene['title'] = 'Changed'
        path.write_text(json.dumps(scene))
        with self.assertRaises(ValueError):
            proof.export(self.root, 'try', self.out)
        self.assertFalse(self.out.exists())


if __name__ == '__main__':
    unittest.main()
