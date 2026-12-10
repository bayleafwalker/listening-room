"""Independent acceptance oracles for UXQ-S (room-state honesty), at the session.

Owned by the UXQ-S acceptance author, written from docs/plans/listening-room-uxq-s.md before the implementation.
Source: the exploratory test of 2026-12-10 against main f57355c (release 2.14.0). Two kinds of test live here:

* ORACLE self-tests (class Oracle): the fixture room plays at level 50, an undisturbed wind-down fades and stops the
  music, cancelling one restores the level, and the fixture's failing ambience fails. They pass before the fix.
* PRODUCT checks: everything else. They FAIL (not error) until the outcome is implemented.

What runs: the real `room_session.Controller` behind the real `session_service.Service` (the commands the window
sends), over the session suite's FakeBackend, in its own state folder. No window, no network, no real player.

Only the parts of the criteria the session alone decides are here: what a wind-down does when the room is paused
(criteria 7-9), which timers run (criterion 10), what "retry" retries (criteria 13, 14). Everything the listener reads
(criteria 1-6, 11, 12, 15-20) is the probe's: tests/probes/listening-uxq-s-acceptance.py.

Author-set numbers: WIND_S 6 (the wind-down used; the window's is 30 minutes through the same command), END_S 8 (a
wind-down that goes on has stopped the music 8 s after its own end), LEVEL 50 +/- 1.
"""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import room_session  # noqa: E402
import session_service  # noqa: E402
from test_listening_session import FakeBackend  # noqa: E402

WIND_S, END_S, LEVEL, SLACK = 6., 8., 50., 1.
ROOM = 'midnight-library'
SCORE = {'layer': 'atmosphere', 'action': 'select', 'kind': 'local', 'source_id': 'score-' + ROOM,
         'name': 'Room score · Midnight library'}
AMBIENCE_ERROR = 'Sound bed renderer failed: no such file'


class Backend(FakeBackend):
    """The session suite's fake players, with an ambience that can be made to fail."""
    ambience_error = None

    def start_atmosphere(self, selection, cancel):
        if self.ambience_error and selection.get('kind') != 'none':
            raise ValueError(self.ambience_error)
        super().start_atmosphere(selection, cancel)


class Desk:
    def __init__(self, directory):
        self.backend = Backend()
        self.controller = room_session.Controller(self.backend, Path(directory))
        self.controller._home_action = lambda *_: None
        self.controller._route_preferred = lambda: None
        self.service = session_service.Service(self.controller)

    def close(self):
        self.controller.close()

    def settle(self):
        self.controller.worker.submit(lambda: None).result(timeout=10)
        self.controller.refresh()

    def send(self, action, args=None):
        """A session command as the window sends it. A refusal is returned as text, never raised."""
        try:
            answer = self.service.execute(action, args or {})
        except room_session.SessionError as error:
            answer = {'refused': str(error)}
        self.settle()
        return answer

    def inspect(self):
        self.controller.refresh()
        return self.service.execute('inspect', {})

    def music(self):
        return ((self.inspect().get('layers') or {}).get('music') or {}).get('status')

    def level(self):
        """The level the player was last given and the one the session reports."""
        return self.backend.state['music'].get('volume'), (self.inspect().get('levels') or {}).get('music')

    def timers(self):
        return sorted((self.inspect().get('timers') or {}).keys())

    def wait(self, condition, limit):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(.1)
        return bool(condition())

    def enter(self):
        self.send('enter', {'room_id': ROOM})
        self.wait(lambda: self.music() == 'Playing', 5)

    def half_way(self):
        self.enter()
        self.send('wind_down', {'minutes': WIND_S / 60})
        time.sleep(WIND_S / 2)


class DeskCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.chmod(self.tmp.name, 0o700)
        self.desks = 0
        self.desk = self.new_desk()

    def new_desk(self):
        self.desks += 1
        desk = Desk(Path(self.tmp.name) / ('desk%d' % self.desks))
        self.addCleanup(desk.close)
        return desk

    def near(self, pair, target=LEVEL):
        return all(isinstance(value, (int, float)) and abs(value - target) <= SLACK for value in pair)

    def honest(self, what):
        """Criteria 7-9: the wind-down goes on and stops the music, or it is gone and the level is back at 50."""
        desk = self.desk
        if 'wind_down' in desk.timers():
            self.assertTrue(desk.wait(lambda: desk.music() == 'Stopped', WIND_S + END_S),
                            'after %s the session still lists the wind-down, but the music never stopped (music: %s, level %s)'
                            % (what, desk.music(), desk.level()))
        else:
            time.sleep(1)
            self.assertTrue(self.near(desk.level()),
                            'after %s no wind-down runs and the music level was left faded: the player has %s, the session '
                            'reports %s (expected %s; defect UXQ-02)' % ((what,) + desk.level() + (LEVEL,)))


class Oracle(DeskCase):
    """The fixture is what the product checks assume. These pass on main."""

    def test_the_room_plays_at_level_50(self):
        self.desk.enter()
        self.assertEqual(self.desk.music(), 'Playing')
        self.assertTrue(self.near(self.desk.level()), self.desk.level())

    def test_an_undisturbed_wind_down_fades_and_stops_the_music(self):
        desk = self.desk
        desk.half_way()
        self.assertEqual(desk.timers(), ['wind_down'])
        player, _ = desk.level()
        self.assertTrue(10 <= player <= 40, 'half-way the player is at %s' % player)
        self.assertTrue(desk.wait(lambda: desk.music() == 'Stopped', WIND_S / 2 + END_S), desk.music())

    def test_cancelling_a_wind_down_restores_the_level(self):
        desk = self.desk
        desk.half_way()
        desk.send('wind_down', {'minutes': 0})
        self.assertEqual(desk.timers(), [])
        self.assertTrue(self.near(desk.level()), desk.level())

    def test_the_failing_ambience_fails(self):
        desk = self.desk
        desk.enter()
        desk.backend.ambience_error = AMBIENCE_ERROR
        desk.send('layer', SCORE)
        self.assertIn(AMBIENCE_ERROR, str((desk.inspect().get('errors') or {}).get('atmosphere')))


class WindDownAndPause(DeskCase):
    """UXQ-02 (criteria 7-9)."""

    def test_pause_then_play_half_way(self):
        self.desk.half_way()
        self.desk.send('quiet')
        self.desk.send('resume')
        self.honest('Pause then Play')

    def test_break_then_play_half_way(self):
        self.desk.half_way()
        self.desk.send('quiet', {'minutes': 10})
        self.desk.send('resume')
        self.honest('Break 10 min then Play')


class TimerOrder(DeskCase):
    """UXQ-05 (criterion 10)."""

    def running(self, first, second):
        desk = self.new_desk()
        desk.enter()
        commands = {'dim': ('layer', {'layer': 'picture', 'action': 'sequence', 'minutes': 30}),
                    'wind_down': ('wind_down', {'minutes': 30})}
        for name in (first, second):
            answer = desk.send(*commands[name])
            self.assertNotIn('refused', answer, '%s was refused: %s' % (name, answer))
        return desk.timers()

    def test_the_same_timers_run_whichever_was_chosen_first(self):
        dim_first = self.running('dim', 'wind_down')
        wind_first = self.running('wind_down', 'dim')
        self.assertEqual(dim_first, wind_first,
                         'Dim then Wind down runs %s; Wind down then Dim runs %s (defect UXQ-05)' % (dim_first, wind_first))


class AmbienceRetry(DeskCase):
    """UXQ-03 (criteria 13, 14)."""

    def failed_choice(self):
        desk = self.desk
        desk.enter()
        desk.backend.ambience_error = AMBIENCE_ERROR
        desk.send('layer', SCORE)
        return desk

    def ambience(self):
        return (self.desk.inspect().get('layers') or {}).get('atmosphere') or {}

    def test_retry_starts_the_choice_that_failed_once_the_cause_is_gone(self):
        desk = self.failed_choice()
        desk.backend.ambience_error = None
        answer = desk.send('layer', {'layer': 'atmosphere', 'action': 'retry'})
        desk.wait(lambda: self.ambience().get('status') == 'Playing', 3)
        ambience = self.ambience()
        self.assertEqual((ambience.get('status'), ambience.get('source_id')), ('Playing', SCORE['source_id']),
                         'retry did not start the room score that failed; the session answered %s and the ambience is %s '
                         '(defect UXQ-03)' % (answer, ambience))

    def test_retry_that_fails_again_keeps_the_failure(self):
        desk = self.failed_choice()
        answer = desk.send('layer', {'layer': 'atmosphere', 'action': 'retry'})
        time.sleep(.5)
        error = (desk.inspect().get('errors') or {}).get('atmosphere')
        self.assertTrue(error or 'refused' in answer,
                        'the cause is still there, yet after retry the session reports no ambience error and refused nothing: '
                        'the failed choice was dropped (answer %s; defect UXQ-03)' % (answer,))


if __name__ == '__main__':
    unittest.main(verbosity=2)
