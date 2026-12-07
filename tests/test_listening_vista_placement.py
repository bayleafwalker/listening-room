"""The room's vista shares Watch's placement: with no video playing, the `video` placement action moves the
vista shown in the window, and the `video_placement` setting governs both."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import room_session as sessions  # noqa: E402
from test_listening_watch import WatchBackend  # noqa: E402


class VistaBackend(WatchBackend):
    def __init__(self):
        super().__init__()
        self.vista = None
        self.vista_moves = []

    def picture_state(self):
        return self.vista

    def set_vista_placement(self, where):
        self.vista_moves.append(where)
        if self.vista:
            self.vista['view'] = where
        return {}

    def picture_control(self, action, value=None):
        return {}


class VistaPlacement(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        environment = mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(Path(self.tmp.name) / 'state'),
                                                   'XDG_CONFIG_HOME': str(Path(self.tmp.name) / 'config')})
        environment.start()
        self.addCleanup(environment.stop)
        self.backend = VistaBackend()
        self.controller = sessions.Controller(self.backend, self.tmp.name)
        self.addCleanup(self.controller.close)

    def place(self, value):
        return self.controller.place_video(value)

    def test_without_a_vista_or_video_it_is_refused(self):
        with self.assertRaises(sessions.SessionError):
            self.place('popped')
        self.backend.vista = {'status': 'Playing', 'embedded': False}       # a standalone vista window
        with self.assertRaises(sessions.SessionError):
            self.place('toggle')
        self.assertEqual(self.backend.vista_moves, [])

    def test_with_no_video_the_toggle_moves_the_vista_and_is_remembered(self):
        self.backend.vista = {'status': 'Playing', 'embedded': True, 'view': 'window'}
        with mock.patch('threading.Thread'):                                 # no Hyprland placement here
            result = self.place('toggle')
            self.assertEqual((result['placement'], result['moved']), ('popped', 'vista'))
            self.assertEqual(self.controller.settings['video_placement'], 'popped')
            self.place('toggle')
        self.assertEqual(self.backend.vista_moves, ['popped', 'window'])
        self.assertEqual(self.controller.settings['video_placement'], 'window')

    def test_the_setting_moves_a_vista_in_the_window(self):
        self.backend.vista = {'status': 'Paused', 'embedded': True, 'view': 'window'}
        with mock.patch('threading.Thread'):
            self.controller.apply_settings({'video_placement': 'popped'})
        self.assertEqual(self.backend.vista_moves, ['popped'])
        self.assertNotIn('vista_placement', self.controller.settings)

    def test_under_watch_only_the_video_moves_and_the_vista_follows_when_it_ends(self):
        import session_service
        service = session_service.Service(self.controller)
        self.backend.vista = {'status': 'Playing', 'embedded': True, 'view': 'window'}
        service.execute('video', {'action': 'start', 'url': 'https://www.youtube.com/watch?v=abcdefghijk', 'name': 'Rain'})
        self.controller.worker.submit(lambda: None).result(timeout=5)
        self.assertIsNotNone(self.controller.video)
        with mock.patch('threading.Thread'):
            self.place('popped')
            self.assertEqual(self.controller.video['placement'], 'popped')
            self.assertEqual(self.controller.settings['video_placement'], 'popped')
            self.assertEqual(self.backend.vista_moves, [], 'the paused vista stays where it is under Watch')
            self.assertEqual(self.backend.vista['view'], 'window')
            self.controller.stop_video()
        self.assertIsNone(self.controller.video)
        self.assertEqual(self.backend.vista_moves, ['popped'], 'Watch ended: the vista adopts the placement')
        self.assertEqual(self.backend.vista['view'], 'popped')

    def test_settings_take_the_values_flat_too(self):
        import session_service
        service = session_service.Service(self.controller)
        service.execute('settings', {'video_placement': 'popped'})
        self.controller.worker.submit(lambda: None).result(timeout=5)
        self.assertEqual(self.controller.settings['video_placement'], 'popped')
        service.execute('settings', {'values': {'video_placement': 'window'}})
        self.controller.worker.submit(lambda: None).result(timeout=5)
        self.assertEqual(self.controller.settings['video_placement'], 'window')


if __name__ == '__main__':
    unittest.main()
