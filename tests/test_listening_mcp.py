"""Implementation tests for the MCP service, its store and the desktop link (O18M).

The independent acceptance oracles are tests/test_listening_o18m_oracles.py; these cover the implementation's own
pieces in-process: the token and item store, the JSON-RPC rules, the link's summary and play mapping, and Play here.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import socket
import threading
import time
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from source_tree import use_source   # noqa: E402

use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')

import desktop_link   # noqa: E402
import io   # noqa: E402
import http.client   # noqa: E402
import link_protocol   # noqa: E402
import mcp_public   # noqa: E402
import mcp_service   # noqa: E402
import mcp_store   # noqa: E402
import remote_sources   # noqa: E402
import station_engine   # noqa: E402

LIBRARY = {'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': 'abc123', 'type': 'MusicAlbum',
                                                 'name': 'An album'}}
YOUTUBE = {'source_id': 'youtube-video', 'url': 'https://www.youtube.com/watch?v=Zq8CanaryYT1'}
TWITCH = {'source_id': 'twitch-channel', 'url': 'https://www.twitch.tv/somechannel'}


class TempStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = mcp_store.Store(Path(self.tmp.name) / 'state')


class MayLeave(unittest.TestCase):
    def test_only_library_sources_may_leave(self):
        self.assertTrue(station_engine.may_leave(LIBRARY))
        for source in (YOUTUBE, TWITCH, {'source_id': 'custom-stream', 'url': 'https://radio.example/stream'},
                       dict(LIBRARY, resolver=True), {'reference': {'provider': 'youtube', 'id': 'x'}}, {}, None):
            self.assertFalse(station_engine.may_leave(source), source)


class Tokens(TempStore):
    def test_add_lookup_revoke_rotate(self):
        token, record = self.store.add_token('code', ['read', 'perform'], ['desktop:alpha'])
        self.assertEqual(record['grants'], ['read', 'perform'])
        self.assertEqual(self.store.token(token, 'client')['name'], 'code')
        self.assertIsNone(self.store.token(token, 'desktop'), 'a client token is not a desktop token')
        self.assertNotIn(token, (self.store.directory / 'tokens.json').read_text())
        rotated, _ = self.store.add_token('code', ['read'])
        self.assertIsNone(self.store.token(token, 'client'))
        self.store.revoke_token('code')
        self.assertIsNone(self.store.token(rotated, 'client'))
        self.assertEqual([r['name'] for r in self.store.list_tokens()], ['code'])
        self.assertNotIn('sha256', self.store.list_tokens()[0])

    def test_refuses_bad_names_grants_and_targets(self):
        for args in ((' bad', []), ('ok', ['admin']), ('ok', ['read'], ['desktop:']), ('ok', ['read'], ['room:x'])):
            with self.assertRaises(mcp_store.StoreError, msg=args):
                self.store.add_token(*args)
        with self.assertRaises(mcp_store.StoreError):
            self.store.add_token('desk', ['read'], desktop='alpha')
        with self.assertRaises(mcp_store.StoreError):
            self.store.revoke_token('nobody')
        self.assertFalse((self.store.directory / 'tokens.json').exists())


class Items(TempStore):
    def test_station_lifecycle_and_rooms(self):
        station = self.store.create_station('Evening', [LIBRARY, YOUTUBE, TWITCH])
        described = self.store.describe_station(station)
        self.assertEqual([s['may_leave'] for s in described['sources']], [True, False, False])
        self.assertEqual(described['play_here'], 'listening-room://play?station=' + station['id'])
        room = self.store.create_room('Study', 'midnight-library', station['id'])
        self.assertEqual(self.store.play_definition(room_id=room['id'])['room']['station']['id'], station['id'])
        self.store.update_station(station['id'], name='Late evening')
        self.assertEqual(self.store.station(station['id'])['name'], 'Late evening')
        self.assertEqual(len(self.store.station(station['id'])['sources']), 3, 'a rename keeps the sources')
        self.store.delete_station(station['id'])
        self.assertIsNone(self.store.room(room['id'])['station_id'], 'a deleted station leaves its rooms')
        self.assertIsNone(self.store.play_definition(room_id=room['id'])['room']['station'])

    def test_refuses_unknown_sources_rooms_and_links(self):
        for sources in ([], [{'source_id': 'library'}], [{'source_id': 'youtube-video', 'url': 'https://evil.test/x'}],
                        [{'source_id': 'settings'}], 'x'):
            with self.assertRaises(mcp_store.StoreError, msg=sources):
                self.store.create_station('Bad', sources)
        with self.assertRaises(mcp_store.StoreError):
            self.store.create_room('Bad', 'not-a-room')
        with self.assertRaises(mcp_store.StoreError):
            self.store.create_room('Bad', 'midnight-library', 'svc-station-0000000000000000')
        self.assertEqual(self.store.stations(), [])


class Identities(TempStore):
    """The public route's identities (O19O): the oracles cover the service; these are the store's own rules."""

    def test_identity_is_per_resource_and_revocable(self):
        record = self.store.add_identity('me', 'claude', 'sub-1', ['perform', 'read'], ['desktop:den'])
        self.assertEqual((record['grants'], record['targets']), (['read', 'perform'], ['desktop:den']))
        self.assertEqual(self.store.identity('claude', 'sub-1')['name'], 'me')
        self.assertIsNone(self.store.identity('chatgpt', 'sub-1'))
        self.assertIsNone(self.store.identity('claude', 'sub-2'))
        self.store.revoke_identity('me')
        self.assertIsNone(self.store.identity('claude', 'sub-1'))
        self.assertTrue(self.store.list_identities()[0]['revoked'])
        self.assertRaises(mcp_store.StoreError, self.store.revoke_identity, 'nobody')
        (self.store.directory / 'identities.json').write_text('{"odd": "not a record"}')
        self.store.revoke_identity('odd')                                # a hand-edited file does not crash it
        self.assertTrue(self.store.list_identities()[0]['revoked'])

    def test_one_live_name_per_subject_and_resource(self):
        self.store.add_identity('me', 'claude', 'sub-1', ['read'])
        self.assertRaises(mcp_store.StoreError, self.store.add_identity, 'again', 'claude', 'sub-1', ['read', 'compose'])
        self.store.add_identity('me', 'claude', 'sub-1', [])             # the same name replaces
        self.assertEqual(self.store.identity('claude', 'sub-1')['grants'], [])
        self.store.revoke_identity('me')
        self.store.add_identity('again', 'claude', 'sub-1', ['read'])    # a revoked name no longer holds the subject
        self.assertEqual(self.store.identity('claude', 'sub-1')['name'], 'again')

    def test_bad_identities_are_refused(self):
        for args in (('bad name', 'claude', 's', []), ('me', 'https://x/claude/mcp', 's', []), ('me', 'claude', '', []),
                     ('me', 'claude', 's\n', []), ('me', 'claude', 's', ['admin']), ('me', 'claude', 's', [], ['den'])):
            self.assertRaises(mcp_store.StoreError, self.store.add_identity, *args)

    def test_a_lan_token_is_known_also_when_revoked(self):
        token, _ = self.store.add_token('lan', ['read'])
        self.assertTrue(self.store.known_token(token))
        self.store.revoke_token('lan')
        self.assertTrue(self.store.known_token(token))
        self.assertFalse(self.store.known_token(token + 'x'))


class PublicPieces(unittest.TestCase):
    def test_budget_counts_a_rolling_minute_per_key(self):
        with unittest.mock.patch.object(mcp_public.time, 'monotonic', return_value=1000.0) as clock:
            budget = mcp_public.Budget(2)
            self.assertEqual([budget.take('a'), budget.take('a')], [0, 0])
            self.assertEqual(budget.take('a'), 60)
            self.assertEqual(budget.take('b'), 0, 'another key has its own budget')
            budget.give_back('a')
            self.assertEqual(budget.take('a'), 0, 'a returned slot is free again')
            clock.return_value = 1059.5
            self.assertEqual(budget.take('a'), 1, 'a refused request is not counted, and the wait shrinks')
            clock.return_value = 1061.0
            self.assertEqual(budget.take('a'), 0)
            clock.return_value = 1200.0
            budget.take('c')
            self.assertEqual(set(budget.times), {'c'}, 'idle keys are forgotten')

    def resource(self, **changes):
        item = {'name': 'claude', 'resource': 'https://listen.example.test/claude/mcp',
                'issuer': 'https://auth.example.test/application/o/claude/',
                'introspection_endpoint': 'https://auth.example.test/application/o/introspect/',
                'client_id': 'claude-client', 'client_secret_env': 'SECRET'}
        item.update(changes)
        return mcp_public.Resource(item, 'resource 1', {'SECRET': 'not-in-any-message'})

    def test_resource_defaults_and_challenge(self):
        resource = self.resource()
        self.assertEqual((resource.audience, resource.grants), ('claude-client', ('read',)))
        self.assertEqual(resource.challenge, 'resource_metadata="https://listen.example.test/.well-known/'
                                             'oauth-protected-resource/claude/mcp"')
        self.assertNotIn('scopes_supported', resource.metadata)

    def test_resource_refusals_never_show_the_secret(self):
        for changes in ({'resource': 'https://listen.example.test/claude/mcp?x=1'}, {'resource': 'https://listen.example.test/'},
                        {'resource': 'https://listen.example.test/.well-known/x'}, {'resource': 'https://u:p@listen.example.test/mcp'},
                        {'resource': 'https://listen.example.test/a b'}, {'introspection_endpoint': 'https://auth.example.test/i?x=1'},
                        {'issuer': 'ftp://auth.example.test/'}, {'audience': ''}, {'grants': 'read'}, {'grants': ['configure']},
                        {'scopes': 'openid'}, {'surprise': 1}, {'client_secret': 'not-in-any-message'}, {'client_secret_env': 'OTHER'}):
            with self.assertRaises(mcp_public.ConfigError, msg=changes) as raised:
                self.resource(**changes)
            self.assertNotIn('not-in-any-message', str(raised.exception))

    def answering(self, answer):
        """A loopback authorization server that answers every introspection with `answer` (bytes or a dict) and
        records the Authorization header. Returns (resource, seen headers)."""
        import base64
        import http.server
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get('Content-Length') or 0))
                seen.append(base64.b64decode(self.headers['Authorization'].split()[1]).decode())
                data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return self.resource(introspection_endpoint='http://127.0.0.1:%d/introspect/' % server.server_address[1]), seen

    def claims(self, **changes):
        claims = {'active': True, 'iss': 'https://auth.example.test/application/o/claude/', 'aud': 'claude-client',
                  'sub': 'someone', 'exp': int(time.time()) + 600}
        claims.update(changes)
        return claims

    def test_client_credentials_are_form_urlencoded_in_the_basic_header(self):
        """RFC 6749 section 2.3.1: a secret with '+', '%' or ':' survives the header."""
        resource, seen = self.answering(self.claims())
        resource.client_id, resource.secret = 'client id', 'p+q%r:s t/é'
        self.assertEqual(mcp_public.introspect(resource, 'at-anything'), 'someone')
        identity, _, secret = seen[0].partition(':')
        self.assertEqual((identity, secret), ('client%20id', 'p%2Bq%25r%3As%20t%2F%C3%A9'))
        import urllib.parse
        self.assertEqual((urllib.parse.unquote(identity), urllib.parse.unquote(secret)), ('client id', 'p+q%r:s t/é'),
                         'Authentik decodes with unquote, so a space travels as %20')

    def test_only_an_access_token_that_is_valid_now(self):
        accepted = (self.claims(), self.claims(token_type='Bearer'), self.claims(token_type='bearer'),
                    self.claims(nbf=int(time.time()) - 5))
        for claims in accepted:
            self.assertEqual(mcp_public.introspect(self.answering(claims)[0], 'at'), 'someone', claims)
        refused = (self.claims(token_type='refresh_token'), self.claims(token_type='access_token'), self.claims(token_type=1),
                   self.claims(token_type=''), self.claims(nbf=int(time.time()) + 600), self.claims(nbf='soon'),
                   json.dumps(self.claims()).replace('"exp": %d' % self.claims()['exp'], '"exp": 1e999').encode(),
                   b'{"active": false, ' + json.dumps(self.claims()).encode()[1:])
        for claims in refused:
            with self.assertRaises(mcp_public.Refused, msg=claims):
                mcp_public.introspect(self.answering(claims)[0], 'at')

    def test_an_over_budget_token_is_refused_without_asking(self):
        public = mcp_public.Public([self.resource()], dict(mcp_public.LIMITS, requests_per_minute=1))
        key, claude, other = ('claude', 'someone'), self.resource(), self.resource(name='chatgpt')
        self.assertEqual(public.still_over(claude, 'at-1'), 0)
        self.assertEqual(public.requests.take(key), 0)
        self.assertTrue(public.requests.take(key))
        public.remember_over(claude, 'at-1', 'someone')
        self.assertTrue(public.still_over(claude, 'at-1'))
        self.assertEqual(public.still_over(claude, 'at-2'), 0, 'another token is asked about as usual')
        self.assertEqual(public.still_over(other, 'at-1'), 0, 'the memory is per resource')
        public.requests.give_back(key)
        self.assertEqual(public.still_over(claude, 'at-1'), 0, 'once the budget has room the token is asked about again')
        self.assertEqual(public.over, {})

    def test_introspections_at_once_are_capped(self):
        public = mcp_public.Public([self.resource()], mcp_public.LIMITS)
        for _ in range(mcp_public.MAX_INTROSPECTIONS):
            public.asking.acquire()
        with self.assertRaises(mcp_public.Refused) as raised:
            public.introspect(self.resource(), 'at')
        self.assertEqual((raised.exception.status, raised.exception.asked), (503, False))

    def test_bearer_shape_is_jwt_unless_turned_off(self):
        resource = self.resource()
        self.assertEqual(resource.bearer_shape, 'jwt')
        self.assertTrue(resource.shaped('eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2ln-_'))
        for opaque in ('opaque-refresh-token', 'a.b', 'a.b.c.d', 'a..c', 'a.b.c=', '.b.c'):
            self.assertFalse(resource.shaped(opaque), opaque)
        self.assertTrue(self.resource(bearer_shape='any').shaped('opaque-refresh-token'))
        self.assertRaises(mcp_public.ConfigError, self.resource, bearer_shape='opaque')

    def test_introspection_gives_up_on_a_dripping_server(self):
        """A server that sends a byte now and then never trips the socket timeout; the overall deadline does."""
        listener = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(listener.close)
        stop = threading.Event()
        self.addCleanup(stop.set)

        def drip():
            connection, _ = listener.accept()
            with connection:
                connection.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 4000\r\n\r\n')
                try:
                    while not stop.wait(.1):
                        connection.sendall(b' ')
                except OSError:
                    pass
        threading.Thread(target=drip, daemon=True).start()
        resource = self.resource(introspection_endpoint='http://127.0.0.1:%d/introspect/' % listener.getsockname()[1])
        started = time.monotonic()
        with unittest.mock.patch.object(mcp_public, 'INTROSPECT_SECONDS', 1):
            with self.assertRaises(mcp_public.Refused) as raised:
                mcp_public.introspect(resource, 'at-anything')
        self.assertEqual(raised.exception.status, 503)
        self.assertLess(time.monotonic() - started, 3)


class Rpc(TempStore):
    def context(self, grants=('read',)):
        return mcp_service.Context(self.store, mcp_service.Links(self.store), {'grants': list(grants), 'targets': []})

    def test_rules(self):
        context = self.context()
        status, answer = mcp_service.handle_rpc(b'{"jsonrpc": "2.0", "method": "notifications/initialized"}', context)
        self.assertEqual((status, answer), (202, None))
        status, answer = mcp_service.handle_rpc(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                                            'params': {'name': 'no_such_tool'}}).encode(), context)
        self.assertEqual(answer['error']['code'], -32602)
        status, answer = mcp_service.handle_rpc(b'{"jsonrpc": "2.0", "id": true, "method": "ping"}', context)
        self.assertEqual(answer['error']['code'], -32600)
        status, answer = mcp_service.handle_rpc(b'{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": []}', context)
        self.assertEqual(answer['error']['code'], -32600)
        status, answer = mcp_service.handle_rpc(b'\xff', context)
        self.assertEqual(answer['error']['code'], -32700)

    def test_every_tool_declares_one_grant_and_returns_structured_content(self):
        for tool in mcp_service.TOOLS.values():
            self.assertIn(tool.listing['_meta']['listening-room/grant'], mcp_store.GRANTS)
        result = mcp_service.call_tool({'name': 'list_rooms', 'arguments': {}}, self.context())
        self.assertEqual(json.loads(result['content'][0]['text']), result['structuredContent'])
        self.assertIn('midnight-library', [r['room_id'] for r in result['structuredContent']['built_in']])


class LinkSummary(unittest.TestCase):
    def test_summary_carries_names_and_states_only(self):
        snapshot = {'active': {'name': 'Study', 'room_id': 'midnight-library',
                               'music': dict(YOUTUBE, name='https://www.youtube.com/watch?v=Zq8CanaryYT1')},
                    'layers': {'music': {'status': 'Playing', 'title': 'Video title', 'url': YOUTUBE['url']},
                               'atmosphere': {'status': 'Weird'}},
                    'settings': {'jellyfin_token': 'secret'}}
        status = desktop_link.summary(snapshot)
        self.assertEqual(status, {'available': True, 'room': 'Study', 'room_id': 'midnight-library',
                                  'music': 'Playing', 'atmosphere': None, 'playing': True})
        snapshot['active']['music'] = dict(LIBRARY)
        self.assertEqual(desktop_link.summary(snapshot)['title'], 'Video title')
        self.assertIsNone(desktop_link._name('see https://example.test/x'))

    def test_enter_arguments(self):
        station = {'id': 'svc-station-1', 'name': 'S', 'sources': [LIBRARY]}
        music = desktop_link.enter_args({'station': station})['music']
        self.assertEqual((music['source_id'], music['station']['id'], music['station_source_index']),
                         ('library', 'svc-station-1', 0))
        self.assertEqual(desktop_link.enter_args({'room': {'room_id': 'night-drive', 'station': None}}),
                         {'room_id': 'night-drive'})
        for bad in ({'room': {'room_id': 'my-saved-variant'}}, {}, {'station': station, 'room': {}},
                    {'station': {'name': 'no sources'}}):
            with self.assertRaises(ValueError, msg=bad):
                desktop_link.enter_args(bad)

    def test_unknown_op_never_touches_the_session(self):
        desktop = desktop_link.Desktop.__new__(desktop_link.Desktop)
        desktop._session = lambda *_: self.fail('the session was called')
        for op in ('settings', 'enter', '', None, 'PLAY'):
            self.assertFalse(desktop.handle(op, {})[0], op)
        self.assertFalse(desktop.handle('transport', {'action': 'delete'})[0])


class RemoteVocabulary(unittest.TestCase):
    def test_the_desktop_refuses_what_the_service_could_not_compose(self):
        hostile = [
            {'name': 'x', 'sources': [{'source_id': 'radio', 'url': 'http://127.0.0.1:631/admin', 'resolver': True}]},
            {'name': 'x', 'sources': [{'source_id': 'youtube-video', 'url': 'http://127.0.0.1/watch'}]},
            {'name': 'x', 'sources': [{'source_id': 'youtube-video', 'url': 'https://youtube.com.evil.test/x'}]},
            {'name': 'x', 'sources': [{'source_id': 'youtube-video', 'url': 'https://www.youtube.com:631/x'}]},
            {'name': 'x', 'sources': [{'source_id': 'twitch-channel', 'url': 'https://user:pw@twitch.tv/x'}]},
            {'name': 'x', 'sources': [dict(LIBRARY, url='http://192.168.1.2/')]},
            {'name': 'x', 'sources': []}]
        for definition in hostile:
            with self.assertRaises(ValueError, msg=definition):
                desktop_link.enter_args({'station': definition})
            with self.assertRaises(ValueError, msg=definition):
                desktop_link.enter_args({'room': {'room_id': 'night-drive', 'station': definition}})

    def test_extra_fields_refuse_the_whole_definition(self):
        good = {'id': 'svc-station-1', 'name': 'S', 'sources': [dict(YOUTUBE), LIBRARY]}
        self.assertEqual(len(remote_sources.received(good)['sources']), 2)
        for bad in (dict(good, sources=[dict(YOUTUBE, resolver=True)]),
                    dict(good, preferences={'presenter_clips': [{'audio': '/etc/passwd'}]}),
                    dict(good, fallbacks=[{'source_id': 'custom-stream', 'url': 'https://radio.example/x'}]),
                    dict(good, extra=1), dict(good, sources=[{'source_id': 'somafm-drone-zone', 'url': 'https://x.test'}])):
            with self.assertRaises(ValueError, msg=bad):
                remote_sources.received(bad)
        self.assertTrue(remote_sources.received(dict(good, sources=[{'source_id': 'somafm-drone-zone'}])))


class LinkRetries(unittest.TestCase):
    def test_an_unexpected_exception_is_retried_with_backoff(self):
        desktop = type('Desktop', (), {'first': threading.Event(), 'status': {'available': False}})()
        desktop.first.set()
        link = desktop_link.Link('https://localhost:1', 'token', desktop)
        attempts, waits = [], []

        def session():
            attempts.append(1)
            raise NotImplementedError("Can't dup() SSLSocket instances")

        class Stop(Exception):
            pass

        def sleep(seconds):
            waits.append(seconds)
            if len(waits) == 3:
                raise Stop
        link.session = session
        original, desktop_link.time.sleep = desktop_link.time.sleep, sleep
        try:
            with self.assertRaises(Stop):
                link.run()
        finally:
            desktop_link.time.sleep = original
        self.assertEqual(len(attempts), 3)
        self.assertTrue(all(wait >= 1 for wait in waits) and waits[2] > waits[0], waits)


class Framing(unittest.TestCase):
    def test_a_ping_between_fragments_keeps_the_message(self):
        pings = []
        data = (bytes([0x01, 3]) + b'abc' + link_protocol.frame(link_protocol.PING, b'hi', mask=False)
                + bytes([0x80, 3]) + b'def')
        self.assertEqual(link_protocol.read_message(io.BytesIO(data), False, pings.append), (1, b'abcdef'))
        self.assertEqual(pings, [b'hi'])


class PlayHere(TempStore):
    def test_resolve_with_the_desktop_token_only(self):
        server = mcp_service.Server(('127.0.0.1', 0), self.store, [], [], [])
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        station = self.store.create_station('Here', [LIBRARY])
        desk, _ = self.store.add_token('desk', desktop='alpha')
        client, _ = self.store.add_token('client', ['read'])
        service = 'http://127.0.0.1:%d' % server.server_address[1]
        files = {}
        for name, token in (('desk', desk), ('client', client)):
            files[name] = Path(self.tmp.name) / name
            files[name].write_text(token)
            os.chmod(files[name], 0o600)
        uri = 'listening-room://play?station=' + station['id']
        resolved = desktop_link.resolve(uri, service, files['desk'])
        self.assertEqual(resolved['name'], 'Here')
        self.assertEqual(resolved['enter']['music']['station']['id'], station['id'])
        with self.assertRaises(ValueError):
            desktop_link.resolve(uri, service, files['client'])
        with self.assertRaises(ValueError):
            desktop_link.resolve('listening-room://open?url=x', service, files['desk'])
        for headers in ({'Transfer-Encoding': 'chunked'}, {'Content-Length': '2'}):
            connection = http.client.HTTPConnection('127.0.0.1', server.server_address[1], timeout=10)
            connection.putrequest('POST', '/mcp')
            connection.putheader('Authorization', 'Bearer ' + client)
            connection.putheader('Content-Length', '2')
            for name, value in headers.items():
                connection.putheader(name, value)
            connection.endheaders(b'{}')
            self.assertEqual(connection.getresponse().status, 400, headers)
            connection.close()
        (self.store.directory / 'tokens.json').write_text('{broken')
        connection = http.client.HTTPConnection('127.0.0.1', server.server_address[1], timeout=10)
        connection.request('POST', '/mcp', b'{}', {'Authorization': 'bearer ' + client})
        self.assertEqual(connection.getresponse().status, 500, 'an unreadable token store is an answer, not a drop')
        connection.close()
        os.chmod(files['desk'], 0o640)
        with self.assertRaises(link_protocol.ConfigError):
            desktop_link.resolve(uri, service, files['desk'])


if __name__ == '__main__':
    unittest.main()
