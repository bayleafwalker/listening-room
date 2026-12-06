"""O16R implementation tests: the doorway's proposal and record, the chimes' rules in the controller, the chime's audio,
and the presenter's hour sentence. The acceptance author's oracles are in test_listening_o16r_oracles.py."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_listening_session import FakeBackend
import room_arrival
import room_session


class ChimeBackend(FakeBackend):
    def __init__(self):
        super().__init__()
        self.chimes, self.stopped = [], []

    def start_chime(self, kind, room_id, level):
        self.chimes.append((kind, room_id, level))
        return {'unit': 'chime-%d' % len(self.chimes), 'duration': 3.4 if kind == 'arrival' else 18.}

    def stop_chime(self, player):
        self.stopped.append(player)


def until(condition, seconds=6.):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(.02)
    return condition()


class Base(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.arrival_path = Path(self.folder.name) / 'arrival.json'
        self.backend = ChimeBackend()
        self.controller = self.make()

    def make(self):
        return room_session.Controller(self.backend, Path(self.folder.name) / 'controller', arrival_path=self.arrival_path)

    def tearDown(self):
        self.controller.close()
        self.folder.cleanup()

    def enter(self, room):
        self.controller.dispatch('enter', {'room_id': room})
        self.assertTrue(until(lambda: not self.controller.transition))
        self.controller.refresh()

    def log(self):
        return self.controller.arrival_status()['chimes']['log']


class Proposal(unittest.TestCase):
    def test_same_moment_same_room_and_rooms_follow_the_hour(self):
        import datetime as dt
        zone = 'Europe/Helsinki'
        day = dt.datetime(2026, 1, 15, 12, tzinfo=dt.timezone(dt.timedelta(hours=2)))
        rooms = set()
        for hour in range(24):
            moment = day.replace(hour=hour, minute=30)
            first, second = room_arrival.propose(moment, zone), room_arrival.propose(moment, zone)
            self.assertEqual(first, second)
            self.assertIn(first['room'], {r for seasons in room_arrival.CHOICES.values() for r in seasons.values()})
            rooms.add(first['room'])
        self.assertGreaterEqual(len(rooms), 3)

    def test_every_choice_is_a_builtin_room_with_a_reason(self):
        import room_catalogue
        ids = {room['id'] for room in room_catalogue.rooms()}
        for phase, seasons in room_arrival.CHOICES.items():
            self.assertEqual(set(seasons), {'winter', 'spring', 'summer', 'autumn'})
            for room in seasons.values():
                self.assertIn(room, ids)
                self.assertIn(room, room_arrival.LINE)

    def test_a_broken_time_zone_falls_back_to_the_clock(self):
        import room_hours
        from unittest import mock
        with mock.patch.object(room_hours, 'state', side_effect=OSError('no zone data')):
            value = room_arrival.propose()
        self.assertIn(value['phase'], ('night', 'day'))
        self.assertTrue(value['reason'])


class Doorway(Base):
    def test_fresh_state_is_pending_and_the_record_moves_forward_only(self):
        self.assertEqual(self.controller.arrival_status()['doorway']['state'], 'pending')
        self.controller.dispatch('arrival.seen', {})
        self.assertEqual(self.controller.doorway_state(), 'shown')
        self.controller.dispatch('arrival.resolve', {'outcome': 'dismissed'})
        self.controller.dispatch('arrival.seen', {})
        self.controller.dispatch('arrival.resolve', {'outcome': 'entered'})
        self.assertEqual(self.controller.doorway_state(), 'dismissed')
        with self.assertRaises(room_session.SessionError):
            self.controller.dispatch('arrival.resolve', {'outcome': 'nonsense'})
        self.controller.close()
        self.controller = self.make()
        self.assertEqual(self.controller.doorway_state(), 'dismissed')

    def test_a_window_closed_with_the_doorway_open_is_not_offered_again(self):
        self.controller.dispatch('arrival.seen', {})
        self.controller.close()
        self.controller = self.make()
        self.assertEqual(self.controller.doorway_state(), 'shown')

    def test_a_state_in_use_before_never_shows_it(self):
        self.enter('midnight-library')
        self.assertEqual(self.controller.doorway_state(), 'dismissed')
        self.controller.close()
        self.arrival_path.unlink(missing_ok=True)
        self.controller = self.make()
        self.assertEqual(self.controller.doorway_state(), 'dismissed')     # session.json still has the last room


class Chimes(Base):
    def test_entering_with_nothing_playing_rings_one_arrival_chime(self):
        self.enter('midnight-library')
        self.assertTrue(until(lambda: len(self.backend.chimes) == 1))
        kind, room, level = self.backend.chimes[0]
        self.assertEqual((kind, room), ('arrival', 'midnight-library'))
        self.assertAlmostEqual(level, .5)           # the room volume (100 %) times the music layer's 50
        entry = self.log()[0]
        self.assertEqual((entry['kind'], entry['outcome'], entry['duration']), ('arrival', 'played', 3.4))

    def test_the_room_already_on_now_and_other_starts_ring_nothing(self):
        self.enter('midnight-library')
        self.assertTrue(until(lambda: len(self.backend.chimes) == 1))
        self.enter('midnight-library')
        self.controller.dispatch('return', {})
        self.assertTrue(until(lambda: not self.controller.transition))
        time.sleep(1.)
        self.assertEqual(len(self.backend.chimes), 1)

    def test_a_room_change_while_music_plays_rings_after_the_music_started(self):
        self.enter('midnight-library')
        self.assertTrue(until(lambda: len(self.backend.chimes) == 1))
        self.enter('night-drive')
        self.assertTrue(until(lambda: len(self.backend.chimes) == 2))
        self.assertEqual(self.backend.chimes[1][1], 'night-drive')
        self.assertEqual([p['unit'] for p in self.backend.stopped], ['chime-1'])     # the first chime still rang: a new room ends it

    def test_silent_at_volume_zero_and_muted_and_never_delayed(self):
        self.controller.set_room_volume(0)
        self.enter('midnight-library')
        self.assertTrue(until(lambda: self.log()))
        self.assertEqual((self.log()[0]['outcome'], self.log()[0]['reason']), ('skipped', 'the room volume is 0'))
        self.controller.set_room_volume(60)
        time.sleep(1.)
        self.assertEqual(self.backend.chimes, [])
        self.assertEqual(len(self.log()), 1)

    def test_never_louder_than_the_room_volume(self):
        self.controller.set_room_volume(20)
        self.enter('midnight-library')
        self.assertTrue(until(lambda: self.backend.chimes))
        self.assertLessEqual(self.backend.chimes[0][2], .2)
        self.assertGreater(self.backend.chimes[0][2], 0)

    def test_the_switch_turns_both_off_at_once_and_survives_a_restart(self):
        self.controller.dispatch('settings', {'values': {'arrival_chimes': False}})
        self.assertFalse(self.controller.arrival_status()['chimes']['enabled'])
        self.assertFalse(self.controller.snapshot()['settings']['arrival_chimes'])
        self.enter('midnight-library')
        self.assertTrue(until(lambda: self.log()))
        self.assertEqual((self.log()[0]['outcome'], self.log()[0]['reason']), ('skipped', 'chimes are off'))
        self.assertEqual(self.backend.chimes, [])
        self.controller.close()
        self.controller = self.make()
        self.assertFalse(self.controller.arrival_status()['chimes']['enabled'])
        with self.assertRaises(room_session.SessionError):
            self.controller.dispatch('settings', {'values': {'arrival_chimes': 'yes'}})

    def test_the_closing_bell_rings_once_when_the_timer_runs_out(self):
        self.enter('midnight-library')
        self.assertTrue(until(lambda: len(self.backend.chimes) == 1))
        self.controller.dispatch('wind_down', {'minutes': .05})
        self.assertTrue(until(lambda: len(self.backend.chimes) == 2, 8))
        time.sleep(1.)
        self.assertEqual([c[0] for c in self.backend.chimes], ['arrival', 'closing'])
        self.assertEqual(self.log()[-1]['kind'], 'closing')

    def test_a_cancelled_timer_or_stop_rings_no_bell(self):
        self.enter('midnight-library')
        self.assertTrue(until(lambda: len(self.backend.chimes) == 1))
        self.controller.dispatch('wind_down', {'minutes': .05})
        self.controller.dispatch('wind_down', {'minutes': 0})
        time.sleep(3.5)
        self.controller.dispatch('wind_down', {'minutes': .05})
        self.controller.dispatch('stop', {})
        time.sleep(3.5)
        self.assertEqual([c[0] for c in self.backend.chimes], ['arrival'])

    def test_a_room_change_during_the_timer_rings_no_stale_bell(self):
        self.enter('midnight-library')
        self.assertTrue(until(lambda: len(self.backend.chimes) == 1))
        self.controller.dispatch('wind_down', {'minutes': .05})
        self.enter('night-drive')
        time.sleep(3.5)
        self.assertEqual([c[0] for c in self.backend.chimes], ['arrival', 'arrival'])


class Mid(Base):
    def test_a_mute_during_the_wait_is_honoured(self):
        # the chime waits ARRIVAL_EARLY_SECONDS after entering; muting the music layer in that time silences it
        self.controller.ARRIVAL_EARLY_SECONDS = .8
        self.controller.dispatch('enter', {'room_id': 'midnight-library'})
        time.sleep(.2)
        self.controller.active_or_pending = None
        with self.controller.lock:
            self.controller.room_volume = 0
        self.assertTrue(until(lambda: self.log(), 4))
        self.assertEqual((self.log()[0]['outcome'], self.backend.chimes), ('skipped', []))

    def test_a_failed_settings_save_restores_only_what_it_changed(self):
        from unittest import mock
        self.controller.dispatch('settings', {'values': {'arrival_chimes': False}})
        with mock.patch.object(self.controller, '_persist', side_effect=OSError('disk')):
            with self.assertRaises(OSError):
                self.controller.dispatch('settings', {'values': {'follow_hours': False}})
            self.assertFalse(self.controller.arrival.chimes)       # untouched by a change that did not name it
            with self.assertRaises(OSError):
                self.controller.dispatch('settings', {'values': {'arrival_chimes': True}})
        self.assertFalse(self.controller.arrival.chimes)
        self.controller.close()
        self.controller = self.make()
        self.assertFalse(self.controller.arrival.chimes)

    def test_a_corrupt_record_does_not_reopen_the_doorway_or_turn_chimes_on(self):
        self.controller.dispatch('arrival.resolve', {'outcome': 'dismissed'})
        self.controller.dispatch('settings', {'values': {'arrival_chimes': False}})
        self.arrival_path.write_text('{"doorway": "dism')
        self.assertEqual(self.controller.doorway_state(), 'dismissed')
        self.assertFalse(self.controller.arrival.chimes)
        self.controller.close()
        self.controller = self.make()                     # a fresh start on a damaged file
        self.assertEqual(self.controller.doorway_state(), 'dismissed')


class ChimeAudio(unittest.TestCase):
    def test_render_is_deterministic_and_bounded(self):
        import numpy as np
        import room_chime
        for kind in room_chime.KINDS:
            first, rate = room_chime.render(kind, 'night-drive')
            second, _ = room_chime.render(kind, 'night-drive')
            self.assertTrue(np.array_equal(first, second))
            self.assertLessEqual(np.max(np.abs(first)), 10 ** (-9 / 20) + 1e-9)
            self.assertAlmostEqual(len(first) / rate, room_chime.SECONDS[kind], places=2)
            self.assertLess(np.max(np.abs(first[-int(.02 * rate):])), 1e-3)
        with self.assertRaises(ValueError):
            room_chime.render('dinner')
        from unittest import mock
        with tempfile.TemporaryDirectory() as cache, mock.patch.dict(os.environ, {'XDG_CACHE_HOME': cache}):
            self.assertNotEqual(room_chime.file_for('arrival', 'a/b'), room_chime.file_for('arrival', 'ab'))


class PresenterHour(unittest.TestCase):
    def test_the_sentence_names_the_phase_and_the_season_and_nothing_else(self):
        import presenter
        os.environ['LISTENING_HOURS_AT'] = '2026-01-15T23:30:00+02:00 Europe/Helsinki'
        try:
            text = presenter.hour_context()
        finally:
            del os.environ['LISTENING_HOURS_AT']
        self.assertIn('night', text)
        self.assertIn('winter', text)
        self.assertFalse(any(word in text.lower() for word in ('lat', 'lon', 'helsinki')))


if __name__ == '__main__':
    unittest.main()
