"""UXQ-L: launch links and Listen, as found by the exploratory test of 2026-12-10 (LC-1, LC-2, LC-4, LC-5, L1 to L9).

The real main window on a private Xvfb with the fixtures of tests/probes/o6_env.py (a real controller, fake
players, a private HOME): it re-executes itself under xvfb-run and dbus-run-session, and nothing reaches the
desktop session or real credentials. The link server is a loopback HTTP server of this file.
"""
import http.server
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / 'probes'))
sys.path.insert(0, str(HERE))
if '--output' not in sys.argv:
    sys.argv += ['--output', tempfile.mkdtemp(prefix='listening-uxq-l-')]
import o6_env  # noqa: E402  (re-executes this file on Xvfb when there is no private display yet)

ENV = o6_env.Env(__doc__)
STREAM = 'https://radio.example.test/live.mp3'
OPEN = 'listening-room://open?url=https%3A%2F%2Fradio.example.test%2Flive.mp3'


class Answers(http.server.BaseHTTPRequestHandler):
    """/stream is audio without an extension, /page a web page, /moved redirects to /stream."""

    def do_GET(self):
        if self.path == '/moved':
            self.send_response(302)
            self.send_header('Location', '/stream')
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Type', 'audio/mpeg' if self.path == '/stream' else 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(b'x' * 64)

    def log_message(self, *_):
        pass


class Command:
    def __init__(self, *arguments):
        self.arguments, self.errors = ['listening-room'] + list(arguments), []

    def get_arguments(self):
        return self.arguments

    def printerr(self, text):
        self.errors.append(text)


SERVER = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Answers)


def setUpModule():
    ENV.__enter__()
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()


def tearDownModule():
    SERVER.shutdown()
    SERVER.server_close()
    ENV.__exit__(None, None, None)


def next_station_end(station):
    import next_station
    return next_station.with_end(station, 'Stop' if next_station.end_label(station) == 'Repeat' else 'Repeat')


class Pure(unittest.TestCase):
    """What needs no window."""

    @classmethod
    def setUpClass(cls):
        cls.env, cls.base = ENV, 'http://127.0.0.1:%d' % SERVER.server_address[1]

    def test_a_launch_hands_over_whatever_link_it_was_given(self):
        parse = self.env.next_window.launch_arguments
        self.assertEqual(parse([]), ('browse', None))
        self.assertEqual(parse(['listening-room://open']), ('browse', ''))
        self.assertEqual(parse(['listening-room://open?url=']), ('browse', ''))
        self.assertEqual(parse(['not a link at all']), ('browse', 'not a link at all'))
        self.assertEqual(parse(['--mini', OPEN]), ('mini', STREAM))

    def test_save_as_station_knows_a_saved_library_station_by_its_item(self):
        # Operator report 2026-12-11: library music has no stream URL, so after the review repair a saved album was
        # never recognised and its row kept offering Save as station.
        import next_listen
        import next_station
        album = {'provider': 'jellyfin', 'id': 'album-1', 'type': 'MusicAlbum', 'name': 'Set Free'}
        saved = dict(next_station.station_from_source(album), id='station-saved')
        twin = next_listen.saved_twin(next_station.station_from_source(album), [saved])
        self.assertEqual((twin or {}).get('id'), 'station-saved')
        other = dict(album, id='album-2')
        self.assertIsNone(next_listen.saved_twin(next_station.station_from_source(other), [saved]))
        self.assertIsNone(next_listen.saved_twin(next_station.station_from_source(dict(album, name='Other')),
                                                 [dict(saved, sources=[{'url': 'https://radio.example.org/a.mp3'}])]))

    def test_a_new_station_never_takes_the_place_of_a_saved_one(self):
        import station_engine
        evening = station_engine.normalize(dict(o6_env.RADIO_STATION, name='Evening'))
        renamed = dict(station_engine.normalize(dict(o6_env.RADIO_STATION, name='Night')), name='Dusk')
        saved = [evening, renamed]
        second = station_engine.beside({'name': 'evening', 'sources': []}, saved)
        self.assertEqual(second['name'], 'evening 2')
        self.assertNotIn(second['id'], {s['id'] for s in saved})
        third = station_engine.beside({'name': 'Evening'}, saved + [dict(second)])
        self.assertEqual(third['name'], 'Evening 3')
        # "Night" is free as a name, but a renamed station still holds the identity that name gives.
        night = station_engine.beside({'name': 'Night'}, saved)
        self.assertEqual(night['name'], 'Night')
        self.assertNotIn(night['id'], {s['id'] for s in saved})
        self.assertEqual(station_engine.beside({'name': 'Morning'}, saved)['id'], station_engine.name_identity('Morning'))
        self.assertIs(station_engine.beside(evening, saved), evening)        # an edit keeps its identity
        self.assertIs(station_engine.same_station({'name': 'EVENING'}, saved), evening)
        self.assertIs(station_engine.same_station({'id': renamed['id'], 'name': 'Other'}, saved), renamed)
        self.assertIsNone(station_engine.same_station({'name': 'Night'}, saved))
        self.assertEqual(station_engine.normalize(dict(o6_env.RADIO_STATION, name='Evening'))['id'],
                         station_engine.name_identity('Evening'))

    def test_the_server_says_whether_an_extensionless_link_is_audio(self):
        import remote_sources
        self.assertEqual(remote_sources.stream_answer(self.base + '/stream'), {'audio': True, 'type': 'audio/mpeg'})
        self.assertEqual(remote_sources.stream_answer(self.base + '/moved')['audio'], True)
        self.assertEqual(remote_sources.stream_answer(self.base + '/page'), {'audio': False, 'type': 'text/html'})
        with self.assertRaises(OSError):
            remote_sources.stream_answer('http://127.0.0.1:1/stream', timeout=2)
        for kind in ('audio/aacp', 'application/ogg; codecs=opus', 'application/x-mpegURL', 'audio/x-scpls'):
            self.assertTrue(remote_sources.audio_type(kind), kind)
        for kind in ('text/html', 'video/mp4', '', None, 'application/json'):
            self.assertFalse(remote_sources.audio_type(kind), kind)

    def test_only_a_link_the_address_cannot_classify_is_asked_about(self):
        import next_links
        import online_services
        ask = lambda url: next_links.unclassified(next_links.descriptor(url))    # noqa: E731
        self.assertEqual(online_services.playable_link(self.base + '/stream')['actions'], ['music', 'atmosphere', 'original'])
        self.assertEqual(online_services.playable_link(self.base + '/page')['actions'], ['original'])
        self.assertEqual(online_services.playable_link('http://127.0.0.1:1/x')['actions'], ['original'])
        self.assertTrue(ask('https://ice1.somafm.com/groovesalad-128-mp3'))
        for url in (STREAM, 'https://www.youtube.com/@somebody', 'https://www.youtube.com/watch?v=aaaaaaaaaaa',
                    'https://www.twitch.tv/lofigirl', 'https://media.example.test/clip.mp4'):
            self.assertFalse(ask(url), url)
        offered = next_links.sheet_destinations(next_links.stream_preview(
            next_links.descriptor('https://ice1.somafm.com/groovesalad-128-mp3')))
        self.assertEqual([words for _key, words in offered], ['Play', 'Play as ambience', 'Open elsewhere'])
        self.assertIn('a web page, not audio', next_links.not_audio_note('example.org', 'text/html'))

    def test_new_station_search_says_what_is_not_connected_and_keeps_built_in_radio_offline(self):
        import listening_hub as hub
        import next_new_station as new
        radio = [{'kind': 'radio', 'name': 'SomaFM Groove Salad', 'url': 'https://somafm.com/groovesalad.pls', 'tags': []}]
        host = mock.Mock(channels=[], twitch={'state': 'setup'})
        host.window.radio = radio
        host.library_configured.return_value = False
        cancel = threading.Event()
        self.assertEqual(new.seed_search('library', 'piano', host, cancel), ([], new.LIBRARY_SETUP))
        self.assertEqual(new.seed_search('channels', 'lofi', host, cancel), ([], new.TWITCH_SETUP))
        self.assertIn('Connections › Jellyfin', new.LIBRARY_SETUP)
        self.assertIn('Connections › Twitch', new.TWITCH_SETUP)
        with mock.patch.object(hub, 'search_radio', side_effect=OSError('no network')):
            rows, note = new.seed_search('radio', 'soma', host, cancel)
            self.assertEqual([row['title'] for row in rows], ['SomaFM Groove Salad'])
            self.assertEqual(note, new.RADIO_OFFLINE)
            self.assertEqual(new.seed_rows('radio', 'soma', host, cancel), rows)
            self.assertEqual(new.seed_search('radio', 'zzqq', host, cancel), ([], new.RADIO_OFFLINE))
        host.twitch = {'state': 'ready'}
        self.assertEqual(new.seed_search('channels', 'lofi', host, cancel), ([], None))


class Window(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env, cls.base = ENV, 'http://127.0.0.1:%d' % SERVER.server_address[1]

    def setUp(self):
        env = self.env
        env.app.window = None
        self.leave()
        for station in list(env.controller.stations()):
            env.service.execute('station.delete', {'id': station['id']})
        self.said = []

    def tearDown(self):
        for window in list(self.env.app.get_windows()):
            window.close()
        self.env.pump(.3)
        self.env.app.window = None

    def leave(self):
        if self.env.controller.active:
            self.env.service.execute('stop', {})
            self.env.settle(.4)

    def hear(self, window):
        """Record the window's toasts."""
        if getattr(window, 'heard', False):
            return window
        window.heard = True
        real = window.toast

        def toast(title, *args, **kwargs):
            self.said.append(title)
            return real(title, *args, **kwargs)
        window.toast = toast
        return window

    def open(self, page='listen'):
        window = self.hear(self.env.launch(page=page))
        self.env.app.window = window
        return window

    def launch(self, *arguments, wait=1.5):
        """A second launch, delivered to the running application the way GApplication delivers it."""
        env = self.env
        code = env.next_window.NextApp.do_command_line(env.app, Command(*arguments))
        self.hear(env.app.window)
        env.pump(wait)
        return code

    def dialog(self, window):
        dialog = window.get_visible_dialog()
        return type(dialog).__name__ if dialog is not None else None

    def close_dialog(self, window):
        dialog = window.get_visible_dialog()
        if dialog is not None:
            dialog.force_close()
            self.env.pump(.8)

    def sheet_words(self, window):
        sheet = window.get_visible_dialog()
        return [button.get_label() for button in self.env.widgets(sheet.buttons)
                if isinstance(button, self.env.Gtk.Button)]

    # ---- launch links ----------------------------------------------------------------------------------

    def test_lc1_a_play_here_link_asks_before_playing_and_a_failure_is_said(self):
        import desktop_link
        window = self.open()
        with mock.patch.object(desktop_link, 'resolve', return_value={'name': 'Late reading', 'enter': {}}):
            self.launch('listening-room://play?station=abc')
            self.assertEqual(self.dialog(window), 'AlertDialog')
            self.assertEqual(window.get_visible_dialog().get_heading(), 'Play Late reading?')
            self.close_dialog(window)
        with mock.patch.object(desktop_link, 'resolve', side_effect=ValueError('the service did not resolve this link')):
            self.launch('listening-room://play?room=midnight-library')
            self.assertIsNone(self.dialog(window))
            self.assertEqual(self.said, ['This Play here link could not be opened: the service did not resolve this link'])
        self.assertEqual(window.section_errors, {})

    def test_lc2_a_link_given_while_a_dialog_is_open_waits_and_opens_when_it_closes(self):
        import next_listen
        window = self.open()
        window.open_preferences()
        self.env.pump(.8)
        self.launch(OPEN)
        self.assertEqual(self.dialog(window), 'PreferencesDialog')
        self.assertEqual(window.listen.launch_link, STREAM)
        self.assertEqual(self.said.count(next_listen.LINK_WAITING), 1)
        self.env.pump(1.5)       # later snapshots neither drop the link nor repeat the words
        self.assertEqual(self.said.count(next_listen.LINK_WAITING), 1)
        self.close_dialog(window)
        self.assertEqual(self.dialog(window), 'LinkSheet')
        self.assertIsNone(window.listen.launch_link)
        self.assertEqual(self.sheet_words(window), ['Play', 'Play as ambience', 'Open elsewhere'])

    def test_lc2_a_play_here_link_resolved_under_a_dialog_asks_when_it_closes(self):
        import desktop_link
        window = self.open()
        with mock.patch.object(desktop_link, 'resolve', return_value={'name': 'Late reading', 'enter': {}}):
            window.shortcuts_dialog()
            self.env.pump(.6)
            first = self.dialog(window)
            window.listen.open_play_here('listening-room://play?station=abc')
            self.env.pump(1.0)
            self.assertEqual(self.dialog(window), first)
            self.close_dialog(window)
        self.assertEqual(self.dialog(window), 'AlertDialog')

    def test_lc4_a_link_for_the_mini_player_alone_shows_its_sheet_on_a_visible_window(self):
        window = self.open()
        window.open_mini()
        self.env.pump(.6)
        window.set_visible(False)
        self.env.pump(.4)
        self.launch('--mini', OPEN)
        self.assertEqual(self.dialog(window), 'LinkSheet')
        self.assertTrue(window.get_visible() and window.get_mapped(), 'the sheet is on a hidden window')

    def test_lc5_what_is_not_a_link_is_said_so_and_never_silent(self):
        import next_listen
        window = self.open()
        for argument in ('not a link at all', 'listening-room://bogus', 'listening-room://open',
                         'listening-room://open?url=', 'listening-room://open?url=file%3A%2F%2F%2Fetc%2Fpasswd',
                         'listening-room://open?url=ftp%3A%2F%2Fexample.com%2Fa.mp3', 'http://[::1'):
            del self.said[:]
            self.assertEqual(self.launch(argument, wait=.6), 0)
            empty = argument.endswith(('//open', 'url='))
            self.assertEqual(self.said, [next_listen.NO_LINK if empty else next_listen.NOT_A_LINK], argument)
            self.assertIsNone(self.dialog(window))
        del self.said[:]
        self.launch('listening-room://open?url=http%3A%2F%2F192.168.1.5%3A8096%2Fx', wait=.6)
        self.assertEqual(self.said, [next_listen.PRIVATE_LINK])
        self.assertEqual(next_listen.NOT_A_LINK, 'That is not a link Listening Room can open.')

    # ---- stations ----------------------------------------------------------------------------------------

    def stations(self):
        return {station['name']: station for station in self.env.controller.stations()}

    def test_l1_a_station_saved_again_is_left_alone_and_undo_removes_only_a_new_one(self):
        env = self.env
        window = self.open()
        listen = window.listen
        item = next(item for item in window.radio if item.get('kind') == 'radio')
        listen.save_as_station(item)
        env.settle(.8)
        name = item['name']
        self.assertIn(name, self.stations())
        identity = self.stations()[name]['id']
        env.service.execute('station.update', {'id': identity, 'preferences': {'energy': 'Low'}})
        env.settle(.8)
        mark = len(env.log)
        listen.save_as_station(item)
        env.settle(.8)
        self.assertEqual([c for c in env.commands(mark) if c[0].startswith('station.')], [])
        self.assertEqual(self.stations()[name]['preferences'], {'energy': 'Low'})
        self.assertIn(name + ' is already one of your stations. Nothing was changed.', self.said)

    def test_l1_new_station_under_a_taken_name_is_saved_beside_it_and_says_so(self):
        env = self.env
        window = self.open()
        second = [item for item in window.radio if item.get('kind') == 'radio'][1]
        env.service.execute('station.save', {'station': dict(o6_env.RADIO_STATION, name='Evening',
                                                              preferences={'energy': 'Low'})})
        env.settle(.8)
        window.listen.new_station()
        env.pump(.6)
        dialog = window.get_visible_dialog()
        dialog.choose(second, second['name'])
        dialog.name.set_text('Evening')
        env.pump(.3)
        self.assertTrue(dialog.name_note.get_visible())
        self.assertIn('saved beside it as Evening 2', dialog.name_note.get_text())
        self.assertTrue(dialog.create.get_sensitive())
        dialog.create.emit('clicked')
        env.settle(1.0)
        stations = self.stations()
        self.assertEqual(sorted(stations), ['Evening', 'Evening 2'])
        self.assertEqual(stations['Evening']['preferences'], {'energy': 'Low'})
        self.assertEqual(stations['Evening']['sources'][0]['url'], o6_env.RADIO_STATION['sources'][0]['url'])
        self.assertEqual(stations['Evening 2']['sources'][0]['url'], second['url'])

    def test_l9_a_run_of_a_deleted_station_offers_to_save_it_not_to_tune_in(self):
        env = self.env
        window = self.open()
        row = {'id': 7, 'name': 'Gone', 'tracks': 0, 'station_id': 'station-gone', 'action': 'tune',
               'detail': 'Station · no tracks kept · today', 'station': dict(o6_env.RADIO_STATION, name='Gone')}
        entry = window.listen.history_entry(row)
        self.assertEqual(entry['action'][0], 'Save as station')
        self.assertIn('station deleted', entry['detail'])
        self.assertNotIn('Save as station', [words for words, _call in entry['menu']])
        env.service.execute('station.save', {'station': dict(o6_env.RADIO_STATION, name='Gone', id='station-gone')})
        env.settle(.8)
        entry = window.listen.history_entry(row)
        self.assertEqual(entry['action'][0], 'Tune in')
        self.assertEqual(entry['detail'], row['detail'])

    def test_l9_review_history_is_drawn_again_when_the_saved_stations_change(self):
        # Review 2026-12-11: the drawn history was cached by its rows alone, so deleting or saving the station
        # left a stale Tune in or "station deleted" until the rows themselves changed.
        env = self.env
        window = self.open()
        listen = window.listen
        row = {'id': 7, 'name': 'Gone', 'tracks': 0, 'station_id': 'station-gone', 'action': 'tune',
               'detail': 'Station · no tracks kept · today', 'station': dict(o6_env.RADIO_STATION, name='Gone')}
        with mock.patch.object(listen, 'history_rows', return_value=[row]):
            listen.render_history()
            drawn = listen.rebuilds['history']
            listen.render_history()
            self.assertEqual(listen.rebuilds['history'], drawn)
            env.service.execute('station.save', {'station': dict(o6_env.RADIO_STATION, name='Gone', id='station-gone')})
            env.settle(.8)
            listen.render_history()
            self.assertEqual(listen.rebuilds['history'], drawn + 1)

    def test_l1_review_another_stream_under_a_saved_name_is_saved_beside_it(self):
        # Review 2026-12-11: Save as station matched by name alone, so a different stream called like a saved
        # station was refused as "already one of your stations".
        env = self.env
        window = self.open()
        env.service.execute('station.save', {'station': dict(o6_env.RADIO_STATION, name='Evening')})
        env.settle(.8)
        item = {'kind': 'radio', 'name': 'Evening', 'url': self.base + '/other-evening.mp3'}
        window.listen.save_as_station(item)
        env.settle(.8)
        stations = self.stations()
        self.assertEqual(sorted(stations), ['Evening', 'Evening 2'])
        self.assertEqual(stations['Evening 2']['sources'][0]['url'], item['url'])
        self.assertNotIn('Evening is already one of your stations. Nothing was changed.', self.said)

    def test_lc1_review_a_desktop_link_setup_error_never_shows_its_settings(self):
        # Review 2026-12-11: the command-line wording of a setup error reached the toast and could quote a
        # service URL with its password.
        import desktop_link
        import link_protocol
        window = self.open()
        error = link_protocol.ConfigError("--service 'https://ada:hunter2@desk.example:99999' is not a valid URL")
        with mock.patch.object(desktop_link, 'resolve', side_effect=error):
            self.launch('listening-room://play?station=abc')
        self.assertEqual(len(self.said), 1)
        self.assertIn('desktop link is not set up', self.said[0])
        self.assertNotIn('hunter2', self.said[0])
        self.assertNotIn('--service', self.said[0])

    def test_a_setting_changed_on_a_station_that_only_played_says_it_saved_it(self):
        # Operator report 2026-12-11: a setting changed on an unsaved station's page saved it into Your stations
        # without a word.
        env = self.env
        window = self.open()
        listen = window.listen
        station = dict(o6_env.RADIO_STATION, name='Only played', id='station-only-played')
        listen.station, listen.station_id = station, station['id']
        listen.save_station(next_station_end(station))
        env.settle(1.0)
        self.assertIn('Only played', self.stations())
        self.assertIn('Saved Only played as one of your stations', self.said)
        listen.save_station(next_station_end(listen.station))
        env.settle(.8)
        self.assertEqual(self.said.count('Saved Only played as one of your stations'), 1)

    def test_a_dialog_on_now_keeps_the_cursor_and_brings_it_back(self):
        # Operator report 2026-12-11: on a floating window, a dialog over Now could sit under a hidden cursor, since
        # the idle fade hid it and a dialog's pointer never reaches the Now overlay that brings it back.
        env = self.env
        window = self.open(page='now')
        name = lambda: (window.get_cursor().get_name() if window.get_cursor() else None)   # noqa: E731
        window.set_cursor_from_name('none')         # as the idle fade leaves it
        dialog = env.Adw.AlertDialog(heading='A question', body='Close me')
        dialog.add_response('close', 'Close')
        dialog.present(window)
        env.pump(.4)
        self.assertNotEqual(name(), 'none')
        self.assertFalse(window.fades())
        window.fade_out()
        self.assertNotEqual(name(), 'none')
        self.close_dialog(window)

    # ---- layers without a room ---------------------------------------------------------------------------

    def test_l2_ambience_and_a_scene_are_refused_in_words_with_no_room(self):
        import next_listen
        env = self.env
        window = self.open()
        listen = window.listen
        item = next(item for item in window.radio if item.get('kind') == 'radio')
        video = o6_env.VIDEOS[0]
        mark = len(env.log)
        for act, what in ((lambda: listen.play_ambience(item), 'Ambience'),
                          (lambda: listen.play_ambience(video), 'Ambience'),
                          (lambda: listen.scene_from_video(video), 'A scene'),
                          (lambda: listen.show_as_scene(video['url']), 'A scene'),
                          (lambda: listen.choose_destination('atmosphere', STREAM), 'Ambience'),
                          (lambda: listen.choose_destination('picture', video['url']), 'A scene')):
            del self.said[:]
            act()
            env.settle(.5)
            self.assertEqual(self.said, [next_listen.NEEDS_ROOM % what])
        self.assertEqual(env.commands(mark), [])
        layers = env.controller.snapshot().get('layers') or {}
        self.assertFalse([name for name, layer in layers.items() if (layer or {}).get('status') == 'Playing'])
        # In a room the same request plays, and the toast names it.
        env.start_station_room()
        env.pump(1.0)
        del self.said[:]
        listen.play_ambience(item)
        env.settle(1.0)
        self.assertEqual([c[0] for c in env.commands()], ['atmosphere'])
        self.assertEqual(self.said, ['Ambience: ' + item['name']])
        env.service.execute('layer', {'layer': 'atmosphere', 'action': 'stop'})   # the next start brings no ambience along
        env.settle(.5)
        self.leave()

    # ---- links -------------------------------------------------------------------------------------------

    def test_l3_an_extensionless_stream_plays_when_its_server_says_audio_and_a_page_is_explained(self):
        import next_links
        env = self.env
        window = self.open()
        listen = window.listen
        listen.open_link(self.base + '/stream')
        env.pump(1.5)
        self.assertEqual(self.sheet_words(window), ['Play', 'Play as ambience', 'Open elsewhere'])
        self.assertEqual(window.get_visible_dialog().note.get_text(), next_links.CHOOSE_NOTE)
        mark = len(env.log)
        env.press(window.get_visible_dialog(), 'Play')
        env.settle(1.2)
        self.assertEqual(env.commands(mark), [('link', {'url': self.base + '/stream', 'destination': 'music'})])
        self.assertEqual((env.controller.active or {}).get('music', {}).get('url'), self.base + '/stream')
        self.leave()
        env.pump(.6)
        listen.open_link(self.base + '/page')
        env.pump(1.5)
        self.assertEqual(self.sheet_words(window), ['Open elsewhere'])
        said = window.get_visible_dialog().note.get_text()
        self.assertIn('answered with a web page, not audio', said)
        self.close_dialog(window)
        listen.open_link('http://127.0.0.1:1/nothing')
        env.pump(1.5)
        self.assertEqual(self.sheet_words(window), ['Open elsewhere'])
        self.assertIn('could not be asked', window.get_visible_dialog().note.get_text())

    # ---- the index -----------------------------------------------------------------------------------------

    def scope(self, window, key):
        import next_listen
        listen = window.listen
        keys = [name for name, _title in listen.scope_list]
        if key in keys:
            listen.scopes.set_active(keys.index(key))
        else:
            self.assertIn(key, dict(next_listen.MORE_SOURCES), 'not a scope and not under More sources')
            listen.more_sources.emit('clicked')         # More sources, then the source
            self.env.pump(.3)
            listen.source_items[key].emit('clicked')
        self.env.pump(1.0)

    def shown(self, window):
        return [widget.get_text() for widget in self.env.widgets(window.listen.index_body)
                if isinstance(widget, self.env.Gtk.Label) and widget.get_mapped() and widget.get_text()]

    def test_l4_library_without_jellyfin_points_to_its_connection(self):
        import next_listen_more
        env = self.env
        window = self.open()
        listen = window.listen
        with mock.patch.object(type(listen), 'library_identity', staticmethod(lambda: None)):
            listen.config_changed()
            self.scope(window, 'library')
            env.pump(1.0)
            self.assertEqual(listen.library_state, 'unavailable')
            for query in ('', 'piano'):
                listen.search.set_text(query)
                env.pump(1.5)
                shown = self.shown(window)
                self.assertIn(next_listen_more.LIBRARY_SETUP, shown)
                self.assertNotIn('Nothing matched', shown)
                self.assertFalse([text for text in shown if 'not available yet' in text])
                self.assertTrue(env.buttons(listen.index_body, 'Open Preferences'))
            self.assertIn('Preferences › Connections › Jellyfin', next_listen_more.LIBRARY_SETUP)
            env.press(listen.index_body, 'Open Preferences')
            env.pump(.8)
            self.assertEqual(self.dialog(window), 'PreferencesDialog')

    def test_l6_a_stopped_search_says_it_was_stopped(self):
        env = self.env
        window = self.open()
        listen = window.listen
        env.yt_delay = 5.
        try:
            self.scope(window, 'youtube')
            listen.search.set_text('rain')
            env.pump(1.2)
            self.assertTrue(listen.searching)
            env.press(listen.index_body, 'Stop')
            env.pump(.5)
            shown = self.shown(window)
            self.assertIn('Search stopped', shown)
            self.assertNotIn('Nothing matched', shown)
            self.assertTrue(env.buttons(listen.index_body, 'Search again'))
            listen.search.set_text('rain on')
            env.pump(.3)
            self.assertNotIn('Search stopped', self.shown(window))
        finally:
            env.yt_delay = 0.
            listen.search.set_text('')
            env.pump(.3)
        env.yt_available = False
        try:
            listen.search.set_text('fire')
            env.pump(1.2)
            self.assertNotIn('Nothing matched', self.shown(window))
        finally:
            env.yt_available = True

    def test_l7_the_played_page_shows_what_played_and_calls_bookmarks_bookmarks(self):
        # AMB criterion 15: one Played page (the History chip and the History page became it).
        env = self.env
        window = self.open()
        listen = window.listen
        import next_listen
        self.assertNotIn('remembered', dict(next_listen.MORE_SOURCES))
        self.assertNotIn('remembered', dict(listen.scope_list))
        listen.show_history()
        env.pump(1.0)
        self.assertEqual(listen.stack.get_visible_child_name(), 'history')
        page = listen.stack.get_visible_child()
        shown = set(env.texts(page))
        self.assertIn('Played', shown)
        self.assertIn('Bookmarks', shown)
        self.assertNotIn('History', shown)
        if not (listen.snapshot.get('history') or {}).get('plays'):
            self.assertIn('Nothing has played yet.', shown)
        self.assertFalse([text for text in shown if 'Nothing remembered' in text])
        listen.show_index()
        env.start_station_room()
        env.pump(2.0)
        plays = (listen.snapshot.get('history') or {}).get('plays') or []
        self.assertTrue(plays, 'the fixture recorded no play')
        env.press(listen.index_body, 'Played')          # the Music index offers Played once something played
        env.pump(.6)
        self.assertEqual(listen.stack.get_visible_child_name(), 'history')
        self.assertIn(plays[0].get('name') or 'Untitled', set(env.texts(page)))
        self.leave()

    # ---- a failed start ------------------------------------------------------------------------------------

    def test_l5_back_after_try_again_returns_to_listen_and_the_mix_is_not_connecting(self):
        env = self.env
        window = self.open()
        item = next(item for item in window.radio if item.get('kind') == 'radio')
        env.start_error = 'The stream did not answer'
        try:
            window.listen.tune_radio(item)
            env.settle(1.5)
            self.assertIsNone(env.controller.active, 'the fixture left a room that this start joined')
            self.assertEqual((window.pending or {}).get('state'), 'failed')
            self.assertNotEqual(window.mix_summary.get_text(), 'Connecting…')
            window.pending_retry.emit('clicked')
            env.settle(1.5)
            self.assertEqual((window.pending or {}).get('state'), 'failed')
            self.assertNotEqual(window.mix_summary.get_text(), 'Connecting…')
            window.pending_back.emit('clicked')
            env.pump(.6)
        finally:
            env.start_error = None
        self.assertEqual((window.current_page(), window.browse.get_visible_child_name()), ('browse', 'listen'))


if __name__ == '__main__':
    unittest.main(argv=[sys.argv[0]] + os.environ.get('UXQ_L_ONLY', '').split())   # e.g. UXQ_L_ONLY='-k l4 -k l5'
