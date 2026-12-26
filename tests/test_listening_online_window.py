"""Stations an assistant made, in the real window: they arrive, open with their tracks, play from any of them, go.

On a private Xvfb with the fixtures of tests/probes/o6_env.py (a real controller, fake players, a private HOME).
Set ONLINE_WINDOW_SHOTS to a directory to keep screenshots."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / 'probes'))
sys.path.insert(0, str(HERE))
if '--output' not in sys.argv:
    sys.argv += ['--output', os.environ.get('ONLINE_WINDOW_SHOTS') or tempfile.mkdtemp(prefix='listening-online-')]
import o6_env  # noqa: E402  (re-executes this file on Xvfb when there is no private display yet)

ENV = o6_env.Env(__doc__)
ID = 'svc-station-0123456789abcdef'
SONGS = [('RADWIMPS', 'Dream lantern'), ('YOASOBI', 'たぶん'), ('Rokudenashi', '花泡沫'), ('Fujii Kaze', '死ぬのがいいわ'),
         ('imase', 'NIGHT DANCER'), ('ReoNa', 'Scar/let')]


def setUpModule():
    ENV.__enter__()


def tearDownModule():
    ENV.__exit__(None, None, None)


class Window(unittest.TestCase):
    def setUp(self):
        self.env, self.said = ENV, []
        self.env.app.window = None
        import online_stations
        (self.env.controller.directory / online_stations.SEEN).unlink(missing_ok=True)
        self.keep()

    def tearDown(self):
        if self.env.controller.active:
            self.env.service.execute('stop', {})
            self.env.settle(.4)
        for window in list(self.env.app.get_windows()):
            window.close()
        self.env.pump(.3)
        self.env.app.window = None

    def keep(self, *stations, ok=True):
        """What the desktop link would have written: these stations are online."""
        import listening_hub as hub
        import online_stations
        import station_engine
        hub.save_json(self.env.controller.directory / online_stations.FILE, {
            'service': 'http://one', 'ok': ok, 'checked': time.time(), 'stations': [
                {'station': station_engine.normalize(station), 'created': 5, 'maker': 'claude',
                 'revision': str(len(station['sources']))} for station in stations]})
        self.env.controller._changed()

    def station(self, count=len(SONGS), identity=ID, name='Last Train, Wrong Platform'):
        sources = [{'source_id': 'youtube-video', 'id': 'youtube-video', 'artist': SONGS[n % 6][0], 'name': SONGS[n % 6][1],
                    'url': 'https://www.youtube.com/watch?v=%011d' % n} for n in range(count)]
        return {'id': identity, 'name': name, 'sources': sources, 'generation': {'kind': 'sequence'}}

    def open(self):
        window = self.env.launch(page='listen')
        self.env.app.window = window
        real = window.toast

        def toast(title, *args, **kwargs):
            self.said.append((title, args))
            return real(title, *args, **kwargs)
        window.toast = toast
        return window

    def states(self, listen):
        return [listen.track_rows[n]['state'].get_text() for n in sorted(listen.track_rows)]

    def test_it_arrives_opens_plays_from_a_track_and_pauses(self):
        window = self.open()
        listen = window.listen
        self.env.pump(1.)
        self.keep(self.station())
        self.env.pump(2.5)
        self.assertEqual([title for title, _ in self.said], ['New station: Last Train, Wrong Platform'])
        self.assertIsNone(self.env.controller.active, 'arriving plays nothing')
        self.assertTrue([t for t in self.env.texts(listen.index_body) if t == 'New · From Claude · In order · 6 tracks'])
        self.env.shot(window, 'shelf')
        self.said[0][1][1]()                    # the toast's Open
        self.env.pump(1.2)
        self.assertEqual(listen.station_id, ID)
        self.assertEqual(len(listen.track_rows), 6)
        self.assertIn('たぶん', self.env.texts(listen.tracks_card))
        self.assertFalse(listen.fallbacks_card.get_visible() or listen.presenter_card.get_visible()
                         or listen.station_rename.get_visible(), 'nothing here can be changed')
        self.assertEqual(listen.station_tune.get_label(), 'Tune in')
        self.assertEqual(listen.station_origin.get_text(), 'From Claude · Plays in order · 6 sources · YouTube')
        self.assertFalse(self.env.controller.snapshot()['online_stations']['items'][0]['new'])
        self.env.shot(window, 'tracks')
        listen.tracks_list.emit('row-activated', listen.track_rows[2]['row'])
        self.env.settle(2.)
        window.show_listen()
        self.env.pump(1.)
        self.assertEqual(self.states(listen), ['', '', 'Playing', '', '', ''])
        self.assertEqual(listen.station_tune.get_label(), 'Pause')
        self.assertTrue(listen.station_next.get_visible())
        rows = dict(listen.track_rows)
        listen.play_from(4)                     # already on: the page stays, the rows are the same widgets
        self.env.settle(2.)
        self.assertEqual(self.states(listen)[4], 'Playing')
        self.assertEqual(window.page_name, 'browse')
        self.assertIs(rows[4]['row'], listen.track_rows[4]['row'])
        self.env.shot(window, 'playing')
        listen.station_tune.emit('clicked')
        self.env.settle(1.5)
        self.assertEqual((listen.station_tune.get_label(), self.states(listen)[4]), ('Play', 'Paused'))
        self.assertEqual(window.section_errors, {})

    def test_deleting_asks_and_a_refusal_is_said(self):
        import desktop_link
        self.keep(self.station())
        window = self.open()
        card = window.listen.online_stations()[0]
        for failure in (ValueError('The service cannot be reached.'), None):
            with mock.patch.object(desktop_link, 'delete_online', side_effect=failure) as delete:
                window.listen.delete_dialog(card)
                self.env.pump(.6)
                dialog = window.get_visible_dialog()
                self.assertIn('every computer', dialog.get_body())
                delete.assert_not_called()
                dialog.emit('response', 'delete')
                dialog.force_close()
                self.env.pump(.8)
                delete.assert_called_once_with(ID)
        self.assertEqual([title for title, _ in self.said], [
            'Last Train, Wrong Platform was not deleted. The service cannot be reached.',
            'Deleted Last Train, Wrong Platform'])

    def test_one_deleted_elsewhere_leaves_its_page_and_a_failed_check_does_not(self):
        self.keep(self.station())
        window = self.open()
        listen = window.listen
        listen.show_station(listen.online_stations()[0])
        self.env.pump(1.)
        self.keep(self.station(), ok=False)
        self.env.pump(2.5)
        self.assertEqual(listen.station_id, ID)
        self.keep()
        self.env.pump(2.5)
        self.assertIsNone(listen.station_id)
        self.assertEqual(self.said[-1][0], 'Last Train, Wrong Platform is no longer online')
        self.assertEqual(window.section_errors, {})

    def test_a_long_station_shows_its_first_tracks_then_all_and_a_copy_is_kept(self):
        self.keep(self.station(187))
        window = self.open()
        listen = window.listen
        listen.show_station(listen.online_stations()[0])
        self.env.pump(1.)
        self.assertEqual((len(listen.track_rows), listen.tracks_more.get_label()), (50, 'Show all 187'))
        listen.tracks_more.emit('clicked')
        self.env.pump(.5)
        self.assertEqual(len(listen.track_rows), 187)
        listen.station_copy.emit('clicked')
        self.env.pump(2.)
        kept = self.env.controller.stations()[-1]
        self.assertEqual((len(kept['sources']), kept['id'].startswith('svc-')), (187, False))
        self.env.service.execute('station.delete', {'id': kept['id']})
        self.assertEqual(window.section_errors, {})


if __name__ == '__main__':
    unittest.main(argv=sys.argv[:1])
