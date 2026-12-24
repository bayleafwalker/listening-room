"""Canvas transforms and edits, without a display or an active player."""
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_tree  # noqa: E402
source_tree.use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')
import pixel_catalogue
from next_pixel_canvas import Canvas


class CanvasTest(unittest.TestCase):
    def setUp(self):
        canvas = self.canvas = Canvas.__new__(Canvas)
        canvas.on_edit = mock.Mock()
        canvas.on_zoom, canvas.on_select = mock.Mock(), mock.Mock()
        canvas.queue_draw = canvas.grab_focus = canvas._cursor = mock.Mock()
        canvas._size = (900, 500)
        canvas.texture = canvas._moving = canvas._panning = canvas.layer = None
        canvas.width_px = canvas.height_px = 0
        canvas.drag, canvas.middle = object(), object()
        canvas.tool, canvas.guides = 'edit', True
        canvas.set_frame(mock.Mock(get_width=lambda: 1720, get_height=lambda: 720))

    def test_letterbox_zoom_pan_and_reset(self):
        c = self.canvas
        self.assertAlmostEqual(c.scale, 900/1720)
        self.assertIsNone(c._pixel(140, 11))
        self.assertEqual(c.center_pixel(), (860, 360))
        xy = (795, 279)
        anchor = c.to_screen(*xy)
        c.zoom_by(4, anchor)
        self.assertEqual(c._pixel(*anchor), xy)
        c._begin(c.middle, *anchor)
        c._end(c.middle, 48, 37)
        self.assertEqual(c._pixel(anchor[0]+48, anchor[1]+37), xy)
        c.on_edit.assert_not_called()
        c.fit()
        self.assertEqual(c.to_screen(*xy), anchor)
        for corner in [(0, 0), (1719, 0), (0, 719), (1719, 719)]:
            self.assertEqual(c._pixel(*c.to_screen(*corner)), corner)

    def test_editing_the_harbour_keeps_the_source_intact(self):
        c = self.canvas
        src = pixel_catalogue.read(pixel_catalogue.ROOT / 'talvisatama')
        layer = next(layer for layer in src['layers'] if layer['id'] == 'water')
        c.set_layer(layer)
        x, y = layer['area'][0][0]
        c._begin(c.drag, *c.to_screen(x, y))
        c._drag(c.drag, 5*c.scale, 9*c.scale)
        c._end(c.drag, 10*c.scale, 12*c.scale)
        interim, final = [call.args for call in c.on_edit.call_args_list]
        self.assertEqual(interim[0]['area'][0][0], [x+5, y+9])
        self.assertEqual(interim[1:], (('area', 0, 0), False))
        self.assertEqual(final[0]['area'][0][0], [x+10, y+12])
        self.assertEqual(final[1:], (('area', 0, 0), True))
        self.assertEqual(layer['area'][0][0], [x, y])
        c._begin(c.drag, *c.to_screen(x+10, y+12))
        c._drag(c.drag, 4, 6)
        c.cancel()
        self.assertEqual(c.on_edit.call_args.args, final)

    def test_stroke_motion_preserves_step_width_and_monotonicity_in_both_directions(self):
        c = self.canvas
        spec = json.loads((pixel_catalogue.ROOT / 'kipinakoski' / 'strokes.json').read_text())
        for name in ('main-fall', 'hot-core'):
            layer = next(layer for layer in spec['layers'] if layer['id'] == name)
            c.set_layer(layer)
            stroke = layer['strokes'][0]
            t, x, y, width = stroke[1]
            c._begin(c.drag, *c.to_screen(x, y))
            c._end(c.drag, -5000, 5000)
            value, selection, final = c.on_edit.call_args.args
            self.assertTrue(final)
            self.assertEqual(selection, ('strokes', 0, 1))
            self.assertEqual(value['strokes'][0][1],
                             [t, (width-1)//2, max(stroke[0][2], stroke[2][2])-1, width])
            self.assertEqual(stroke[1], [t, x, y, width])

    def test_polygon_draft_is_inert_until_finished_and_cancelled_on_switch(self):
        c = self.canvas
        c.set_layer({'kind': 'snow'})
        c.set_tool('exclude')
        first, second, third = [50, 80], [130, 170], [60, 170]
        for point in (first, second):
            c._pressed(None, 1, *c.to_screen(*point))
        self.assertFalse(c.finish())
        c.on_edit.assert_not_called()
        c._pressed(None, 1, *c.to_screen(*third))
        c._pressed(None, 2, *c.to_screen(*third))
        self.assertEqual(c.on_edit.call_args.args,
                         ({'kind': 'snow', 'exclude': [[first, second, third]]}, ('exclude', 0, 2), True))
        c._pressed(None, 1, *c.to_screen(*first))
        c.set_layer(None)
        self.assertFalse(c.finish())
        self.assertFalse(c.draft)
        self.assertEqual(c.on_edit.call_count, 1)

    def test_hidden_handles_and_occupied_path_pixels_do_not_move_art(self):
        c = self.canvas
        layer = {'kind': 'cycle', 'path': [[99, 55], [108, 55]]}
        c.set_layer(layer)
        c.set_guides(False)
        c._begin(c.drag, *c.to_screen(99, 55))
        c._end(c.drag, 38, 0)
        c.on_select.assert_not_called()
        c.set_guides(True)
        c._begin(c.drag, *c.to_screen(99, 55))
        c._end(c.drag, 9*c.scale, 0)
        c.on_select.assert_called_once_with(('path', 0, 0))
        c.on_edit.assert_not_called()
        c.set_tool('path')
        for p in [(40, 35), (40, 35), (41, 35)]:
            c._pressed(None, 1, *c.to_screen(*p))
        self.assertTrue(c.finish())
        self.assertEqual(c.layer['path'], [[40, 35], [41, 35]])
        self.assertEqual(layer['path'], [[99, 55], [108, 55]])

    def test_draw_upwards_without_reversing_or_leaving_the_plate(self):
        c = self.canvas
        c.set_layer({'kind': 'cycle', 'strokes': []})
        c.set_tool('strokes')
        for p in [(0, 48), (9, 32), (11, 33), (17, 16)]:
            c._pressed(None, 1, *c.to_screen(*p))
        self.assertTrue(c.finish())
        self.assertEqual(c.layer['strokes'][0], [[0, 0, 48, 1], [4, 9, 32, 4], [8, 17, 16, 4]])
        self.assertFalse(c.finish())


if __name__ == '__main__':
    unittest.main()
