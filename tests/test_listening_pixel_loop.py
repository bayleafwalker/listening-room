"""The live pixel paintable hands one frame back to GTK and sleeps off screen."""
import gc
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import weakref

sys.path.insert(0, str(Path(os.environ.get('LISTENING_HUB_SOURCE', Path(__file__).resolve().parents[1] / 'src/listening_hub.py')).parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import next_pixel_scene as pixels
from gi.repository import GLib


def pump(done):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + 5
    while not done() and time.monotonic() < deadline:
        if not context.iteration(False):
            time.sleep(.002)
    return done()


class PixelLoopTest(unittest.TestCase):
    def setUp(self):
        self.plate = Path('/scenes') / self._testMethodName / 'plate.png'
        self.loop = pixels.shared_loop(str(self.plate))
        self.addCleanup(self.loop.want, self, False)
        self.now = 250
        self.engine = SimpleNamespace(width=4, height=2, fps=20, frames=60, frame_at=lambda ms: (ms // 50) % 60,
                                      rgba=mock.Mock(return_value=bytes([0, 0, 0, 255]) * 8))
        self.load = mock.Mock(return_value=self.engine)
        for patch in (mock.patch.dict(sys.modules, pixel_scene=SimpleNamespace(load=self.load)),
                      mock.patch.object(pixels, '_now_ms', lambda: self.now)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_preview_and_vista_share_one_worker_and_rejoin_the_current_instant(self):
        media = self.loop.media
        self.assertIs(self.loop, pixels.shared_loop(self.plate))
        self.assertIsNone(media.get_error())
        self.assertEqual(media.get_intrinsic_width(), 0)
        self.assertFalse(media.is_seekable())
        self.load.assert_not_called()
        popped = object()
        self.addCleanup(self.loop.want, popped, False)
        delivery, render = [], []
        media.connect('invalidate-contents', lambda *_: delivery.append(threading.get_ident()))
        self.engine.rgba.side_effect = lambda frame: render.append(threading.get_ident()) or bytes(32)
        self.loop.want(self, True)
        self.loop.want(popped, True)
        self.loop.want(self, False)
        self.assertTrue(pump(lambda: len(delivery) == 1))
        self.assertNotEqual(render[0], threading.get_ident())
        self.assertEqual(delivery, [threading.get_ident()])
        self.assertEqual((media.get_intrinsic_width(), media.get_intrinsic_height()), (4, 2))
        self.assertEqual((media.get_timestamp(), media.get_duration()), (250000, 3000000))
        self.assertTrue(media.get_playing())
        self.loop.want(popped, False)
        self.assertFalse(media.get_playing())
        self.assertFalse(self.loop._timer)
        self.now = 4_501
        self.assertEqual(media.get_timestamp(), 250000)
        self.loop.want(self, True)
        self.assertTrue(pump(lambda: len(delivery) == 2))
        self.assertEqual(media.get_timestamp(), 1500000)
        self.load.assert_called_once_with(self.plate.parent)

    def test_a_late_result_cannot_replace_the_new_frame_or_queue_more_work(self):
        blocked, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def render(index):
            blocked.set()
            release.wait(5)
            return bytes(32)

        self.engine.rgba.side_effect = render
        arrivals = []
        self.loop.media.connect('invalidate-contents', lambda media: arrivals.append(media.get_timestamp()))
        self.loop.want(self, True)
        self.assertTrue(blocked.wait(5))
        self.now = 1500
        for _ in range(10):
            self.loop.want(self, False)
            self.loop.want(self, True)
        self.assertEqual(self.engine.rgba.call_count, 1)
        release.set()
        self.assertTrue(pump(lambda: arrivals))
        self.assertEqual(arrivals, [1500000])
        self.assertEqual(self.engine.rgba.call_count, 2)

    def test_error_notifies_still_fallback_once_and_stops(self):
        self.load.side_effect = ValueError('bad plate')
        reported = []
        self.loop.media.connect('notify::error', lambda media, _spec: reported.append(media.get_error()))
        self.loop.want(self, True)
        self.assertTrue(pump(lambda: reported))
        self.assertEqual(reported, ['bad plate'])
        self.assertFalse(self.loop.media.get_playing())
        self.assertFalse(self.loop._timer)

    def test_upscale_preserves_the_painted_pixels(self):
        self.loop.want(self, True)
        self.assertTrue(pump(lambda: self.loop.texture is not None))
        snapshot = mock.Mock()
        self.loop.do_snapshot(snapshot, 8, 4)
        snapshot.append_scaled_texture.assert_called_once_with(
            self.loop.texture, pixels.Gsk.ScalingFilter.NEAREST, mock.ANY)
        self.loop.do_snapshot(snapshot, 2, 1)
        snapshot.append_texture.assert_called_once_with(self.loop.texture, mock.ANY)

    def test_cache_alone_does_not_keep_an_unused_loop(self):
        unused = weakref.ref(pixels.shared_loop('/other/plate.png'))
        gc.collect()
        self.assertIsNone(unused())


class TalvisatamaTest(unittest.TestCase):
    def test_now_and_pop_out_share_the_live_scene_without_a_media_file(self):
        import next_model
        import next_vista
        import next_widgets
        import pixel_catalogue
        from test_listening_render_cache import FakePicture

        # Exercise the actual Scene and Vista state machines without opening a display.
        active = {'picture': {'preset_id': 'pixel-talvisatama'}}
        assets = next_model.scene_assets(active, pixel_catalogue.presets())
        now = next_widgets.Scene.__new__(next_widgets.Scene)
        now.picture = FakePicture()
        now.media = now.loop = now.still = now.key = None
        now.error_handler, now.want_motion = 0, False
        now.get_mapped = lambda: True
        self.addCleanup(now.close)
        vista = next_vista.Vista.__new__(next_vista.Vista)
        vista.window = SimpleNamespace(scene=now, system_animations=True, snapshot={'active': active})
        vista.player = mock.Mock(scene={'name': 'Talvisatama', 'url': assets['loop'], 'paused': False})
        vista.popped = vista.loop = None
        vista.closed, vista.visibility = False, 0
        vista.picture, vista.controls, vista.away = mock.Mock(), mock.Mock(), mock.Mock()
        self.addCleanup(vista.close)

        with mock.patch.object(next_widgets, 'gst_ready', return_value=False), \
                mock.patch.object(next_widgets.Gtk.MediaFile, 'new_for_filename') as decoder, \
                mock.patch.object(next_vista, 'VideoWindow'), mock.patch.object(next_vista, 'on_screen', return_value=True):
            now.show_room(assets, False)
            self.assertIsNone(now.loop)
            self.assertIsNotNone(now.still)
            self.assertIs(now.picture.paintable, now.still)
            now.show_room(assets, True)
            loop = now.loop
            self.assertIsInstance(loop, pixels.PixelLoop)
            self.assertTrue(pump(lambda: loop.texture is not None), loop.get_error())
            self.assertEqual((loop.texture.get_width(), loop.texture.get_height()), (1720, 720))
            self.assertEqual(loop.get_duration(), 24_000_000)
            self.assertFalse(vista.state()['seekable'])
            with mock.patch.object(now, '_request_zones') as prepare:
                now.set_living_context(on_now=True, music=True)
                prepare.assert_not_called()
                now.set_living_context(on_now=False)
            stale = mock.Mock()
            now._failed(stale, None, now)
            self.assertIs(now.loop, loop)
            now._visibility(minimized=True)
            self.assertFalse(loop.get_playing())
            now._visibility(minimized=False)
            self.assertTrue(loop.get_playing())
            vista.apply('popped')
            self.assertIs(vista.loop, loop)
            self.assertEqual(loop.wanted, {id(vista)})
            self.assertIs(now.picture.paintable, now.still)
            vista.scene['paused'] = True
            vista.refresh_target()
            self.assertFalse(loop.get_playing())
            vista.scene['paused'] = False
            vista.apply('window')
            self.assertIs(now.picture.paintable, loop.media)
            self.assertEqual(loop.wanted, {id(now)})
            now.show_room(assets, False)
            self.assertFalse(loop.get_playing())
            self.assertTrue(pump(lambda: loop._pending is None))
            self.assertIs(now.picture.paintable, now.still)
            decoder.assert_not_called()


if __name__ == '__main__':
    unittest.main()
