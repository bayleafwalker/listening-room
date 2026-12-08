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

    def watch(self):
        import session_service
        service = session_service.Service(self.controller)
        service.execute('video', {'action': 'start', 'url': 'https://www.youtube.com/watch?v=abcdefghijk', 'name': 'Rain'})
        self.controller.worker.submit(lambda: None).result(timeout=5)
        self.assertIsNotNone(self.controller.video)

    def test_two_quick_toggles_end_where_they_began(self):
        moves = []
        self.backend.set_video_placement = lambda where: moves.append(where) or {}
        self.watch()
        self.place('toggle')
        self.place('toggle')
        self.assertEqual(moves[-2:], ['popped', 'window'])
        self.assertEqual(self.controller.video['placement'], 'window')
        self.assertEqual(self.controller.settings['video_placement'], 'window')

    def test_a_standalone_player_cannot_pop_out_and_nothing_is_recorded(self):
        import ambience
        def refuse(where):
            raise ambience.AmbienceError("Pop out needs the window's player")
        self.backend.set_video_placement = refuse
        self.watch()
        with self.assertRaises(sessions.SessionError) as caught:
            self.place('popped')
        self.assertIn("window's player", str(caught.exception))
        self.assertEqual(self.controller.settings['video_placement'], 'window')
        self.assertEqual(self.controller.video['placement'], 'window')

    def test_a_vista_window_closed_under_watch_pops_out_again_when_watch_ends(self):
        # The vista is popped, Watch starts with the setting at popped, the listener closes the vista's window:
        # the session records the vista back in the window, so Watch's end is a real change (popped again).
        self.backend.vista = {'status': 'Playing', 'embedded': True, 'view': 'window'}
        with mock.patch.object(self.controller, '_place_popped_vista'):    # no Hyprland here
            self.place('popped')
            self.assertEqual(self.backend.vista['view'], 'popped')
            self.watch()
            self.controller.place_vista_only('window')      # Vista.popped_closed under Watch (target vista)
            self.assertEqual(self.backend.vista_moves[-1], 'window')
            self.assertEqual(self.controller.settings['video_placement'], 'popped', 'the remembered placement stays')
            self.assertEqual(self.controller.video['placement'], 'popped', 'the video did not move')
            self.controller.stop_video()
        self.assertEqual(self.backend.vista_moves[-1], 'popped')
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


class StandalonePlacement(unittest.TestCase):
    def test_ambience_refuses_to_pop_out_a_standalone_player(self):
        import ambience
        with mock.patch.object(ambience, '_in_window', return_value=False), \
                mock.patch.object(ambience, '_standalone_alive', return_value=True):
            with self.assertRaises(ambience.AmbienceError):
                ambience.place_video('popped')
            self.assertEqual(ambience.place_video('popped', 'ambience', strict=False), {})
        with mock.patch.object(ambience, '_in_window', return_value=False), \
                mock.patch.object(ambience, '_standalone_alive', return_value=False):
            self.assertEqual(ambience.place_video('popped'), {}, 'nothing plays: only remembered')


if __name__ == '__main__':
    unittest.main()
