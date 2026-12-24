"""Private scene time and UTC playback share a renderer, never a clock or overrides."""
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_tree
source_tree.use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')
from test_listening_pixel_preview import pump
import next_pixel_preview as preview
import next_pixel_scene as player


class WorldClockTests(unittest.TestCase):
    def setUp(self):
        pixel = bytes([0, 0, 0, 255])
        self.engine = SimpleNamespace(
            width=1, height=1, fps=24, frames=576, spec={'layers': []},
            world=SimpleNamespace(duration_ms=960000),
            frame_at=lambda ms: (ms*24//1000) % 576,
            rgba=mock.Mock(return_value=pixel), rgba_at=mock.Mock(return_value=pixel),
        )

    def test_player_passes_full_utc_sample_and_retains_short_media_position(self):
        now = 1766635778042
        with mock.patch.object(player, '_now_ms', return_value=now) as clock:
            _, index, _ = player._render(None, self.engine, threading.Event())
            clock.assert_called_once_with()
        self.assertEqual(index, self.engine.frame_at(now))
        self.engine.rgba_at.assert_called_once_with(now)
        self.engine.rgba.assert_not_called()
        self.engine.world = None
        with mock.patch.object(player, '_now_ms', return_value=now):
            player._render(None, self.engine, threading.Event())
        self.engine.rgba.assert_called_once_with(index)

    def test_nonintegral_loop_count_keeps_local_phase_after_world_wrap(self):
        self.engine.fps = 25
        frames, errors = [], []
        view = preview.Preview(lambda _, tick, mask: frames.append(tick), errors.append)
        self.addCleanup(view.close)
        view.set_visible(False)
        view.set_scene(self.engine)
        view.update(None, world={})
        view.seek(24000)
        view.set_visible(True)
        self.assertTrue(pump(lambda: frames or errors))
        self.assertEqual(frames, [0])
        self.assertEqual(view.position % self.engine.frames, 384)
        self.engine.rgba_at.assert_called_once_with(960000, hidden=frozenset())
        view.update(None)
        self.assertTrue(pump(lambda: len(frames) == 2 or errors))
        self.assertEqual(frames, [0, 384])
        self.assertFalse(errors)

    def test_preview_snapshots_options_wraps_seeks_and_returns_to_loop(self):
        frames, errors = [], []
        view = preview.Preview(lambda _, tick, mask: frames.append(tick), errors.append)
        self.addCleanup(view.close)

        def expect(tick):
            self.assertTrue(pump(lambda: frames or errors))
            self.assertFalse(errors, errors)
            self.assertEqual(frames.pop(0), tick)

        view.set_visible(False)
        view.set_scene(self.engine)
        options = dict(branch='crossing', weather=0)
        view.update(None, {'beacon'}, world=options)
        options['weather'] = 1
        view.seek(138*24 + 1)
        self.engine.rgba_at.assert_not_called()
        view.set_visible(True)
        expect(138*24 + 1)
        self.engine.rgba_at.assert_called_once_with(138042, hidden={'beacon'}, weather=0, branch='crossing')
        view.seek(-1)
        expect(23039)
        self.engine.rgba_at.assert_called_with(959959, hidden={'beacon'}, weather=0, branch='crossing')
        view.update(None)
        expect(575)
        self.engine.rgba.assert_called_once_with(575, hidden=set())


if __name__ == '__main__':
    unittest.main()
