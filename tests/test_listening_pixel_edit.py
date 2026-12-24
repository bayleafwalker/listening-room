"""Snapshot history, layer operations and geometry edits in the scene editor."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_tree  # noqa: E402
source_tree.use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')
import pixel_catalogue
import pixel_documents
import pixel_edit
import pixel_scene


class DocumentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.harbour, cls.winter = pixel_documents.open_scene(pixel_catalogue.ROOT / 'talvisatama')
        cls.falls, cls.summer = pixel_documents.open_scene(pixel_catalogue.ROOT / 'kipinakoski')

    def tiny(self, frames=8):
        layer = dict(kind='cycle', id='raw', colors=[[0, 0, 0], [255, 255, 255]],
                     cycles=1, path=[[0, 0], [1, 0], [1, 1], [0, 1]])
        return pixel_edit.Document(dict(self.harbour, frames=frames, size=[2, 2],
                                        signals={}, layers=[layer]))

    def test_grouped_edits_restore_source_layer_and_selection(self):
        original = deepcopy(self.harbour)
        doc = pixel_edit.Document(self.harbour)
        selection = ('area', 0, 2)
        doc.select('beacon-lens', selection)
        doc.hidden.add('water')
        self.assertFalse(doc.dirty)
        with mock.patch('pixel_edit.time.monotonic', return_value=1) as clock:
            doc.set_layer(dict(doc.layer, strength=.1), selection, group='strength')
            first = doc.source
            clock.return_value += .2
            doc.set_layer(dict(doc.layer, strength=.2), selection, group='strength')
            clock.return_value += 1
            doc.set_layer(dict(doc.layer, strength=.3), selection, group='strength')
            doc.set_signal('beacon', dict(cycles=1, keys=[[0, 1], [1, 1]]), group='signal')
        final = doc.source
        self.assertTrue(doc.dirty)
        self.assertEqual(len(doc.undo_stack), 3)
        self.assertEqual(first['layers'][doc.index]['strength'], .1)
        doc.select('water')
        doc.undo()
        self.assertEqual((doc.active, doc.selection), ('beacon-lens', selection))
        self.assertEqual(doc.layer['strength'], .3)
        self.assertEqual(doc.source['signals'], original['signals'])
        doc.undo()
        self.assertEqual(doc.layer['strength'], .2)
        doc.undo()
        self.assertFalse(doc.dirty)
        self.assertIs(doc.source, doc.base)
        self.assertEqual(doc.base, original)
        for _ in range(3):
            doc.redo()
        self.assertIs(doc.source, final)
        self.assertEqual(doc.hidden, {'water'})
        doc.undo()
        doc.rename('lens')
        doc.redo()
        self.assertEqual(doc.active, 'lens')

    def test_duplicate_reorder_and_delete_without_changing_original(self):
        doc = pixel_edit.Document(self.harbour)
        doc.move(-1)
        self.assertFalse(doc.undo_stack)
        doc.duplicate()
        copied = doc.active
        self.assertNotEqual(copied, 'water')
        self.assertEqual(doc.index, 1)
        doc.select(copied, ('area', 0, 1))
        doc.move(-1)
        self.assertEqual(doc.index, 0)
        self.assertEqual(doc.selection, ('area', 0, 1))
        before = deepcopy(doc.source)
        snapshot = doc.source
        doc.delete_point()
        self.assertEqual(snapshot, before)
        self.assertEqual(doc.source['layers'][1], before['layers'][1])
        self.assertEqual(len(doc.layer['area'][0]), len(before['layers'][0]['area'][0])-1)
        doc.hidden.add(copied)
        doc.delete()
        self.assertEqual(doc.active, 'water')
        self.assertFalse(doc.hidden)
        self.assertFalse(doc.dirty)
        doc.undo()
        self.assertEqual(doc.active, copied)

    def test_add_each_layer_to_each_bundled_scene_and_render(self):
        for source, engine in [(self.harbour, self.winter), (self.falls, self.summer)]:
            with self.subTest(scene=source['id']):
                original = deepcopy(source)
                doc = pixel_edit.Document(source)
                for kind in pixel_edit.KINDS:
                    doc.add(kind)
                    self.assertEqual(doc.layer['kind'], kind)
                    self.assertEqual(doc.index, len(doc.source['layers']) - 1)
                spec = pixel_documents.compile_spec(doc.source)
                pixel_catalogue.validate(spec, source['id'])
                edited = pixel_scene.Scene(spec, engine.indices, engine.palette, previous=engine)
                self.assertTrue(edited.rgba(0) != engine.rgba(0))
                self.assertTrue(edited.rgba(0) == edited.rgba(edited.frames))
                self.assertEqual(source, original)
                for _ in pixel_edit.KINDS:
                    doc.undo()
                self.assertFalse(doc.dirty)

    def test_smallest_plate_accepts_all_layers_at_corners(self):
        for center in [(0, 0), (1, 0), (1, 1), (0, 1)]:
            with self.subTest(center=center):
                doc = self.tiny()
                for kind in pixel_edit.KINDS:
                    doc.add(kind, center)
                spec = pixel_documents.compile_spec(doc.source)
                pixel_catalogue.validate(spec, spec['id'])
                engine = pixel_scene.Scene(spec, np.zeros((2, 2), dtype=np.uint8), self.winter.palette)
                for layer in spec['layers']:
                    self.assertTrue(engine.mask(layer)[center[1], center[0]])
                self.assertEqual(len(engine.rgba(7)), 16)

    def test_short_loops_and_layer_count_limits(self):
        doc = self.tiny(frames=2)
        with self.assertRaises(ValueError):
            doc.delete()
        with self.assertRaises(ValueError):
            doc.add('snow')
        self.assertFalse(doc.dirty)
        for kind in ('cycle', 'light', 'ripple'):
            doc.add(kind)
        while len(doc.source['layers']) < 32:
            doc.duplicate()
        with self.assertRaises(ValueError):
            doc.add('cycle')
        with self.assertRaises(ValueError):
            doc.duplicate()
        pixel_documents.compile_spec(doc.source)

    def test_remove_stroke_point_then_whole_stroke(self):
        doc = pixel_edit.Document(self.falls)
        doc.select('main-fall', ('strokes', 0, 1))
        old = deepcopy(doc.layer['strokes'])
        doc.delete_point()
        self.assertEqual(doc.layer['strokes'][0], old[0][:1] + old[0][2:])
        self.assertIsNone(doc.selection)
        doc.select('main-fall', ('strokes', 0, 0))
        doc.delete_point(whole=True)
        self.assertEqual(doc.layer['strokes'], old[1:])
        pixel_documents.compile_spec(doc.source)
        doc.undo()
        doc.undo()
        self.assertEqual(doc.layer['strokes'], old)
        self.assertEqual(doc.selection, ('strokes', 0, 1))

    def test_raw_path_keeps_order_and_at_least_two_distinct_pixels(self):
        doc = self.tiny()
        for _ in range(2):
            doc.select('raw', ('path', 0, 1))
            doc.delete_point()
        self.assertEqual(doc.layer['path'], [[0, 0], [0, 1]])
        doc.select('raw', ('path', 0, 1))
        with self.assertRaises(ValueError):
            doc.delete_point()
        self.assertEqual(pixel_documents.compile_spec(doc.source), doc.source)
        self.assertEqual(len(doc.base['layers'][0]['path']), 4)

    def test_exclusion_and_optional_snow_area_can_be_removed(self):
        doc = pixel_edit.Document(self.harbour)
        original = self.winter.mask(doc.layer)
        doc.select('water', ('exclude', 0, 0))
        doc.delete_point(whole=True)
        self.assertNotIn('exclude', doc.layer)
        self.assertGreater(self.winter.mask(doc.layer).sum(), original.sum())
        doc.select('water', ('area', 0, 0))
        doc.delete_point(whole=True)
        doc.select('water', ('area', 0, 0))
        with self.assertRaises(ValueError):
            doc.delete_point(whole=True)
        doc.select('near')
        doc.set_layer(dict(doc.layer, area=[[[0, 0], [1, 0], [0, 1]]]), ('area', 0, 0))
        self.assertFalse(self.winter.mask(doc.layer).all())
        doc.delete_point()
        self.assertTrue(self.winter.mask(doc.layer).all())

    def test_unique_layer_names_follow_manifest_rules(self):
        doc = pixel_edit.Document(self.harbour)
        for name in ('', 'Upper', 'a b', '-x', 'x-', 'a--b', 'x'*65, 'sunset'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                doc.rename(name)
        doc.rename(doc.active)
        self.assertFalse(doc.undo_stack)
        doc.hidden.add(doc.active)
        doc.rename('pool-1')
        self.assertEqual(doc.active, 'pool-1')
        self.assertEqual(doc.hidden, {'pool-1'})
        doc.rename('x'*57 + '-abc')
        doc.duplicate()
        pixel_documents.compile_spec(doc.source)

    def test_numeric_fields_preserve_stroke_direction_and_plate_edges(self):
        ribbon = [[0, 0, 2, 1], [1, 3, 5, 4], [2, 7, 9, 1]]
        for nodes in (ribbon, ribbon[::-1]):
            self.assertEqual(pixel_edit.stroke_bounds(nodes, 1, 8, 10), ((1, 5), (3, 8), (1, 8)))
        self.assertEqual(pixel_edit.stroke_bounds(ribbon, 0, 8, 10)[2], (1, 2))
        self.assertEqual(pixel_edit.stroke_bounds(ribbon, 2, 8, 10)[2], (1, 1))

    def test_share_a_light_curve_then_give_the_water_its_own(self):
        doc = pixel_edit.Document(self.harbour)
        doc.link_signal('beacon')
        shared = doc.source
        self.assertIn('dim', doc.layer)
        doc.link_signal(None, independent=True)
        key = doc.layer['signal']
        self.assertNotEqual(key, 'beacon')
        doc.set_signal(key, dict(doc.source['signals'][key], cycles=3))
        self.assertEqual(doc.source['signals']['beacon']['cycles'], 4)
        pixel_documents.compile_spec(doc.source)
        doc.undo()
        doc.undo()
        self.assertIs(shared, doc.source)
        doc.link_signal(None)
        self.assertFalse(doc.dirty)
        doc.select('beacon-lens')
        with self.assertRaises(ValueError):
            doc.link_signal(None)


if __name__ == '__main__':
    unittest.main()
