"""STS implementation tests (the acceptance oracles are in test_listening_sts_oracles.py): how a station goes on
after its seed, and the edges the independent review found. No player, account or network is used."""
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import room_session
import station_engine
from test_listening_session import FakeBackend


def track(n):
    return {'provider': 'jellyfin', 'id': str(n), 'type': 'Audio', 'name': 'Track ' + str(n)}


def station(kind='MusicAlbum', end_policy='stop'):
    return {'name': 'Evening', 'end_policy': end_policy, 'sources': [{'source_id': 'library', 'reference': {
        'provider': 'jellyfin', 'id': 'seed', 'type': kind, 'name': 'Seed'}}]}


class Asked:
    """A stand-in for the continuation request: answers in turn, each held until released when `hold` is set."""
    def __init__(self, *answers, hold=False):
        self.answers, self.asked = list(answers), []
        self.release = threading.Event()
        self.entered = threading.Event()
        if not hold:
            self.release.set()

    def __call__(self, reference, seeds, cancel):
        self.asked.append((reference.get('id'), [seed.get('id') for seed in seeds]))
        self.entered.set()
        self.release.wait(3)
        return self.answers.pop(0) if self.answers else []


class GoesOn(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = mock.patch.dict(os.environ, {'HOME': self.temp.name, 'XDG_CONFIG_HOME': self.temp.name + '/config',
                              'XDG_STATE_HOME': self.temp.name + '/state', 'XDG_CACHE_HOME': self.temp.name + '/cache',
                              'XDG_RUNTIME_DIR': self.temp.name + '/runtime'})
        env.start()
        self.addCleanup(env.stop)
        self.backend = FakeBackend()
        self.controller = room_session.Controller(self.backend, self.temp.name)
        self.addCleanup(self.controller.close)
        for patch in (mock.patch.object(self.controller, '_home_action'),
                      mock.patch.object(self.controller, '_route_preferred')):
            patch.start()
            self.addCleanup(patch.stop)

    def settle(self):
        for _ in range(3):
            self.controller.worker.submit(lambda: None).result(timeout=5)
            self.controller.more_worker.submit(lambda: None).result(timeout=5)

    def start(self, asked, seed=(1,), kind='MusicAlbum', end_policy='stop'):
        patch = mock.patch.object(room_session.Controller, '_station_continuation', side_effect=asked)
        patch.start()
        self.addCleanup(patch.stop)
        saved = self.controller.dispatch('station.save', {'station': station(kind, end_policy)})['station']
        with mock.patch('online_services.jellyfin_queue', return_value=[track(n) for n in seed]):
            self.controller.dispatch('station.start', {'id': saved['id']})
            self.controller.worker.submit(lambda: None).result(timeout=5)
        return saved

    def started(self):
        return [call[1] for call in self.backend.calls if call[0] == 'start_music']

    def test_a_pause_while_the_continuation_is_asked_for_keeps_it(self):
        """Review should-fix 1: an answer that lands after a pause (a new generation) still joins the station."""
        asked = Asked([track(10), track(11)], hold=True)
        self.start(asked)
        self.assertTrue(asked.entered.wait(3), 'the continuation is asked for while the last seed track plays')
        self.controller._invalidate(keep_timers=True)         # what Pause, a call or a layer stop does
        asked.release.set()
        self.settle()
        self.assertEqual({x['id'] for x in self.controller.program.continuation}, {'10', '11'})
        self.controller.queue_step(1)
        self.settle()
        self.assertIn(self.started()[-1], ('jellyfin-10', 'jellyfin-11'))
        self.assertNotIn('music', {k for k, v in self.controller.errors.items() if v})

    def test_next_during_the_request_waits_for_it_and_steps_once(self):
        """Review should-fix 1: Next pressed while the continuation is asked for neither ends the station nor steps
        twice; it is taken when the answer lands."""
        asked = Asked([track(10), track(11)], hold=True)
        self.start(asked)
        self.assertTrue(asked.entered.wait(3))
        first = self.controller.queue_step(1)
        second = self.controller.queue_step(1)
        self.assertNotIn('exhausted', str(first) + str(second))
        self.assertFalse(self.controller.errors.get('music'))
        asked.release.set()
        self.settle()
        self.assertEqual(len(asked.asked), 1)
        self.assertEqual(len(self.started()), 2, self.started())
        self.assertIn(self.started()[-1], ('jellyfin-10', 'jellyfin-11'))

    def test_a_song_station_starts_before_its_continuation_is_answered(self):
        """Review should-fix 2: a slow AudioMuse or Jellyfin never delays the first track; Up next fills when the
        answer lands."""
        asked = Asked([track(10), track(11)], hold=True)
        self.start(asked, kind='Audio')
        self.assertEqual(self.started(), ['jellyfin-1'])
        self.assertTrue(asked.entered.wait(3))
        self.assertEqual(self.controller.snapshot()['station']['upcoming'], [])
        asked.release.set()
        self.settle()
        self.assertEqual({x['id'] for x in self.controller.snapshot()['station']['upcoming']}, {'10', '11'})

    def test_an_album_asks_only_while_its_last_track_plays(self):
        asked = Asked([track(10)])
        self.start(asked, seed=(1, 2))
        self.settle()
        self.assertEqual(asked.asked, [])
        self.controller.queue_step(1)
        self.settle()
        self.assertEqual(asked.asked, [('seed', ['1', '2'])])
        self.assertEqual([x['id'] for x in self.controller.snapshot()['station']['upcoming']], ['10'])

    def test_a_station_asks_again_from_the_latest_aired_track_and_ends_in_words_when_nothing_new_comes(self):
        """Review minor 7: one answer is not the end; nothing new is."""
        asked = Asked([track(10)], [track(1), track(20)], [track(10), track(20)])
        self.start(asked, kind='Audio')
        for _ in range(3):
            self.controller.queue_step(1)
            self.settle()
        self.assertEqual(self.started(), ['jellyfin-1', 'jellyfin-10', 'jellyfin-20'])
        self.assertEqual([reference for reference, _ in asked.asked], ['seed', '10', '20'])
        self.assertEqual(self.controller.errors.get('music'), 'Station queue exhausted')

    def test_a_failed_request_lets_the_station_go_on_as_it_would_without_it(self):
        asked = Asked(None)
        self.start(asked, end_policy='repeat')
        self.settle()
        self.controller.queue_step(1)
        self.settle()
        self.assertEqual(self.started(), ['jellyfin-1', 'jellyfin-1'])

    def test_a_replay_or_a_genre_does_not_ask(self):
        asked = Asked([track(10)])
        self.start(asked, kind='MusicGenre')
        self.settle()
        self.assertEqual(asked.asked, [])


    def test_undo_of_delete_brings_the_station_back_as_it_was(self):
        """Review minor 4: in its place in the list, with what it learned."""
        controller = self.controller
        saved = [controller.dispatch('station.save', {'station': dict(station(), name=name)})['station']
                 for name in ('First', 'Second', 'Third')]
        memory = {'liked_artists': ['Artist'], 'disliked': [['jellyfin', '9', None]], 'reset_at': 12.5}
        controller.station_memory[saved[1]['id']] = memory
        answer = controller.dispatch('station.delete', {'id': saved[1]['id']})
        self.assertNotIn(saved[1]['id'], controller.station_memory)
        restored = controller.dispatch('station.restore', answer['restore'])
        self.assertEqual(restored['station']['id'], saved[1]['id'])
        self.assertEqual([s['name'] for s in controller.stations()], ['First', 'Second', 'Third'])
        self.assertEqual(controller.station_memory[saved[1]['id']], memory)


class Engine(unittest.TestCase):
    def test_copies_share_the_run_and_new_programs_do_not(self):
        import copy
        program = station_engine.Program(station(), [track(1)])
        self.assertEqual(copy.deepcopy(program).run, program.run)
        self.assertNotEqual(station_engine.Program(station(), [track(1)]).run, program.run)

    def test_go_on_with_takes_only_what_is_new(self):
        program = station_engine.Program(station(), [track(1)])
        program.go_on_from(track(1), [track(1)])
        program.next()
        self.assertTrue(program.go_on_with([track(1), track(2), track(2)]))
        self.assertEqual([x['id'] for x in program.continuation], ['2'])
        self.assertFalse(program.go_on_with([track(1), track(2)]))
        self.assertIsNone(program.continue_from)



class Phone(unittest.TestCase):
    """Review should-fix 3: the phone plays a station as the desktop does."""
    def test_a_genre_or_artist_station_streams_its_instant_mix(self):
        import station_stream
        library = station_stream.Library({'JELLYFIN_URL': 'https://library.example.test', 'JELLYFIN_TOKEN': 't',
                                          'JELLYFIN_USER_ID': 'u'})
        asked = []

        def answer(request, *args, **kwargs):
            asked.append(request.full_url)
            return {'Items': [{'Id': 'a1', 'Type': 'Audio', 'Name': 'One'}, {'Id': '../x', 'Type': 'Audio'},
                              {'Id': 'v1', 'Type': 'Video', 'Name': 'Not audio'}]}
        with mock.patch('http_fetch.fetch_json', side_effect=answer):
            for kind in ('MusicGenre', 'MusicArtist'):
                tracks = library.tracks({'provider': 'jellyfin', 'id': 'g1', 'type': kind, 'name': 'Ambient'})
                self.assertEqual([t['id'] for t in tracks], ['a1'])
        self.assertTrue(all('/Items/g1/InstantMix' in url for url in asked), asked)

    def snapshot(self, reference, generation='collection'):
        definition = {'id': 'station-x', 'name': 'Evening', 'sources': [{'source_id': 'library', 'reference': reference}],
                      'fallbacks': [], 'preferences': {}, 'end_policy': 'stop', 'arc': 'none',
                      'generation': {'kind': generation}}
        current = {'provider': 'jellyfin', 'id': 't1', 'type': 'Audio', 'name': 'One'}
        return {'station': {'definition': definition, 'current': current, 'upcoming': [], 'recent': [current]},
                'active': {'music': {'reference': current, 'station': definition, 'name': 'One'}},
                'layers': {'music': {'status': 'Playing', 'item': 't1', 'position': 4.}}}

    def test_a_song_album_or_playlist_station_is_handed_off_as_one_that_goes_on(self):
        import desktop_link
        for kind in ('Audio', 'MusicAlbum', 'Playlist'):
            body, _ = desktop_link.handoff_body(self.snapshot({'provider': 'jellyfin', 'id': 'a1', 'type': kind,
                                                               'name': 'Album'}))
            self.assertEqual(body['station']['generation'], {'kind': 'audiomuse'}, kind)
        for kind in ('MusicGenre', 'MusicArtist'):
            body, _ = desktop_link.handoff_body(self.snapshot({'provider': 'jellyfin', 'id': 'a1', 'type': kind,
                                                               'name': 'Ambient'}))
            self.assertEqual(body['station']['generation'], {'kind': 'collection'}, kind)



class Runs(unittest.TestCase):
    """Review minors 5 and 6: an unsaved run has an identity of its own and is said to be not saved."""
    def test_a_run_has_its_own_identity(self):
        first, second = station_engine.run_identity(), station_engine.run_identity()
        self.assertNotEqual(first, second)
        self.assertTrue(station_engine.is_run({'id': first}))
        self.assertFalse(station_engine.is_run({'id': station_engine.name_identity('Evening')}))
        self.assertEqual(station_engine.normalize(dict(station(), id=first))['id'], first)

    def test_history_says_a_run_was_not_saved_and_a_deleted_station_was_deleted(self):
        import next_listen

        class Page:
            saved_stations = staticmethod(lambda: [])
            save_as_station = open_external = staticmethod(lambda *a: None)
        for identity, words in ((station_engine.run_identity(), 'not saved'), ('station-gone', 'station deleted')):
            row = {'id': 1, 'name': 'Evening', 'tracks': 0, 'station_id': identity, 'action': 'tune',
                   'detail': 'Station · today', 'station': dict(station(), id=identity)}
            entry = next_listen.ListenPage.history_entry(Page(), row)
            self.assertIn(words, entry['detail'])
            self.assertEqual(entry['action'][0], 'Save as station')


class Library(unittest.TestCase):
    """Review minors 8-10: one bad row is left out, a large playlist listing is paged, playlists are checked
    together."""
    def test_a_bad_row_is_left_out_of_an_instant_mix_and_the_playlists(self):
        import online_services
        rows = [{'Id': 'a1', 'Type': 'Audio', 'Name': 'One'}, {'Id': '../bad', 'Type': 'Audio', 'Name': 'Bad'},
                {'Id': 'p1', 'Type': 'Playlist', 'Name': 'Mine'}, {'Id': '../p', 'Type': 'Playlist', 'Name': 'Bad'}]
        with mock.patch('online_services._request', return_value={'Items': rows}), \
                mock.patch('online_services.jellyfin_user', return_value='u'):
            mix = online_services.jellyfin_instant_mix({'provider': 'jellyfin', 'id': 'g', 'type': 'MusicGenre'})
            lists = online_services.jellyfin_playlists()
        self.assertEqual([x['id'] for x in mix], ['a1'])
        self.assertEqual([x['id'] for x in lists], ['p1'])

    def test_a_large_playlist_listing_is_asked_in_pages_without_images(self):
        import online_services
        asked = []

        def answer(service, path, params=None, cancel_event=None):
            asked.append(dict(params))
            start = params['StartIndex']
            count = max(0, min(params['Limit'], 1200 - start))
            return {'Items': [{'Id': 'p%d' % n, 'Type': 'Playlist', 'Name': 'List %d' % n}
                              for n in range(start, start + count)]}
        with mock.patch('online_services._request', side_effect=answer), \
                mock.patch('online_services.jellyfin_user', return_value='u'):
            found = online_services.jellyfin_playlists()
        self.assertEqual(len(found), 1200)
        self.assertEqual([a['StartIndex'] for a in asked], [0, 500, 1000])
        self.assertTrue(all(a['EnableImages'] == 'false' and a['Limit'] <= 500 for a in asked))

    def test_playlists_are_checked_together(self):
        import station_shelves
        together = threading.Barrier(2, timeout=3)
        found = [{'provider': 'jellyfin', 'id': 'p%d' % n, 'type': 'Playlist', 'name': 'List %d' % n} for n in range(2)]

        def playable(item, cancel_event=None):
            together.wait()             # breaks (and fails the shelf) unless two checks run at once
            return True
        with mock.patch('station_shelves.connected', return_value=True), \
                mock.patch('online_services.jellyfin_playlists', return_value=found), \
                mock.patch('online_services.jellyfin_playable', side_effect=playable):
            shelves = station_shelves.playlists(threading.Event())
        self.assertEqual(len(shelves['playlists']['choices']), 2, shelves['playlists'])


class AiredWindow(unittest.TestCase):
    """STS review minor 4: a pick that failed (the library did not give it, or it could not be decoded) has not
    aired. It is not the track the continuation starts from and not part of the no-repeat window."""

    def test_a_pick_taken_back_leaves_the_aired_tracks(self):
        program = station_engine.Program(station(), [track(1), track(2), track(3)], seed=1)
        picked = [program.next() for _ in range(3)]
        program.not_aired(picked[1])
        aired = [x['id'] for x in (picked[0], picked[2])]
        self.assertEqual([x['id'] for x in program.recent], aired)
        self.assertEqual([x['id'] for x in program.played], aired)
        self.assertIn(station_engine.identity(picked[1]), program.consumed)   # not offered again in this pass
        self.assertIsNone(program.next())

    def test_the_stream_continues_from_the_last_track_that_played_not_from_a_failed_pick(self):
        import queue
        import types
        import station_stream
        seeds, missing = [], {'3', '5'}
        mixes = {'2': [track(3), track(5), track(4)]}       # of track 2: two the library will not give, and one new

        def fetch(identity, path, cancelled, timeout):
            return identity not in missing

        def instant_mix(seed, timeout):
            seeds.append(seed)
            return mixes.get(seed, [])
        with tempfile.TemporaryDirectory() as directory:
            fake = types.SimpleNamespace(
                problems=[], end_reason=None, stopped=threading.Event(), key='aired-test', unplayable=set(),
                generated=True, speaks=False, attempts=0, fetched=0, directory=Path(directory), lock=threading.Lock(),
                ready=queue.Queue(maxsize=16), station=station_engine.normalize(station()),
                program=station_engine.Program(station(), [track(1), track(2), track(3)], seed=1),
                similar=types.SimpleNamespace(configured=lambda: False),
                library=types.SimpleNamespace(fetch=fetch, instant_mix=instant_mix),
                _decoder=lambda entry: None, _title=station_stream.Stream._title)
            for name in ('_bounded', '_note', '_continue', '_fetched', '_not_aired', '_discard', '_prepare'):
                setattr(fake, name, types.MethodType(getattr(station_stream.Stream, name), fake))
            fake.program.queue.sort(key=lambda x: x['id'])      # 1, 2, then 3, which the library does not give
            with mock.patch.object(station_stream, 'RETRY_SECONDS', 0):
                fake._prepare()
        aired = []
        while not fake.ready.empty():
            entry = fake.ready.get()
            aired.append(entry and entry['item']['id'])
        self.assertEqual(aired, ['1', '2', '4', None])                       # 3 and 5 never air, nor are retried
        self.assertEqual(seeds[0], '2', 'the continuation starts from the last track that played')
        self.assertEqual(seeds, ['2', '4'])
        self.assertEqual([x['id'] for x in fake.program.recent], ['1', '2', '4'])
        self.assertEqual(fake.unplayable, {'3', '5'})
        self.assertIn('Instant Mix', fake.end_reason)


if __name__ == '__main__':
    unittest.main(verbosity=2)
