"""Ownership, cancellation and failure controls for the shared room session."""
import copy
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_tree  # noqa: E402  (keeps a --source/--repo tree the caller already chose)
source_tree.use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')
import room_session as sessions
import session_client
import session_service


class FakeBackend:
    def __init__(self):
        self.state = {name: {'status': 'Stopped'} for name in ('music', 'atmosphere', 'picture')}
        self.calls = []
        self.fail_music = False
        self.fail_picture = False
        self.started = threading.Event()
        self.block = None
        self.picture_block = None
        self.picture_started = threading.Event()
        self.media = {}
        self.presenter_started = threading.Event()
        self.presenter_stopped = threading.Event()

    def layers(self):
        return copy.deepcopy(self.state)

    def start_music(self, source, cancel):
        self.started.set()
        if self.block:
            self.block.wait(2)
        if cancel.is_set():
            raise ValueError('Cancelled before source commit')
        if self.fail_music:
            raise ValueError('Station could not load')
        if source.get('reference', {}).get('provider') == 'jellyfin':
            source = dict(source, id='jellyfin-' + source['reference']['id'], name=source['reference']['name'])
        self.media = {}
        self.calls.append(('start_music', source['id']))
        self.state['music'] = {'status': 'Playing', 'source_id': source['id'], 'name': source['name'], 'volume': 50, 'muted': False}
        return source

    def start_verified_music(self, source, cancel, audio_file, player_unit=None):
        return self.start_music(source, cancel)

    def media_details(self):
        return copy.deepcopy(self.media)

    def start_presenter(self, segment, level, muted):
        self.calls.append(('start_presenter', segment.get('duration'), level, muted))
        self.presenter_started.set()
        return {'unit': 'presenter-test'}

    def stop_presenter(self, unit):
        if unit:
            self.calls.append(('stop_presenter', unit))
            self.presenter_stopped.set()

    def presenter_control(self, unit, action, value):
        self.calls.append(('presenter_control', action, value))

    def music_control(self, action, value=None):
        self.calls.append(('music', action, value))
        self._control('music', action, value)

    def start_atmosphere(self, selection, cancel):
        if cancel.is_set():
            raise ValueError('Cancelled')
        self.calls.append(('start_atmosphere', copy.deepcopy(selection)))
        self.state['atmosphere'] = dict(selection, status='Stopped' if selection.get('kind') == 'none' else 'Playing')

    def atmosphere_control(self, action, value=None):
        self.calls.append(('atmosphere', action, value))
        self._control('atmosphere', action, value)

    def start_picture(self, picture, cancel=None):
        self.picture_started.set()
        if self.picture_block:
            self.picture_block.wait(2)
        if cancel is not None and cancel.is_set():
            raise ValueError('Picture start cancelled')
        if self.fail_picture:
            raise ValueError('No monitor')
        self.calls.append(('start_picture', copy.deepcopy(picture)))
        self.state['picture'] = dict(picture, status='Playing' if picture.get('enabled') else 'Stopped')

    def picture_control(self, action, value=None):
        self.calls.append(('picture', action, value))
        self._control('picture', action, value)

    def extra_video_control(self, action):
        self.calls.append(('owned_video', action))

    def _control(self, layer, action, value):
        if action in ('pause', 'play', 'stop'):
            self.state[layer]['status'] = {'pause': 'Paused', 'play': 'Playing', 'stop': 'Stopped'}[action]
        elif action in ('volume', 'muted'):
            self.state[layer][action] = value
        elif action == 'window':
            self.state[layer]['window_open'] = value
        elif action == 'mute':
            self.state[layer]['muted'] = not self.state[layer].get('muted', False)


class SessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        environment = mock.patch.dict(os.environ, {
            'XDG_CONFIG_HOME': str(Path(self.tmp.name) / 'config'),
            'XDG_STATE_HOME': str(Path(self.tmp.name) / 'state'),
            'XDG_CACHE_HOME': str(Path(self.tmp.name) / 'cache'),
        })
        environment.start()
        self.addCleanup(environment.stop)
        self.backend = FakeBackend()
        self.now = 1000.
        self.controller = sessions.Controller(self.backend, self.tmp.name, clock=lambda: self.now)
        self.addCleanup(self.controller.close)
        self.sources = [{'id': 'piano', 'name': 'Piano', 'kind': 'radio', 'url': 'https://example.test/piano'},
                        {'id': 'ambient', 'name': 'Ambient', 'kind': 'radio', 'url': 'https://example.test/ambient'}]
        self.rooms = [{'id': 'library', 'name': 'Midnight library', 'source_id': 'piano', 'view_id': 'room-library',
                       'poster_path': '/artwork/library.jpg', 'accent': '#c79b68'},
                      {'id': 'north', 'name': 'Northern quiet', 'source_id': 'ambient', 'view_id': 'room-north'}]
        for patch in (mock.patch.object(sessions.hub, 'sources', return_value=self.sources),
                      mock.patch.object(sessions.room_catalogue, 'rooms', return_value=self.rooms),
                      mock.patch.object(self.controller, '_home_action'),
                      mock.patch.object(self.controller, '_route_preferred')):
            patch.start()
            self.addCleanup(patch.stop)

    def test_room_transport_pauses_presenter_slot_without_spending_its_remaining_time(self):
        station = {'id': 'spoken-links', 'presenter': {'enabled': True,
                   'budget': {'every_tracks': 4, 'max_seconds': 5}}}
        self.controller.active = {'id': 'room', 'music': {'station': station}}
        self.controller.program = mock.Mock(station=station)
        self.controller.station_history = [{'tracks': [{'id': 'one'}]}]
        self.controller.presenter_slot = {'state': 'ready', 'segment': {'text': 'Words', 'sources': [], 'outcome': 'played',
            'duration': .3, '_max_seconds': 5, '_audio_path': '', '_station_id': station['id']}}
        self.controller.queue_step = mock.Mock()
        self.controller._presenter_then_next(self.controller.generation)
        with self.controller.presenter_pause:
            self.assertTrue(self.controller.presenter_pause.wait_for(
                lambda: self.controller.presenter_unit is not None, timeout=1))
        self.controller.transport('pause')
        time.sleep(.35)
        self.assertFalse(self.backend.presenter_stopped.is_set())
        self.assertIn(('presenter_control', 'pause', None), self.backend.calls)
        self.controller.transport('play')
        self.assertTrue(self.backend.presenter_stopped.wait(1))
        self.assertIn(('presenter_control', 'play', None), self.backend.calls)
        deadline = time.monotonic() + 1
        while not self.controller.queue_step.called and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertEqual(self.controller.queue_step.call_count, 1)

    def test_entry_cancel_stops_presenter_and_discards_prepared_work(self):
        audio = Path(self.tmp.name) / 'prepared.wav'
        audio.write_bytes(b'prepared')
        self.controller.presenter_unit = {'unit': 'presenter-test'}
        self.controller.presenter_slot = {'state': 'ready', 'segment': {'_audio_path': str(audio), 'text': 'Prepared'}}
        self.controller.entry = {'id': 7, 'name': 'Next room', 'state': 'connecting'}
        self.controller.entry_before = {'id': 7, 'active': False}
        self.controller.transition = {'kind': 'enter', 'id': 7}
        result = self.controller.cancel_entry({'id': 7})
        self.assertTrue(result['cancelled'])
        self.assertIn(('stop_presenter', {'unit': 'presenter-test'}), self.backend.calls)
        self.assertFalse(audio.exists())
    def settle(self):
        self.controller.worker.submit(lambda: None).result(timeout=3)
        self.controller.refresh()

    def enter(self, identity='library', **kwargs):
        self.controller.enter(dict(room_id=identity, **kwargs))
        self.settle()

    def test_pixel_scene_changes_only_the_view_and_survives_saving(self):
        import ambience
        import next_model
        import next_rooms_model
        self.enter()
        self.controller.active['picture'].update(preset_id='pasted-link', url='https://example.test/old')
        self.backend.calls.clear()
        self.controller.layer({'action': 'select', 'layer': 'picture', 'preset_id': 'pixel-talvisatama'})
        self.assertEqual([call[0] for call in self.backend.calls], ['start_picture'])
        saved = self.controller.save({'name': 'Winter library'})['variant']
        self.assertEqual(saved['picture']['preset_id'], 'pixel-talvisatama')
        self.assertNotIn('url', saved['picture'])
        self.assertEqual(saved['music']['source_id'], 'piano')
        self.assertEqual(self.controller.variants()[0]['picture'], saved['picture'])
        snapshot = self.controller.snapshot()
        self.assertEqual(snapshot['accessibility']['scene']['name'], 'Talvisatama')
        self.assertEqual(next_model.mix_rows(snapshot)[2]['source'], 'Talvisatama')
        presets = ambience.presets()
        assets = next_model.scene_assets(saved, presets)
        plate = assets['still']
        self.assertEqual(plate, assets['loop'])
        self.assertTrue(Path(plate).is_file())
        self.assertEqual(next_model.hero(snapshot, self.rooms)['poster'], plate)
        card = next_rooms_model.saved_entry(saved, self.rooms, self.sources)
        self.assertEqual(card['poster'], plate)
        card['recipe']['picture']['still'] = True
        self.assertIn('still', next_rooms_model.preview(card, snapshot)['scene'])
        self.assertEqual(card['accent'], next_model.now_model(snapshot)['accent'])
        saved['picture']['enabled'] = False
        self.assertIsNone(next_model.scene_assets(saved, presets)['loop'])
        self.controller.layer({'action': 'select', 'layer': 'picture', 'preset_id': 'room-library'})
        self.assertEqual(next_model.hero(self.controller.snapshot(), self.rooms)['poster'], '/artwork/library.jpg')

    def test_enter_is_explicit_and_save_roundtrips_all_three_layers(self):
        self.assertIsNone(self.controller.snapshot()['active'])
        self.assertEqual(self.backend.calls, [])
        self.enter(atmosphere={'kind': 'local', 'source_id': 'rain', 'volume': 18,
                               'muted': False, 'window_open': 40},
                   picture={'still': True, 'placement': 'pip', 'display': 'DP-1'})
        self.backend.state['music']['volume'] = 31
        self.backend.state['atmosphere']['volume'] = 12
        self.controller.refresh()
        saved = self.controller.save({'name': 'Midnight Library · Rainy reading'})['variant']
        self.assertEqual(saved['music']['source_id'], 'piano')
        self.assertEqual(saved['music']['volume'], 31)
        self.assertEqual(saved['atmosphere']['source_id'], 'rain')
        self.assertEqual(saved['atmosphere']['volume'], 12)
        self.assertEqual(saved['atmosphere']['window_open'], 40)
        self.assertEqual(saved['picture'], {'preset_id': 'room-library', 'enabled': True,
                         'still': True, 'placement': 'pip', 'display': 'DP-1'})
        before = list(self.backend.calls)
        reopened = sessions.Controller(self.backend, self.tmp.name)
        self.addCleanup(reopened.close)
        self.assertIsNone(reopened.snapshot()['active'])
        self.assertEqual(reopened.snapshot()['last_session']['id'], saved['id'])
        self.assertEqual(before, self.backend.calls, 'Reopening must not autoplay')

    def test_failed_music_load_keeps_previous_active_room(self):
        self.enter()
        self.backend.fail_music = True
        self.enter('north')
        snapshot = self.controller.snapshot()
        self.assertEqual(snapshot['active']['id'], 'library')
        self.assertEqual(snapshot['layers']['music']['source_id'], 'piano')
        self.assertIn('could not load', snapshot['errors']['music'])

    def test_missing_source_fails_before_invalidating_or_playback(self):
        self.enter()
        original = self.controller.generation
        with self.assertRaisesRegex(sessions.SessionError, 'source unavailable'):
            self.controller.enter({'music': {'source_id': 'missing'}})
        self.assertEqual(original, self.controller.generation)
        self.assertEqual(self.controller.active['id'], 'library')

    def test_quiet_cancels_pending_entry_before_its_music_commit(self):
        self.enter()
        self.backend.block = threading.Event()
        self.backend.started.clear()
        self.controller.enter({'room_id': 'north'})
        self.assertTrue(self.backend.started.wait(1))
        result = self.controller.quiet(10)
        self.backend.block.set()
        self.settle()
        self.assertEqual(result['paused'], ['music', 'picture'])
        self.assertEqual(self.controller.active['id'], 'library')
        self.assertEqual(self.backend.state['music']['status'], 'Paused')
        self.assertNotIn(('start_music', 'ambient'), self.backend.calls)

    def test_timed_quiet_only_offers_resume_and_never_resumes_itself(self):
        self.enter(atmosphere={'kind': 'local', 'source_id': 'rain'})
        self.controller.quiet(10)
        self.now += 601
        self.controller.refresh()
        snapshot = self.controller.snapshot()
        self.assertTrue(snapshot['resume_offer']['ready'])
        self.assertEqual(snapshot['layers']['music']['status'], 'Paused')
        self.controller.resume()
        self.assertEqual(self.backend.state['music']['status'], 'Playing')
        self.assertIsNone(self.controller.resume_offer)

    # ---- O10 control: one room transport, per-layer pause, visible start failures ----------------------

    def playing_room(self):
        self.enter(atmosphere={'kind': 'local', 'source_id': 'rain'})
        self.assertEqual(self.backend.state['atmosphere']['status'], 'Playing')

    def statuses(self):
        return {name: self.backend.state[name]['status'] for name in ('music', 'atmosphere')}

    def test_room_pause_then_resume_restores_exactly_what_played(self):
        self.playing_room()
        self.controller.dispatch('transport', {'action': 'toggle'})
        self.assertEqual(self.statuses(), {'music': 'Paused', 'atmosphere': 'Paused'})
        self.assertEqual(set(self.controller.resume_offer['layers']), {'music', 'atmosphere', 'picture'})
        self.controller.dispatch('transport', {'action': 'toggle'})
        self.assertEqual(self.statuses(), {'music': 'Playing', 'atmosphere': 'Playing'})
        self.assertIsNone(self.controller.resume_offer)

    def test_a_layer_paused_on_its_own_stays_paused_when_the_room_resumes(self):
        self.playing_room()
        self.controller.layer({'layer': 'music', 'action': 'pause'})
        self.settle()
        self.assertTrue(self.controller.audible(), 'ambience still sounds, so the room still pauses')
        self.controller.dispatch('transport', {'action': 'pause'})
        self.assertEqual(self.controller.resume_offer['layers'], ['atmosphere', 'picture'])
        self.controller.dispatch('transport', {'action': 'play'})
        self.assertEqual(self.statuses(), {'music': 'Paused', 'atmosphere': 'Playing'})

    def test_a_layer_resumed_during_room_pause_leaves_the_offer_and_a_second_pause_keeps_the_rest(self):
        self.playing_room()
        self.controller.quiet()
        self.controller.layer({'layer': 'atmosphere', 'action': 'play'})
        self.settle()
        self.assertEqual(self.controller.resume_offer['layers'], ['music', 'picture'])
        self.controller.quiet()     # the room is audible again: Pause adds to the offer, never erases it
        self.assertEqual(self.controller.resume_offer['layers'], ['music', 'atmosphere', 'picture'])
        self.controller.resume()
        self.assertEqual(self.statuses(), {'music': 'Playing', 'atmosphere': 'Playing'})

    def test_repeated_quiet_keeps_the_offer(self):
        self.playing_room()
        self.controller.quiet()
        first = list(self.controller.resume_offer['layers'])
        self.controller.quiet()
        self.assertEqual(self.controller.resume_offer['layers'], first)

    def test_room_play_resumes_layers_paused_one_by_one_when_there_is_no_offer(self):
        self.playing_room()
        for layer in ('music', 'atmosphere'):
            self.controller.layer({'layer': layer, 'action': 'pause'})
        self.settle()
        self.assertIsNone(self.controller.resume_offer)
        self.controller.dispatch('transport', {'action': 'toggle'})
        self.assertEqual(self.statuses(), {'music': 'Playing', 'atmosphere': 'Playing'})

    def test_a_layer_stopped_during_room_pause_is_not_resumed(self):
        self.playing_room()
        self.controller.quiet()
        self.controller.layer({'layer': 'atmosphere', 'action': 'stop'})
        self.settle()
        self.controller.resume()
        self.assertEqual(self.statuses(), {'music': 'Playing', 'atmosphere': 'Stopped'})

    def test_room_play_with_nothing_to_resume_enters_the_room_again(self):
        self.enter()
        self.controller.layer({'layer': 'music', 'action': 'stop'})
        self.settle()
        before = len([c for c in self.backend.calls if c[0] == 'start_music'])
        self.controller.dispatch('transport', {'action': 'play'})
        self.settle()
        self.assertEqual(len([c for c in self.backend.calls if c[0] == 'start_music']), before + 1)
        self.assertEqual(self.backend.state['music']['status'], 'Playing')

    def test_transport_without_a_room_says_so(self):
        with self.assertRaisesRegex(sessions.SessionError, 'Choose a room'):
            self.controller.dispatch('transport', {'action': 'toggle'})
        with self.assertRaisesRegex(sessions.SessionError, 'toggle, pause or play'):
            self.controller.dispatch('transport', {'action': 'stop'})

    def test_transport_runs_at_once_like_quiet(self):
        self.assertTrue(sessions.ACTIONS['transport'].runs_immediately({'action': 'pause'}))

    def test_a_failed_start_from_idle_where_nothing_starts_is_recorded_under_the_room_it_tried(self):
        self.backend.fail_music = self.backend.fail_picture = True
        reply = self.controller.enter({'room_id': 'north'})
        self.settle()
        entry = self.controller.snapshot()['entry']
        self.assertIsNone(self.controller.snapshot()['active'])
        self.assertEqual(entry, {'id': reply['id'], 'name': 'Northern quiet', 'state': 'failed',
                                 'error': 'Station could not load', 'kept': None})

    def test_from_idle_a_room_whose_music_fails_is_entered_with_the_rest_playing(self):
        # Coordinator decision (O10 criterion 1): each layer fails on its own.
        self.backend.fail_music = True
        reply = self.controller.enter({'room_id': 'north', 'atmosphere': {'kind': 'local', 'source_id': 'rain'}})
        self.settle()
        snapshot = self.controller.snapshot()
        self.assertEqual(snapshot['active']['id'], 'north')
        self.assertEqual(snapshot['errors']['music'], 'Station could not load')
        self.assertEqual(snapshot['entry']['id'], reply['id'])
        self.assertEqual((snapshot['entry']['state'], snapshot['entry']['music_error']), ('started', 'Station could not load'))
        self.assertEqual(self.backend.state['atmosphere']['status'], 'Playing')
        self.assertEqual(self.backend.state['music']['status'], 'Stopped')
        self.backend.fail_music = False
        self.controller.layer({'layer': 'music', 'action': 'retry'})
        self.settle()
        self.assertEqual(self.backend.state['music']['status'], 'Playing')
        self.assertNotIn('music', self.controller.snapshot()['errors'])

    def test_a_failed_start_while_another_room_plays_keeps_it_and_names_both(self):
        self.enter()
        self.backend.fail_music = True
        reply = self.controller.enter({'room_id': 'north'})
        self.settle()
        snapshot = self.controller.snapshot()
        self.assertEqual(snapshot['active']['id'], 'library')
        self.assertEqual(snapshot['entry']['id'], reply['id'])
        self.assertEqual((snapshot['entry']['state'], snapshot['entry']['name'], snapshot['entry']['kept']),
                         ('failed', 'Northern quiet', 'Midnight library'))

    def test_a_successful_start_is_recorded_as_started(self):
        reply = self.controller.enter({'room_id': 'library'})
        self.settle()
        self.assertEqual(self.controller.snapshot()['entry'], {'id': reply['id'], 'name': 'Midnight library',
                                                               'state': 'started'})

    def test_new_room_invalidates_old_resume_offer(self):
        self.enter()
        self.controller.quiet()
        self.enter('north')
        with self.assertRaisesRegex(sessions.SessionError, 'no paused room'):
            self.controller.resume()

    def test_picture_failure_is_local_and_music_remains_active(self):
        self.backend.fail_picture = True
        self.enter()
        snapshot = self.controller.snapshot()
        self.assertEqual(snapshot['active']['id'], 'library')
        self.assertEqual(snapshot['layers']['music']['status'], 'Playing')
        self.assertEqual(snapshot['errors']['picture'], 'No monitor')
        self.assertNotIn('music', snapshot['errors'])

    def test_stopped_atmosphere_metadata_cannot_reappear_in_saved_recipe(self):
        self.enter()
        self.backend.state['atmosphere'] = {'status': 'Stopped', 'kind': 'local', 'source_id': 'old-rain',
                                             'volume': 20, 'muted': False}
        self.controller.refresh()
        saved = self.controller.save({'name': 'Quiet library'})['variant']
        self.assertEqual(saved['atmosphere']['kind'], 'none')
        self.assertNotIn('source_id', saved['atmosphere'])

    def test_invalid_interruption_does_not_pause_anything(self):
        self.enter()
        before = list(self.backend.calls)
        with self.assertRaises(sessions.SessionError):
            self.controller.quiet(float('nan'))
        self.assertEqual(before, self.backend.calls)

    def test_stop_uses_only_owned_layer_operations(self):
        self.enter(atmosphere={'kind': 'local', 'source_id': 'rain'})
        self.backend.calls.clear()
        self.controller.stop()
        self.assertEqual({row[0] for row in self.backend.calls}, {'music', 'atmosphere', 'picture', 'owned_video'})
        self.assertIsNone(self.controller.active)
        self.assertIsNotNone(self.controller.last_session)

    def test_reduced_motion_is_applied_to_new_rooms(self):
        self.controller.apply_settings({'reduced_motion': True, 'placement': 'here'})
        self.enter()
        self.assertTrue(self.controller.active['picture']['still'])
        self.assertEqual(self.controller.active['picture']['placement'], 'here')

    def test_picture_mode_change_and_atmosphere_do_not_restart_music(self):
        self.enter()
        self.backend.calls.clear()
        self.controller.dispatch('picture', {'action': 'still', 'still': True})
        self.controller.dispatch('atmosphere', {'kind': 'local', 'source_id': 'rain', 'volume': 15})
        self.assertFalse(any(row[0] == 'start_music' for row in self.backend.calls))
        self.assertTrue(self.controller.active['picture']['still'])
        self.assertEqual(self.controller.active['atmosphere']['source_id'], 'rain')

    def test_stop_during_picture_load_cannot_resurrect_late_picture(self):
        self.backend.picture_block = threading.Event()
        self.controller.enter({'room_id': 'library'})
        self.assertTrue(self.backend.picture_started.wait(1))
        self.controller.stop()
        self.backend.picture_block.set()
        self.settle()
        self.assertIsNone(self.controller.active)
        self.assertEqual(self.backend.state['picture']['status'], 'Stopped')
        self.assertEqual(self.backend.state['music']['status'], 'Stopped')

    def test_private_favorite_is_saved_only_by_source_reference(self):
        secret = 'secret-marker-must-never-be-copied'
        self.sources.append({'id': 'private-favorite', 'name': 'Private station', 'kind': 'radio',
                             'url': 'https://example.test/stream?token=' + secret})
        self.controller.enter({'music': {'source_id': 'private-favorite'}})
        self.settle()
        self.controller.save({'name': 'Private station room'})
        serialized = json.dumps(self.controller.snapshot())
        self.assertNotIn(secret, serialized)
        self.assertNotIn(secret, (Path(self.tmp.name) / 'session.json').read_text())
        self.assertNotIn(secret, (Path(self.tmp.name) / 'room-variants.json').read_text())
        self.assertEqual(self.controller.active['music']['source_id'], 'private-favorite')

    def test_library_relay_capability_is_not_persisted_or_exposed(self):
        ref = {'provider': 'jellyfin', 'id': 'abc', 'type': 'Audio', 'name': 'A track'}
        prepared = {'id': 'jellyfin-abc', 'kind': 'radio', 'name': 'A track', 'reference': ref,
                    'url': 'http://127.0.0.1:12345/private-relay-capability',
                    'mpv_options': ['--include=/private/auth.conf']}
        with mock.patch.object(self.backend, 'start_music', return_value=prepared):
            self.controller.dispatch('online', {'item': ref})
            self.settle()
        saved = self.controller.save({'name': 'Library room'})
        serialized = json.dumps(self.controller.snapshot()) + json.dumps(saved)
        self.assertNotIn('private-relay-capability', serialized)
        self.assertNotIn('auth.conf', serialized)
        self.assertEqual(self.controller.active['music']['reference'], ref)

    def test_repeated_disconnect_does_not_erase_original_resume_offer(self):
        self.enter()
        import audio_devices
        with mock.patch.object(audio_devices, 'poll_policy', return_value={'disconnect': True, 'call_active': False}):
            self.controller.poll_policy()
            first = copy.deepcopy(self.controller.resume_offer)
            self.controller.refresh()
            self.controller.poll_policy()
        self.assertEqual(first, self.controller.resume_offer)
        self.assertIn('music', first['layers'])

    def test_call_end_respects_volume_changed_during_call(self):
        self.enter(atmosphere={'kind': 'local', 'source_id': 'rain', 'volume': 20})
        self.controller.settings['duck_on_call'] = True
        import audio_devices
        with mock.patch.object(audio_devices, 'poll_policy', return_value={'call_active': True, 'duck': True}):
            self.controller.poll_policy()
        self.assertEqual(self.backend.state['music']['volume'], 10)
        self.assertEqual(self.backend.state['atmosphere']['volume'], 4)
        self.controller.layer({'layer': 'music', 'action': 'volume', 'value': 37})
        with mock.patch.object(audio_devices, 'poll_policy', return_value={'call_active': False}):
            self.controller.poll_policy()
        self.assertEqual(self.backend.state['music']['volume'], 37)
        self.assertEqual(self.backend.state['atmosphere']['volume'], 20)

    def test_browser_discovery_link_fails_before_picture_or_music_effects(self):
        before = list(self.backend.calls)
        with self.assertRaisesRegex(sessions.SessionError, 'cannot be sent'):
            self.controller.open_link({'url': 'https://www.youtube.com/results?search_query=piano', 'destination': 'picture'})
        self.assertEqual(before, self.backend.calls)

    def test_stale_queued_atmosphere_action_cannot_start_after_stop(self):
        generation, cancel = self.controller.generation, self.controller.cancel
        self.controller.stop()
        self.backend.calls.clear()
        result = self.controller.layer({'layer': 'atmosphere', 'action': 'select', 'kind': 'local', 'source_id': 'rain',
                                        '_request_generation': generation, '_cancel_event': cancel})
        self.assertIn('cancelled', result['message'])
        self.assertEqual(self.backend.calls, [])

    def enter_library_queue(self):
        queue = [{'provider': 'jellyfin', 'id': 'track1', 'type': 'Audio', 'name': 'First track'},
                 {'provider': 'jellyfin', 'id': 'track2', 'type': 'Audio', 'name': 'Second track'}]
        self.controller.enter({'music': {'reference': queue[0], 'source_id': 'jellyfin-track1',
                                         'name': 'First track', 'queue': queue, 'queue_index': 0}})
        self.settle()
        return queue

    def test_intentional_music_stop_does_not_advance_library_queue(self):
        self.enter_library_queue()
        before = len([call for call in self.backend.calls if call[0] == 'start_music'])
        self.controller.layer({'layer': 'music', 'action': 'stop'})
        self.settle()
        self.assertEqual(self.controller.active['music']['queue_index'], 0)
        self.assertEqual(self.backend.state['music']['status'], 'Stopped')
        self.assertEqual(before, len([call for call in self.backend.calls if call[0] == 'start_music']))

    def test_disappeared_player_does_not_advance_library_queue(self):
        self.enter_library_queue()
        self.backend.state['music']['status'] = 'Stopped'
        self.controller.refresh()
        self.settle()
        self.assertEqual(self.controller.active['music']['queue_index'], 0)
        self.assertEqual(self.backend.state['music']['status'], 'Stopped')

    def test_positive_eof_from_current_library_source_advances_queue(self):
        self.enter_library_queue()
        self.backend.state['music']['status'] = 'Paused'
        self.backend.media = {'eof_reached': True, 'seekable': True, 'position': 100, 'duration': 100}
        self.controller.refresh()
        self.settle()
        self.assertEqual(self.controller.active['music']['queue_index'], 1)
        self.assertEqual(self.backend.state['music']['source_id'], 'jellyfin-track2')
        self.assertEqual(self.backend.state['music']['status'], 'Playing')

    def test_eof_from_a_different_source_cannot_advance_current_library(self):
        self.enter_library_queue()
        self.backend.state['music'].update(status='Paused', source_id='some-other-source')
        self.backend.media = {'eof_reached': True}
        self.controller.refresh()
        self.settle()
        self.assertEqual(self.controller.active['music']['queue_index'], 0)

    def test_save_waits_behind_previously_accepted_layer_update(self):
        self.enter()
        started, release = threading.Event(), threading.Event()
        original = self.backend.music_control
        def slow_volume(action, value=None):
            if action == 'volume':
                started.set()
                release.wait(2)
            return original(action, value)
        service = session_service.Service(self.controller)
        with mock.patch.object(self.backend, 'music_control', side_effect=slow_volume):
            service.execute('layer', {'layer': 'music', 'action': 'volume', 'value': 23})
            self.assertTrue(started.wait(1))
            result = service.execute('save', {'name': 'After slider'})
            self.assertTrue(result['accepted'])
            self.assertEqual(self.controller.variants(), [])
            release.set()
            self.settle()
        self.assertEqual(self.controller.variants()[0]['music']['volume'], 23)

    def test_failed_routing_write_does_not_change_session_preferences(self):
        self.enter()
        import audio_devices
        before = copy.deepcopy(self.controller.settings)
        durable = (Path(self.tmp.name) / 'session.json').read_bytes()
        with mock.patch.object(audio_devices, 'configure', side_effect=PermissionError('Routing store is read-only')):
            with self.assertRaisesRegex(PermissionError, 'read-only'):
                self.controller.apply_settings({'preferred_output': 'headphones'})
        self.assertEqual(self.controller.settings, before)
        self.assertEqual((Path(self.tmp.name) / 'session.json').read_bytes(), durable)

    def test_failed_session_write_rolls_back_audio_preferences(self):
        self.enter()
        import audio_devices
        audio_devices.configure(preferred_output='speakers', pause_on_disconnect=False, duck_on_call=False)
        before = audio_devices.settings()
        session_before = copy.deepcopy(self.controller.settings)
        with mock.patch.object(self.controller, '_persist', side_effect=PermissionError('Session store is read-only')):
            with self.assertRaisesRegex(PermissionError, 'read-only'):
                self.controller.apply_settings({'preferred_output': 'headphones'})
        self.assertEqual(audio_devices.settings(), before)
        self.assertEqual(self.controller.settings, session_before)

    def test_failed_eof_advance_keeps_error_and_does_not_retry_in_a_loop(self):
        self.enter_library_queue()
        import audio_devices
        self.backend.state['music']['status'] = 'Paused'
        self.backend.media = {'eof_reached': True, 'seekable': True, 'position': 100, 'duration': 100}
        generation = self.controller.generation
        with mock.patch.object(audio_devices, 'configure', side_effect=PermissionError('Routing store is read-only')) as write:
            self.controller.refresh()
            self.settle()
            self.assertEqual(self.controller.active['music']['queue_index'], 0)
            self.assertIn('read-only', self.controller.errors['music'])
            self.assertEqual(self.controller.generation, generation + 1)
            self.controller.refresh()
            self.settle()
            self.assertEqual(self.controller.generation, generation + 1)
            write.assert_called_once()

    def test_routing_configuration_is_written_only_under_test_directory(self):
        import audio_devices
        self.controller.apply_settings({'preferred_output': None, 'pause_on_disconnect': True})
        path = Path(os.environ['XDG_CONFIG_HOME']) / 'listening-hub' / 'audio.json'
        self.assertTrue(path.is_relative_to(self.tmp.name))
        self.assertTrue(path.is_file())


class MprisTests(unittest.TestCase):
    def test_live_radio_never_advertises_skip_or_seek_even_if_decoder_seekable(self):
        values = session_service.mpris_values({'layers': {'music': {'status': 'Playing', 'source_id': 'piano', 'volume': 30}},
                                               'media': {'seekable': True, 'duration': 100, 'position': 10}})
        self.assertTrue(values['CanPause'])
        self.assertFalse(values['CanGoNext'])
        self.assertFalse(values['CanGoPrevious'])
        self.assertFalse(values['CanSeek'])
        self.assertEqual(values['Position'], 0)
        self.assertEqual(values['Volume'], .3)

    def test_known_seekable_video_exposes_position_and_stable_track_identity(self):
        snapshot = {'layers': {'music': {'status': 'Paused', 'source_id': 'youtube-video', 'title': 'A video'}},
                    'media': {'seekable': True, 'duration': 100, 'position': 10}}
        values = session_service.mpris_values(snapshot)
        self.assertTrue(values['CanSeek'])
        self.assertEqual(values['Position'], 10_000_000)
        self.assertEqual(values['Metadata']['mpris:length'], 100_000_000)
        self.assertEqual(values['Metadata']['mpris:trackid'], session_service.mpris_values(snapshot)['Metadata']['mpris:trackid'])

    def test_stopped_service_has_no_track_or_spurious_play_capability(self):
        values = session_service.mpris_values({'layers': {}})
        self.assertEqual(values['Metadata'], {})
        self.assertFalse(values['CanPlay'])
        self.assertFalse(values['CanPause'])


class MprisRoomTransportTests(unittest.TestCase):
    """MPRIS reports and drives the room, as the window's Play/Pause does."""
    def snapshot(self, music='Playing', ambience='Playing', **extra):
        value = {'active': {'id': 'library', 'name': 'Midnight library', 'music': {'source_id': 'piano', 'name': 'Piano'}},
                 'layers': {'music': {'status': music, 'source_id': 'piano', 'name': 'Piano', 'title': 'Nocturne'},
                            'atmosphere': {'status': ambience, 'kind': 'local', 'name': 'Rain on glass'}}}
        value.update(extra)
        return value

    def test_status_is_the_rooms(self):
        status = lambda snap: session_service.mpris_values(snap)['PlaybackStatus']
        self.assertEqual(status(self.snapshot(music='Paused')), 'Playing', 'ambience still sounds')
        self.assertEqual(status(self.snapshot(music='Stopped')), 'Playing')
        self.assertEqual(status(self.snapshot(music='Paused', ambience='Paused')), 'Paused')
        self.assertEqual(status(self.snapshot(music='Stopped', ambience='Stopped', resume_offer={'layers': ['music']})), 'Paused')
        self.assertEqual(status(self.snapshot(music='Stopped', ambience='Stopped')), 'Stopped')

    def test_metadata_names_the_room_and_what_plays(self):
        metadata = session_service.mpris_values(self.snapshot())['Metadata']
        self.assertEqual(metadata['xesam:title'], 'Nocturne')
        self.assertEqual(metadata['xesam:artist'], ['Piano'])
        self.assertEqual(metadata['xesam:album'], 'Midnight library')
        self.assertIn('Midnight library', metadata['xesam:comment'][0])
        only_ambience = session_service.mpris_values(self.snapshot(music='Stopped'))['Metadata']
        self.assertEqual(only_ambience['xesam:title'], 'Rain on glass')
        self.assertEqual(only_ambience['xesam:album'], 'Midnight library')

    def test_methods_send_the_room_transport(self):
        sent = []
        service = mock.Mock()
        service.execute.side_effect = lambda action, args: sent.append((action, args))
        snapshot = self.snapshot()
        service.controller.snapshot.return_value = snapshot
        mpris = session_service.Mpris.__new__(session_service.Mpris)
        mpris.service = mpris_service = service
        mpris.GLib = mock.Mock()
        invocation = mock.Mock()
        for method in ('Pause', 'PlayPause', 'Play', 'Stop'):
            mpris.method(None, None, None, session_service.PLAYER_INTERFACE, method, None, invocation)
        self.assertEqual(sent, [('transport', {'action': 'pause'}), ('transport', {'action': 'toggle'}),
                                ('transport', {'action': 'play'}), ('leave', {})])
        self.assertFalse(invocation.return_dbus_error.called, invocation.return_dbus_error.call_args)
        self.assertIs(mpris.service, mpris_service)


class ProtocolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'private' / 'session.sock'
        controller = mock.Mock()
        controller.dispatch.side_effect = lambda action, args: {'action': action, 'args': args}
        self.service = session_service.Service(controller)
        self.server, self.fd = session_service.make_server(self.path, self.service)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.server.shutdown()
        self.server.server_close()
        os.close(self.fd)

    def test_private_socket_roundtrip_and_single_instance_lock(self):
        self.assertEqual(self.path.stat().st_mode & 0o077, 0)
        self.assertEqual(session_client._exchange(self.path, 'inspect', {}, 1), {'action': 'inspect', 'args': {}})
        duplicate, descriptor = session_service.make_server(self.path, self.service)
        self.assertIsNone(duplicate)
        self.assertIsNone(descriptor)

    def test_malformed_request_is_rejected_without_dispatch(self):
        with socket.socket(socket.AF_UNIX) as connection:
            connection.connect(str(self.path))
            connection.sendall(b'{"action":"inspect","args":[1]}\n')
            response = json.loads(connection.recv(4096))
        self.assertFalse(response['ok'])
        self.service.controller.dispatch.assert_not_called()

    def test_unexpected_non_socket_path_is_never_replaced(self):
        path = self.path.parent / 'wrong.sock'
        path.write_text('keep me')
        with self.assertRaisesRegex(sessions.SessionError, 'unexpected'):
            session_service.make_server(path, self.service)
        self.assertEqual(path.read_text(), 'keep me')


if __name__ == '__main__':
    unittest.main()
