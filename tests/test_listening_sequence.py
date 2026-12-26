"""Stations that play their own tracks in the order given: library tracks and YouTube videos, one after another.

No player, network, account or real home is used."""
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import listening_hub as hub
import mcp_store
import remote_sources
import room_session
import station_engine
import youtube_search
from test_listening_session import FakeBackend

IDS = ['%s%s' % (letter, 'x' * 10) for letter in 'abcdefghijklmnopqrstuvwxyz']


def video(n, **extra):
    return dict({'source_id': 'youtube-video', 'id': 'youtube-video', 'name': 'Song %d' % n,
                 'url': 'https://www.youtube.com/watch?v=' + IDS[n]}, **extra)


def library(identity, kind='Audio'):
    return {'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': identity, 'type': kind,
                                                  'name': 'Library ' + identity}}


def sequence(*sources, **extra):
    return dict({'name': 'Last train', 'sources': list(sources), 'generation': {'kind': 'sequence'}}, **extra)


class Player(FakeBackend):
    """Refuses the video ids in `gone`; remembers what it started, in order."""

    def __init__(self, gone=()):
        super().__init__()
        self.gone, self.order, self.tried = set(gone), [], []

    def start_music(self, source, cancel):
        identity = (source.get('reference') or {}).get('id')
        self.tried.append(identity)
        if identity in self.gone:
            raise hub.HubError('Could not start radio: Video unavailable')
        self.order.append(identity)
        self.media = {}
        return super().start_music(source, cancel)


class Engine(unittest.TestCase):
    def test_tracks_keep_their_order_past_one_queue(self):
        sources = [video(n) for n in range(20)]
        for policy, extra in (('stop', []), ('repeat', IDS[:3])):
            station = station_engine.normalize(sequence(*sources, end_policy=policy))
            program = station_engine.Program(station, [station_engine.track(s) for s in station['sources']], seed=5)
            picked = [(program.next() or {}).get('id') for _ in range(20 + len(extra))]
            self.assertEqual(picked, IDS[:20] + extra)
        self.assertEqual(station_engine.Program(sequence(video(0)), [station_engine.track(video(0))]).station['sources'][0]['name'],
                         'Song 0')

    def test_moods_do_not_reorder_a_sequence(self):
        station = station_engine.normalize(sequence(*[video(n) for n in range(6)], preferences={'familiarity': 'Familiar'}))
        program = station_engine.Program(station, [dict(station_engine.track(s), favorite=n == 5)
                                                   for n, s in enumerate(station['sources'])])
        program.next()
        program.retune()
        self.assertEqual([x['id'] for x in program.queue], IDS[1:6])

    def test_what_a_sequence_takes(self):
        self.assertEqual(len(station_engine.normalize(sequence(*[video(n % 26) for n in range(150)]))['sources']), 150)
        for bad in (sequence(*[video(0)] * (station_engine.MAX_SEQUENCE + 1)),
                    sequence({'source_id': 'twitch-channel', 'url': 'https://www.twitch.tv/somebody'}),
                    sequence({'source_id': 'custom', 'url': 'https://example.test/live.mp3'}),
                    sequence(library('g', 'MusicGenre')),
                    sequence(video(0, url='https://www.youtube.com/playlist?list=PLabc'))):
            with self.assertRaises(ValueError):
                station_engine.normalize(bad)

    def test_a_track_handed_to_the_phone_is_followed_by_the_next_one(self):
        import station_stream
        tracks = [{'provider': 'jellyfin', 'id': name, 'type': 'Audio', 'name': name} for name in 'abcd']
        stream = station_stream.Stream('k', sequence(*[library(t['id']) for t in tracks]), tracks, [], None, 60)
        self.addCleanup(stream._abort)
        picked = []

        def fetched(track, *_args):
            picked.append(track['id'])
        with mock.patch.object(stream, '_fetched', fetched), mock.patch.object(station_stream, 'ffmpeg'), \
                self.assertRaises(station_stream.StreamError):
            stream.start('c')
        self.assertEqual(picked, ['c', 'd'])

    def test_a_video_never_leaves_the_machine(self):
        self.assertFalse(station_engine.may_leave({'reference': station_engine.track(video(0))}))


class Playing(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = mock.patch.dict(os.environ, {'HOME': self.temp.name, 'XDG_CONFIG_HOME': self.temp.name + '/config',
                                           'XDG_STATE_HOME': self.temp.name + '/state',
                                           'XDG_CACHE_HOME': self.temp.name + '/cache',
                                           'XDG_RUNTIME_DIR': self.temp.name + '/runtime'})
        env.start()
        self.addCleanup(env.stop)

    def controller(self, backend):
        controller = room_session.Controller(backend, self.temp.name)
        self.addCleanup(controller.close)
        for name in ('_home_action', '_route_preferred'):
            patch = mock.patch.object(controller, name)
            patch.start()
            self.addCleanup(patch.stop)
        return controller

    def start(self, controller, definition):
        saved = controller.dispatch('station.save', {'station': definition})['station']
        controller.dispatch('station.start', {'id': saved['id']})
        controller.worker.submit(lambda: None).result(timeout=3)
        return saved

    def ends(self, controller, backend):
        """The playing track reaches its end."""
        backend.media = {'eof_reached': True}
        controller.refresh()
        for _ in range(3):
            controller.worker.submit(lambda: None).result(timeout=3)

    def test_each_video_follows_the_one_before(self):
        backend = Player()
        controller = self.controller(backend)
        self.start(controller, sequence(video(0, artist='Someone'), video(1), video(2)))
        snapshot = controller.snapshot()
        self.assertEqual([x['id'] for x in snapshot['station']['upcoming']], IDS[1:3])
        self.assertEqual((snapshot['station']['current']['name'], snapshot['station']['current']['artist']),
                         ('Song 0', 'Someone'))
        for _ in range(3):
            self.ends(controller, backend)
        self.assertEqual(backend.order, IDS[:3])
        self.assertIn('exhausted', controller.errors.get('music', ''))

    def test_it_starts_from_the_top_every_time(self):
        backend = Player()
        controller = self.controller(backend)
        saved = self.start(controller, sequence(video(0), video(1), video(2)))
        self.ends(controller, backend)
        controller.dispatch('station.start', {'id': saved['id']})
        controller.worker.submit(lambda: None).result(timeout=3)
        self.assertEqual(backend.order, [IDS[0], IDS[1], IDS[0]])

    def test_returning_goes_on_from_the_track_it_was_at(self):
        backend = Player()
        controller = self.controller(backend)
        self.start(controller, sequence(video(0), video(1), video(2)))
        self.ends(controller, backend)
        controller.close()
        again = Player()
        controller = self.controller(again)
        controller.dispatch('return', {})
        controller.worker.submit(lambda: None).result(timeout=3)
        self.ends(controller, again)
        self.assertEqual(again.order, IDS[1:3])

    def test_a_missing_video_is_skipped_and_named(self):
        backend = Player(gone=(IDS[1], IDS[2]))
        controller = self.controller(backend)
        self.start(controller, sequence(*[video(n) for n in range(4)]))
        self.ends(controller, backend)
        self.assertEqual(backend.order, [IDS[0], IDS[3]])
        self.assertEqual([x['name'] for x in controller.snapshot()['station']['skipped']], ['Song 1', 'Song 2'])
        self.assertNotIn('music', controller.errors)
        self.assertEqual([x['id'] for x in controller.station_history[0]['tracks']], [IDS[0], IDS[3]],
                         'a skipped video was not played')

    def test_a_missing_first_video_is_skipped(self):
        backend = Player(gone=(IDS[0],))
        controller = self.controller(backend)
        self.start(controller, sequence(video(0), video(1)))
        self.assertEqual(backend.order, [IDS[1]])

    def test_when_nothing_plays_it_stops_trying(self):
        backend = Player(gone=IDS)
        controller = self.controller(backend)
        self.start(controller, sequence(*[video(n) for n in range(20)]))
        self.assertEqual(len(backend.tried), room_session.MAX_SKIPS + 1)
        self.assertIn('Video unavailable', controller.errors['music'])

    def test_a_video_that_drops_twice_gives_way_to_the_next(self):
        backend = Player()
        controller = self.controller(backend)
        self.start(controller, sequence(video(0), video(1)))
        controller.refresh()
        backend.gone.add(IDS[0])
        backend.state['music']['status'] = 'Stopped'
        controller.refresh()
        for _ in range(3):
            controller.worker.submit(lambda: None).result(timeout=3)
        self.assertEqual(backend.order, IDS[:2])

    def test_library_music_and_videos_mix(self):
        backend = Player()
        controller = self.controller(backend)
        album = [{'provider': 'jellyfin', 'id': 'one', 'type': 'Audio', 'name': 'One'},
                 {'provider': 'jellyfin', 'id': 'two', 'type': 'Audio', 'name': 'Two'}]
        with mock.patch('online_services.jellyfin_queue', return_value=album):
            self.start(controller, sequence(video(0), library('single'), library('album', 'MusicAlbum'), video(1)))
        for _ in range(4):
            self.ends(controller, backend)
        self.assertEqual(backend.order, [IDS[0], 'single', 'one', 'two', IDS[1]])
        self.assertNotIn('resolver', controller.active['music'])


class RealBackend(unittest.TestCase):
    def test_a_video_is_resolved_and_kept_open_at_its_end(self):
        backend = room_session.Backend.__new__(room_session.Backend)
        backend.remote = None
        started = {}

        def start_radio(item, ytdlp=None, cancel_event=None, mpv_options=None):
            started.update(item=item, ytdlp=ytdlp, options=mpv_options)
        with mock.patch.object(hub, 'start_radio', start_radio), mock.patch('shutil.which', return_value='/bin/yt-dlp'):
            actual = backend.start_music({'reference': station_engine.track(video(0))}, threading.Event())
        self.assertEqual(started['item']['url'], 'https://www.youtube.com/watch?v=' + IDS[0])
        self.assertEqual(started['ytdlp'], '/bin/yt-dlp')
        self.assertIn('--keep-open=yes', started['options'])
        self.assertEqual(actual['id'], 'youtube-' + IDS[0])


class Service(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = mcp_store.Store(self.temp.name)

    def test_several_tracks_are_saved_in_order(self):
        for sources, kind in (([video(1), video(0)], 'sequence'), ([library('a'), video(0)], 'sequence'),
                              ([video(0)], 'collection'),
                              ([video(0), {'source_id': 'twitch-channel', 'url': 'https://www.twitch.tv/x'}], 'collection')):
            station = self.store.create_station('S', sources)
            self.assertEqual(station['generation']['kind'], kind)
            self.assertEqual(remote_sources.received(station)['generation']['kind'], kind)
            self.assertEqual(self.store.describe_station(station)['plays_in_order'], kind == 'sequence')

    def test_a_station_saved_before_this_plays_in_order_too(self):
        station = self.store.create_station('Old', [video(1), video(0)])
        with self.store._write('stations.json', []) as stations:
            stations[0]['generation'] = {'kind': 'collection'}
        self.assertEqual(self.store.station(station['id'])['generation']['kind'], 'sequence')

    def test_it_says_who_can_hear_the_station(self):
        def note(*sources):
            return self.store.describe_station(self.store.create_station('S', list(sources))).get('note', '')
        self.assertIn('only on the desktop', note(video(0), video(1)))
        self.assertIn('1 of its 2', note(video(0), library('a')))
        self.assertEqual(note(library('a')), '')


class Playlist(unittest.TestCase):
    def test_which_links_are_playlists(self):
        for url, wanted in (('https://www.youtube.com/playlist?list=PLabcdef123456', 'PLabcdef123456'),
                            ('https://music.youtube.com/playlist?list=OLAK5uy_abc', 'OLAK5uy_abc'),
                            ('https://www.youtube.com/watch?v=aaaaaaaaaaa&list=RDaaaaaaaaaaa', 'RDaaaaaaaaaaa'),
                            ('https://youtu.be/aaaaaaaaaaa?list=PLabcdef123456', 'PLabcdef123456'),
                            ('https://www.youtube.com/watch?v=aaaaaaaaaaa', None),
                            ('https://example.test/playlist?list=PLabcdef123456', None),
                            ('http://www.youtube.com/playlist?list=PLabcdef123456', None),
                            ('https://www.youtube.com/playlist?list=PL%20x', None)):
            self.assertEqual(youtube_search.playlist_id(url), wanted, url)

    def test_a_playlist_becomes_a_station(self):
        lines = ['{"id": "%s", "title": "Song %d", "channel": "Band - Topic", "duration": 200, "playlist_title": "Mix"}'
                 % (IDS[n], n) for n in range(3)]
        lines.insert(1, '{"id": "%s", "title": "[Private video]", "playlist_title": "Mix"}' % IDS[9])
        asked = []

        def runner(argv, _cancel, _timeout):
            asked.append(argv)
            return lines
        found = youtube_search.playlist('https://www.youtube.com/playlist?list=PLabcdef123456', runner=runner)
        self.assertEqual((found['name'], found['left_out'], [row['id'] for row in found['rows']]), ('Mix', 1, IDS[:3]))
        self.assertEqual(asked[0][-1], 'https://www.youtube.com/playlist?list=PLabcdef123456')
        self.assertIn('--ignore-config', asked[0])
        station = station_engine.normalize(youtube_search.playlist_station(found))
        self.assertEqual(station['generation']['kind'], 'sequence')
        self.assertEqual([station_engine.track(s) for s in station['sources']][0],
                         {'provider': 'youtube', 'id': IDS[0], 'type': 'Audio', 'name': 'Song 0', 'artist': 'Band'})

    def test_the_link_sheet_offers_a_station(self):
        import next_links
        for url, keys in (('https://www.youtube.com/playlist?list=PLabcdef123456', ['station', 'original']),
                          ('https://www.youtube.com/watch?v=aaaaaaaaaaa&list=PLabcdef123456',
                           ['music', 'video', 'picture', 'atmosphere', 'station', 'original']),
                          ('https://www.youtube.com/watch?v=aaaaaaaaaaa',
                           ['music', 'video', 'picture', 'atmosphere', 'original'])):
            preview = next_links.descriptor(url)
            self.assertEqual([key for key, _words in next_links.sheet_destinations(preview)], keys)
            self.assertEqual(next_links.playlist_link(preview), url if 'station' in keys else None)

    def test_what_the_window_says(self):
        import next_station
        station = station_engine.normalize(sequence(video(0), library('a')))
        self.assertFalse(next_station.programmable(station))
        self.assertEqual(next_station.origin(station), 'Plays in order · 2 sources · Jellyfin · YouTube')
        self.assertEqual(next_station.skipped_words(['One']), 'Skipped One: it can’t be played here')
        self.assertEqual(next_station.skipped_words(list('abcde')), 'Skipped a, b, c and 2 more: they can’t be played here')

    def test_an_empty_playlist_is_said(self):
        with self.assertRaises(youtube_search.SearchError):
            youtube_search.playlist('https://www.youtube.com/playlist?list=PLabcdef123456', runner=lambda *_: [])


if __name__ == '__main__':
    unittest.main()
