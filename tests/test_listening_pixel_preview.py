"""Private editor playback, incremental rendering and handoff to the GTK main loop."""
import copy
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest import mock

from PIL import Image
from gi.repository import GLib

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_tree  # noqa: E402
source_tree.use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')
import next_pixel_preview as preview
import pixel_catalogue
import pixel_documents
import pixel_scene


def pump(done, seconds=5):
    context = GLib.MainContext.default()
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        if not context.iteration(False):
            time.sleep(.002)
    return done()


def image(texture):
    download = preview.Gdk.TextureDownloader.new(texture)
    download.set_format(preview.Gdk.MemoryFormat.R8G8B8A8)
    data, stride = download.download_bytes()
    size = (texture.get_width(), texture.get_height())
    return Image.frombytes('RGBA', size, data.get_data(), 'raw', 'RGBA', stride)


class PreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.harbour, cls.winter = pixel_documents.open_scene(pixel_catalogue.ROOT / 'talvisatama')
        cls.pool, cls.summer = pixel_documents.open_scene(pixel_catalogue.ROOT / 'kipinakoski')

    def setUp(self):
        self.frames, self.errors = [], []
        self.view = preview.Preview(lambda *args: self.frames.append(args), self.errors.append)
        self.addCleanup(self.view.close)

    def next_frame(self):
        self.assertTrue(pump(lambda: self.frames or self.errors), 'no frame from editor')
        self.assertFalse(self.errors, self.errors)
        return self.frames.pop(0)

    def test_edit_lit_beacon_at_a_paused_frame_and_reuse_unchanged_programs(self):
        self.view.set_scene(self.winter, self.harbour)
        self.view.seek(90)
        self.view.update(self.harbour, set(), 'beacon-lens')
        original, tick, overlay = self.next_frame()
        self.assertEqual(tick, 90)
        self.assertTrue(image(original).tobytes() == self.winter.rgba(90))
        mask = image(overlay)
        self.assertGreater(mask.getpixel((795, 279))[3], 0)
        self.assertEqual(mask.getpixel((10, 10))[3], 0)
        changed = copy.deepcopy(self.harbour)
        changed['signals']['beacon']['keys'] = [[0, 1], [1, 1]]
        self.view.update(changed, set(), 'beacon-lens')
        edited, tick, second_mask = self.next_frame()
        self.assertEqual(tick, 90)
        self.assertIs(overlay, second_mask)
        self.assertNotEqual(image(edited).getpixel((795, 279)), image(original).getpixel((795, 279)))
        expected = pixel_scene.Scene(changed, self.winter.indices, self.winter.palette)
        self.assertTrue(image(edited).tobytes() == expected.rgba(tick))
        current = self.view._prepared.engine
        self.assertIs(current.base, self.winter.base)
        for layer, old, updated in zip(changed['layers'], self.winter.layers, current.layers):
            self.assertEqual(old is updated, layer.get('signal') != 'beacon')
        # Dragging the mask invalidates just its overlay.
        moved = copy.deepcopy(changed)
        lens = next(l for l in moved['layers'] if l['id'] == 'beacon-lens')
        for vertex in lens['area'][0]:
            vertex[0] += 20
        self.view.update(moved, set(), 'beacon-lens')
        _, _, new_mask = self.next_frame()
        self.assertEqual(image(new_mask).getpixel((795, 279))[3], 0)
        self.assertGreater(image(new_mask).getpixel((815, 279))[3], 0)

    def test_redrawing_a_waterfall_retraces_only_its_strokes_and_matches_full_render(self):
        self.view.set_scene(self.summer, self.pool)
        self.view.seek(11)
        original, _, _ = self.next_frame()
        changed = copy.deepcopy(self.pool)
        layer = next(l for l in changed['layers'] if l['id'] == 'main-fall')
        layer['strokes'][0][3][1] += 14
        calls = []
        trace = pixel_documents.stroke_path

        def record(strokes, size, colors, name):
            calls.append((name, threading.get_ident()))
            return trace(strokes, size, colors, name)

        with mock.patch.object(pixel_documents, 'stroke_path', record):
            self.view.update(changed, set())
            edited, tick, _ = self.next_frame()
        self.assertEqual([name for name, _ in calls], ['main-fall'])
        self.assertNotEqual(calls[0][1], threading.get_ident())
        expected = pixel_scene.Scene(pixel_documents.compile_spec(changed), self.summer.indices, self.summer.palette)
        self.assertEqual(tick, 11)
        self.assertTrue(image(edited).tobytes() == expected.rgba(11))
        self.assertTrue(image(edited).tobytes() != image(original).tobytes())
        # Muting all layers must show exactly the unmodified plate.
        self.view.update(changed, {layer['id'] for layer in changed['layers']})
        plain, _, overlay = self.next_frame()
        self.assertIsNone(overlay)
        self.assertTrue(image(plain).tobytes() == self.summer.base.tobytes())

    def test_seed_and_frame_count_changes_invalidate_the_relevant_programs(self):
        for changed in (dict(self.harbour, seed=7), dict(self.harbour, frames=480)):
            with self.subTest(seed=changed['seed'], frames=changed['frames']):
                old = self.winter
                incremental = pixel_scene.Scene(changed, old.indices, old.palette, previous=old)
                expected = pixel_scene.Scene(changed, old.indices, old.palette)
                self.assertTrue(incremental.rgba(177) == expected.rgba(177))
                self.assertTrue(incremental.rgba(177) != old.rgba(177))

    def test_play_visibility_pause_and_non_monotonic_seek(self):
        self.view.set_scene(self.winter, self.harbour)
        for tick in (575, 14, 23, -1, 579):
            self.view.seek(tick)
            self.assertEqual(self.next_frame()[1], tick % 576)
        self.view.play(True)
        self.assertTrue(pump(lambda: len({args[1] for args in self.frames}) >= 2))
        self.view.set_visible(False)
        self.frames.clear()
        self.assertFalse(pump(lambda: self.frames, .14))
        self.assertTrue(self.view.playing)
        self.view.set_visible(True)
        self.assertTrue(pump(lambda: len({args[1] for args in self.frames}) >= 2))
        self.view.play(False)
        self.frames.clear()
        tick = self.view.tick
        self.view.update(self.harbour, {'water'})
        self.assertEqual(self.next_frame()[1], tick)
        self.assertFalse(pump(lambda: self.frames, .1))

    def test_bad_edit_reports_once_then_undo_resumes_playback(self):
        self.view.set_scene(self.winter, self.harbour)
        self.view.play(True)
        bad = copy.deepcopy(self.harbour)
        bad['layers'][0]['select'] = {'red_minus_green': [255, 255]}
        self.view.update(bad, set(), 'water')
        self.assertTrue(pump(lambda: self.errors))
        self.assertIn('selects no pixels', self.errors.pop())
        self.assertFalse(pump(lambda: self.errors or self.frames, .1))
        self.view.update(self.harbour, set())
        self.assertTrue(pump(lambda: len({args[1] for args in self.frames}) >= 2))
        self.assertFalse(self.errors)

    def test_switch_while_busy_discards_errors_and_coalesces_seeks(self):
        blocked, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        calls = []
        render = preview._render

        def delay(*args):
            calls.append(args[-1])
            if len(calls) == 1:
                blocked.set()
                release.wait(5)
                raise ValueError('obsolete')
            return render(*args)

        with mock.patch.object(preview, '_render', delay):
            self.view.set_scene(self.winter, self.harbour)
            self.assertTrue(blocked.wait(5))
            self.view.set_scene(self.summer, self.pool)
            for i in range(120):
                self.view.seek(i)
            self.assertEqual(calls, [0])
            release.set()
            texture, tick, _ = self.next_frame()
            self.assertEqual(calls, [0, 119])
            self.assertEqual(tick, 119)
            self.assertTrue(image(texture).tobytes() == self.summer.rgba(tick))

    def test_close_rejects_an_already_rendered_frame(self):
        self.view.set_scene(self.summer, self.pool)
        self.view.close()
        self.assertTrue(pump(lambda: not self.view._busy))
        self.assertEqual((self.frames, self.errors), ([], []))


if __name__ == '__main__':
    unittest.main()
