"""O19H implementation tests: the play history model, the session's marks for runs and queues, and the link's and the
service's argument checks. The acceptance author's oracles are tests/test_listening_o19h_oracles.py."""
import json
import os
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
import session_client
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


def setUpModule():
    """A start writes the audio routing under the config home: keep it in a scratch directory, as other suites do."""
    scratch = tempfile.TemporaryDirectory()
    unittest.addModuleCleanup(scratch.cleanup)
    patcher = mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': scratch.name})
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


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


class Storage(unittest.TestCase):
    """The review's must-fixes: a file that cannot be read is never overwritten; odd documents do not crash."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.path = self.dir / play_history.FILE
        self.legacy = [{'id': 'run', 'time': 5., 'station': {'name': 'Old'}, 'tracks': [track(1)]}]

    def kept(self):
        return sorted(path for path in self.dir.iterdir() if '.bad-' in path.name)

    def filled(self):
        history = play_history.load(self.dir)
        history.record(fields('a', 'Mine'), 'chosen', 1.)
        history.record(fields('b', 'Mine'), 'chosen', 2.)
        history.save()
        return history

    def test_only_an_absent_file_is_migrated(self):
        first = play_history.load(self.dir, self.legacy, lambda item: True)
        self.assertEqual([play['name'] for play in first.plays], ['Track 1'])
        self.assertTrue(self.path.is_file())
        again = play_history.load(self.dir, self.legacy + self.legacy, lambda item: True)
        self.assertEqual(again.plays, first.plays)
        self.assertEqual(self.kept(), [])

    def test_a_file_that_cannot_be_read_is_set_aside_not_overwritten(self):
        self.filled()
        whole = self.path.read_bytes()
        for broken in (whole[:len(whole) // 2], b'', b'[1, 2]', b'{"plays": 5}', b'{"version": 99, "plays": []}',
                       b'{"version": 1, "plays": [], "removed": 7}', b'\xff\xfe'):
            for path in self.kept():
                path.unlink()
            self.path.write_bytes(broken)
            with self.assertLogs('listening-history', 'WARNING'):
                history = play_history.load(self.dir, self.legacy, lambda item: True)
            self.assertEqual(history.plays, [], 'an unreadable file is not replaced by a new migration: %r' % broken[:30])
            self.assertEqual([path.read_bytes() for path in self.kept()], [broken])
            history.record(fields('c'), 'chosen', 3.)
            history.save()
            self.assertEqual([path.read_bytes() for path in self.kept()], [broken])
            self.assertEqual(len(play_history.load(self.dir).plays), 1)

    def test_when_it_cannot_be_set_aside_nothing_is_written(self):
        self.filled()
        self.path.write_bytes(b'not json')
        with mock.patch('os.replace', side_effect=OSError(13, 'denied')), self.assertLogs('listening-history', 'ERROR'):
            history = play_history.load(self.dir)
        history.record(fields('c'), 'chosen', 3.)
        history.save()
        self.assertEqual(self.path.read_bytes(), b'not json')

    def test_odd_plays_are_dropped_with_a_copy_of_the_original_kept(self):
        self.filled()
        document = json.loads(self.path.read_text())
        good = dict(document['plays'][0])
        document['plays'] += [dict(good, id='x1', artist=7), dict(good, id='x2', time=float('nan')), 'odd',
                              dict(good, id='x3', mark='mine'), dict(good, id='x4', may_leave='yes'), {'id': 'x5'}]
        self.path.write_text(json.dumps(document))
        original = self.path.read_bytes()
        with self.assertLogs('listening-history', 'WARNING'):
            history = play_history.load(self.dir)
        self.assertEqual([play['name'] for play in history.plays], ['a', 'b'])
        self.assertEqual([path.read_bytes() for path in self.kept()], [original])
        history.taste(), history.listing()      # nothing odd is left to break an answer

    def test_a_controller_starts_on_a_broken_file_and_keeps_it(self):
        self.path.write_bytes(b'{"plays": 5}')
        with self.assertLogs('listening-history', 'WARNING'):
            controller = room_session.Controller(FakeBackend(), self.dir)
        self.addCleanup(controller.close)
        self.assertEqual(controller.dispatch('history.list', {}), {'plays': [], 'total': 0})
        self.assertEqual([path.read_bytes() for path in self.kept()], [b'{"plays": 5}'])
        for limit in (float('inf'), float('nan'), -1, 'all', True):
            with self.assertRaises(room_session.SessionError, msg=limit):
                controller.dispatch('history.list', {'limit': limit})

    def test_a_directory_that_cannot_be_written_does_not_stop_the_start(self):
        with mock.patch('tempfile.mkstemp', side_effect=PermissionError(13, 'denied')), \
                self.assertLogs('listening-history', 'ERROR'):
            history = play_history.load(self.dir, self.legacy, lambda item: True)
        self.assertEqual((len(history.plays), history.writable), (1, False))
        history.save()
        self.assertFalse(self.path.exists())

    def test_a_save_is_flushed_before_it_replaces_the_file(self):
        history = play_history.load(self.dir)
        order = []
        with mock.patch('os.fsync', side_effect=lambda fd: order.append('fsync')), \
                mock.patch('os.replace', side_effect=lambda a, b: order.append('replace')):
            history.save()
        self.assertEqual(order, ['fsync', 'replace'])


class LinkLimits(unittest.TestCase):
    """The review's must-fixes 2 and 3, through the real controller and the link's own request mapping."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.controller = room_session.Controller(FakeBackend(), self.temp.name)
        self.addCleanup(self.controller.close)
        self.desktop = desktop_link.Desktop.__new__(desktop_link.Desktop)
        self.desktop._session = lambda action, args: self.controller.dispatch(action, args)

    def test_a_local_only_artist_cannot_be_named_or_removed_over_the_link(self):
        history = self.controller.history
        history.record(fields('Local stream', 'Secret Artist', may_leave=False), 'chosen', 1.)
        history.record(fields('Library piece', 'Library Artist'), 'chosen', 2.)
        history.record(fields('Mixed local', 'Mixed Artist', may_leave=False), 'chosen', 3.)
        history.record(fields('Mixed library', 'Mixed Artist'), 'chosen', 4.)
        ids = {row['name']: row['id'] for row in history.taste()['artists']}
        before = json.dumps(history.stored(), sort_keys=True)
        unknown = self.desktop.handle('taste.correct', {'id': 'artist-0000000000000000', 'removed': True})
        secret = self.desktop.handle('taste.correct', {'id': ids['Secret Artist'], 'removed': True, 'client': 'curator'})
        self.assertEqual(secret, unknown, 'a local-only artist is refused exactly as an unknown id is')
        self.assertFalse(secret[0])
        self.assertNotIn('Secret', json.dumps(secret))
        self.assertEqual(json.dumps(history.stored(), sort_keys=True), before)
        self.assertNotEqual(ids['Secret Artist'], 'artist-' + __import__('hashlib').sha256(b'secret artist').hexdigest()[:16],
                            'an artist id cannot be computed from the name')
        ok, answer = self.desktop.handle('taste.correct', {'id': ids['Mixed Artist'], 'removed': True, 'client': 'curator'})
        self.assertEqual((ok, answer['artist']), (True, {'id': ids['Mixed Artist'], 'name': 'Mixed Artist', 'plays': 1,
                                                         'removed': True, 'removed_by': 'curator'}))
        mine = {row['name']: row for row in self.controller.dispatch('taste.list', {})['artists']}
        self.assertEqual((mine['Mixed Artist']['removed'], mine['Mixed Artist']['removed_by'], mine['Mixed Artist']['plays']),
                         (True, 'curator', 2))
        self.assertFalse(mine['Secret Artist']['removed'])
        self.assertTrue(self.desktop.handle('taste.correct', {'id': ids['Mixed Artist'], 'removed': False})[0])

    def test_a_full_history_fits_one_link_frame(self):
        history = self.controller.history
        long = 'x' * 200
        for n in range(play_history.MAX_PLAYS):
            history.record({'name': long, 'artist': long, 'station': long, 'may_leave': True, 'item': 'i%d' % n},
                           'someone_else', float(n), by='c' * 64)
        ok, answer = self.desktop.handle('history', {})
        self.assertTrue(ok)
        self.assertEqual((answer['total'], answer['truncated']), (play_history.MAX_PLAYS, True))
        self.assertTrue(500 < len(answer['plays']) <= play_history.LINK_PLAYS)
        frame = link_protocol.text({'type': 'response', 'id': 'q1', 'ok': True, 'result': answer}, mask=True)
        self.assertLess(len(frame), link_protocol.MAX_FRAME, 'the worst-case answer fits a link frame')
        self.assertFalse(self.desktop.handle('history', {'limit': play_history.LINK_PLAYS + 1})[0])
        schema = mcp_service.TOOLS['list_history'].listing['inputSchema']['properties']['limit']
        self.assertEqual((schema['maximum'], schema['default']), (play_history.LINK_PLAYS, play_history.LINK_PLAYS))


class Bounds(unittest.TestCase):
    """The re-review: answers are bounded in bytes, and a stored file is held to the limits a recorded play has."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.path = self.dir / play_history.FILE

    def play(self, n, **changes):
        return dict({'id': '%016x' % n, 'time': 1000. + n, 'mark': 'chosen', 'attributed': 'chosen', 'corrected': False,
                     'corrected_by': None, 'by': None, 'name': 'n', 'artist': 'a%d' % n, 'station': None,
                     'may_leave': True, 'migrated': False, 'item': str(n)}, **changes)

    def stored(self, plays=(), raw=None, **more):
        self.path.write_text(raw if raw is not None else json.dumps(dict({'version': 1, 'plays': list(plays), 'removed': {}}, **more)))
        for path in self.dir.iterdir():
            if '.bad-' in path.name:
                path.unlink()
        with self.assertLogs('listening-history', 'WARNING'):
            return play_history.load(self.dir)

    def kept(self):
        return [path for path in self.dir.iterdir() if '.bad-' in path.name]

    def frames(self, history):
        """The link's two list answers for a history, as response frames."""
        for op in ('history', 'taste'):
            action, args, shape = desktop_link.history_request(op, {})
            answer = shape(history.listing(args['limit'], leaving=True) if op == 'history' else history.taste(True))
            yield op, answer, len(link_protocol.text({'type': 'response', 'id': 'q1', 'ok': True, 'result': answer}, mask=True))

    def test_multibyte_answers_fit_a_frame_and_say_they_were_cut(self):
        history = play_history.History({})
        for n in range(1000):
            history.record(play_history.describe({'reference': {'id': n, 'provider': 'jellyfin', 'name': '漢' * 300, 'artist': '字%d' % n + '字' * 300},
                                                  'station': {'name': '局' * 300}}, True), 'chosen', 1000. + n)
        for op, answer, size in self.frames(history):
            self.assertLess(size, link_protocol.MAX_FRAME, op)
            self.assertIs(answer['truncated'], True, op)
        plays = dict((op, answer) for op, answer, _ in self.frames(history))['history']['plays']
        self.assertEqual(plays[0]['id'], history.plays[-1]['id'], 'the newest plays are the ones kept')
        self.assertEqual(dict((op, a) for op, a, _ in self.frames(history))['history']['total'], 1000)
        small = play_history.History({})
        small.record(play_history.describe({'reference': {'id': 1, 'name': 'One', 'artist': 'A'}}, True), 'chosen', 1.)
        self.assertEqual([answer['truncated'] for _, answer, _ in self.frames(small)], [False, False])

    def test_the_session_bounds_what_it_hands_the_link(self):
        controller = room_session.Controller(FakeBackend(), self.dir)
        self.addCleanup(controller.close)
        for n in range(1000):
            controller.history.record({'name': '漢' * 200, 'artist': '字%d' % n + '字' * 190, 'station': '局' * 200,
                                       'may_leave': True, 'item': 'i%d' % n}, 'chosen', 1000. + n)
        for action, keys in (('history.list', ('plays',)), ('taste.list', ('artists', 'from_chosen'))):
            sent = controller.dispatch(action, {'leaving': True})
            self.assertLess(play_history.encoded(sent), session_client.MAX_MESSAGE, action)
            self.assertIs(sent['truncated'], True, action)
            self.assertTrue(all(len(sent[key]) >= 20 for key in keys), action)
            mine = controller.dispatch(action, {})
            self.assertNotIn('truncated', mine, 'the window\'s own answer is whole')
        self.assertEqual(controller.dispatch('history.list', {'leaving': True})['total'], 1000)

    def test_the_service_holds_the_same_bound(self):
        wide = [{'id': str(n), 'name': '漢' * 200, 'artist': '字' * 200, 'station': '局' * 200} for n in range(1000)]
        class Link:
            session = 'main'
            def request(self, op, args):
                return {'ok': True, 'result': {'plays': wide, 'total': 1000, 'artists': wide, 'from_chosen': wide, 'counts': {}}}
        with mock.patch.object(mcp_service, '_desktop', return_value=Link()):
            for op, keys in (('history', ('plays', 'total', 'truncated')), ('taste', ('artists', 'from_chosen', 'counts', 'truncated'))):
                shown = mcp_service._ask(None, 'desktop:main', op, {}, keys)
                self.assertLess(play_history.encoded(shown), play_history.LINK_BYTES + 1024, op)
                self.assertIs(shown['truncated'], True, op)

    def test_a_stored_play_is_held_to_the_limits_of_a_recorded_one(self):
        odd = [self.play(1, name='x' * 5000), self.play(2, artist='y' * 201), self.play(3, station='z' * 201),
               self.play(4, by='b' * 65), self.play(5, mark='station', corrected=True, corrected_by='c' * 65),
               self.play(6, item='i' * 201), self.play(7, id='d' * 101), self.play(8, time=10 ** 400)]
        history = self.stored([self.play(0)] + odd)
        self.assertEqual([play['id'] for play in history.plays], [self.play(0)['id']])
        self.assertEqual((history.dropped, len(self.kept())), (len(odd), 1))

    def test_text_that_cannot_be_encoded_is_not_loaded(self):
        whole = json.dumps({'version': 1, 'plays': [self.play(1), self.play(2, name='BAD'), self.play(3, artist='BAD')],
                            'removed': {'bad': {'name': 'BAD'}}, 'salt': 'BAD'}).replace('BAD', '\\ud800')
        history = self.stored(raw=whole)
        self.assertEqual(len(history.plays), 1)
        self.assertEqual((history.removed, history.dropped, len(self.kept())), ({}, 4, 1))
        history.taste(), history.save()
        link_protocol.text({'result': history.listing(5, True)}, mask=False)
        self.assertEqual(len(play_history.load(self.dir).plays), 1)
        self.assertIsNone(play_history.describe({'reference': {'id': 1, 'name': '\ud800'}}, True)['name'])
        self.assertIsNone(play_history.client_name('\ud800'))

    def test_removed_entries_that_are_dropped_or_rekeyed_keep_a_copy(self):
        history = self.stored(removed={'foo': {'name': 'Bar', 'by': 'curator'}, 'q': 7, 'z': {'name': 3}, 'k': [1],
                                       'long': {'name': 'n' * 201}, 'who': {'name': 'Who', 'by': 5}})
        self.assertEqual(history.removed, {'bar': {'name': 'Bar', 'by': 'curator'}, 'who': {'name': 'Who', 'by': None}})
        self.assertEqual((history.dropped, len(self.kept())), (6, 1))
        bar = next(row for row in history.taste()['artists'] if row['name'] == 'Bar')
        self.assertTrue(bar['removed'])
        history.correct_taste(bar['id'], False)
        self.assertNotIn('bar', history.removed, 'an entry stored under another key can be restored')

    def test_extra_keys_in_a_play_are_not_written_back(self):
        history = self.stored([self.play(1, extra=[[[[1]]]])])
        self.assertEqual((len(history.plays), history.dropped, len(self.kept())), (1, 1, 1))
        self.assertNotIn('extra', history.plays[0])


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
        self.assertEqual(plays.artist_detail({'plays': 2, 'removed': True, 'removed_by': 'curator'}), 'Removed by curator · 2 chosen plays')
        self.assertEqual(plays.chosen_entries({'from_chosen': [{'name': 'Piece', 'artist': 'A'}, 'odd']}),
                         [{'kind': 'chosen', 'name': 'Piece', 'detail': 'A'}])
        self.assertEqual(plays.chosen_entries(None), [])


if __name__ == '__main__':
    unittest.main()
