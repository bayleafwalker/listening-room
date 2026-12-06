"""O19H implementation tests: who started each play (chosen, station, other), the preferences inferred from chosen
plays and their corrections, the migration of the older station history, and the path to the MCP service over the
desktop link. The acceptance author's oracles are separate."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_listening_session import FakeBackend
from test_listening_stations import station, track
import desktop_link
import link_protocol
import mcp_service
import mcp_store
import play_history
import room_session
import station_engine


def chosen(history, artist, title='T', at=1., **extra):
    fields = dict({'kind': 'track', 'title': title, 'artist': artist, 'album': None, 'genres': [], 'station': None,
                   'room': 'Room', 'room_id': None, 'source_id': 'library', 'item': 'jellyfin:' + title,
                   'may_leave': True}, **extra)
    return history.record(fields, 'chosen', at)


class Model(unittest.TestCase):
    def test_preferences_come_from_chosen_plays_only(self):
        history = play_history.History({})
        chosen(history, 'Arvo Pärt', 'a')
        chosen(history, 'Arvo Pärt', 'b')
        fields = play_history.describe({'name': 'R', 'music': {'reference': dict(track(1), artist='Station Band')}}, True)
        for _ in range(5):
            history.record(fields, 'station', 2.)
            history.record(dict(fields, artist='Guest Band'), 'other', 3., by='Claude Code')
        rows = history.preferences()
        self.assertEqual([(row['key'], row['plays'], row['active'], row['basis']) for row in rows],
                         [('artist:arvo pärt', 2, True, 'chosen')])
        self.assertEqual(history.chosen_artists(), {'arvo pärt'})
        self.assertEqual(history.counts(), {'chosen': 2, 'station': 5, 'other': 5})
        self.assertEqual(history.listing(1)[0]['by'], 'Claude Code')
        self.assertIsNone(history.listing(1, 'station')[0]['by'])

    def test_a_continued_play_is_not_new_evidence(self):
        history = play_history.History({})
        chosen(history, 'A', 'a')
        history.record(dict(history.last(), title='b'), 'chosen', 2., continued=True)
        self.assertEqual(history.preferences(), [])

    def test_corrections_survive_and_can_be_cleared(self):
        history = play_history.History({})
        chosen(history, 'A', 'a')
        chosen(history, 'A', 'b')
        self.assertFalse(history.correct('artist:A', 'remove')['active'])
        self.assertEqual(history.chosen_artists(), set())
        self.assertTrue(history.correct('genre:Ambient', 'keep')['active'])
        again = play_history.History(json.loads(json.dumps(history.stored())))
        self.assertEqual({row['key']: row['verdict'] for row in again.preferences()},
                         {'artist:a': 'remove', 'genre:ambient': 'keep'})
        self.assertTrue(again.correct('artist:a', None)['active'])
        for key, verdict in (('artist:Unknown', 'remove'), ('mood:x', 'keep'), ('artist:A', 'sometimes'), (7, 'keep')):
            with self.assertRaises(play_history.HistoryError, msg=key):
                again.correct(key, verdict)

    def test_correcting_a_mark_changes_what_is_inferred(self):
        history = play_history.History({})
        first, second = chosen(history, 'A', 'a'), chosen(history, 'A', 'b')
        self.assertEqual(history.chosen_artists(), {'a'})
        corrected = history.mark(second['id'], 'other')
        self.assertTrue(corrected['corrected'])
        self.assertEqual(history.chosen_artists(), set())
        history.forget(first['id'])
        self.assertEqual(len(history.plays), 1)
        with self.assertRaises(play_history.HistoryError):
            history.mark('nope', 'chosen')

    def test_migration_keeps_every_track_of_the_old_station_history(self):
        old = [{'id': 'new', 'time': 200., 'station': {'id': 's', 'name': 'Evening'}, 'tracks': [track(3)]},
               {'id': 'old', 'time': 100., 'station': {'id': 's', 'name': 'Evening'}, 'tracks': [track(1), track(2)]},
               'junk', {'id': 'empty', 'tracks': None}]
        history = play_history.History(None, old)
        self.assertEqual([(play['title'], play['mark'], play['at'], play['station']) for play in history.plays],
                         [('Track 1', 'station', 100., 'Evening'), ('Track 2', 'station', 100., 'Evening'),
                          ('Track 3', 'station', 200., 'Evening')])
        self.assertEqual(len({play['id'] for play in history.plays}), 3)
        self.assertEqual(play_history.History(history.stored(), old).plays, history.plays)   # once only

    def test_a_local_only_play_leaves_without_its_title(self):
        history = play_history.History({})
        local = chosen(history, 'Channel', 'A video', may_leave=False, station='https://youtu.be/x')
        shared = play_history.outward(local)
        self.assertEqual((shared['title'], shared['artist'], shared['station'], shared['local_only'], shared['mark']),
                         (None, None, None, True, 'chosen'))
        self.assertEqual(play_history.outward(chosen(history, 'A', 'Song'))['title'], 'Song')


class Session(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

    def controller(self):
        controller = room_session.Controller(FakeBackend(), self.temp.name)
        self.addCleanup(controller.close)
        for name in ('_home_action', '_route_preferred'):
            patcher = mock.patch.object(controller, name)
            patcher.start()
            self.addCleanup(patcher.stop)
        return controller

    @staticmethod
    def settle(controller):
        controller.worker.submit(lambda: None).result(timeout=3)

    def plays(self, controller):
        return controller.dispatch('history.list', {})['plays']

    def test_rooms_are_marked_by_who_entered_them(self):
        controller = self.controller()
        controller.dispatch('enter', {'room_id': 'northern-quiet'})
        self.settle(controller)
        controller.dispatch('enter', {'room_id': 'night-drive', 'started_by': 'Claude Code'})
        self.settle(controller)
        self.assertEqual([(play['room'], play['mark'], play['by']) for play in self.plays(controller)],
                         [('Night drive', 'other', 'Claude Code'), ('Northern quiet', 'chosen', None)])
        self.assertEqual(controller.snapshot()['history_revision'], 2)
        with self.assertRaises(room_session.SessionError):
            controller.dispatch('history.list', {'mark': 'mine'})

    def test_a_station_marks_its_own_tracks_and_the_starter_marks_the_first(self):
        controller = self.controller()
        with mock.patch('online_services.jellyfin_queue', return_value=[track(1), track(2), track(3)]):
            saved = controller.dispatch('station.save', {'station': station()})['station']
            controller.dispatch('station.start', {'id': saved['id']})
            self.settle(controller)
            controller.refresh()
            controller.backend.media = {'eof_reached': True}
            controller.refresh()
            self.settle(controller)
            controller.dispatch('layer', {'layer': 'music', 'action': 'next', 'started_by': 'Claude Code'})
            self.settle(controller)
            controller.dispatch('station.start', {'id': saved['id'], 'started_by': 'Claude Code'})
            self.settle(controller)
        plays = self.plays(controller)
        self.assertEqual([play['mark'] for play in reversed(plays)], ['chosen', 'station', 'station', 'other'])
        self.assertTrue(all(play['station'] == saved['name'] and play['may_leave'] for play in plays))
        # The plays are in their own file, and a restart reads them back.
        stored = json.loads((Path(self.temp.name) / 'play-history.json').read_text())
        self.assertEqual(len(stored['plays']), 4)
        controller.close()
        self.assertEqual(len(self.plays(self.controller())), 4)

    def test_older_state_is_migrated_once_and_kept(self):
        old = {'version': 1, 'recent': ['northern-quiet'], 'station_memory': {}, 'settings': {},
               'station_history': [{'id': 'h1', 'time': 50., 'source_index': 0,
                                    'station': station_engine.normalize(station()), 'tracks': [track(1), track(2)]}]}
        Path(self.temp.name, 'session.json').write_text(json.dumps(old))
        controller = self.controller()
        self.assertEqual([(play['title'], play['mark']) for play in self.plays(controller)],
                         [('Track 2', 'station'), ('Track 1', 'station')])
        snapshot = controller.snapshot()
        self.assertEqual(snapshot['recent'], ['northern-quiet'])
        self.assertEqual(snapshot['station_recent'][0]['tracks'], [track(1), track(2)])
        controller.close()
        self.assertEqual(len(self.plays(self.controller())), 2)

    def test_corrections_reach_the_running_station(self):
        controller = self.controller()
        album = {'provider': 'jellyfin', 'id': 'al', 'type': 'MusicAlbum', 'name': 'Album', 'artist': 'A'}
        with mock.patch('online_services.jellyfin_queue', return_value=[dict(track(1), artist='A')]):
            for n in (1, 2):
                controller.dispatch('online', {'item': dict(album, id='al%d' % n)})
                self.settle(controller)
        listed = controller.dispatch('preferences.list', {})
        self.assertEqual([(row['key'], row['active']) for row in listed['preferences']], [('artist:a', True)])
        self.assertEqual(listed['basis'], 'chosen')
        controller.program = station_engine.Program(station(), [])
        answer = controller.dispatch('preferences.correct', {'key': 'artist:a', 'verdict': 'remove'})
        self.assertFalse(answer['preference']['active'])
        self.assertEqual(controller.program.chosen_artists, set())
        controller.dispatch('preferences.correct', {'key': 'artist:a', 'verdict': 'clear'})
        self.assertEqual(controller.program.chosen_artists, {'a'})
        play = self.plays(controller)[0]
        self.assertEqual(controller.dispatch('history.mark', {'id': play['id'], 'mark': 'other'})['play']['mark'], 'other')
        self.assertEqual(controller.dispatch('preferences.list', {})['preferences'], [])
        with self.assertRaises(room_session.SessionError):
            controller.dispatch('history.forget', {'id': 'missing'})

    def test_a_familiar_station_prefers_chosen_artists(self):
        definition = station()
        definition['preferences'] = {'familiarity': 'Familiar'}
        candidates = [dict(track(n), artist='Other') for n in range(1, 6)] + [dict(track(9), artist='Mine')]
        program = station_engine.Program(definition, candidates, seed=3)
        program.chosen_artists = {'mine'}
        program.retune()
        self.assertEqual(program.queue[0]['id'], '9')


class OverTheLink(unittest.TestCase):
    def desktop(self, calls):
        desktop = desktop_link.Desktop.__new__(desktop_link.Desktop)
        desktop.history, desktop.history_revision, desktop.history_changed = None, None, None

        def session(action, args):
            calls.append((action, args))
            if action == 'inspect' and 'history' in args:
                return {'history': {'plays': [], 'counts': {}, 'preferences': []}}
            return {'active': None, 'layers': {}}
        desktop._session = session
        return desktop

    def test_whatever_the_service_starts_is_someone_elses(self):
        calls = []
        desktop = self.desktop(calls)
        definition = {'id': 'svc-station-1', 'name': 'S', 'sources': [
            {'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': 'abc', 'type': 'MusicAlbum', 'name': 'An album'}}]}
        self.assertTrue(desktop.handle('play', {'station': definition, 'by': 'Claude Code'})[0])
        self.assertTrue(desktop.handle('play', {'room': {'room_id': 'night-drive'}})[0])
        self.assertTrue(desktop.handle('transport', {'action': 'next', 'by': 'see https://example.test'})[0])
        starters = [args.get('started_by') for action, args in calls if action in ('enter', 'layer')]
        self.assertEqual(starters, ['Claude Code', 'An MCP client', 'An MCP client'])

    def test_correct_is_a_closed_shape(self):
        calls = []
        desktop = self.desktop(calls)
        self.assertIn('correct', link_protocol.LINK_OPS)
        self.assertTrue(desktop.handle('correct', {'preference': 'artist:a', 'verdict': 'remove'})[0])
        self.assertTrue(desktop.handle('correct', {'play': 'p1', 'mark': 'station'})[0])
        self.assertTrue(desktop.handle('correct', {'play': 'p1', 'forget': True})[0])
        self.assertEqual([call for call in calls if call[0] != 'inspect'],
                         [('preferences.correct', {'key': 'artist:a', 'verdict': 'remove'}),
                          ('history.mark', {'id': 'p1', 'mark': 'station'}), ('history.forget', {'id': 'p1'})])
        del calls[:]
        for bad in ({}, {'preference': 'artist:a', 'verdict': 'always'}, {'play': 'p1', 'mark': 'mine'},
                    {'play': 'p1', 'mark': 'chosen', 'settings': {}}, {'play': 'p1', 'forget': False},
                    {'action': 'settings', 'jellyfin_token': 'x'}):
            self.assertFalse(desktop.handle('correct', bad)[0], bad)
        self.assertEqual(calls, [])

    def test_the_history_message_carries_no_local_title_and_no_evidence(self):
        plays = {'plays': [{'id': 'p1', 'at': 1., 'mark': 'chosen', 'kind': 'music', 'title': 'A video', 'room': 'Study',
                            'may_leave': False},
                           {'id': 'p2', 'at': 2., 'mark': 'other', 'by': 'Claude Code', 'kind': 'track', 'title': 'Song',
                            'artist': 'A', 'may_leave': True}], 'counts': {'chosen': 1, 'station': 0, 'other': 1}}
        preferences = {'preferences': [{'key': 'artist:a', 'kind': 'artist', 'name': 'A', 'plays': 2, 'verdict': None,
                                        'inferred': True, 'active': True, 'evidence': [{'title': 'secret'}]},
                                       {'key': 'artist:x', 'kind': 'artist', 'name': 'https://youtu.be/x', 'plays': 2}]}
        body = desktop_link.shared_history(plays, preferences)
        self.assertEqual([(play['title'], play['local_only']) for play in body['plays']], [(None, True), ('Song', False)])
        self.assertEqual([row['key'] for row in body['preferences']], ['artist:a'])
        self.assertNotIn('secret', json.dumps(body))


class FakeLink:
    session, closed = 'desk', None

    def __init__(self):
        self.status, self.history, self.requests = {'available': True}, None, []
        self.closed = mock.Mock(is_set=lambda: False)

    def request(self, op, args):
        self.requests.append((op, args))
        return {'ok': True, 'result': {'available': True}}


class Tools(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = mcp_store.Store(Path(self.temp.name) / 'state')
        self.links = mcp_service.Links(self.store)
        self.link = FakeLink()
        self.links.by_session['desk'] = self.link
        self.links.get = lambda session: self.links.by_session.get(session)

    def call(self, name, arguments, grants=('read', 'configure', 'perform'), targets=('desktop:desk',)):
        context = mcp_service.Context(self.store, self.links, {'name': 'Claude Code', 'grants': list(grants),
                                                             'targets': list(targets)})
        return mcp_service.call_tool({'name': name, 'arguments': arguments}, context)

    def test_grants(self):
        grants = {name: mcp_service.TOOLS[name].grant for name in ('play_history', 'list_preferences',
                                                                   'correct_preference', 'correct_play')}
        self.assertEqual(grants, {'play_history': 'read', 'list_preferences': 'read',
                                  'correct_preference': 'configure', 'correct_play': 'configure'})
        self.link.history = mcp_service._checked_history({})
        denied = self.call('correct_preference', {'target': 'desktop:desk', 'key': 'artist:a', 'verdict': 'remove'},
                           grants=('read', 'perform', 'compose'))
        self.assertTrue(denied['isError'])
        self.assertIn('no configure grant', denied['content'][0]['text'])
        self.assertTrue(self.call('play_history', {'target': 'desktop:desk'}, grants=('configure',))['isError'])
        self.assertTrue(self.call('play_history', {'target': 'desktop:other'})['isError'])
        self.assertTrue(self.call('correct_play', {'target': 'desktop:other', 'id': 'p', 'mark': 'chosen'})['isError'])
        self.assertEqual(self.link.requests, [])

    def test_read_answers_from_what_the_desktop_sent(self):
        self.assertIn('unavailable', self.call('play_history', {'target': 'desktop:desk'})['content'][0]['text'])
        self.link.history = mcp_service._checked_history({'plays': [
            {'id': 'p2', 'at': 2., 'mark': 'other', 'by': 'Claude Code', 'title': 'Song', 'secret': 'x'},
            {'id': 'p1', 'at': 1., 'mark': 'chosen', 'title': 'Mine'}, {'id': 'bad', 'at': 1., 'mark': 'mine'}, 7],
            'counts': {'chosen': 1, 'other': 1, 'station': 'many'},
            'preferences': [{'key': 'artist:a', 'kind': 'artist', 'name': 'A', 'plays': 2, 'inferred': True, 'active': True}]})
        answer = self.call('play_history', {'target': 'desktop:desk'})['structuredContent']
        self.assertEqual([(play['id'], play['mark']) for play in answer['plays']], [('p2', 'other'), ('p1', 'chosen')])
        self.assertEqual(answer['counts'], {'chosen': 1, 'station': 0, 'other': 1})
        self.assertNotIn('secret', json.dumps(answer))
        only = self.call('play_history', {'target': 'desktop:desk', 'mark': 'chosen', 'limit': 1})['structuredContent']
        self.assertEqual([play['id'] for play in only['plays']], ['p1'])
        self.assertTrue(self.call('play_history', {'target': 'desktop:desk', 'mark': 'mine'})['isError'])
        listed = self.call('list_preferences', {'target': 'desktop:desk'})['structuredContent']
        self.assertEqual((listed['basis'], listed['preferences'][0]['key']), ('chosen plays only', 'artist:a'))
        self.assertEqual(self.link.requests, [])

    def test_configure_sends_one_correction_and_play_names_the_client(self):
        self.call('correct_preference', {'target': 'desktop:desk', 'key': 'artist:a', 'verdict': 'remove'})
        self.call('correct_play', {'target': 'desktop:desk', 'id': 'p1', 'mark': 'station'})
        self.call('correct_play', {'target': 'desktop:desk', 'id': 'p1', 'forget': True})
        self.assertEqual(self.link.requests, [('correct', {'preference': 'artist:a', 'verdict': 'remove'}),
                                              ('correct', {'play': 'p1', 'mark': 'station'}),
                                              ('correct', {'play': 'p1', 'forget': True})])
        for bad in ({'key': 'artist:a', 'verdict': 'always'}, {'key': '', 'verdict': 'keep'}):
            self.assertTrue(self.call('correct_preference', dict(bad, target='desktop:desk'))['isError'])
        self.assertTrue(self.call('correct_play', {'target': 'desktop:desk', 'id': 'p1'})['isError'])
        self.assertEqual(len(self.link.requests), 3)
        self.call('transport', {'target': 'desktop:desk', 'action': 'next'})
        self.assertEqual(self.link.requests[-1], ('transport', {'action': 'next', 'by': 'Claude Code'}))


if __name__ == '__main__':
    unittest.main()
