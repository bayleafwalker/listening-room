"""Implementation tests for phone continuation (PHC), from the independent review of feat/phc.

The acceptance oracles are the acceptance author's (test_listening_phc_oracles.py and the PHC probe); these pin the
review's findings: what may go to a phone as public radio (Decision 4 and D3), how a source's kind is told (never
from its name), the resume of an ended generated station, the desktop's reading of the service's answers, the
continuation's words when the library cannot confirm AudioMuse, and the phone stream line once the window closes.
"""
import http.server
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from source_tree import use_source   # noqa: E402

use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')

import desktop_link   # noqa: E402


def radio_snapshot(url, kind='radio', name='Public radio', source_id='somafm-groove-salad', **extra):
    return {'active': {'music': dict({'source_id': source_id, 'name': name, 'kind': kind, 'url': url}, **extra)},
            'layers': {'music': {'status': 'Playing'}}}


class PublicRadio(unittest.TestCase):
    """Review should-fix 1: only a radio source on a public host goes to a phone by its own address."""

    def test_public_radio_goes_by_its_own_address(self):
        offer = desktop_link.phone_offer(radio_snapshot('https://ice.somafm.example.org/groovesalad-128-mp3'))
        self.assertEqual(offer[:2], ('radio', 'https://ice.somafm.example.org/groovesalad-128-mp3'))

    def test_streams_that_are_not_public_radio_stay_here_with_words(self):
        cases = {
            'a pasted stream': radio_snapshot('https://radio.example.org/live', kind='stream', source_id='custom-stream'),
            'a stream without a kind': radio_snapshot('https://radio.example.org/live', kind=None, source_id='custom-stream'),
            'a resolver preview': radio_snapshot('https://radio.example.org/live', resolver=True),
            'loopback': radio_snapshot('http://127.0.0.1:8000/stream'),
            'a private address': radio_snapshot('http://192.168.1.20:8000/stream'),
            'link-local': radio_snapshot('http://169.254.10.1/stream'),
            'IPv6 loopback': radio_snapshot('http://[::1]:8000/stream'),
            'a .local name': radio_snapshot('http://music-box.local/stream'),
            'a bare machine name': radio_snapshot('http://jukebox/stream'),
            'a credential in the query': radio_snapshot('https://radio.example.org/live?token=abc'),
        }
        for label, snapshot in cases.items():
            with self.subTest(label):
                offer = desktop_link.phone_offer(snapshot)
                self.assertEqual(offer[0], 'stays', offer)
                self.assertGreaterEqual(len(offer[1].split()), 8, offer)
                self.assertNotIn('://', offer[1])


class KindNotName(unittest.TestCase):
    """Review should-fix 2: YouTube and Twitch are told by the source's kind, id and host, never by its name."""

    def test_a_radio_named_after_twitch_or_youtube_is_still_radio(self):
        for name in ('Twitch FM', 'YouTube Hits Radio', 'youtube'):
            with self.subTest(name):
                offer = desktop_link.phone_offer(radio_snapshot('https://stream.example.org/hits', name=name,
                                                                tags=['twitch', 'youtube']))
                self.assertEqual(offer[0], 'radio', offer)

    def test_youtube_and_twitch_stay_here_and_are_named(self):
        cases = {
            'YouTube': radio_snapshot('https://www.youtube.com/watch?v=aaaaaaaaaaa', kind=None, source_id='youtube-video',
                                      name='YouTube audio', resolver=True),
            'Twitch': radio_snapshot('https://www.twitch.tv/somechannel', kind=None, source_id='twitch-channel',
                                     name='Twitch · somechannel', resolver=True),
        }
        cases['YouTube by host'] = radio_snapshot('https://youtu.be/aaaaaaaaaaa', kind='radio', source_id='x')
        for label, snapshot in cases.items():
            with self.subTest(label):
                offer = desktop_link.phone_offer(snapshot)
                self.assertEqual(offer[0], 'stays', offer)
                self.assertIn(label.split()[0], offer[1])


class EndedGeneratedStation(unittest.TestCase):
    """Review minor 5: an ended generated station goes on after its last track even when no position is known."""

    def snapshot(self, layer, media):
        reference = {'provider': 'jellyfin', 'id': 'a' * 32, 'type': 'Audio', 'name': 'Seed'}
        definition = {'name': 'One song mix', 'sources': [{'source_id': 'library', 'reference': reference}],
                      'end_policy': 'stop', 'generation': {'kind': 'audiomuse'}}
        return {'station': {'definition': definition, 'current': reference, 'can_next': False},
                'active': {'music': {'reference': reference, 'station': definition}},
                'layers': {'music': layer}, 'media': media}

    def test_no_position_sends_one_past_the_end(self):
        for label, media, wanted in (('with its length', {'eof_reached': True, 'duration': 212.4}, 212.4),
                                     ('without its length', {'eof_reached': True}, desktop_link.PAST_THE_END)):
            with self.subTest(label):
                body, _ = desktop_link.handoff_body(self.snapshot({'status': 'Paused'}, media))
                self.assertEqual(body['item']['id'], 'a' * 32)
                self.assertEqual(body['position'], wanted)
                self.assertEqual(body['station']['generation'], {'kind': 'audiomuse'})

    def test_a_known_position_is_kept(self):
        body, _ = desktop_link.handoff_body(self.snapshot({'status': 'Paused', 'position': 99.5}, {'eof_reached': True}))
        self.assertEqual(body['position'], 99.5)


class ServiceAnswers(unittest.TestCase):
    """Review minor 8: an answer that is not a JSON object is "answered", not "cannot be reached"; a connection cut
    short (IncompleteRead) is unreachable; nothing raises AttributeError."""

    def serve(self, body, length=None):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(length if length is not None else len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                self.close_connection = True
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        token = Path(folder.name) / 'token'
        token.write_text('desktop-token-test\n')
        os.chmod(token, 0o600)
        return 'http://127.0.0.1:%d' % server.server_address[1], str(token)

    def test_unreadable_answers_are_answered(self):
        for label, body in (('not JSON', b'<html>proxy</html>'), ('a JSON list', b'[1, 2]'), ('a JSON string', b'"on"')):
            with self.subTest(label):
                service, token = self.serve(body)
                with self.assertRaises(desktop_link.Answered):
                    desktop_link.handoff_state(service, token)
                with self.assertRaises(ValueError) as caught:
                    desktop_link.handoff({'station': {}}, service, token)
                self.assertNotIn('cannot be reached', str(caught.exception))

    def test_an_answer_cut_short_is_unreachable(self):
        service, token = self.serve(b'{"available": tr', length=400)
        with self.assertRaises(desktop_link.Unreachable):
            desktop_link.handoff_state(service, token)

    def test_nothing_listening_is_unreachable(self):
        service, token = self.serve(b'{}')
        port = int(service.rsplit(':', 1)[1])
        with self.assertRaises(desktop_link.Unreachable):
            desktop_link.handoff_state('http://127.0.0.1:%d' % (port + 1 if port < 65535 else port - 1), token)


class ContinuationWords(unittest.TestCase):
    """Review minor 3: when the library cannot confirm AudioMuse's suggestions, the words say so, not that AudioMuse
    suggested nothing new."""

    def stream(self, verify):
        import station_stream
        fake = types.SimpleNamespace(problems=[], end_reason=None, stopped=threading.Event(), key='handoff-test',
                                     unplayable=set())
        fake.program = types.SimpleNamespace(recent=[{'id': 'a' * 32}])
        fake.similar = types.SimpleNamespace(configured=lambda: True, similar=lambda seed, timeout: ['b' * 32])
        fake.library = types.SimpleNamespace(verify=verify, instant_mix=lambda seed, timeout: [{'id': 'a' * 32}])
        for name in ('_bounded', '_note'):
            setattr(fake, name, types.MethodType(getattr(station_stream.Stream, name), fake))
        return fake, station_stream

    def test_a_failed_library_check_is_said_as_such(self):
        def broken(ids, timeout):
            raise OSError('library down')
        fake, station_stream = self.stream(broken)
        self.assertFalse(station_stream.Stream._continue(fake))
        self.assertTrue(any('could not confirm' in problem for problem in fake.problems), fake.problems)
        self.assertFalse(any('suggested nothing new' in problem for problem in fake.problems), fake.problems)
        self.assertIn('could not confirm', fake.end_reason)

    def test_an_empty_confirmation_still_says_nothing_new(self):
        fake, station_stream = self.stream(lambda ids, timeout: [])
        self.assertFalse(station_stream.Stream._continue(fake))
        self.assertTrue(any('suggested nothing new' in problem for problem in fake.problems), fake.problems)


class PhoneStreamClosed(unittest.TestCase):
    """Review minor 7: once the window closes, the phone stream line schedules and shows nothing."""

    def test_close_cancels_the_ended_timer_and_late_answers_do_nothing(self):
        import gi
        gi.require_version('GLib', '2.0')
        from gi.repository import GLib
        import next_phone
        shown = []
        stream = next_phone.PhoneStream.__new__(next_phone.PhoneStream)
        stream.window = types.SimpleNamespace(closed=False)
        stream.box = types.SimpleNamespace(set_visible=lambda value: shown.append(('box', value)))
        stream.say = lambda *args, **kwargs: shown.append(('say',) + args)
        stream.name, stream.status, stream.read_at, stream.on_air = 'Mix', None, 0., True
        stream.timer = stream.polling = stream.hide_timer = None
        stream.generation = 1
        stream.ended('The phone stream ended: it played its last track.')
        self.assertIsNotNone(stream.hide_timer)
        timer = stream.hide_timer
        stream.window.closed = True
        stream.close()
        self.assertIsNone(stream.hide_timer)
        self.assertIsNone(GLib.main_context_default().find_source_by_id(timer))
        shown.clear()
        stream.on_air = True        # an answer that was in flight when the window closed
        stream.read(stream.generation, {'available': True, 'status': {'title': 'Late', 'listeners': 1}})
        stream.unreachable(stream.generation, desktop_link.Unreachable('gone'))
        stream.show({'title': 'Late'})
        self.assertEqual(shown, [])
        self.assertIsNone(stream.timer)


class PhoneStreamRecovery(unittest.TestCase):
    """A temporary service outage hides controls, but a later successful poll restores the phone stream."""

    def test_controls_and_track_return_after_the_service_recovers(self):
        import next_phone

        stream = next_phone.PhoneStream.__new__(next_phone.PhoneStream)
        stream.window = types.SimpleNamespace(closed=False)
        stream.name, stream.status, stream.read_at, stream.on_air = 'Evening station', None, 0., True
        stream.timer = stream.polling = stream.hide_timer = None
        stream.generation = 4
        stream.headline = types.SimpleNamespace(set_text=lambda text: rendered.append(('headline', text)))
        stream.detail = types.SimpleNamespace(set_text=lambda text: rendered.append(('detail', text)),
                                              set_visible=lambda visible: rendered.append(('detail-visible', visible)))
        stream.box = types.SimpleNamespace(set_visible=lambda visible: rendered.append(('box-visible', visible)))
        stream.next = types.SimpleNamespace(set_visible=lambda visible: rendered.append(('next-visible', visible)),
                                            set_sensitive=lambda enabled: rendered.append(('next-enabled', enabled)),
                                            set_tooltip_text=lambda text: None)
        stream.stop = types.SimpleNamespace(set_visible=lambda visible: rendered.append(('stop-visible', visible)),
                                            set_sensitive=lambda enabled: rendered.append(('stop-enabled', enabled)),
                                            set_tooltip_text=lambda text: None)
        stream.back = types.SimpleNamespace(set_visible=lambda visible: rendered.append(('back-visible', visible)),
                                            set_sensitive=lambda enabled: rendered.append(('back-enabled', enabled)))
        schedules, rendered = [], []
        stream.schedule = schedules.append

        stream.unreachable(4, desktop_link.Unreachable('offline'))
        self.assertTrue(stream.on_air, 'a lost status poll does not end the handoff')
        self.assertEqual(schedules, [next_phone.UNREACHABLE_POLL_SECONDS])
        self.assertIn(('next-visible', False), rendered)

        recovered = {'station': 'Evening station', 'title': 'First light', 'artist': 'Fixture Ensemble',
                     'listeners': 2, 'playing': True}
        stream.read(4, {'available': True, 'status': recovered})

        self.assertEqual(stream.status, recovered)
        self.assertTrue(stream.on_air)
        self.assertEqual(schedules, [next_phone.UNREACHABLE_POLL_SECONDS, next_phone.POLL_SECONDS])
        self.assertIn(('next-visible', True), rendered)
        self.assertIn(('stop-visible', True), rendered)
        self.assertIn(('headline', 'Playing on phone · Evening station'), rendered)
        self.assertIn(('detail', 'First light · Fixture Ensemble · 2 listening'), rendered)


if __name__ == '__main__':
    unittest.main()
