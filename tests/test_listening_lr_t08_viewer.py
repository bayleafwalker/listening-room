"""Portable disagreement proofs exercise real palette playback on a tiny synthetic rain scene."""
import base64
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
import zlib

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'experiments/lr_t08'), str(ROOT / 'src')]

import author_projects
import authoring
import viewer


def decode(raw, kind):
    return np.frombuffer(zlib.decompress(base64.b64decode(raw)), kind)


class StudyViewer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / 'comparison.html'
        self.row = dict(id='rain', title='Rain </script>', case='q001', track='rain', box=[2, 1, 64, 69],
                        intent='Light rain over the bay', truth='pass', private='Hidden note',
                        picks={'Rules': 'B', 'Vision': 'pass', 'Graph': 'C', 'Jev-style': 'A'})
        (self.root / 'demo.json').write_text(json.dumps([self.row]))
        plate = self.root / 'test.png'
        Image.new('RGB', (120, 80), '#101d29').save(plate)
        original = self.root / 'painting'
        source, engine = authoring.new(original, plate, 'Private title', 'Example')
        brief = dict(schema=authoring.SCHEMA, intent='Rain on the bay', size=[120, 80],
                     tracks=[dict(id='rain', kind='rain', box=self.row['box'])],
                     cue=dict(source=[70, 5, 95, 29], spill=[70, 50, 95, 75]))
        draw, world = authoring.run(source, None, engine, brief).final
        self.scenes = {}
        for label, alpha in zip('ABCD', [.4, .55, .7, .85]):
            draw['layers'][0]['opacity'] = alpha
            parent = self.root / 'rain' / label
            parent.mkdir(parents=True)
            self.scenes[label] = author_projects._save(parent / 'painting', original, dict(source=draw, world=world))

    def test_one_plate_native_motion_and_both_light_branches(self):
        data = viewer._case(self.root, self.row)
        index = decode(data['plate'], np.uint8)
        base = np.asarray(data['palette'], dtype=np.uint8)[index]
        self.assertEqual(list(data['versions']), list('ABCD'))
        for label, version in data['versions'].items():
            scene = self.scenes[label]
            motion = version['motion']
            bank = decode(motion['bank'], np.uint8).reshape(3, -1, 96)
            ids = decode(motion['ids'], '<u4')
            at = decode(motion['address'], '<u4').cumsum()
            rgb = base.copy()
            for tick in range(96):
                rgb[at] = bank[:, ids, tick].T
                native = np.frombuffer(scene.rgba(tick), np.uint8).reshape(-1, 4)
                self.assertEqual(rgb.tobytes(), native[:, :3].tobytes())
            self.assertEqual({c['branch'] for c in version['checks']}, {'quiet', 'active'})
            for check in version['checks']:
                raw = scene.rgba_at(check['ms'], branch=check['branch'])
                self.assertEqual(check['hash'], sha256(raw).hexdigest())

    def test_bound_portable_payload_and_no_overwrite(self):
        self.assertEqual(viewer.export(self.root, self.out), self.out)
        html = self.out.read_text()
        payload = html.split('const cases=', 1)[1].split(", digest='", 1)[0]
        self.assertIn(sha256(payload.encode()).hexdigest(), html)
        self.assertEqual(json.loads(payload)[0]['title'], self.row['title'])
        for text in ('Rain </script>', 'Hidden note', 'Private title', '/*DATA*/null', 'localStorage'):
            self.assertNotIn(text, html)
        self.assertIn("default-src 'none'", html)
        with self.assertRaises(FileExistsError):
            viewer.export(self.root, self.out)
        with self.assertRaises(ValueError):
            viewer.export(self.root, self.root / 'rain/A/painting/viewer.html')

    def test_no_mixed_or_invalid_cases(self):
        for change in (dict(id='../rain'), dict(box=[0, 0, 120, 79]), dict(truth='E'), dict(picks={})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                viewer._case(self.root, dict(self.row, **change))
        altered = self.root / 'rain/B/painting/plate.png'
        Image.new('RGB', (120, 80), 'white').quantize().save(altered)
        with self.assertRaisesRegex(ValueError, 'share a plate'):
            viewer.export(self.root, self.out)
        self.assertFalse(self.out.exists())


if __name__ == '__main__':
    unittest.main()
