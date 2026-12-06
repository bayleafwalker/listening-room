"""O19H implementation tests: the play history model, the session's marks for runs and queues, and the link's and the
service's argument checks. The acceptance author's oracles are tests/test_listening_o19h_oracles.py."""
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


def fields(name, artist=None, may_leave=True, station_name=None):
    return {'name': name, 'artist': artist, 'station': station_name, 'may_leave': may_leave, 'item': 'item-' + name}


class Model(unittest.TestCase):
    def test_taste_counts_chosen_plays_and_a_removed_artist_stays_removed(self):
        history = play_history.History({})
        history.record(fields('a', 'Mine'), 'chosen', 1.)
        history.record(fields('a', 'Mine'), 'chosen', 2.)
        history.record(fields('s', 'Theirs'), 'station', 3.)
        history.record(fields('g', 'Guest'), 'someone_else', 4., by='agent')
        taste = history.taste()
        self.assertEqual([(row['name'], row['plays'], row['removed']) for row in taste['artists']], [('Mine', 2, False)])
        self.assertEqual([(row['name'], row['play']) for row in taste['from_chosen']], [('a', history.plays[1]['id'])])
        self.assertEqual(taste['counts'], {'chosen': 2, 'station': 1, 'someone_else': 1})
        history.correct_taste(taste['artists'][0]['id'], True)
        history.record(fields('b', 'MINE'), 'chosen', 5.)
        again = play_history.History(json.loads(json.dumps(history.stored())))
        self.assertEqual([(row['plays'], row['removed']) for row in again.taste()['artists']], [(3, True)])
        self.assertEqual(again.taste()['from_chosen'], [])
        again.correct_taste(taste['artists'][0]['id'], False)
        self.assertEqual([row['name'] for row in again.taste()['from_chosen']], ['b', 'a'])

    def test_a_correction_keeps_the_attributed_mark_and_names_the_client(self):
        history = play_history.History({})
        play = history.record(fields('a', 'Mine'), 'station', 1.)
        fixed = history.correct(play['id'], 'chosen', 'curator')['play']
        self.assertEqual((fixed['mark'], fixed['attributed'], fixed['corrected'], fixed['corrected_by']),
                         ('chosen', 'station', True, 'curator'))
        self.assertEqual(set(fixed), set(play_history.PLAY_FIELDS))
        back = history.correct(play['id'], 'station', 'curator')['play']
        self.assertEqual((back['corrected'], back['corrected_by']), (False, None))
        for identity, mark in ((play['id'], 'Chosen'), ('nope', 'chosen'), (None, 'chosen'), (play['id'], None)):
            with self.assertRaises(play_history.HistoryError):
                history.correct(identity, mark)

    def test_what_leaves_carries_no_local_name(self):
        history = play_history.History({})
        history.record(fields('Local stream', 'Local artist', may_leave=False), 'chosen', 1.)
        history.record(fields('Library piece', 'Library artist'), 'chosen', 2.)
        sent = history.listing(leaving=True)['plays']
        self.assertEqual([(play['name'], play['artist']) for play in sent], [('Library piece', 'Library artist'), (None, None)])
        taste = history.taste(leaving=True)
        self.assertEqual(([row['name'] for row in taste['artists']], [row['name'] for row in taste['from_chosen']]),
                         (['Library artist'], ['Library piece']))
        self.assertEqual(taste['counts']['chosen'], 2)

    def test_client_names(self):
        self.assertEqual([play_history.client_name(value) for value in ('agent', '', 'x' * 65, 'two\nlines', 7, None, '  ')],
                         ['agent', None, None, None, None, None, None])

    def test_migration_orders_runs_by_time_and_skips_odd_entries(self):
        old = [{'id': 'new', 'time': 200., 'station': {'name': 'Evening'}, 'tracks': [track(3)]}, 'junk',
               {'id': 'old', 'time': 100., 'station': {'name': 'Morning'}, 'tracks': [track(1), 'odd', track(2)]},
               {'id': 'none', 'tracks': None}]
        history = play_history.History(None, old, lambda item: True)
        self.assertTrue(history.fresh)
        self.assertEqual([(play['name'], play['time'], play['station']) for play in history.listing()['plays']],
                         [('Track 3', 200., 'Evening'), ('Track 2', 100., 'Morning'), ('Track 1', 100., 'Morning')])
        self.assertTrue(all(play['migrated'] and play['mark'] == 'station' for play in history.plays))
        self.assertEqual(history.taste()['artists'], [])


class Session(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = [1000.]
        self.controller = room_session.Controller(FakeBackend(), self.temp.name, clock=self.tick)
        self.addCleanup(self.controller.close)
        for name in ('_home_action', '_route_preferred'):
            patcher = mock.patch.object(self.controller, name)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tick(self):
        self.now[0] += 1
        return self.now[0]

    def act(self, action, args=None):
        result = self.controller.dispatch(action, args or {})
        self.controller.worker.submit(lambda: None).result(timeout=3)
        return result

    def marks(self):
        return [(play['name'], play['mark'], play['by']) for play in reversed(self.act('history.list')['plays'])]

    def test_a_named_item_is_chosen_and_a_room_is_station(self):
        album = [dict(track(n), artist='A') for n in (1, 2, 3)]
        with mock.patch('online_services.jellyfin_queue', return_value=album):
            self.act('online', {'item': {'provider': 'jellyfin', 'id': 'al', 'type': 'MusicAlbum', 'name': 'Album'}})
            self.act('enter', {'room_id': 'northern-quiet'})
            self.act('return')
            self.act('enter', {'room_id': 'night-drive', 'link': True, 'client': 'agent'})
        marks = self.marks()
        self.assertEqual([mark for _, mark, _ in marks], ['chosen', 'station', 'someone_else'])
        self.assertEqual(marks[-1][2], 'agent')
        self.assertEqual(self.controller.snapshot()['history']['total'], 3)

    def test_a_guest_run_stays_the_guests_until_the_listener_starts_something(self):
        with mock.patch('online_services.jellyfin_queue', return_value=[track(1), track(2), track(3), track(4)]):
            saved = self.act('station.save', {'station': station()})['station']
            self.act('station.start', {'id': saved['id'], 'link': True, 'client': 'agent'})
            self.act('layer', {'layer': 'music', 'action': 'next'})
            self.act('station.play_next', {'item': dict(track(9), artist='Mine')})
            self.act('layer', {'layer': 'music', 'action': 'next'})
            self.act('layer', {'layer': 'music', 'action': 'next'})
            self.act('station.start', {'id': saved['id']})
        self.assertEqual([(mark, by) for _, mark, by in self.marks()],
                         [('someone_else', 'agent'), ('someone_else', 'agent'), ('chosen', None), ('someone_else', 'agent'),
                          ('station', None)])
        self.assertEqual([row['name'] for row in self.act('taste.list')['artists']], ['Mine'])

    def test_refused_corrections_write_nothing(self):
        self.act('enter', {'room_id': 'northern-quiet'})
        path = Path(self.temp.name) / 'play-history.json'
        before = path.read_bytes()
        for action, args in (('history.correct', {'id': 'nope', 'mark': 'chosen'}), ('history.correct', {'mark': 'chosen'}),
                             ('taste.correct', {'id': 'nope', 'removed': True}), ('taste.correct', {'id': 7, 'removed': 'yes'}),
                             ('history.list', {'limit': 'all'})):
            with self.assertRaises(room_session.SessionError, msg=action):
                self.controller.dispatch(action, args)
        self.assertEqual(path.read_bytes(), before)
        play = self.act('history.list')['plays'][0]
        self.act('history.correct', {'id': play['id'], 'mark': 'chosen'})
        self.assertIn('"corrected": true', path.read_text())


class Link(unittest.TestCase):
    def desktop(self, calls, answer=None):
        desktop = desktop_link.Desktop.__new__(desktop_link.Desktop)

        def session(action, args):
            calls.append((action, args))
            return answer if action != 'inspect' else {'active': None, 'layers': {}}
        desktop._session = session
        return desktop

    def test_a_link_play_always_carries_the_link_flag(self):
        calls = []
        desktop = self.desktop(calls)
        self.assertEqual(link_protocol.LINK_OPS[3:], ('history', 'taste', 'history.correct', 'taste.correct'))
        for extra in ({'client': 'agent'}, {'client': {'x': 1}, 'link': False, 'mark': 'chosen', '_play': None}):
            self.assertTrue(desktop.handle('play', dict({'room': {'room_id': 'night-drive'}}, **extra))[0])
        entered = [args for action, args in calls if action == 'enter']
        self.assertEqual(entered, [{'room_id': 'night-drive', 'link': True, 'client': 'agent'},
                                   {'room_id': 'night-drive', 'link': True, 'client': None}])

    def test_history_ops_check_their_arguments_and_send_only_the_named_fields(self):
        calls = []
        play = dict.fromkeys(play_history.PLAY_FIELDS, None)
        play.update(id='p', name='Local', artist='Local artist', station='Local station', may_leave=False, secret='x')
        desktop = self.desktop(calls, {'play': play, 'plays': [play], 'total': 1})
        ok, result = desktop.handle('history.correct', {'id': 'p', 'mark': 'station', 'client': 'agent', 'name': 'Renamed'})
        self.assertTrue(ok)
        self.assertEqual(calls, [('history.correct', {'id': 'p', 'mark': 'station', 'client': 'agent', 'leaving': True})])
        self.assertEqual((result['play']['name'], result['play']['artist'], result['play']['station']), (None, None, None))
        self.assertNotIn('secret', result['play'])
        ok, result = desktop.handle('history', {'limit': 5})
        self.assertEqual((ok, result['plays'][0]['name'], result['total']), (True, None, 1))
        del calls[:]
        for op, args in (('history.correct', {'id': 'p', 'mark': 'deleted'}), ('history.correct', {'id': ['p'], 'mark': 'station'}),
                         ('taste.correct', {'id': 'a', 'removed': 'yes'}), ('taste.correct', {'removed': True}),
                         ('history', {'limit': 'all'}), ('history.forget', {'id': 'p'}), ('taste.reset', {})):
            self.assertFalse(desktop.handle(op, args)[0], op)
        self.assertEqual(calls, [])


class FakeLink:
    session = 'desk'

    def __init__(self):
        self.status, self.requests = {'available': True}, []
        self.closed = mock.Mock(is_set=lambda: False)

    def request(self, op, args):
        self.requests.append((op, args))
        return {'ok': True, 'result': {'play': {'id': args.get('id'), 'mark': args.get('mark')}, 'extra': 'dropped'}}


class Tools(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = mcp_store.Store(Path(self.temp.name) / 'state')
        self.links = mcp_service.Links(self.store)
        self.link = FakeLink()
        self.links.get = lambda session: self.link if session == 'desk' else None

    def call(self, name, arguments, grants=('read', 'configure')):
        context = mcp_service.Context(self.store, self.links, {'name': 'curator', 'grants': list(grants),
                                                             'targets': ['desktop:desk']})
        return mcp_service.call_tool({'name': name, 'arguments': arguments}, context)

    def test_the_token_names_the_client_and_bad_arguments_stop_on_the_service(self):
        answer = self.call('correct_history', {'target': 'desktop:desk', 'id': 'p', 'mark': 'chosen', 'client': 'listener'})
        self.assertEqual(answer['structuredContent'], {'target': 'desktop:desk', 'play': {'id': 'p', 'mark': 'chosen'}})
        self.assertEqual(self.link.requests, [('history.correct', {'id': 'p', 'mark': 'chosen', 'client': 'curator'})])
        for name, arguments in (('correct_history', {'id': 'p', 'mark': 'deleted'}), ('correct_taste', {'id': 'a', 'removed': 1}),
                                ('list_history', {'limit': 0}), ('list_history', {'limit': True})):
            self.assertTrue(self.call(name, dict(arguments, target='desktop:desk')).get('isError'), name)
        self.assertTrue(self.call('correct_taste', {'target': 'desktop:desk', 'id': 'a', 'removed': True},
                                  grants=('read', 'perform', 'compose'))['isError'])
        self.assertEqual(len(self.link.requests), 1)


class Words(unittest.TestCase):
    def test_a_row_says_one_mark_and_offers_the_two_others(self):
        import next_listen_plays as plays
        now = 10_000.
        station = {'mark': 'station', 'station': 'Evening', 'artist': 'A', 'time': now, 'by': None}
        self.assertEqual(plays.play_detail(station, now), 'Station · Evening · A · Just now')
        guest = {'mark': 'someone_else', 'by': 'agent', 'station': 'Evening', 'time': now, 'corrected': True,
                 'corrected_by': 'curator'}
        self.assertEqual(plays.play_detail(guest, now), 'Someone else · agent · Just now · corrected by curator')
        chosen = {'mark': 'chosen', 'station': 'Evening', 'time': now, 'corrected': True, 'corrected_by': None}
        self.assertEqual(plays.play_detail(chosen, now), 'You chose · Just now · corrected')
        self.assertEqual(plays.corrections(chosen), [('A station played this', 'station'), ('Someone else chose this', 'someone_else')])
        self.assertEqual(plays.artist_detail({'plays': 1, 'removed': True}), 'Removed by you · 1 chosen play')
        self.assertEqual(plays.chosen_entries({'from_chosen': [{'name': 'Piece', 'artist': 'A'}, 'odd']}),
                         [{'kind': 'chosen', 'name': 'Piece', 'detail': 'A'}])
        self.assertEqual(plays.chosen_entries(None), [])


if __name__ == '__main__':
    unittest.main()
