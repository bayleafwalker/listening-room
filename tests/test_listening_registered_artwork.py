"""Registered alternative art. Use real pack readers, branch clocks and composite pixels."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image, ImageChops

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))
import pixel_corrections as reviews
import pixel_documents as documents
import pixel_scene
import pixel_trace
import scene_artwork as art

FIRE = SRC / 'pixel_scenes/kipinakoski'
ICE = SRC / 'pixel_scenes/talvisatama'


class RegisteredArt(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def test_coverage_and_no_motion_leak(self):
        engine = pixel_scene.load(art.build(FIRE, self.root/'my-ash'))
        base = pixel_scene.load(FIRE)
        self.assertNotEqual(reviews._plate(base), reviews._plate(engine))
        self.assertEqual(engine.rgba(327), base.rgba(327))
        for t in (0, 690000, 810000, 937000, 960000):
            self.assertEqual(engine.rgba_at(t), base.rgba_at(t))
        cover = np.zeros(engine.indices.shape, bool)
        cover.ravel()[engine.artwork.at] = True
        for layer in engine.spec['layers'][9:]:
            self.assertTrue(cover[engine.mask(layer)].all(), layer['id'])
        for t in (690000, 810000, 810043, 810000-960000):
            frame = np.frombuffer(engine.rgba_at(t, branch='unattended'), '<u4')
            unpainted = np.frombuffer(base.rgba_at(t, branch='unattended'), '<u4')
            np.testing.assert_array_equal(frame[~cover.ravel()], unpainted[~cover.ravel()])
            np.testing.assert_array_equal(frame[engine.artwork.at], engine.artwork.ink)
        trace = pixel_trace.explain(engine, 1280, 543, 810000, branch='unattended')
        self.assertEqual(trace['steps'][-1]['kind'], 'artwork')
        self.assertEqual(trace['steps'][-1]['status'], 'active')

    def test_ice_occludes_water_below_foreground(self):
        engine = pixel_scene.load(art.build(ICE, self.root/'my-ice'))
        base = pixel_scene.load(ICE)
        self.assertEqual(base.rgba_at(138000), engine.rgba_at(138000))
        visible = engine.artwork.at
        self.assertGreater(len(visible), 10000)
        self.assertNotIn(458+630*1720, visible)
        raw = np.frombuffer(engine.rgba_at(138000, season=.1, snow=False), '<u4')
        np.testing.assert_array_equal(raw[visible], engine.artwork.ink)
        snow = np.frombuffer(engine.rgba_at(138000, season=.1), '<u4')
        self.assertTrue((snow[visible] != raw[visible]).any())
        original = np.frombuffer(base.rgba_at(138000, season=.1, snow=False), '<u4')
        self.assertTrue(np.isin(np.flatnonzero(raw != original), visible).all())
        trace = pixel_trace.explain(engine, 600, 555, 138000, season=.1)
        ops = [r['op'] for r in trace['steps']]
        self.assertLess(ops.index('occlude'), ops.index('snow'))

    def test_reject_shift_missing_coverage_and_links(self):
        pack = art.build(FIRE, self.root/'my-test')
        file = pack / art.NAME
        raw = file.read_bytes()
        for change in ('shift', 'hole'):
            data = json.loads(raw)
            if change == 'shift':
                data['origin'][0] += 1
            else:
                data['rows'][301] = '00'*data['size'][0]
            file.write_bytes(json.dumps(data, separators=(',', ':')).encode()+b'\n')
            with self.assertRaisesRegex(ValueError, 'registration'):
                pixel_scene.load(pack)
        file.write_bytes(raw)
        (pack/'plate.png').write_bytes((ICE/'plate.png').read_bytes())
        with self.assertRaises(ValueError):
            pixel_scene.load(pack)
        (pack/'plate.png').write_bytes((FIRE/'plate.png').read_bytes())
        file.rename(pack/'other')
        file.symlink_to(pack/'other')
        with self.assertRaisesRegex(ValueError, 'Linked'):
            pixel_scene.load(pack)

    def test_one_pixel_translation_of_same_plate(self):
        pack = art.build(ICE, self.root/'translated')
        with Image.open(pack/'plate.png') as plate:
            shifted = ImageChops.offset(plate, 1, 0)
        shifted.save(pack/'plate.png')
        with self.assertRaisesRegex(ValueError, 'shifted plate'):
            pixel_scene.load(pack)

    def test_copy_and_edited_preview(self):
        pack = art.build(FIRE, self.root/'my-ash')
        source, engine = documents.open_scene(pack)
        new = documents.export_copy(pack, source, 'Ash study', self.root)
        self.assertEqual(art.source(pack), art.source(new))
        copy = pixel_scene.load(new)
        self.assertEqual(copy.rgba_at(810000, branch='unattended'),
                         engine.rgba_at(810000, branch='unattended'))
        with self.assertRaises(ValueError):
            documents.export_copy(pack, source, 'Detached', self.root, world=None)
        spec = json.loads((pack/'scene.json').read_bytes())
        next(l for l in spec['layers'] if l['id'] == 'hot-core')['path'][0] = [1, 1]
        with self.assertRaisesRegex(ValueError, 'cover'):
            pixel_scene.Scene(spec, engine.indices, engine.palette, previous=engine)

    def test_switch_failure_and_rollback(self):
        store = self.root/'store'
        before = art.install(ICE, store)
        pack = art.build(ICE, self.root/'my-ice')
        with patch.object(art.os, 'replace', side_effect=OSError('interrupted')):
            with self.assertRaises(OSError):
                art.install(pack, store)
        self.assertEqual(art.current(store), before)
        new = art.install(pack, store)
        (pack/art.NAME).write_bytes(b'{}')
        with self.assertRaises(ValueError):
            art.install(pack, store)
        self.assertEqual(art.current(store), new)
        self.assertEqual(art.rollback(store), before)
        self.assertEqual(art.current(store), before)
        (new/art.NAME).unlink()
        with self.assertRaises(ValueError):
            art.rollback(store)
        self.assertEqual(art.current(store), before)
        (store/'selection.json').write_text('{"active": [], "previous": null}')
        with self.assertRaises(ValueError):
            art.current(store)


if __name__ == '__main__':
    unittest.main()
