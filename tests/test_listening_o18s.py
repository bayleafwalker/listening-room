"""Implementation tests for station streams (O18S): station_stream.py and the service's listener routes.

The independent acceptance oracles are the acceptance author's; these cover the implementation's own pieces: MP3
framing, a listener that falls behind, the source split (Decision 4), presenter slots of equal length, and the real
service end to end against a fake Jellyfin that serves generated audio (ffmpeg makes the fixtures).
"""
import email.message
import http.client
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.parse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from source_tree import use_source   # noqa: E402

use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')

import mcp_public   # noqa: E402
import mcp_service   # noqa: E402
import mcp_store   # noqa: E402
import station_stream   # noqa: E402

SERVICE = Path(mcp_service.__file__)
FFMPEG = shutil.which('ffmpeg')
ALBUM = {'provider': 'jellyfin', 'id': 'a1b2c3d4a1b2c3d4a1b2c3d4a1b2c3d4', 'type': 'MusicAlbum', 'name': 'Fixture album'}
LIBRARY = {'source_id': 'library', 'reference': ALBUM}
YOUTUBE = {'source_id': 'youtube-video', 'url': 'https://www.youtube.com/watch?v=Zq8CanaryYT1', 'name': 'A video'}
JELLYFIN_SECRET = 'jellyfin-fixture-secret'


def tone(path, frequency, seconds, extra=()):
    subprocess.run([FFMPEG, '-nostdin', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
                    'sine=frequency=%d:duration=%s' % (frequency, seconds), *extra, str(path)], check=True)


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def wait_until(check, seconds, step=.1):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(step)
    return bool(check())


class Units(unittest.TestCase):
    def frame(self, padding=0, fill=b'\x55'):
        header = bytes([0xFF, 0xFB, 0xA0 | (padding << 1), 0x00])       # MPEG-1 Layer III, 160 kbit/s, 44.1 kHz
        return header + fill * (station_stream.frame_length(header) - 4)

    def test_frame_length(self):
        self.assertEqual(station_stream.frame_length(bytes([0xFF, 0xFB, 0xA0, 0])), 522)
        self.assertEqual(station_stream.frame_length(bytes([0xFF, 0xFB, 0xA2, 0])), 523)
        self.assertEqual(station_stream.frame_length(b'ID3\x04'), 0)
        self.assertEqual(station_stream.frame_length(bytes([0xFF, 0xFB, 0xF0, 0])), 0)

    def test_framer_emits_whole_frames_only(self):
        stream = b'junk' + self.frame() + self.frame(1) + self.frame()
        framer, out, count = station_stream.Framer(), b'', 0
        for start in range(0, len(stream), 97):                         # arbitrary read sizes
            frames, n = framer.feed(stream[start:start + 97])
            self.assertEqual(sum(1 for _ in self.split(frames)), n)
            out, count = out + frames, count + n
        self.assertEqual(count, 3)
        self.assertEqual(out, stream[4:])

    def split(self, data):
        position = 0
        while position < len(data):
            length = station_stream.frame_length(data[position:position + 4])
            self.assertTrue(length, 'every piece handed to a listener starts on a frame')
            yield data[position:position + length]
            position += length
        self.assertEqual(position, len(data))

    def test_listener_that_stops_reading_keeps_only_the_newest(self):
        listener = station_stream.Listener('full', 'phone')
        for number in range(100):
            listener.push(b'%03d' % number + bytes(997), 5000)
        data = listener.read(0)
        self.assertLessEqual(len(data), 5000)
        self.assertEqual(data[:3], b'099', 'the newest frames are what a listener hears first')
        self.assertEqual(listener.dropped, 99, 'what the first delivery leaves out counts as dropped too')
        self.assertEqual(listener.read(0), b'')
        listener.close()
        self.assertIsNone(listener.read(0))

    def test_only_library_sources_leave(self):
        radio = {'source_id': 'somafm', 'id': 'somafm', 'name': 'A radio'}
        path = {'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': '..', 'type': 'Audio'}}
        leaving, skipped = station_stream.split_sources({'sources': [LIBRARY, YOUTUBE, radio, path]})
        self.assertEqual(leaving, [LIBRARY])
        self.assertEqual([(entry['source_id'], entry['name']) for entry in skipped],
                         [('youtube-video', 'A video'), ('somafm', 'A radio'), ('library', 'library')])
        for entry in skipped:
            self.assertTrue(entry['reason'])
            self.assertNotIn('youtube.com', json.dumps(entry))

    def test_no_leaving_source_refuses_with_the_reason(self):
        stations = station_stream.Stations(library=station_stream.Library({}))
        with self.assertRaises(station_stream.StreamError) as caught:
            stations.start('x', {'name': 'Only video', 'sources': [YOUTUBE]})
        self.assertIn('may leave', str(caught.exception))
        self.assertEqual(caught.exception.skipped[0]['source_id'], 'youtube-video')

    def test_library_asks_jellyfin_for_item_ids_only(self):
        library = station_stream.Library({'JELLYFIN_URL': 'http://127.0.0.1:9', 'JELLYFIN_TOKEN': 't',
                                          'JELLYFIN_USER_ID': 'u'})
        for identity in ('../../System/Info', 'a/b', 'a?b=c', 'http://127.0.0.1/x', '', None, '..'):
            with self.assertRaises(station_stream.StreamError):
                library.tracks({'provider': 'jellyfin', 'id': identity, 'type': 'Audio'})
            self.assertFalse(library.fetch(identity, os.devnull))

    def test_the_service_gives_jellyfin_its_key_in_the_authorization_header_under_its_own_name(self):
        library = station_stream.Library({'JELLYFIN_URL': 'http://127.0.0.1:9', 'JELLYFIN_TOKEN': 'the-key',
                                          'JELLYFIN_USER_ID': 'u'})
        request = library._request('/Items', {'Ids': 'abc'})
        headers = {key.lower(): value for key, value in request.header_items()}
        self.assertTrue(headers['authorization'].startswith('MediaBrowser Client="listening-mcp", Device="listening-mcp'))
        self.assertTrue(headers['authorization'].endswith(', Token="the-key"'))
        self.assertNotIn('x-emby-token', headers)
        self.assertNotIn('the-key', request.full_url)
        self.assertNotIn('api_key', request.full_url)

    def test_listener_tokens_are_a_third_kind(self):
        with tempfile.TemporaryDirectory() as directory:
            store = mcp_store.Store(Path(directory) / 'state')
            token, record = store.add_token('phone', listener=['svc-station-1'])
            self.assertEqual((record['kind'], record['stations']), ('listener', ['svc-station-1']))
            self.assertIsNone(store.token(token, 'client'))
            self.assertIsNone(store.token(token, 'desktop'))
            self.assertEqual(store.token(token, 'listener')['name'], 'phone')
            self.assertEqual(store.add_token('any', listener=[])[1]['stations'], [])
            for bad in (dict(grants=['read'], listener=[]), dict(desktop='den', listener=[]), dict(listener=['a/b'])):
                with self.assertRaises(mcp_store.StoreError):
                    store.add_token('bad', **bad)
            self.assertNotIn(token, (Path(directory) / 'state' / 'tokens.json').read_text())

    def test_a_handoff_token_never_touches_another_token(self):
        with tempfile.TemporaryDirectory() as directory:
            store = mcp_store.Store(Path(directory) / 'state')
            operator, _ = store.add_token('handoff-den', ['read'])
            with self.assertRaises(mcp_store.StoreError):
                store.handoff_token('den', 'handoff-den')
            store.revoke_handoff('den')
            self.assertEqual(store.token(operator, 'client')['name'], 'handoff-den', 'the operator\'s token is untouched')
            plain, _ = store.add_token('handoff-attic', listener=[])
            with self.assertRaises(mcp_store.StoreError):
                store.handoff_token('attic', 'handoff-attic')
            store.revoke_handoff('attic')
            self.assertIsNotNone(store.token(plain, 'listener'))
            first, record = store.handoff_token('study', 'handoff-study')
            self.assertEqual((record['name'], record['kind'], record['stations']), ('handoff-study', 'listener', ['handoff-study']))
            second, _ = store.handoff_token('study', 'handoff-study')
            self.assertIsNone(store.token(first, 'listener'))
            self.assertIsNotNone(store.token(second, 'listener'))
            store.revoke_handoff('study')
            self.assertIsNone(store.token(second, 'listener'))
            # two long session names with the same first 56 characters get different token names
            one, two = 'a' * 60 + '1', 'a' * 60 + '2'
            names = {store.handoff_name(one), store.handoff_name(two)}
            self.assertEqual(len(names), 2)
            self.assertTrue(all(mcp_store.NAME.fullmatch(name) for name in names))
            kept, _ = store.handoff_token(one, 'handoff-' + one)
            store.handoff_token(two, 'handoff-' + two)
            store.revoke_handoff(two)
            self.assertIsNotNone(store.token(kept, 'listener'))

    def test_a_late_stop_hook_leaves_the_next_handoff_token_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            store = mcp_store.Store(Path(directory) / 'state')
            first, _ = store.handoff_token('study', 'handoff-study')
            second, _ = store.handoff_token('study', 'handoff-study')
            store.revoke_handoff('study', mcp_store.digest(first))      # the first station's hook, running late
            self.assertIsNotNone(store.token(second, 'listener'))
            store.revoke_handoff('study', mcp_store.digest(second))
            self.assertIsNone(store.token(second, 'listener'))

    def test_links_without_a_public_url_only_for_a_request_over_loopback_to_a_loopback_name(self):
        def local(peer, host, **headers):
            message = email.message.Message()
            for name, value in headers.items():
                message[name.replace('_', '-')] = value
            request = types.SimpleNamespace(client_address=(peer, 4000), headers=message)
            return mcp_service.Handler.local(request, host)
        self.assertTrue(local('127.0.0.1', '127.0.0.1:8765'))
        self.assertTrue(local('::1', '[::1]:8765'))
        self.assertTrue(local('127.0.0.1', 'localhost'))
        self.assertFalse(local('127.0.0.1', 'listening.example.test'), 'a reverse proxy on this machine')
        self.assertFalse(local('127.0.0.1', '127.0.0.1:8765', X_Forwarded_For='192.0.2.7'))
        self.assertFalse(local('192.0.2.7', '127.0.0.1:8765'))
        self.assertFalse(local('127.0.0.1', '192.0.2.1:8765'))
        self.assertFalse(local('127.0.0.1', 'bad host:x'))

    def test_a_response_cut_short_is_no_track_and_no_crash(self):
        answers = [b'HTTP/1.1 200 OK\r\nContent-Length: 5000\r\n\r\n' + b'x' * 100,
                   b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n400\r\n' + b'x' * 100]
        server = socket.socket()
        server.bind(('127.0.0.1', 0))
        server.listen()
        self.addCleanup(server.close)

        def serve():
            for number in range(4):
                try:
                    connection, _ = server.accept()
                except OSError:
                    return
                connection.recv(65536)
                connection.sendall(answers[number % 2])
                connection.close()
        threading.Thread(target=serve, daemon=True).start()
        library = station_stream.Library({'JELLYFIN_URL': 'http://127.0.0.1:%d' % server.getsockname()[1],
                                          'JELLYFIN_TOKEN': 't', 'JELLYFIN_USER_ID': 'u'})
        with tempfile.TemporaryDirectory() as directory:
            for _ in answers:
                self.assertFalse(library.fetch('abc', Path(directory) / 'x'))
            for _ in answers:
                with self.assertRaises(station_stream.StreamError):
                    library.tracks({'id': 'abc', 'type': 'Audio'})

    def test_station_options_are_validated(self):
        with tempfile.TemporaryDirectory() as directory:
            store = mcp_store.Store(Path(directory) / 'state')
            station = store.create_station('S', [LIBRARY], {'enabled': True, 'budget': {'every_tracks': 2, 'max_seconds': 6}},
                                           'repeat')
            self.assertEqual((station['presenter']['enabled'], station['end_policy']), (True, 'repeat'))
            kept = store.update_station(station['id'], name='T')
            self.assertEqual((kept['presenter'], kept['end_policy']), (station['presenter'], 'repeat'))
            self.assertEqual(store.describe_station(kept)['end_policy'], 'repeat')
            for presenter, policy in (({'enabled': 'yes'}, None), ({'clips': []}, None), ({'budget': 3}, None),
                                      (None, 'loop'), ({'budget': {'every_tracks': 1}}, None)):
                with self.assertRaises(mcp_store.StoreError):
                    store.create_station('S', [LIBRARY], presenter, policy)

    @unittest.skipUnless(FFMPEG, 'ffmpeg is not on PATH')
    def test_presenter_slot_is_one_length_in_both_variants(self):
        with tempfile.TemporaryDirectory() as directory:
            speech = Path(directory) / 'speech.wav'
            tone(speech, 300, 1.5, ('-ar', '22050', '-ac', '1'))
            full, music = station_stream.render_slot(speech, 1.5)
        self.assertEqual(len(full), len(music))
        self.assertEqual(len(full), int(2.5 * station_stream.RATE) * station_stream.FRAME)
        self.assertNotEqual(full, music, 'full carries the speech; music carries the bed alone')
        self.assertTrue(any(music[1000:200000]), 'the music-only slot is filled, not silent')


# ================================================================================================ end to end

TRACKS = {'11111111111111111111111111111111': (440, 'one.flac'), '22222222222222222222222222222222': (880, 'two.mp3')}


class PublicListener(unittest.TestCase):
    """The public listener of O19O carries no station stream: no route, no listener token, no station target."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = mcp_store.Store(Path(self.tmp.name) / 'state')
        closed = socket.socket()
        closed.bind(('127.0.0.1', 0))
        self.addCleanup(closed.close)           # bound and never listening: an introspection call would fail (503)
        config = Path(self.tmp.name) / 'public.json'
        config.write_text(json.dumps({'resources': [{
            'name': 'alpha', 'resource': 'https://public.example.test/alpha/mcp',
            'issuer': 'https://id.example.test/application/o/alpha/',
            'introspection_endpoint': 'http://127.0.0.1:%d/introspect' % closed.getsockname()[1],
            'client_id': 'client-alpha', 'client_secret_env': 'O18S_TEST_SECRET', 'grants': ['read', 'perform']}]}))
        public = mcp_public.load(config, {'O18S_TEST_SECRET': 'not-a-secret'})
        self.server = mcp_service.Server(('127.0.0.1', 0), self.store, [], [], [], public, mcp_service.Links(self.store))
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def ask(self, method, path, token=None, body=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.server.server_address[1], timeout=10)
        self.addCleanup(connection.close)
        headers = {'Authorization': 'Bearer ' + token} if token else {}
        if body is not None:
            headers['Content-Type'] = 'application/json'
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        return response.status, response.read()

    def test_it_has_no_stream_and_no_handoff(self):
        listener, _ = self.store.add_token('phone', listener=[])
        desktop, _ = self.store.add_token('desk', desktop='alpha')
        self.assertIsNone(self.server.stations)
        for variant in station_stream.VARIANTS:
            path = '/stream/handoff-alpha/%s.mp3' % variant
            for method in ('GET', 'HEAD'):
                self.assertEqual(self.ask(method, path + '?token=' + listener)[0], 404)
                self.assertEqual(self.ask(method, path, listener)[0], 404)
        for method in ('POST', 'DELETE'):
            self.assertEqual(self.ask(method, '/desktop/handoff', desktop, '{}' if method == 'POST' else None)[0], 404)

    def test_a_listener_token_is_refused_like_every_lan_token(self):
        listener, _ = self.store.add_token('phone', listener=[])
        handoff, _ = self.store.handoff_token('alpha', 'handoff-alpha')
        for token in (listener, handoff):
            self.assertTrue(self.store.known_token(token))
            status, _ = self.ask('POST', '/alpha/mcp', token, '{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}')
            self.assertEqual(status, 401, 'refused here, and never sent to the authorization server (that is 503)')

    def test_a_station_target_is_unavailable_there(self):
        self.store.create_station('S', [LIBRARY])
        context = mcp_service.Context(self.store, self.server.links, {'name': 'chat', 'grants': ['read', 'perform'],
                                                                      'targets': ['station:s']})
        self.assertIsNone(context.stations)
        self.assertEqual(mcp_service.station_status(context, 'station:s')['available'], False)
        for call in (lambda: mcp_service.station_play(context, 'station:s', None, None),
                     lambda: mcp_service.station_transport(context, 'station:s', 'stop')):
            with self.assertRaises(mcp_service.ToolError) as caught:
                call()
            self.assertIn('unavailable', str(caught.exception))


class FakeJellyfin:
    """Serves one album of two 6 s tracks (tones) and requires the service's token."""

    def __init__(self, directory):
        owner = self
        self.files = {}
        for identity, (frequency, name) in TRACKS.items():
            self.files[identity] = Path(directory) / name
            tone(self.files[identity], frequency, 6, ('-ac', '2'))
        self.requests, self.authorizations = [], []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                owner.requests.append(self.path)
                # As the real server: the legacy token header and ?api_key= are refused; only the MediaBrowser
                # Authorization header carries the key.
                authorization = self.headers.get('Authorization', '')
                owner.authorizations.append(authorization)
                if (self.headers.get('X-Emby-Token') is not None or 'api_key' in self.path.lower()
                        or not authorization.startswith('MediaBrowser ')
                        or 'Token="%s"' % JELLYFIN_SECRET not in authorization):
                    self.send_error(401)
                    return
                match = re.match(r'/Audio/([0-9a-f]+)/stream', self.path)
                if match:
                    data, kind = owner.files[match.group(1)].read_bytes(), 'application/octet-stream'
                else:
                    rows = [{'Id': identity, 'Name': 'Track %d' % number, 'Type': 'Audio', 'Artists': ['Fixture'],
                             'Album': 'Fixture album', 'RunTimeTicks': 60000000}
                            for number, identity in enumerate(owner.files, 1)]
                    data, kind = json.dumps({'Items': rows}).encode(), 'application/json'
                self.send_response(200)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@unittest.skipUnless(FFMPEG, 'ffmpeg is not on PATH')
class Service(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.jellyfin = FakeJellyfin(cls.dir)
        cls.port, cls.state = free_port(), cls.dir / 'state'
        cls.env = dict(os.environ, JELLYFIN_URL=cls.jellyfin.url, JELLYFIN_TOKEN=JELLYFIN_SECRET,
                       JELLYFIN_USER_ID='feedfacefeedfacefeedfacefeedface', PYTHONUNBUFFERED='1')
        for name in ('PRESENTER_LLM_URL', 'PRESENTER_VOICE_URL'):
            cls.env.pop(name, None)
        cls.log = open(cls.dir / 'service.log', 'ab')
        cls.process = subprocess.Popen([sys.executable, str(SERVICE), 'serve', '--listen', '127.0.0.1:%d' % cls.port,
                                        '--state', str(cls.state), '--public-url', 'https://listening.example.test/'],
                                       stdout=cls.log, stderr=subprocess.STDOUT, env=cls.env, cwd=cls.dir)

        def up():
            try:
                socket.create_connection(('127.0.0.1', cls.port), timeout=.2).close()
                return True
            except OSError:
                return False
        assert wait_until(up, 15), 'the service did not start'
        composer = cls.token('composer', '--grants', 'compose')
        station = cls.tool(composer, 'create_station', {'name': 'Fixture station', 'sources': [LIBRARY, YOUTUBE],
                                                        'end_policy': 'repeat'})
        cls.station = station['id']
        cls.target = 'station:' + cls.station
        cls.owner = cls.token('owner', '--grants', 'read,compose,perform,configure', '--target', cls.target)
        cls.phone = cls.token('phone', '--listener', '--station', cls.station)
        cls.path = '/stream/%s/' % cls.station

    @classmethod
    def tearDownClass(cls):
        cls.process.terminate()
        try:
            cls.process.wait(5)
        except subprocess.TimeoutExpired:
            cls.process.kill()
        cls.log.close()
        cls.jellyfin.stop()
        cls.tmp.cleanup()

    @classmethod
    def cli(cls, *arguments):
        return subprocess.run([sys.executable, str(SERVICE), 'token', arguments[0], *arguments[1:], '--state',
                               str(cls.state)], capture_output=True, text=True, env=cls.env, check=True).stdout

    @classmethod
    def token(cls, name, *arguments):
        return json.loads(cls.cli('add', name, *arguments).strip().splitlines()[-1])['token']

    @classmethod
    def request(cls, method, path, token=None, body=None, timeout=10):
        connection = http.client.HTTPConnection('127.0.0.1', cls.port, timeout=timeout)
        headers = {'Authorization': 'Bearer ' + token} if token else {}
        if body is not None:
            body = json.dumps(body).encode()
            headers['Content-Type'] = 'application/json'
        connection.request(method, path, body, headers)
        return connection, connection.getresponse()

    @classmethod
    def fetch(cls, method, path, token=None, body=None):
        connection, response = cls.request(method, path, token, body)
        try:
            return response.status, response.read()
        finally:
            connection.close()

    @classmethod
    def call(cls, token, name, arguments):
        status, raw = cls.fetch('POST', '/mcp', token, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                                      'params': {'name': name, 'arguments': arguments}})
        assert status == 200, (status, raw)
        return json.loads(raw)['result']

    @classmethod
    def tool(cls, token, name, arguments):
        result = cls.call(token, name, arguments)
        assert not result.get('isError'), result
        return result['structuredContent']

    def on_air(self):
        return self.tool(self.owner, 'play', {'target': self.target, 'station_id': self.station})

    def status(self):
        return self.tool(self.owner, 'session_status', {'target': self.target})

    def capture(self, path, seconds, token=None):
        connection, response = self.request('GET', path, token, timeout=seconds + 10)
        if response.status != 200:
            self.fail('GET %s answered %s: %r' % (path.split('?')[0], response.status, response.read()[:300]))
        self.assertEqual(response.getheader('Content-Type'), 'audio/mpeg')
        self.assertIsNone(response.getheader('Content-Length'))
        data, deadline = b'', time.monotonic() + seconds
        try:
            while time.monotonic() < deadline:
                chunk = response.read1(65536)
                if not chunk:
                    break
                data += chunk
        finally:
            connection.close()
        return data

    def ends(self, response, seconds):
        started = time.monotonic()
        while response.read1(65536):
            self.assertLess(time.monotonic() - started, seconds)

    # ------------------------------------------------------------------------------------------- tests

    def test_1_play_puts_the_station_on_air_and_names_what_it_skipped(self):
        before = self.status()
        self.assertIs(before['available'], False)
        self.assertIn('reason', before)
        self.assertFalse(any('/Audio/' in path for path in self.jellyfin.requests), 'status starts nothing')
        self.assertEqual(self.fetch('GET', self.path + 'full.mp3', self.phone)[0], 404)
        played = self.on_air()
        self.assertEqual(played['streams'], {'full': self.path + 'full.mp3', 'music': self.path + 'music.mp3'})
        self.assertEqual([(entry['source_id'], entry['name']) for entry in played['skipped']],
                         [('youtube-video', 'A video')])
        self.assertIn('may not leave', played['skipped'][0]['reason'])
        text = json.dumps(played)
        self.assertNotIn('Zq8CanaryYT1', text)
        self.assertNotIn(JELLYFIN_SECRET, text)
        time.sleep(1.5)
        status = self.status()
        self.assertIs(status['available'], True)
        self.assertEqual(status['streams'], played['streams'])
        self.assertEqual(status['skipped'], played['skipped'])
        inner = status['status']
        self.assertEqual((inner['playing'], inner['station'], inner['listeners']), (True, 'Fixture station', 0))
        self.assertIn(inner['item'], TRACKS)
        self.assertTrue(1 <= inner['position'] <= 4, inner)
        again = self.on_air()
        self.assertEqual(again['status']['item'], inner['item'], 'a second play does not restart it')
        self.assertGreaterEqual(again['status']['position'], inner['position'])
        for arguments in ({'room_id': 'x'}, {'station_id': 'svc-station-0000000000000000'}):
            refused = self.call(self.owner, 'play', dict({'target': self.target}, **arguments))
            self.assertTrue(refused.get('isError'), arguments)

    def test_1_search_reads_the_library_with_the_authorization_header(self):
        reader = self.token('reader-jf1', '--grants', 'read')
        del self.jellyfin.requests[:], self.jellyfin.authorizations[:]
        found = self.tool(reader, 'search_library', {'query': 'Track'})
        self.assertIn('Track 1', json.dumps(found))
        self.assertNotIn(JELLYFIN_SECRET, json.dumps(found))
        self.assertTrue(self.jellyfin.authorizations[-1].startswith('MediaBrowser Client="listening-mcp", '))
        self.assertFalse([path for path in self.jellyfin.requests if JELLYFIN_SECRET in path])

    def test_2_listeners_need_a_listener_token(self):
        self.on_air()
        other = self.token('other-phone', '--listener', '--station', 'svc-station-0000000000000000')
        everywhere = self.token('tablet', '--listener')
        desktop = self.token('desk', '--desktop', 'alpha')
        gone = self.token('gone', '--listener')
        self.cli('revoke', 'gone')
        for path in (self.path + 'full.mp3', self.path + 'music.mp3', '/stream/svc-station-ffffffffffffffff/full.mp3'):
            self.assertEqual(self.fetch('GET', path)[0], 401, path)
            for bad in ('A' * 43, self.owner, desktop, gone):
                self.assertEqual(self.fetch('GET', path, bad)[0], 401, path)
                self.assertEqual(self.fetch('GET', path + '?token=' + bad)[0], 401, path)
            self.assertEqual(self.fetch('GET', path, other)[0], 403, path)
        self.assertEqual(self.fetch('GET', self.path + 'voice.mp3', self.phone)[0], 404)
        self.assertEqual(self.fetch('GET', '/stream/svc-station-ffffffffffffffff/full.mp3', everywhere)[0], 404)
        self.assertEqual(self.fetch('HEAD', self.path + 'full.mp3')[0], 401)
        self.assertEqual(self.fetch('HEAD', self.path + 'full.mp3', self.phone)[0], 200)
        self.assertGreater(len(self.capture(self.path + 'music.mp3', 1, everywhere)), 5000)
        ping = {'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}
        self.assertEqual(self.fetch('POST', '/mcp', self.phone, ping)[0], 401, 'a listener token opens nothing else')
        self.assertEqual(self.fetch('POST', '/desktop/handoff', self.phone, {'station': {}})[0], 401)
        self.assertEqual(self.fetch('POST', '/mcp?token=' + self.owner, None, ping)[0], 401)
        self.assertEqual(self.fetch('GET', '/desktop/play?station=x&token=' + desktop)[0], 401)
        self.capture(self.path + 'full.mp3?token=' + self.phone, 1)
        log = (self.dir / 'service.log').read_text(errors='replace')
        self.assertNotIn(self.phone, log)
        self.assertNotIn('token=', log)

    def test_3_both_variants_stream_live_mp3(self):
        self.on_air()
        captures = {}

        def listen(variant, in_query):
            path = self.path + variant + '.mp3'
            captures[variant] = (self.capture(path + '?token=' + self.phone, 4) if in_query
                                 else self.capture(path, 4, self.phone))
        threads = [threading.Thread(target=listen, args=pair) for pair in (('full', True), ('music', False))]
        for thread in threads:
            thread.start()
        time.sleep(2)
        status = self.status()['status']
        for thread in threads:
            thread.join()
        self.assertEqual(status['listeners'], 2)
        self.assertIs(status['same_programme'], True)
        self.assertLess(status['variant_offset_ms'], 500)
        for variant, data in captures.items():
            self.assertTrue(station_stream.frame_length(data[:4]), '%s starts on an MP3 frame' % variant)
            seconds = len(data) * 8 / (station_stream.BITRATE * 1000)
            self.assertTrue(2.5 < seconds < 5.5, 'a 4 s capture holds about 4 s of audio, not the past (%s: %.1f s)'
                            % (variant, seconds))

    def test_4_revoking_the_token_ends_that_listener_only(self):
        self.on_air()
        token = self.token('guest', '--listener', '--station', self.station)
        connection, response = self.request('GET', self.path + 'full.mp3', token, timeout=15)
        staying, kept = self.request('GET', self.path + 'full.mp3', self.phone, timeout=15)
        self.assertEqual((response.status, kept.status), (200, 200))
        response.read1(4096)
        self.cli('revoke', 'guest')
        try:
            self.ends(response, 5)
            self.assertTrue(kept.read1(65536), 'another listener keeps playing')
        finally:
            connection.close()
            staying.close()
        self.assertEqual(self.fetch('GET', self.path + 'full.mp3', token)[0], 401)

    def test_5_handoff_starts_where_the_desktop_was_and_gives_links(self):
        desktop = self.token('desk', '--desktop', 'alpha')
        item = '22222222222222222222222222222222'
        body = {'station': {'name': 'From the desktop', 'sources': [LIBRARY], 'end_policy': 'repeat'},
                'item': {'provider': 'jellyfin', 'id': item}, 'position': 2}
        self.assertEqual(self.fetch('POST', '/desktop/handoff', self.owner, body)[0], 401)
        status, raw = self.fetch('POST', '/desktop/handoff', desktop, body)
        self.assertEqual(status, 200, raw)
        answer = json.loads(raw)
        self.assertEqual(answer['station'], 'handoff-alpha')
        self.assertEqual(answer['starts']['item'], item)
        self.assertTrue(2 <= answer['starts']['position'] < 4, answer['starts'])
        token = urllib.parse.parse_qs(urllib.parse.urlsplit(answer['links']['full']).query)['token'][0]
        for variant in station_stream.VARIANTS:
            self.assertEqual(answer['links'][variant], 'https://listening.example.test/stream/handoff-alpha/%s.mp3?token=%s'
                             % (variant, token))
        local = urllib.parse.urlsplit(answer['links']['music'])
        self.assertGreater(len(self.capture(local.path + '?' + local.query, 2)), 10000)
        self.assertEqual(self.fetch('GET', self.path + 'full.mp3', token)[0], 403, 'the link plays its own station only')
        listed = [json.loads(line) for line in self.cli('list').splitlines()]
        record = next(entry for entry in listed if entry['name'] == 'handoff-alpha')
        self.assertEqual((record['kind'], record['stations'], record['revoked']), ('listener', ['handoff-alpha'], None))
        self.assertNotIn(token, json.dumps(listed))
        # a newer handoff replaces the older station and link
        connection, response = self.request('GET', local.path + '?' + local.query, timeout=15)
        response.read1(4096)
        newer = json.loads(self.fetch('POST', '/desktop/handoff', desktop, dict(body, position=9999))[1])
        try:
            self.ends(response, 5)
        finally:
            connection.close()
        self.assertEqual(self.fetch('GET', local.path + '?' + local.query)[0], 401)
        self.assertNotEqual(newer['starts']['item'], item, 'a position past the end starts the next track')
        self.assertLess(newer['starts']['position'], 2)
        unknown = json.loads(self.fetch('POST', '/desktop/handoff', desktop,
                                        dict(body, item={'provider': 'jellyfin', 'id': 'f' * 32}))[1])
        self.assertIn(unknown['starts']['item'], TRACKS)
        fresh = urllib.parse.urlsplit(unknown['links']['full'])
        self.assertEqual(self.fetch('DELETE', '/desktop/handoff', self.owner)[0], 401)
        self.assertEqual(self.fetch('DELETE', '/desktop/handoff', desktop)[0], 200)
        self.assertEqual(self.fetch('GET', fresh.path + '?' + fresh.query)[0], 401)
        # nothing that may leave: 409 with the reason, and nothing starts
        video = {'station': {'name': 'Video only', 'sources': [dict(YOUTUBE)]}}
        status, raw = self.fetch('POST', '/desktop/handoff', desktop, video)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(raw)['skipped'][0]['source_id'], 'youtube-video')
        for hostile in ({'station': {'name': 'x', 'sources': [dict(LIBRARY, url='http://127.0.0.1:9/a.mp3')]}},
                        {'station': {'name': 'x', 'sources': [dict(LIBRARY, resolver={'argv': ['true']})]}},
                        {'station': {'name': 'x', 'sources': [LIBRARY], 'fallbacks': [LIBRARY]}},
                        {'station': {'name': 'x', 'sources': [LIBRARY], 'preferences': {'presenter_clips': []}}},
                        dict(body, position=-1), dict(body, item={'provider': 'http', 'id': 'x'}), {'station': 3}):
            self.assertEqual(self.fetch('POST', '/desktop/handoff', desktop, hostile)[0], 400, hostile)
        self.assertFalse([path for path in self.jellyfin.requests if '..' in path])

    def test_6_stop_takes_the_station_off_air_for_everyone(self):
        self.on_air()
        connection, response = self.request('GET', self.path + 'full.mp3', self.phone, timeout=15)
        response.read1(4096)
        for action in ('pause', 'resume'):
            refused = self.call(self.owner, 'transport', {'target': self.target, 'action': action})
            self.assertTrue(refused.get('isError'))
            self.assertIn('pause on the listening device', refused['content'][0]['text'])
        before = self.status()['status']['item']
        self.tool(self.owner, 'transport', {'target': self.target, 'action': 'next'})
        self.assertTrue(wait_until(lambda: self.status()['status']['item'] not in (before, None), 5), 'next skips the track')
        self.tool(self.owner, 'transport', {'target': self.target, 'action': 'stop'})
        try:
            self.ends(response, 5)
        finally:
            connection.close()
        self.assertEqual(self.fetch('GET', self.path + 'full.mp3', self.phone)[0], 404)
        self.assertIs(self.status()['available'], False)


@unittest.skipUnless(FFMPEG, 'ffmpeg is not on PATH')
class Programme(unittest.TestCase):
    """The stream engine in-process, with a library and a voice that need no network."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        directory = Path(self.tmp.name)
        self.files = {'aa': directory / 'a.wav', 'bb': directory / 'b.wav', 'cc': directory / 'c.wav'}
        for number, path in enumerate(self.files.values()):
            tone(path, 300 + 200 * number, 2, ('-ac', '2'))
        self.speech = directory / 'speech.wav'
        tone(self.speech, 5000, 1, ('-ar', '22050', '-ac', '1'))
        owner = self

        class Library:
            def configured(self):
                return True

            def tracks(self, reference, timeout=8):
                return [{'provider': 'jellyfin', 'id': identity, 'type': 'Audio', 'name': identity.upper(),
                         'artist': 'Fixture'} for identity in owner.files]

            def fetch(self, identity, path, cancelled=None, timeout=30):
                shutil.copy(owner.files[identity], path)
                return True

        self.stations = station_stream.Stations(Library(), idle_seconds=30)
        self.addCleanup(self.stations.close)

    def station(self, **extra):
        return dict({'name': 'In process', 'sources': [LIBRARY]}, **extra)

    def test_a_station_that_ends_closes_its_listeners(self):
        stream, starts = self.stations.start('s', self.station(end_policy='stop'))
        self.assertEqual(starts['position'], 0)
        listener, received = stream.join('music', 'phone'), 0
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            data = listener.read(1)
            if data is None:
                break
            received += len(data)
        self.assertIsNone(listener.read(0), 'the stream ended after the last track')
        seconds = received * 8 / (station_stream.BITRATE * 1000)
        self.assertTrue(5 < seconds < 7.5, 'three 2 s tracks without a gap: %.1f s' % seconds)
        self.assertIsNone(self.stations.get('s'))
        self.assertIn('last track', self.stations.ended['s'])

    def test_the_presenter_slot_airs_in_both_variants_without_moving_the_clock(self):
        speech = self.speech.read_bytes()

        class Voice(station_stream.Voice):
            def configured(self):
                return True

            def _chat(self, sources, seconds, timeout):
                return 'A link about %s, number %d.' % (sources[0]['value'], len(self.segments))

            def _speech(self, text, timeout):
                return speech
        original, station_stream.Voice = station_stream.Voice, Voice
        self.addCleanup(setattr, station_stream, 'Voice', original)
        stream, _ = self.stations.start('s', self.station(end_policy='stop', presenter={
            'enabled': True, 'budget': {'every_tracks': 2, 'max_seconds': 5}}))
        listeners = {variant: stream.join(variant, 'phone') for variant in station_stream.VARIANTS}
        received = dict.fromkeys(listeners, 0)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and listeners:
            for variant, listener in list(listeners.items()):
                data = listener.read(.2)
                if data is None:
                    del listeners[variant]
                else:
                    received[variant] += len(data)
        self.assertFalse(listeners, 'both variants ended')
        played = [segment for segment in stream.voice.segments if segment['outcome'] == 'played']
        self.assertEqual(len(played), 1, stream.voice.segments)
        self.assertLess(abs(received['full'] - received['music']), 2 * 523, 'both variants carried the same clock')
        seconds = received['full'] * 8 / (station_stream.BITRATE * 1000)
        self.assertTrue(7 < seconds < 9.5, 'three 2 s tracks and one 2 s slot: %.1f s' % seconds)

    def slow_library(self, seconds=1., fail=None):
        """The fixture library, slower, counting its fetches; `fail(count)` may raise in a fetch."""
        library, fetch, owner = self.stations.library, self.stations.library.fetch, self
        self.fetches = []

        def slow(identity, path, cancelled=None, timeout=30):
            owner.fetches.append(identity)
            if fail:
                fail(len(owner.fetches))
            time.sleep(seconds)
            return fetch(identity, path)
        library.fetch = slow

    def test_two_plays_of_one_station_start_it_once(self):
        self.slow_library()
        results = []

        def play():
            results.append(self.stations.start('s', self.station(end_policy='repeat'), reuse=True))
        threads = [threading.Thread(target=play) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        self.assertEqual(len(results), 3)
        self.assertEqual(len({id(stream) for stream, _ in results}), 1, 'every play got the one stream')
        self.assertEqual(self.fetches.count(self.fetches[0]), 1, 'the first track was fetched once')
        self.assertEqual(sorted(starts is None for _, starts in results), [False, True, True])
        self.assertFalse(self.stations.starting)

    def test_a_stop_during_a_start_keeps_the_station_off_air(self):
        self.slow_library()
        outcome = []

        def play():
            try:
                outcome.append(self.stations.start('s', self.station(end_policy='repeat')))
            except station_stream.StreamError as error:
                outcome.append(error)
        thread = threading.Thread(target=play)
        thread.start()
        self.assertTrue(wait_until(lambda: 's' in self.stations.starting, 3))
        self.assertTrue(self.stations.stop('s', 'the handoff ended'), 'a stop during the start is a stop')
        thread.join(20)
        self.assertIsInstance(outcome[0], station_stream.StreamError, outcome)
        self.assertIn('stopped while it started', str(outcome[0]))
        self.assertIsNone(self.stations.get('s'))
        self.assertFalse(self.stations.starting or self.stations.cancelled)
        self.assertFalse(self.stations.stop('s'), 'and nothing is left to stop')

    def test_a_start_that_waited_behind_another_has_its_own_time(self):
        self.slow_library(1.5)
        self.addCleanup(setattr, station_stream, 'START_SECONDS', station_stream.START_SECONDS)
        station_stream.START_SECONDS = 2.5
        outcomes = []

        def play():
            try:
                outcomes.append(self.stations.start('s', self.station(end_policy='repeat'))[0])
            except station_stream.StreamError as error:
                outcomes.append(error)
        threads = [threading.Thread(target=play) for _ in range(2)]
        for thread in threads:
            thread.start()
            time.sleep(.2)
        for thread in threads:
            thread.join(20)
        self.assertTrue(all(isinstance(outcome, station_stream.Stream) for outcome in outcomes), outcomes)
        self.assertIs(self.stations.get('s'), outcomes[1], 'the later start replaced the earlier')

    def test_a_start_in_progress_counts_toward_the_limit(self):
        self.slow_library()
        self.addCleanup(setattr, station_stream, 'MAX_STREAMS', station_stream.MAX_STREAMS)
        station_stream.MAX_STREAMS = 1
        outcomes = {}

        def play(key):
            try:
                outcomes[key] = self.stations.start(key, self.station(end_policy='repeat'))[0]
            except station_stream.StreamError as error:
                outcomes[key] = error
        threads = [threading.Thread(target=play, args=(key,)) for key in ('a', 'b', 'c')]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        running = [key for key, value in outcomes.items() if isinstance(value, station_stream.Stream)]
        self.assertEqual(len(running), 1, outcomes)
        self.assertEqual(self.fetches.count(self.fetches[0]), 1)
        self.assertEqual(sum('already runs' in str(value) for value in outcomes.values()), 2)

    def test_a_start_that_fails_unexpectedly_leaves_nothing_behind(self):
        private = tempfile.mkdtemp(dir=self.tmp.name)
        self.addCleanup(setattr, tempfile, 'tempdir', tempfile.tempdir)
        tempfile.tempdir = private

        def explode(count):
            raise http.client.IncompleteRead(b'x', 4900)
        self.slow_library(0, explode)
        with self.assertRaises(station_stream.StreamError) as caught:
            self.stations.start('s', self.station())
        self.assertIn('could not start', str(caught.exception))
        self.assertEqual(os.listdir(private), [], 'no station directory is left')
        self.assertIsNone(self.stations.get('s'))
        self.assertFalse(self.stations.starting)
        self.stations.library.tracks = lambda reference, timeout=8: 1 / 0
        with self.assertRaises(station_stream.StreamError):
            self.stations.start('s', self.station())
        self.assertEqual(os.listdir(private), [])

    def test_a_thread_that_fails_takes_the_station_off_air(self):
        joined = threading.Event()

        def explode(count):
            if count > 1:
                joined.wait(5)
                raise http.client.IncompleteRead(b'x', 4900)
        self.slow_library(0, explode)
        stream, _ = self.stations.start('s', self.station(end_policy='repeat'))
        listener = stream.join('full', 'phone')
        joined.set()
        self.assertTrue(wait_until(stream.stopped.is_set, 5), 'the station does not air silence for ever')
        self.assertIn('station-prepare failed', stream.reason)
        self.assertTrue(wait_until(lambda: listener.read(0) is None, 3), 'its listeners\' streams end')
        self.assertTrue(wait_until(lambda: all(v.process.poll() is not None for v in stream.variants.values()), 5),
                        'its encoders are gone')
        self.assertIsNone(self.stations.get('s'), 'and it no longer counts toward the limit')

    def test_next_is_carried_out_once(self):
        stream, _ = self.stations.start('s', self.station(end_policy='repeat'))
        time.sleep(.5)
        first = stream.status()['item']
        stream.skip()
        self.assertTrue(wait_until(lambda: stream.status()['item'] not in (first, None), 3))
        second = stream.status()['item']
        time.sleep(.8)
        self.assertEqual(stream.status()['item'], second, 'one next skips one track')
        self.assertFalse(stream.skip_track.is_set())

    def test_idle_stop(self):
        self.stations.idle_seconds = 1
        stopped = []
        self.stations.on_stop = stopped.append
        stream, _ = self.stations.start('s', self.station(end_policy='repeat'))
        listener = stream.join('full', 'phone')
        time.sleep(2.5)
        self.assertFalse(stream.stopped.is_set(), 'a connected listener keeps it running')
        stream.leave(listener)
        self.assertTrue(wait_until(stream.stopped.is_set, 4))
        self.assertIn('nobody listened', stream.reason)
        self.assertTrue(wait_until(lambda: stopped == [stream], 3), 'the stop hook ran once, for this stream')


if __name__ == '__main__':
    unittest.main()
