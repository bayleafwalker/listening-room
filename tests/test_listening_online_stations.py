"""Stations the service keeps (made by an assistant): copied to the desktop, listed, played from any track, deleted.

A real service and link on loopback, a fake player; no network, account or real home."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import desktop_link
import link_protocol
import listening_hub as hub
import mcp_service
import mcp_store
import next_station
import online_stations
import room_session
import station_engine
from test_listening_sequence import IDS, Player, library, sequence, video

ID = 'svc-station-0123456789abcdef'


def until(check, seconds=6):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(.02)
    raise AssertionError('it did not happen within %s s' % seconds)


class Home(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = mock.patch.dict(os.environ, {'HOME': temp.name, 'XDG_CONFIG_HOME': temp.name + '/config',
                                           'XDG_STATE_HOME': temp.name + '/state', 'XDG_CACHE_HOME': temp.name + '/cache',
                                           'XDG_RUNTIME_DIR': temp.name + '/runtime'})
        env.start()
        self.addCleanup(env.stop)


class FakeDesktop:
    status = {'available': False}

    def __init__(self):
        self.first = threading.Event()
        self.first.set()

    def handle(self, _op, _args):
        return False, 'no'


class Service(Home):
    def setUp(self):
        super().setUp()
        self.store = mcp_store.Store(self.root / 'service')
        self.token, _ = self.store.add_token('desk', desktop='den')
        self.client, _ = self.store.add_token('claude', ['read', 'compose'])
        self.server = mcp_service.Server(('127.0.0.1', 0), self.store, [], [], [])
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = 'http://127.0.0.1:%d' % self.server.server_address[1]
        self.desk = self.root / 'desk'
        self.desk.mkdir()
        patch = mock.patch.object(online_stations, 'SETTLE_SECONDS', 0)
        patch.start()
        self.addCleanup(patch.stop)

    def context(self, name='claude'):
        return mcp_service.Context(self.store, self.server.links, {'name': name, 'grants': ['read', 'compose']})

    def request(self, method, path, token=None):
        return desktop_link._request(self.base, '127.0.0.1', method, path, token=token or self.token)

    def copy(self):
        return [entry['station']['name'] for entry in (online_stations.load(self.desk) or {}).get('stations') or []]

    def test_a_made_station_arrives_and_a_deleted_one_goes(self):
        mcp_service.create_station(self.context(), {'name': 'Before', 'sources': [video(0), video(1)]})
        link = desktop_link.Link(self.base, self.token, FakeDesktop(), directory=self.desk)
        threading.Thread(target=link.run, daemon=True).start()
        until(lambda: self.copy() == ['Before'])
        made = mcp_service.create_station(self.context(), {'name': 'After', 'sources': [video(2), video(3)]})
        until(lambda: self.copy() == ['Before', 'After'])
        entry = online_stations.load(self.desk)['stations'][1]
        self.assertEqual((entry['maker'], entry['station']['generation']['kind']), ('claude', 'sequence'))
        self.assertAlmostEqual(entry['created'], time.time(), delta=60)
        self.assertEqual(self.request('DELETE', '/desktop/stations/' + made['id']), (200, {'deleted': made['id']}))
        until(lambda: self.copy() == ['Before'])
        self.assertEqual(self.request('DELETE', '/desktop/stations/' + made['id'])[0], 404)

    def test_only_a_paired_desktop_may_list_and_delete(self):
        made = self.store.create_station('Mine', [video(0)])
        for method, path in (('GET', '/desktop/stations'), ('DELETE', '/desktop/stations/' + made['id'])):
            self.assertEqual(self.request(method, path, self.client)[0], 401)
        for path in ('svc-room-0123456789abcdef', '../tokens.json', '', made['id'] + '/x'):
            self.assertEqual(self.request('DELETE', '/desktop/stations/' + path)[0], 404, path)
        self.assertEqual(len(self.store.stations()), 1)
        public = {tool.name for tool in mcp_service.TOOLS.values() if tool.grant in ('read', 'compose')}
        self.assertFalse(public & {'delete_station', 'update_station', 'play', 'transport'})

    def test_an_edit_keeps_who_made_it_and_changes_the_revision(self):
        made = self.store.create_station('Mine', [video(0), video(1)], maker='claude')
        before = self.store.stations_index()[0]
        self.store.update_station(made['id'], name='Renamed')
        after = self.store.stations_index()[0]
        self.assertEqual((before['maker'], before['created']), (after['maker'], after['created']))
        self.assertNotEqual(before['revision'], after['revision'])
        self.assertNotIn('maker', self.request('GET', '/desktop/play?station=' + made['id'])[1]['station'],
                         'an older desktop refuses unknown fields')

    def test_delete_from_the_window(self):
        made = self.store.create_station('Mine', [video(0), video(1)])
        token = self.root / 'token'
        token.write_text(self.token)
        token.chmod(0o600)
        hub.save_json(self.desk / online_stations.FILE, {'service': self.base, 'ok': True, 'checked': 1, 'stations': [
            {'station': self.store.station(made['id'])}]})
        self.assertEqual(self.copy(), ['Mine'])
        for _ in range(2):          # the second finds it already gone, which is what was asked
            desktop_link.delete_online(made['id'], self.base, str(token), self.desk)
            self.assertEqual((self.copy(), self.store.stations()), ([], []))
        self.server.shutdown()
        self.server.server_close()
        with self.assertRaises(desktop_link.Unreachable):
            desktop_link.delete_online(made['id'], self.base, str(token), self.desk)


class Copy(Home):
    def mirror(self, answers, service='http://one'):
        def ask(path):
            value = answers(path)
            if isinstance(value, Exception):
                raise value
            return value
        return online_stations.Mirror(self.root, ask, lambda: service)

    def answers(self, *stations):
        definitions = {s['id']: s for s in stations}

        def answer(path):
            if path == '/desktop/stations':
                return 200, {'stations': [{'id': i, 'name': 'x', 'revision': 'r'} for i in definitions]}
            return 200, {'station': definitions[path.split('=')[1]]}
        return answer

    def names(self):
        return [entry['station']['name'] for entry in online_stations.load(self.root)['stations']]

    def test_a_failed_check_keeps_the_copy_and_says_so(self):
        good = station_engine.normalize(sequence(video(0), video(1), id=ID))
        self.mirror(self.answers(good)).pull()
        for failure in (ConnectionError('down'), ValueError('odd'), (404, {}), (500, {}), (200, {'stations': 'x'})):
            self.mirror(lambda _path, failure=failure: failure).pull()
            online = online_stations.load(self.root)
            self.assertEqual((self.names(), online['ok']), (['Last train'], False), failure)
            self.assertTrue(online['checked'])
        self.mirror(self.answers(good)).pull()
        self.assertTrue(online_stations.load(self.root)['ok'])

    def test_a_bad_definition_is_left_out_alone(self):
        good = station_engine.normalize(sequence(video(0), video(1), id=ID))
        other = 'svc-station-%016x'
        bad = [dict(good, id=other % 1, sources=[{'source_id': 'custom', 'url': 'http://127.0.0.1/x'}]),
               dict(good, id=other % 2, secret='x'), dict(good, id='../../etc'), dict(good, id=other % 3, sources=[])]
        self.mirror(self.answers(*bad, good)).pull()
        self.assertEqual([e['station']['id'] for e in online_stations.load(self.root)['stations']], [ID])

    def test_unpairing_forgets_them_and_another_service_replaces_them(self):
        good = station_engine.normalize(sequence(video(0), video(1), id=ID))
        self.mirror(self.answers(good)).pull()
        self.mirror(lambda _path: ConnectionError(), 'http://two').pull()
        self.assertEqual(self.names(), [])
        self.mirror(self.answers(good)).pull()
        self.mirror(self.answers(good), None).pull()
        self.assertIsNone(online_stations.load(self.root))


class Session(Home):
    def controller(self, backend=None):
        controller = room_session.Controller(backend or Player(), self.root)
        self.addCleanup(controller.close)
        for name in ('_home_action', '_route_preferred'):
            patch = mock.patch.object(controller, name)
            patch.start()
            self.addCleanup(patch.stop)
        return controller

    def keep(self, *sources, **extra):
        station = station_engine.normalize(sequence(*sources, **dict({'id': ID}, **extra)))
        hub.save_json(self.root / online_stations.FILE, {'service': 'http://one', 'ok': True, 'checked': 1., 'stations': [
            {'station': station, 'created': 5, 'maker': 'claude', 'revision': 'r'}]})
        return station

    def wait(self, controller):
        for _ in range(3):
            controller.worker.submit(lambda: None).result(timeout=3)

    def test_the_snapshot_lists_them_shortly_and_playing_ends_new(self):
        self.keep(*[video(n % 26, name='N' * 300) for n in range(200)])
        controller = self.controller()
        item = controller.snapshot()['online_stations']['items'][0]
        self.assertEqual((item['id'], item['count'], item['in_order'], item['new']), (ID, 200, True, True))
        self.assertLess(len(json.dumps(controller.snapshot()['online_stations'])), 1000)
        self.assertEqual(controller.live.get('music', {}).get('status', 'Stopped'), 'Stopped', 'arriving plays nothing')
        controller.dispatch('station.get', {'id': ID})
        self.assertFalse(controller.snapshot()['online_stations']['items'][0]['new'])

    def test_it_plays_from_any_track_and_says_where_it_is(self):
        self.keep(*[video(n) for n in range(5)])
        backend = Player(gone=(IDS[3],))
        controller = self.controller(backend)
        controller.dispatch('station.start', {'id': ID, 'index': 2})
        self.wait(controller)
        self.assertEqual(controller.snapshot()['station']['current_index'], 2)
        backend.media = {'eof_reached': True}
        controller.refresh()
        self.wait(controller)
        station = controller.snapshot()['station']
        self.assertEqual(backend.order, [IDS[2], IDS[4]])
        self.assertEqual((station['current_index'], station['heard'], station['skipped'][0]['index']), (4, [2, 4], 3))
        rows = next_station.tracks(station, station['definition'])
        self.assertEqual([row['state'] for row in rows], ['', '', 'played', 'skipped', 'playing'])
        controller.dispatch('station.start', {'id': ID, 'index': 0})      # back up, while it is on
        self.wait(controller)
        self.assertEqual((backend.order[-1], controller.snapshot()['station']['heard']), (IDS[0], [0]))

    def test_an_album_in_the_middle_starts_at_its_first_track(self):
        self.keep(video(0), library('album', 'MusicAlbum'), video(1))
        backend = Player()
        controller = self.controller(backend)
        album = [{'provider': 'jellyfin', 'id': x, 'type': 'Audio', 'name': x} for x in ('one', 'two')]
        with mock.patch('online_services.jellyfin_queue', return_value=album):
            controller.dispatch('station.start', {'id': ID, 'index': 1})
            self.wait(controller)
        self.assertEqual((backend.order, controller.snapshot()['station']['current_index']), (['one'], 1))
        self.assertEqual(next_station.tracks(controller.snapshot()['station'],
                                             controller.snapshot()['station']['definition'])[1]['detail'], 'Playing: one')

    def test_a_song_named_twice_can_be_started_the_second_time(self):
        self.keep(video(0), video(1), video(0), video(2))
        backend = Player()
        controller = self.controller(backend)
        controller.dispatch('station.start', {'id': ID, 'index': 2})
        self.wait(controller)
        self.assertEqual(backend.order, [IDS[0]])

    def test_a_track_it_does_not_have_is_refused(self):
        self.keep(video(0), video(1))
        controller = self.controller()
        for index in (2, -1, True, 'x', 1.5):
            with self.assertRaises(room_session.SessionError, msg=index):
                controller.dispatch('station.start', {'id': ID, 'index': index})

    def test_it_cannot_be_changed_here_but_a_copy_can(self):
        station = self.keep(video(0), video(1))
        controller = self.controller()
        with self.assertRaises(room_session.SessionError):
            controller.dispatch('station.save', {'station': dict(station, name='Changed')})
        copied = controller.dispatch('station.save', {'station': dict(station, id=None)})['station']
        self.assertFalse(online_stations.is_online(copied['id']))
        self.assertEqual(len(controller.snapshot()['online_stations']['items']), 1)


class Words(unittest.TestCase):
    def test_cards(self):
        card = next_station.online_card({'id': ID, 'name': 'X', 'maker': 'claude', 'count': 14, 'in_order': True})
        self.assertEqual(next_station.descriptor(card), 'From Claude · In order · 14 tracks')
        self.assertEqual(next_station.origin(card), 'From Claude · In order · 14 tracks')
        self.assertTrue(next_station.descriptor(dict(card, online=dict(card['online'], maker=''))).startswith('From your'))
        self.assertIsNone(next_station.online_note({'ok': True}))
        self.assertIn('Last checked', next_station.online_note({'ok': False, 'checked': time.time()}))


if __name__ == '__main__':
    unittest.main()
