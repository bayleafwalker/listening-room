"""The window's own video player (embedded_video) driven the way the session drives it (ambience).

Uses the real libmpv ($LISTENING_LIBMPV, set by the dev shell and the package check) with no audio output
and a short clip made with ffmpeg; skipped when either is missing. No display is needed: frames are
GdkMemoryTextures and the GLib main context is iterated by hand.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import libmpv  # noqa: E402

try:
    libmpv.load()
    AVAILABLE = shutil.which('ffmpeg') is not None
except libmpv.Unavailable:
    AVAILABLE = False

if AVAILABLE:
    from gi.repository import GLib  # noqa: E402
    import ambience  # noqa: E402
    import embedded_video  # noqa: E402


def pump(condition, seconds=10):
    deadline = time.monotonic() + seconds
    context = GLib.MainContext.default()
    while time.monotonic() < deadline:
        while context.iteration(False):
            pass
        if condition():
            return True
        time.sleep(.02)
    return False


def wait_for_host(test, mode):
    """The player announces itself asynchronously (user-data/listening/host=window, set once its renderer exists),
    and the session uses it only from then on: before that, ambience.start takes the standalone-player path, which
    these tests mock away and which then waits 35 s for a socket that never comes. On a busy host the announcement
    can come after setUp returns, so every test starts from the announced player."""
    test.assertTrue(pump(lambda: ambience._host_available(mode), 30), 'the window\'s player never said it hosts ' + mode)


class Completed:
    returncode, stdout, stderr = 0, '', ''


@unittest.skipUnless(AVAILABLE, 'libmpv or ffmpeg is unavailable')
class EmbeddedPlayer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.clip = Path(cls.tmp.name) / 'clip.mp4'
        subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=640x360:rate=30',
                        '-f', 'lavfi', '-i', 'sine=frequency=440', '-t', '6', '-c:v', 'libx264', '-preset', 'ultrafast',
                        '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-shortest', str(cls.clip)], check=True, timeout=60)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        runtime = Path(self.home.name) / 'run'
        runtime.mkdir(mode=0o700)
        patches = [mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': str(runtime), 'LISTENING_EMBEDDED_VIDEO': '1'}),
                   mock.patch.object(ambience, 'STATE_HOME', Path(self.home.name) / 'state'),
                   mock.patch.object(ambience, '_run', side_effect=self.run_command),
                   mock.patch('audio_devices.player_options', return_value=[])]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.commands = []
        self.player = embedded_video.create()
        self.assertIsNotNone(self.player)
        self.addCleanup(self.close_player)
        self.player.mpv.set('ao', 'null')
        wait_for_host(self, 'video')
        self.placements = []
        self.player.connect('placement', lambda _player, where: self.placements.append(where))

    def close_player(self):
        self.player.close()
        self.assertTrue(self.player.wait_closed(10), 'the core is torn down off the GTK thread')

    def run_command(self, args, check=True):
        self.commands.append(args)
        return Completed()

    def start(self, placement='window'):
        result = {}

        def work():
            try:
                result['state'] = ambience.start({'id': 'clip', 'name': 'Clip', 'url': str(self.clip)}, mode='video',
                                                 video_placement=placement)
            except Exception as error:      # reported below
                result['error'] = error
        thread = threading.Thread(target=work)
        thread.start()
        self.assertTrue(pump(lambda: not thread.is_alive(), 30), 'start did not finish')
        self.assertNotIn('error', result)
        return result['state']

    def test_watch_plays_in_the_window_without_a_player_process(self):
        state = self.start()
        self.assertEqual(state['status'], 'Playing')
        self.assertTrue(state['embedded'])
        self.assertEqual(state['placement'], 'window')
        self.assertFalse(any(args[:1] == ['systemd-run'] for args in self.commands), 'no player unit is spawned')
        self.assertTrue(pump(lambda: not self.player.state['idle']))

    def test_frames_are_drawn_only_while_visible(self):
        self.start()
        self.player.set_target(False, None)
        self.assertTrue(pump(lambda: self.player.skipped > 5), 'hidden frames are skipped, the clock runs on')
        drawn = self.player.rendered
        position = self.player._position()
        self.assertTrue(pump(lambda: (self.player._position() or 0) > position + .3))
        self.assertEqual(self.player.rendered, drawn, 'nothing is drawn off screen')
        self.player.set_target(True, (320, 180))
        self.assertTrue(pump(lambda: self.player.rendered > drawn + 5))
        self.assertTrue(pump(lambda: self.player.paintable.texture is not None))
        self.assertEqual(self.player.paintable.texture.get_width(), 320)

    def test_the_session_moves_it_and_stop_keeps_the_player(self):
        self.start()
        self.assertEqual(ambience.place_video('popped'), {})
        self.assertTrue(pump(lambda: self.placements[-1:] == ['popped']))
        self.player.move('popped')
        self.assertTrue(pump(lambda: (ambience.state('video') or {}).get('placement') == 'popped', 5))
        self.assertTrue(pump(lambda: ((ambience.state('video') or {}).get('last_move') or {}).get('audio_gap_ms')
                             is not None, 5))
        move = ambience.state('video')['last_move']
        self.assertEqual((move['from'], move['to'], move['restarted']), ('window', 'popped', False))
        ambience.control('seek', 'video', 3)
        self.assertTrue(pump(lambda: (self.player._position() or 0) >= 2.9))
        before = len(self.commands)
        ambience.control('stop', 'video')
        self.assertTrue(pump(lambda: self.player.state['idle']))
        self.assertIsNone(ambience.state('video'))
        self.assertEqual(self.commands[before:], [], 'Stop stops the video, not a unit: the player stays for the next')

    def test_a_second_window_does_not_take_the_player(self):
        self.assertIsNone(embedded_video.create())

    def test_the_window_never_writes_the_placement_request(self):
        # The session is the only writer of user-data/listening/placement: the window's own move is reported in
        # `report` and never echoes back as a request (two quick toggles cannot bounce the video).
        self.start()
        self.player.move('popped')
        self.assertTrue(pump(lambda: (ambience.state('video') or {}).get('placement') == 'popped', 5))
        request = ambience._ipc(['get_property', 'user-data/listening/placement'], 'video')
        self.assertEqual(request, 'window', 'the request is still the session\'s (set at start)')
        pump(lambda: False, .5)
        self.assertEqual(self.placements, [], 'no request came back to the window from its own move')

    def test_close_returns_at_once_and_tears_down_in_the_background(self):
        self.start()
        started = time.monotonic()
        self.player.close()
        self.assertLess(time.monotonic() - started, .5, 'close() does not wait on the GTK thread')
        self.assertTrue(self.player.wait_closed(10))
        self.assertFalse(self.player._thread.is_alive(), 'the render thread ended before the core went')
        replacement = embedded_video.create()
        self.assertIsNotNone(replacement, 'the lock was released')
        replacement.close()
        self.assertTrue(replacement.wait_closed(10))

    def test_a_failed_start_leaks_nothing(self):
        self.close_player()
        with mock.patch.object(embedded_video.EmbeddedPlayer, '_start', side_effect=libmpv.Error('boom')):
            self.assertIsNone(embedded_video.create())
        # The failed core's teardown releases the lock: a new player can start.
        deadline = time.monotonic() + 10
        player = None
        while player is None and time.monotonic() < deadline:
            player = embedded_video.create()
            if player is None:
                time.sleep(.1)
        self.assertIsNotNone(player, 'the lock and the core of the failed start were released')
        self.player = player


@unittest.skipUnless(AVAILABLE, 'libmpv or ffmpeg is unavailable')
class Vista(unittest.TestCase):
    """The picture layer's vista: no separate window while the app window hosts its player."""

    setUpClass = EmbeddedPlayer.__dict__['setUpClass']
    tearDownClass = EmbeddedPlayer.__dict__['tearDownClass']
    run_command = EmbeddedPlayer.run_command
    close_player = EmbeddedPlayer.close_player

    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        runtime = Path(self.home.name) / 'run'
        runtime.mkdir(mode=0o700)
        for patcher in (mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': str(runtime), 'LISTENING_EMBEDDED_VIDEO': '1'}),
                        mock.patch.object(ambience, 'STATE_HOME', Path(self.home.name) / 'state'),
                        mock.patch.object(ambience, '_run', side_effect=self.run_command)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.commands = []
        self.player = embedded_video.create('ambience')
        self.assertIsNotNone(self.player)
        self.addCleanup(self.close_player)
        wait_for_host(self, 'ambience')
        self.placements = []
        self.player.connect('placement', lambda _player, where: self.placements.append(where))

    def start(self, url, kind='local'):
        result = {}

        def work():
            try:
                result['state'] = ambience.start({'id': 'vista', 'name': 'Harbour', 'url': url, 'kind': kind},
                                                 mode='ambience',
                                                 placement='here', video_placement='window')
            except Exception as error:      # reported below
                result['error'] = error
        thread = threading.Thread(target=work)
        thread.start()
        self.assertTrue(pump(lambda: not thread.is_alive(), 30), 'start did not finish')
        self.assertNotIn('error', result)
        return result['state']

    def test_a_local_vista_is_nows_scene_and_nothing_decodes_it_again(self):
        state = self.start(str(self.clip))
        self.assertEqual((state['status'], state['source'], state['view'], state['embedded']),
                         ('Playing', 'scene', 'window', True))
        self.assertFalse(any(args[:1] == ['systemd-run'] for args in self.commands), 'no vista window is spawned')
        self.assertTrue(pump(lambda: self.player.scene is not None))
        self.assertEqual(self.player.scene['url'], str(self.clip))
        self.assertTrue(self.player.state['idle'], 'the vista player does not decode the scene')
        ambience.control('toggle', 'ambience')
        self.assertEqual(ambience.state('ambience')['status'], 'Paused')
        self.assertTrue(pump(lambda: self.player.scene.get('paused')))
        ambience.place_video('popped', 'ambience')
        self.assertTrue(pump(lambda: self.placements[-1:] == ['popped']))
        self.player.move('popped')
        self.assertTrue(pump(lambda: ambience.state('ambience')['view'] == 'popped'))
        ambience.place('pip', 'ambience')       # shown in the window: kept for the popped window
        self.assertEqual(ambience._saved()['ambience']['placement'], 'pip')
        ambience.control('stop', 'ambience')
        self.assertIsNone(ambience.state('ambience'))
        self.assertTrue(pump(lambda: self.player.scene is None))

    def test_the_request_after_a_local_move_is_a_real_change(self):
        # Writing the request's current value raises no event: after the window moved on its own (its popped window
        # closed) the session records 'window', so the next 'popped' reaches the window.
        self.start(str(self.clip))
        ambience.place_video('popped', 'ambience')
        self.assertTrue(pump(lambda: self.placements[-1:] == ['popped']))
        self.player.move('popped')
        self.player.move('window')                          # the popped window was closed
        ambience.place_video('window', 'ambience')          # what Vista.popped_closed tells the session
        pump(lambda: False, .3)
        ambience.place_video('popped', 'ambience')          # Watch ended with the setting at popped
        self.assertTrue(pump(lambda: self.placements[-1:] == ['popped'] and len(self.placements) == 2),
                        self.placements)

    def test_a_vista_from_a_link_plays_in_the_window_player(self):
        link = {'id': 'pasted-link', 'name': 'Harbour', 'url': self.clip.as_uri()}     # a link: not Now's scene
        with mock.patch.object(ambience, 'source', return_value=link):
            state = self.start(link['url'], kind='link')
        self.assertEqual((state['status'], state['source'], state['has_audio']), ('Playing', 'player', False))
        self.assertFalse(any(args[:1] == ['systemd-run'] for args in self.commands), 'no vista window is spawned')
        self.assertTrue(pump(lambda: not self.player.state['idle']))
        self.assertIsNone(self.player.scene)
        self.player.set_target(True, (320, 180))
        self.assertTrue(pump(lambda: self.player.rendered > 3))
        ambience.control('stop', 'ambience')
        self.assertTrue(pump(lambda: self.player.state['idle']))
        self.assertIsNone(ambience.state('ambience'))


if __name__ == '__main__':
    unittest.main()
