"""UXQ-S implementation tests: timers that coexist and a wind-down that runs through a pause (UXQ-02, UXQ-05), the
ambience that failed and its Try again (UXQ-03), the presenter's need for a saved station (UXQ-06) and the active
room's state on Rooms (UXQ-09). The acceptance author's oracles are tests/test_listening_uxq_s_oracles.py; the
window's parts (the start bar, the mini player offline, where toasts go) are in the uxq-s probe."""
from pathlib import Path
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_listening_session as session_tests     # the module, so its own tests are not collected here again
import test_listening_next_model as model_tests
import next_model as model
import room_session as sessions

snapshot = model_tests.snapshot


def until(check, seconds=4.):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(.02)
    return bool(check())


class Timers(unittest.TestCase):
    setUp = session_tests.SessionTests.setUp
    enter = session_tests.SessionTests.enter
    settle = session_tests.SessionTests.settle

    def start(self):
        self.enter(atmosphere={'kind': 'local', 'source_id': 'rain'})
        self.settle()
        lighting = mock.patch.object(sessions.ambience, 'set_lighting')
        self.lighting = lighting.start()
        self.addCleanup(lighting.stop)

    def timers(self):
        return set(self.controller.snapshot()['timers'])

    def music_levels(self):
        return [call[2] for call in self.backend.calls if call[:2] == ('music', 'volume')]

    def test_dim_and_wind_down_coexist_in_either_order(self):
        self.start()
        self.controller.dispatch('layer', {'layer': 'picture', 'action': 'sequence', 'minutes': 30})
        self.controller.dispatch('wind_down', {'minutes': 30})
        self.assertEqual(self.timers(), {'dim', 'wind_down'})
        self.controller.dispatch('wind_down', {'minutes': 0})
        self.assertEqual(self.timers(), {'dim'})        # cancelling one leaves the other
        self.controller.dispatch('wind_down', {'minutes': 30})
        self.controller.dispatch('layer', {'layer': 'picture', 'action': 'sequence', 'minutes': 30})
        self.assertEqual(self.timers(), {'dim', 'wind_down'})

    def test_break_keeps_both_timers_and_adds_its_own(self):
        self.start()
        self.controller.dispatch('layer', {'layer': 'picture', 'action': 'sequence', 'minutes': 30})
        self.controller.dispatch('wind_down', {'minutes': 30})
        self.controller.dispatch('quiet', {'minutes': 10})
        self.assertEqual(self.timers(), {'dim', 'wind_down', 'break'})
        self.controller.dispatch('resume', {})
        self.assertEqual(self.timers(), {'dim', 'wind_down'})
        self.assertEqual(self.controller.snapshot()['transition']['kind'], 'wind_down')

    def test_a_wind_down_goes_on_through_pause_and_play_and_ends_the_music(self):
        self.start()
        self.controller.dispatch('wind_down', {'minutes': .04})     # 2.4 s
        self.controller.dispatch('quiet', {})
        self.assertIn('wind_down', self.timers())
        self.controller.dispatch('resume', {})
        self.assertTrue(until(lambda: self.backend.state['music']['status'] == 'Stopped', 6))
        self.assertEqual(self.music_levels()[-1], 0)
        self.assertNotIn('wind_down', self.timers())
        self.assertIsNone(self.controller.snapshot()['transition'])

    def test_a_wind_down_that_ends_while_paused_stops_the_music_and_leaves_play_nothing_to_restart(self):
        self.start()
        self.controller.dispatch('wind_down', {'minutes': .02})
        self.controller.dispatch('quiet', {})
        self.assertTrue(until(lambda: self.backend.state['music']['status'] == 'Stopped', 6))
        self.assertNotIn('music', (self.controller.snapshot()['resume_offer'] or {}).get('layers', []))
        self.controller.dispatch('resume', {})
        self.assertEqual(self.backend.state['music']['status'], 'Stopped')
        self.assertEqual(self.backend.state['atmosphere']['status'], 'Playing')

    def test_cancelling_a_wind_down_after_a_pause_restores_the_level(self):
        self.start()
        self.controller.dispatch('wind_down', {'minutes': 30})
        self.controller.dispatch('quiet', {})
        self.controller.dispatch('resume', {})
        self.controller.dispatch('wind_down', {'minutes': 0})
        self.assertEqual(self.music_levels()[-1], 50)
        self.assertEqual(self.timers(), set())
        count = len(self.backend.calls)
        time.sleep(.3)
        self.assertEqual([c for c in self.backend.calls[count:] if c[:2] == ('music', 'volume')], [])

    def test_pausing_or_stopping_one_layer_keeps_the_timers_and_stopping_the_music_ends_its_wind_down(self):
        self.start()
        self.controller.dispatch('layer', {'layer': 'picture', 'action': 'sequence', 'minutes': 30})
        self.controller.dispatch('wind_down', {'minutes': 30})
        self.controller.dispatch('layer', {'layer': 'atmosphere', 'action': 'pause'})
        self.controller.dispatch('layer', {'layer': 'atmosphere', 'action': 'stop'})
        self.assertEqual(self.timers(), {'dim', 'wind_down'})
        self.controller.dispatch('layer', {'layer': 'music', 'action': 'stop'})
        self.assertEqual(self.timers(), {'dim'})

    def test_a_pause_during_a_leave_keeps_the_leave_in_view_until_it_stops(self):
        # Review 2026-12-11: a pause cleared the leave from the snapshot while its fade ran on to the stop.
        self.start()
        self.controller.dispatch('leave', {'fade_seconds': 2})
        self.controller.dispatch('quiet', {})
        self.assertEqual((self.controller.snapshot()['transition'] or {}).get('kind'), 'leave')
        self.assertTrue(until(lambda: self.controller.snapshot()['active'] is None, 6))

    def test_a_new_room_and_stop_still_end_every_timer(self):
        self.start()
        self.controller.dispatch('layer', {'layer': 'picture', 'action': 'sequence', 'minutes': 30})
        self.controller.dispatch('wind_down', {'minutes': 30})
        self.enter('north')
        self.settle()
        self.assertEqual(self.timers(), set())
        self.controller.dispatch('wind_down', {'minutes': 30})
        self.controller.dispatch('stop', {})
        self.assertEqual(self.timers(), set())


class AmbienceAttempt(unittest.TestCase):
    setUp = session_tests.SessionTests.setUp
    enter = session_tests.SessionTests.enter
    settle = session_tests.SessionTests.settle
    CHOICE = {'layer': 'atmosphere', 'action': 'select', 'kind': 'local', 'source_id': 'score-library',
              'name': 'Room score · Midnight library'}

    def test_try_again_retries_the_ambience_that_failed_not_the_one_before_it(self):
        self.enter()
        self.settle()
        start = self.backend.start_atmosphere
        with mock.patch.object(self.backend, 'start_atmosphere', side_effect=ValueError('no sound device')):
            with self.assertRaises(ValueError):
                self.controller.layer(dict(self.CHOICE))
        self.assertEqual(self.controller.snapshot()['attempts'],
                         {'atmosphere': {'name': 'Room score · Midnight library', 'kind': 'local'}})
        self.assertEqual(self.controller.active['atmosphere'].get('kind', 'none'), 'none')
        self.backend.start_atmosphere = start
        self.controller.layer({'layer': 'atmosphere', 'action': 'retry'})
        started = [call[1] for call in self.backend.calls if call[0] == 'start_atmosphere'][-1]
        self.assertEqual((started['source_id'], started['name']), ('score-library', 'Room score · Midnight library'))
        self.assertEqual(self.controller.active['atmosphere']['source_id'], 'score-library')
        self.assertEqual(self.controller.snapshot()['attempts'], {})

    def test_a_new_room_forgets_the_attempt(self):
        self.enter()
        self.settle()
        with mock.patch.object(self.backend, 'start_atmosphere', side_effect=ValueError('no sound device')):
            with self.assertRaises(ValueError):
                self.controller.layer(dict(self.CHOICE))
        self.enter('north')
        self.settle()
        self.assertEqual(self.controller.snapshot()['attempts'], {})

    def test_the_mix_row_names_what_failed(self):
        value = snapshot(errors={'atmosphere': 'no sound device'},
                         attempts={'atmosphere': {'name': 'Room score · Midnight library', 'kind': 'local'}})
        value['active']['atmosphere'] = {'kind': 'none'}
        value['layers']['atmosphere'] = {'status': 'Stopped'}
        row = next(row for row in model.mix_rows(value) if row['layer'] == 'atmosphere')
        self.assertEqual((row['source'], row['detail'], row['state'], row['failed']),
                         ('Room score · Midnight library', 'Offline sound', 'couldn’t start', True))
        value['errors'] = {}        # an attempt with no failure (it is starting) changes nothing
        row = next(row for row in model.mix_rows(value) if row['layer'] == 'atmosphere')
        self.assertEqual(row['source'], 'None')


class Words(unittest.TestCase):
    def test_the_badge_follows_the_room(self):
        self.assertEqual(model.room_badge(snapshot()), 'Playing')
        paused = snapshot(resume_offer={'layers': ['music']})
        for layer in ('music', 'atmosphere'):
            paused['layers'][layer]['status'] = 'Paused'
        self.assertEqual(model.room_badge(paused), 'Paused')
        failed = snapshot(errors={'music': 'Station could not load'})
        for layer in ('music', 'atmosphere'):
            failed['layers'][layer]['status'] = 'Stopped'
        self.assertEqual(model.room_badge(failed), 'Couldn’t start')
        failed['errors'] = {}
        self.assertEqual(model.room_badge(failed), 'Not playing')

    def test_the_presenter_needs_a_saved_station(self):
        station = {'id': 'station-evening', 'name': 'Evening'}
        self.assertFalse(model.presenter_station(snapshot()))
        self.assertFalse(model.presenter_station(snapshot(station={'definition': station}, stations=[])))
        self.assertFalse(model.presenter_station(snapshot(station=None, stations=[station])))
        self.assertTrue(model.presenter_station(snapshot(station={'definition': station}, stations=[station])))


if __name__ == '__main__':
    unittest.main()
