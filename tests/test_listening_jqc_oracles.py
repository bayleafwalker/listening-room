"""Independent acceptance oracles for JQC (Jellyfin sign-in with Quick Connect; sign-in that is never silent).

Owned by the JQC acceptance author, written from docs/plans/listening-room-jellyfin-quick-connect.md alone, before
the implementation. Two kinds of test live here:

* ORACLE self-tests (class Oracle): the fake Jellyfin walks the Quick Connect flow as Jellyfin 12.4 does, refuses the
  legacy authentication forms and a stale token, and the canary scanner finds a planted secret. They pass on any build.
* PRODUCT checks: everything else. Those that need `online_services.jellyfin_quick_connect` FAIL (not error) until it
  exists. The checks of what password sign-in already does right (class PasswordStillWorks, and the 401, network and
  malformed cases of PasswordFailures) pass before and must keep passing.

Revision 2026-12-10 (widening, before any implementation; source: the operator's real failure, relayed by the
coordinator): class Addresses (criterion 8: a server address without a scheme is saved as https:// on every connection
that has one; an invalid address is refused with a message about what is wrong with it; an address that was typed
without a scheme and cannot be reached suggests http://). `FakeHomeAssistant` is its non-Jellyfin server. Criterion 9
(every action on the Connections pages reports its failure beside the control and as a toast) is the probe's.

What runs: the real `online_services` in a temporary HOME, against `FakeJellyfin`, an HTTP server on loopback
(tests/netguard.py blocks anything else). The page itself is the probe's (tests/probes/listening-jqc-acceptance.py,
which imports the fake and the fixtures from this module).

What the checks bind in the product is the plan's section "What the oracles bind": the function's name, its four
parameters, `show_code` called once with the code, `ConnectionError` on failure.

Author-set numbers: WAIT_S 20 (a flow that should end does so well inside it), POLL_S 0.05 (the fake approves after a
few polls), STOP_GRACE_S 0.3 then QUIET_S 0.8 (a stopped flow makes no request in that window).
"""
import contextlib
import http.server
import inspect
import io
import json
import logging
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
PLAN = ROOT / 'docs/plans/listening-room-jellyfin-quick-connect.md'
sys.path.insert(0, str(SOURCE))

NOT_YET = 'NOT IMPLEMENTED YET (JQC): '
# Fixture values only: never real credentials. Each is a canary the scanners look for.
TOKEN = 'jqcTOKENcanary7f3a91c2d5e84b6f'
STALE_TOKEN = 'jqcSTALEcanary0000aaaa1111bbbb'   # gitleaks:allow (a fixture canary, not a credential)
SECRET_MARK = 'jqcSECRETcanary'
PASSWORD = 'jqc-PASSWORD-canary-not-real'
USER_ID = 'a1b2c3d4e5f60718293a4b5c6d7e8f90'
SSO_NAME = 'sso-listener'            # the account Quick Connect signs in
PASSWORD_NAME = 'local-listener'     # the only account that has a password
READY = 'Signed in · library ready'
WAIT_S, POLL_S, STOP_GRACE_S, QUIET_S = 20., .05, .3, .8

INITIATE, CONNECT = '/QuickConnect/Initiate', '/QuickConnect/Connect'
QUICK_AUTH, BY_NAME = '/Users/AuthenticateWithQuickConnect', '/Users/AuthenticateByName'
LEGACY_HEADERS = ('x-emby-token', 'x-mediabrowser-token', 'x-emby-authorization')
LEGACY_QUERY = ('api_key', 'apikey')

HA_TOKEN = 'jqcHAtokencanary55aa66bb'
ADDRESSED = ('jellyfin', 'music_assistant', 'audiomuse', 'home_assistant', 'presenter_llm', 'presenter_voice')
MISLEADING = r'(?i)sign-in details|query parameters'   # what main answers to every address it cannot parse
BARE = {   # typed -> saved: https is assumed, http never is, not even on loopback
    'jellyfin.apps.example.org': 'https://jellyfin.apps.example.org',
    'music.example.org:8095': 'https://music.example.org:8095',
    '192.168.1.20:8096': 'https://192.168.1.20:8096',
    'localhost:8123': 'https://localhost:8123',
    'media.example.org/jellyfin/': 'https://media.example.org/jellyfin',
    '  ha.example.org  ': 'https://ha.example.org',
}
KEPT = ('http://music.example.org:8095', 'https://music.example.org', 'http://127.0.0.1:8096', 'https://media.example.org/jellyfin')
INVALID = {   # typed -> (what the message mentions, whether "sign-in details or query parameters" would be true)
    'my server': (r'(?i)address', False),
    'ftp://files.example.org': (r'(?i)http', False),
    'https://': (r'(?i)address|host|name', False),
    'https://music.example.org:99999': (r'(?i)port', False),
    'music.example.org:99999': (r'(?i)port', False),
    'https://listener:pw@music.example.org': (r'(?i)sign-in|user|password', True),
    'listener:pw@music.example.org': (r'(?i)sign-in|user|password', True),
    'https://music.example.org/?token=1': (r'(?i)query|\?', True),
}

WORDS = {   # the plan's key words, per case
    'disabled': (r'(?i)quick connect', r'(?i)not enabled|disabled|turned off|switched off|not available'),
    'address': (r'(?i)address',),
    'https': (r'HTTPS',),
    'expired': (r'(?i)expired|timed out|ran out|not approved',),
    'rejected': (r'(?i)account|password|quick connect',),
    'missing': (r'(?i)username|password',),
    'network': (r'(?i)reach|connect|server',),
    'try_http': (r'http://',),
    'access': (r'(?i)rejected|access|token|sign',),
    'failure': (r'(?i)\bnot\b|could|fail|invalid|unexpected|error|again|check|reject|refus',),   # a failure, not a progress note
    'any': (),
}


def in_words(message, case='any'):
    """Why `message` is not a displayable sentence for `case` (a key of WORDS, or the patterns themselves), or ''."""
    if not isinstance(message, str) or len(re.findall(r'[A-Za-z]{3,}', message)) < 3:
        return 'not a sentence: %r' % (message,)
    for needle in (TOKEN, STALE_TOKEN, SECRET_MARK, PASSWORD, HA_TOKEN):
        if needle in message:
            return 'a secret is in the message'
    for wanted in (WORDS[case] if isinstance(case, str) else case):
        if not re.search(wanted, message):
            return '%r does not mention %s' % (message, wanted)
    return ''


class FakeJellyfin:
    """Jellyfin 12.4's sign-in and the two library calls a connection check makes, on loopback.

    `approve()` is the user approving the code in Jellyfin; `approve_after=N` does it at the Nth poll. `faults` maps
    'enabled', 'initiate', 'connect', 'quick_auth' or 'by_name' to `(status, body)` answered instead of the real
    answer (`connect` only from poll number `connect_fault_from` on). Every request is kept in `log`.
    """

    def __init__(self, enabled=True, approve_after=None, faults=None, connect_fault_from=1):
        self.enabled, self.approve_after = enabled, approve_after
        self.faults, self.connect_fault_from = dict(faults or {}), connect_fault_from
        self.log, self.secrets, self.codes, self.polls, self.approved = [], [], [], {}, set()
        self.approving = False
        self.lock = threading.Lock()
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_args):   # the request line holds the secret; the fake never prints it
                pass

            def do_GET(self):
                fake.answer(self, 'GET')

            def do_POST(self):
                fake.answer(self, 'POST')

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True, name='fake-jellyfin').start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def approve(self):
        with self.lock:
            self.approving = True
            self.approved.update(self.secrets)

    def paths(self):
        return [entry['path'] for entry in list(self.log)]

    def count(self, path):
        return self.paths().count(path)

    @staticmethod
    def send(handler, status, body=None, raw=None):
        data = raw if raw is not None else (b'' if body is None else json.dumps(body).encode())
        handler.send_response(status)
        handler.send_header('Content-Type', 'application/json')
        handler.send_header('Content-Length', str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    def record(self, secret):
        return {'Authenticated': secret in self.approved, 'Secret': secret, 'Code': self.codes[self.secrets.index(secret)],
                'DeviceId': 'listening-room', 'DeviceName': 'Desktop', 'AppName': 'Listening Room', 'AppVersion': '2.0',
                'DateAdded': '2026-12-10T10:00:00.0000000Z'}

    def session(self, name):
        return {'AccessToken': TOKEN, 'ServerId': 'f' * 32, 'User': {'Id': USER_ID, 'Name': name, 'HasPassword': False}}

    def answer(self, handler, method):
        parts = urllib.parse.urlsplit(handler.path)
        query = urllib.parse.parse_qs(parts.query)
        length = int(handler.headers.get('Content-Length') or 0)
        body = handler.rfile.read(length).decode('utf-8', 'replace') if length else ''
        headers = {key.lower(): value for key, value in handler.headers.items()}
        with self.lock:
            self.log.append({'at': time.monotonic(), 'method': method, 'path': parts.path, 'query': parts.query,
                             'headers': headers, 'body': body})
            status, answer, raw = self.route(method, parts.path, query, headers, body)
        self.send(handler, status, answer, raw)

    def route(self, method, path, query, headers, body):
        authorization = headers.get('authorization', '')
        if any(name in headers for name in LEGACY_HEADERS) or any(key.lower() in LEGACY_QUERY for key in query):
            return 400, {'error': 'legacy authentication is not accepted'}, None
        if not authorization.startswith('MediaBrowser '):
            return 401, None, None
        sent = re.search(r'Token="([^"]*)"', authorization)
        token = sent.group(1) if sent else ''
        if token and token != TOKEN:
            return 401, None, None           # a stale token is refused on every route, sign-in included

        def fault(name):
            if name in self.faults:
                status, raw = self.faults[name]
                return status, None, raw if isinstance(raw, bytes) else json.dumps(raw).encode()
            return None

        try:
            data = json.loads(body) if body else {}
        except ValueError:
            return 400, None, None
        route = (method, path)
        if route == ('GET', '/QuickConnect/Enabled'):
            return fault('enabled') or (200, self.enabled, None)
        if route == ('POST', INITIATE):
            if fault('initiate'):
                return fault('initiate')
            if not self.enabled:
                return 401, None, b'"Quick connect is disabled"'
            number = len(self.secrets) + 1
            secret = '%s%02dx%s' % (SECRET_MARK, number, os.urandom(8).hex())
            self.secrets.append(secret)
            self.codes.append('%06d' % (482913 + 111 * number))
            self.polls[secret] = 0
            if self.approving:
                self.approved.add(secret)
            return 200, self.record(secret), None
        if route == ('GET', CONNECT):
            secret = (query.get('secret') or query.get('Secret') or [''])[0]
            if secret not in self.secrets:
                return 404, None, None
            self.polls[secret] += 1
            if 'connect' in self.faults and self.polls[secret] >= self.connect_fault_from:
                return fault('connect')
            if self.approve_after is not None and self.polls[secret] >= self.approve_after:
                self.approved.add(secret)
            return 200, self.record(secret), None
        if route == ('POST', QUICK_AUTH):
            if fault('quick_auth'):
                return fault('quick_auth')
            if not isinstance(data, dict) or data.get('Secret') not in self.approved:
                return 401, None, None
            return 200, self.session(SSO_NAME), None
        if route == ('POST', BY_NAME):
            if fault('by_name'):
                return fault('by_name')
            if not isinstance(data, dict) or data.get('Username') != PASSWORD_NAME:
                return 500, None, b'"Error processing request."'   # what Jellyfin answers for an unknown user
            if data.get('Pw') != PASSWORD:
                return 401, None, None
            return 200, self.session(PASSWORD_NAME), None
        if token != TOKEN:
            return 401, None, None
        if route == ('GET', '/Users/Me'):
            return 200, {'Id': USER_ID, 'Name': SSO_NAME}, None
        if route == ('GET', '/Items'):
            return 200, {'Items': [{'Id': 'album1', 'Name': 'Fixture album', 'Type': 'MusicAlbum'}],
                         'TotalRecordCount': 1, 'StartIndex': 0}, None
        return 404, None, None


class FakeHomeAssistant:
    """The one Home Assistant call a connection check makes (`GET /api/states` with a bearer token), on loopback.
    `status` answers that instead of the scene list."""

    def __init__(self, status=None):
        self.status, self.log = status, []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_args):
                pass

            def do_GET(self):
                fake.log.append({'path': self.path, 'authorization': self.headers.get('Authorization', '')})
                if fake.status:
                    return FakeJellyfin.send(self, fake.status)
                if self.headers.get('Authorization') != 'Bearer ' + HA_TOKEN:
                    return FakeJellyfin.send(self, 401)
                if urllib.parse.urlsplit(self.path).path != '/api/states':
                    return FakeJellyfin.send(self, 404)
                return FakeJellyfin.send(self, 200, [
                    {'entity_id': 'scene.late_evening', 'attributes': {'friendly_name': 'Late evening', 'entity_id': ['light.desk']}},
                    {'entity_id': 'light.desk', 'attributes': {}}])

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = 'http://127.0.0.1:%d' % self.port
        threading.Thread(target=self.server.serve_forever, daemon=True, name='fake-home-assistant').start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def closed_port():
    """A loopback address nothing listens on: the network error of the checks."""
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return 'http://127.0.0.1:%d' % probe.getsockname()[1]


def canaries(fake=None):
    return [TOKEN, STALE_TOKEN, SECRET_MARK] + list(fake.secrets if fake else [])


def leaks(folder, needles, skip=()):
    """The files under `folder`, other than `skip`, that hold one of `needles`."""
    skip = {Path(path).resolve() for path in skip if path}
    found = []
    for path in sorted(Path(folder).rglob('*')):
        if path.is_file() and path.resolve() not in skip:
            data = path.read_bytes()
            found += ['%s holds %s...' % (path.name, needle[:8]) for needle in needles if needle.encode() in data]
    return found


def wire_faults(log):
    """What is wrong with how the requests in `log` authenticated themselves (criterion 5), as a list."""
    wrong = []
    for entry in log:
        where = entry['method'] + ' ' + entry['path']
        authorization = entry['headers'].get('authorization', '')
        if not authorization.startswith('MediaBrowser '):
            wrong.append(where + ': no MediaBrowser Authorization header')
        for field in ('Client=', 'Device=', 'DeviceId=', 'Version='):
            if field not in authorization:
                wrong.append(where + ': Authorization lacks ' + field)
        wrong += [where + ': sends ' + name for name in LEGACY_HEADERS if name in entry['headers']]
        keys = [key.lower() for key in urllib.parse.parse_qs(entry['query'])]
        wrong += [where + ': uses ' + key + ' in the URL' for key in LEGACY_QUERY if key in keys]
        if TOKEN in entry['path'] + '?' + entry['query']:
            wrong.append(where + ': the token is in the URL')
        if entry['path'] in ('/Users/Me', '/Items') and 'Token="%s"' % TOKEN not in authorization:
            wrong.append(where + ': the token is not in the Authorization header')
        if SECRET_MARK in ' '.join(entry['headers'].values()):
            wrong.append(where + ': the Quick Connect secret is in a header')
        if SECRET_MARK in entry['query'] + entry['body'] and entry['path'] not in (CONNECT, QUICK_AUTH):
            wrong.append(where + ': the Quick Connect secret went to a request that does not need it')
    return wrong


def state_folders():
    return [Path(os.environ['XDG_CONFIG_HOME']) / 'listening-hub', Path(os.environ['XDG_STATE_HOME']) / 'listening-hub']


def wipe():
    """A fresh installation: no saved connection, token or check."""
    for folder in state_folders():
        shutil.rmtree(folder, ignore_errors=True)


def saved():
    import online_services
    return online_services.config()['jellyfin']


def token_path():
    return Path(os.environ['XDG_CONFIG_HOME']) / 'listening-hub' / 'credentials' / 'jellyfin.token'


def signed_in_traces():
    """What says "signed in" on disk: empty on an installation that is not signed in."""
    item = saved()
    traces = ['user_id ' + item['user_id']] if item['user_id'] else []
    traces += ['token_file ' + item['token_file']] if item['token_file'] else []
    traces += ['a token file exists'] if token_path().exists() else []
    return traces


def token_faults():
    """What is wrong with where the access token was stored (criterion 1), as a list."""
    item, wrong = saved(), []
    path = Path(item['token_file']) if item['token_file'] else None
    if path is None or not path.is_file():
        return ['no private token file is saved for the connection']
    if path.read_text().strip() != TOKEN:
        wrong.append('the token file does not hold the token Jellyfin issued')
    if path.stat().st_mode & 0o777 != 0o600:
        wrong.append('the token file has mode %o, not 600' % (path.stat().st_mode & 0o777))
    connections = Path(os.environ['XDG_CONFIG_HOME']) / 'listening-hub' / 'connections.json'
    if TOKEN in connections.read_text():
        wrong.append('the token is in connections.json')
    return wrong


class Captured:
    """Everything logged or printed inside the block, at every level."""

    def __enter__(self):
        self.stream = io.StringIO()
        self.handler = logging.StreamHandler(self.stream)
        self.root = logging.getLogger()
        self.level = self.root.level
        self.root.addHandler(self.handler)
        self.root.setLevel(logging.DEBUG)
        self.stack = contextlib.ExitStack()
        self.stack.enter_context(contextlib.redirect_stdout(self.stream))
        self.stack.enter_context(contextlib.redirect_stderr(self.stream))
        return self

    def __exit__(self, *_exc):
        self.stack.close()
        self.root.removeHandler(self.handler)
        self.root.setLevel(self.level)
        self.text = self.stream.getvalue()
        return False


def setUpModule():
    global _home, _environment, online
    _home = tempfile.TemporaryDirectory(prefix='listening-jqc-tests-')
    _environment = patch.dict(os.environ, {'HOME': _home.name, 'XDG_CONFIG_HOME': _home.name + '/config',
                                           'XDG_STATE_HOME': _home.name + '/state', 'XDG_DATA_HOME': _home.name + '/data',
                                           'XDG_CACHE_HOME': _home.name + '/cache'})
    _environment.start()
    os.environ.pop('JELLYFIN_TOKEN', None)
    import online_services
    online = online_services


def tearDownModule():
    _environment.stop()
    _home.cleanup()


class Outcome:
    def __init__(self, codes, error, seconds, crash=None):
        self.codes, self.error, self.seconds, self.crash = codes, error, seconds, crash


class Case(unittest.TestCase):
    def setUp(self):
        wipe()
        self.fakes = []

    def tearDown(self):
        for fake in self.fakes:
            fake.stop()

    def fake(self, **options):
        fake = FakeJellyfin(**options)
        self.fakes.append(fake)
        online.save_connection('jellyfin', {'endpoint': fake.url})
        return fake

    def product(self):
        function = getattr(online, 'jellyfin_quick_connect', None)
        if not callable(function):
            self.fail(NOT_YET + 'online_services.jellyfin_quick_connect does not exist')
        return function

    def quick(self, cancel=None, wait=WAIT_S, poll=POLL_S, on_code=None):
        """Run Quick Connect to its end. A failure that is not a ConnectionError fails the test."""
        function, codes, started = self.product(), [], time.monotonic()

        def show(code):
            codes.append(code)
            if on_code:
                on_code(code)
        try:
            function(show, cancel, wait_seconds=wait, poll_seconds=poll)
            error = None
        except online.ConnectionError as refused:
            error = str(refused)
        except Exception as crash:   # noqa: BLE001  (any other exception is a product fault, reported as a failure)
            self.fail('Quick Connect raised %r; failures are online_services.ConnectionError' % (crash,))
        return Outcome(codes, error, time.monotonic() - started)

    def assertSignedOut(self, context=''):
        self.assertEqual(signed_in_traces(), [], 'nothing is saved as signed in' + context)

    def assertQuietAfter(self, fake, context):
        time.sleep(STOP_GRACE_S)
        before = len(fake.log)
        time.sleep(QUIET_S)
        self.assertEqual(fake.paths()[before:], [], 'no request after ' + context)


# ------------------------------------------------------------------------------------------------ oracle self-tests

class Oracle(Case):
    """The instruments, checked without the product's Quick Connect."""

    def call(self, fake, path, method='GET', body=None, headers=None, token=''):
        import http_fetch
        sent = {'Authorization': http_fetch.jellyfin_authorization(token), 'Content-Type': 'application/json'}
        sent.update(headers or {})
        request = urllib.request.Request(fake.url + path, method=method, headers=sent,
                                         data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read() or b'null')
        except urllib.error.HTTPError as error:
            error.close()
            return error.code, None

    def test_the_fake_walks_the_quick_connect_flow(self):
        fake = self.fake()
        self.assertEqual(self.call(fake, '/QuickConnect/Enabled'), (200, True))
        status, record = self.call(fake, INITIATE, 'POST')
        self.assertEqual((status, record['Authenticated'], record['Code']), (200, False, fake.codes[0]))
        secret = record['Secret']
        self.assertEqual(self.call(fake, CONNECT + '?secret=' + secret)[1]['Authenticated'], False)
        self.assertEqual(self.call(fake, QUICK_AUTH, 'POST', {'Secret': secret})[0], 401, 'not before approval')
        fake.approve()
        self.assertEqual(self.call(fake, CONNECT + '?secret=' + secret)[1]['Authenticated'], True)
        status, session = self.call(fake, QUICK_AUTH, 'POST', {'Secret': secret})
        self.assertEqual((status, session['AccessToken'], session['User']), (200, TOKEN, {'Id': USER_ID, 'Name': SSO_NAME, 'HasPassword': False}))
        self.assertEqual(self.call(fake, '/Users/Me', token=TOKEN), (200, {'Id': USER_ID, 'Name': SSO_NAME}))
        self.assertEqual(self.call(fake, CONNECT + '?secret=unknown')[0], 404)
        self.assertEqual(wire_faults(fake.log), [])

    def test_the_fake_refuses_what_jellyfin_refuses(self):
        fake = self.fake()
        self.assertEqual(self.call(fake, INITIATE, 'POST', headers={'X-Emby-Token': TOKEN})[0], 400)
        self.assertEqual(self.call(fake, '/Users/Me?api_key=' + TOKEN)[0], 400)
        self.assertEqual(self.call(fake, INITIATE, 'POST', token=STALE_TOKEN)[0], 401, 'a stale token is refused')
        self.assertEqual(self.call(fake, INITIATE, 'POST', headers={'Authorization': 'Bearer x'})[0], 401)
        self.assertEqual(self.call(fake, '/Users/Me')[0], 401, 'the library needs the token')
        self.assertEqual(self.call(FakeJellyfinOff(self), INITIATE, 'POST')[0], 401)
        self.assertEqual(self.call(fake, BY_NAME, 'POST', {'Username': SSO_NAME, 'Pw': 'anything'})[0], 500)
        self.assertEqual(self.call(fake, BY_NAME, 'POST', {'Username': PASSWORD_NAME, 'Pw': 'wrong'})[0], 401)
        wrong = ' / '.join(wire_faults(fake.log))
        for expected in ('sends x-emby-token', 'uses api_key in the URL', 'the token is in the URL', 'no MediaBrowser'):
            self.assertIn(expected, wrong)

    def test_the_scanners_find_a_planted_secret(self):
        folder = Path(_home.name) / 'config' / 'listening-hub'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'planted.json').write_text(json.dumps({'note': SECRET_MARK + '01'}))
        (folder / 'kept.token').write_text(TOKEN)
        self.assertEqual(leaks(_home.name, canaries(), skip=[folder / 'kept.token']), ['planted.json holds jqcSECRE...'])
        self.assertEqual(in_words('HTTP 500'), "not a sentence: 'HTTP 500'")
        self.assertIn('secret', in_words('Could not finish with ' + TOKEN + ' today'))
        self.assertIn('does not mention', in_words('Jellyfin sign-in failed (HTTP 500)', 'rejected'))
        self.assertEqual(in_words('Jellyfin did not accept this account or password', 'rejected'), '')
        with Captured() as captured:
            logging.getLogger('anything').debug('token %s', TOKEN)
            print('printed', SECRET_MARK)
        self.assertIn(TOKEN, captured.text)
        self.assertIn(SECRET_MARK, captured.text)


def FakeJellyfinOff(case):
    fake = FakeJellyfin(enabled=False)
    case.fakes.append(fake)
    return fake


# ------------------------------------------------------------------------------------------------ criterion 1

class QuickConnectSignIn(Case):
    def test_shows_the_code_then_signs_in_once_it_is_approved(self):
        fake = self.fake(approve_after=3)
        seen = []
        outcome = self.quick(on_code=lambda _code: seen.append((fake.count(QUICK_AUTH), list(signed_in_traces()))))
        self.assertIsNone(outcome.error, 'an approved code signs in')
        self.assertEqual(outcome.codes, [fake.codes[0]], 'show_code is called once, with the code Jellyfin issued')
        self.assertIsInstance(outcome.codes[0], str)
        self.assertEqual(seen, [(0, [])], 'the code is shown before anything is signed in or saved')
        item = saved()
        self.assertEqual((item['user_id'], item['username']), (USER_ID, SSO_NAME))
        self.assertEqual(token_faults(), [])

    def test_polls_by_itself_until_approved_and_authenticates_once(self):
        fake = self.fake(approve_after=4)
        outcome = self.quick()
        self.assertIsNone(outcome.error)
        paths = fake.paths()
        self.assertEqual(paths.count(INITIATE), 1, 'one code per attempt')
        self.assertGreaterEqual(paths.count(CONNECT), 4, 'it polls until the code is approved')
        self.assertEqual(paths.count(QUICK_AUTH), 1)
        self.assertGreater(paths.index(QUICK_AUTH), max(i for i, path in enumerate(paths) if path == CONNECT) - 1,
                           'it asks for the token only after the approval was seen')

    def test_the_connection_is_library_ready_after_a_check(self):
        import next_prefs
        fake = self.fake(approve_after=1)

        def status():
            rows = next_prefs.connection_rows(online.config(), online.checks())
            return next(row['status'] for row in rows if row['id'] == 'jellyfin')
        self.assertNotEqual(status(), READY, 'premise: not ready before signing in')
        outcome = self.quick()
        self.assertIsNone(outcome.error)
        result = online.test_connection('jellyfin')
        self.assertEqual(result['state'], 'working')
        self.assertEqual(status(), READY)
        self.assertIn('/Items', fake.paths(), 'the check read the library with the new token')

    def test_a_stale_saved_token_does_not_prevent_signing_in(self):
        self.product()
        fake = self.fake(approve_after=2)
        online.save_token('jellyfin', STALE_TOKEN)
        online.save_connection('jellyfin', {'user_id': 'someone-earlier', 'username': 'earlier'})
        outcome = self.quick()
        self.assertIsNone(outcome.error, 'Jellyfin refuses a stale token, so sign-in must not send one')
        self.assertEqual((saved()['user_id'], saved()['username']), (USER_ID, SSO_NAME))
        self.assertEqual(token_faults(), [])
        self.assertEqual(online.test_connection('jellyfin')['state'], 'working')


# ------------------------------------------------------------------------------------------------ criterion 2

class Bounded(Case):
    def test_waiting_ends_by_itself_with_a_clear_message(self):
        fake = self.fake()
        outcome = self.quick(wait=1., poll=.1)
        self.assertIsNotNone(outcome.error, 'a code nobody approves does not sign in')
        self.assertEqual(in_words(outcome.error, 'expired'), '')
        self.assertGreaterEqual(outcome.seconds, .8, 'it waits for the time it was given')
        self.assertLess(outcome.seconds, 4., 'it stops when that time is over')
        self.assertEqual(outcome.codes, [fake.codes[0]])
        self.assertEqual(fake.count(QUICK_AUTH), 0)
        self.assertSignedOut(' after the wait ran out')
        self.assertQuietAfter(fake, 'the wait ran out')

    def test_the_default_wait_is_about_five_minutes(self):
        parameters = inspect.signature(self.product()).parameters
        for name in ('wait_seconds', 'poll_seconds'):
            self.assertIn(name, parameters, 'the plan names this parameter')
            self.assertIsInstance(parameters[name].default, (int, float))
        self.assertTrue(60 <= parameters['wait_seconds'].default <= 330, 'bounded at about five minutes')
        self.assertTrue(1 <= parameters['poll_seconds'].default <= 10, 'polls every 1 to 10 seconds')

    def test_polling_keeps_to_its_interval(self):
        fake = self.fake()
        self.quick(wait=1.5, poll=.25)
        self.assertTrue(2 <= fake.count(CONNECT) <= 9, '%d polls in 1.5 s at one per 0.25 s' % fake.count(CONNECT))

    def test_the_server_ending_the_code_ends_the_wait(self):
        fake = self.fake(faults={'connect': (404, b'')}, connect_fault_from=3)
        outcome = self.quick(wait=WAIT_S, poll=.05)
        self.assertIsNotNone(outcome.error)
        self.assertEqual(in_words(outcome.error), '')
        self.assertLess(outcome.seconds, 5., 'it does not wait out the limit for a code the server dropped')
        self.assertSignedOut()
        self.assertQuietAfter(fake, 'the server dropped the code')

    def test_cancel_stops_the_polling(self):
        function = self.product()
        fake = self.fake()
        cancel, codes, box = threading.Event(), [], {}

        def work():
            try:
                function(codes.append, cancel, wait_seconds=30., poll_seconds=.1)
                box['end'] = 'returned'
            except online.ConnectionError as refused:
                box['end'] = str(refused)
            except Exception as crash:   # noqa: BLE001
                box['crash'] = repr(crash)
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        deadline = time.monotonic() + 5
        while fake.count(CONNECT) < 2 and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertGreaterEqual(fake.count(CONNECT), 2, 'premise: it was polling')
        cancel.set()
        thread.join(3)
        self.assertFalse(thread.is_alive(), 'the flow ends within 3 s of the cancel')
        self.assertNotIn('crash', box)
        self.assertQuietAfter(fake, 'the cancel')
        self.assertEqual(fake.count(QUICK_AUTH), 0)
        self.assertSignedOut(' after a cancel')
        self.assertEqual(in_words(box.get('end', '') if box.get('end') != 'returned' else 'ended without a message'), '')

    def test_a_cancel_set_beforehand_makes_no_request(self):
        fake = self.fake()
        cancel = threading.Event()
        cancel.set()
        outcome = self.quick(cancel=cancel, wait=2., poll=.1)
        self.assertEqual(fake.paths(), [])
        self.assertEqual(outcome.codes, [])
        self.assertSignedOut()


# ------------------------------------------------------------------------------------------------ criterion 3

class Refused(Case):
    def test_quick_connect_turned_off_on_the_server(self):
        self.product()
        fake = FakeJellyfinOff(self)
        online.save_connection('jellyfin', {'endpoint': fake.url})
        outcome = self.quick(wait=2., poll=.1)
        self.assertIsNotNone(outcome.error)
        self.assertEqual(in_words(outcome.error, 'disabled'), '')
        self.assertEqual(outcome.codes, [], 'no code is shown')
        self.assertEqual(fake.count(CONNECT) + fake.count(QUICK_AUTH), 0)
        self.assertSignedOut()

    def test_no_server_address(self):
        outcome = self.quick(wait=2., poll=.1)
        self.assertIsNotNone(outcome.error)
        self.assertEqual(in_words(outcome.error, 'address'), '')
        self.assertEqual(outcome.codes, [])
        self.assertSignedOut()

    def test_an_address_that_is_neither_https_nor_loopback(self):
        self.product()
        online.save_connection('jellyfin', {'endpoint': 'http://jellyfin.invalid'})
        with patch('socket.getaddrinfo', side_effect=AssertionError('a request was attempted')) as lookup:
            outcome = self.quick(wait=2., poll=.1)
        self.assertEqual(lookup.call_count, 0, 'refused before any request')
        self.assertIsNotNone(outcome.error)
        self.assertEqual(in_words(outcome.error, 'https'), '')
        self.assertEqual(outcome.codes, [])
        self.assertSignedOut()


# ------------------------------------------------------------------------------------------------ criterion 4

BROKEN = {   # what a server that is not a healthy Jellyfin may answer
    'initiate answers HTTP 500': {'faults': {'initiate': (500, b'"Error processing request."')}},
    'initiate answers HTTP 403': {'faults': {'initiate': (403, b'')}},
    'initiate answers text that is not JSON': {'faults': {'initiate': (200, b'<html>proxy sign-in</html>')}},
    'initiate answers without a secret': {'faults': {'initiate': (200, {'Code': '123456', 'Authenticated': False})}},
    'initiate answers without a code': {'faults': {'initiate': (200, {'Secret': SECRET_MARK + 'nocode', 'Authenticated': False})}},
    'initiate answers a list': {'faults': {'initiate': (200, [1, 2, 3])}},
    'the poll answers HTTP 500': {'faults': {'connect': (500, b'')}},
    'the poll answers text that is not JSON': {'faults': {'connect': (200, b'not json')}},
    'the token request answers 401': {'approve_after': 1, 'faults': {'quick_auth': (401, b'')}},
    'the token request answers HTTP 500': {'approve_after': 1, 'faults': {'quick_auth': (500, b'')}},
    'the token request answers without a token': {'approve_after': 1, 'faults': {'quick_auth': (200, {'User': {'Id': USER_ID, 'Name': SSO_NAME}})}},
    'the token request answers without a user': {'approve_after': 1, 'faults': {'quick_auth': (200, {'AccessToken': TOKEN})}},
    'the token request answers a token that cannot go in a header': {
        'approve_after': 1, 'faults': {'quick_auth': (200, {'AccessToken': 'bad"token', 'User': {'Id': USER_ID, 'Name': SSO_NAME}})}},
}


class QuickConnectFailures(Case):
    def test_every_broken_answer_is_reported_in_words_and_saves_nothing(self):
        self.product()
        for name, options in BROKEN.items():
            with self.subTest(name):
                wipe()
                fake = self.fake(**options)
                outcome = self.quick(wait=3., poll=.05)
                self.assertIsNotNone(outcome.error, name + ': this cannot sign in')
                self.assertEqual(in_words(outcome.error), '', name)
                self.assertLess(outcome.seconds, 3.5, name + ': reported promptly')
                self.assertSignedOut(' when ' + name)
                self.assertEqual(leaks(_home.name, canaries(fake)), [], name)

    def test_a_server_that_cannot_be_reached(self):
        self.product()
        online.save_connection('jellyfin', {'endpoint': closed_port()})
        outcome = self.quick(wait=3., poll=.05)
        self.assertIsNotNone(outcome.error)
        self.assertEqual(in_words(outcome.error, 'network'), '')
        self.assertEqual(outcome.codes, [])
        self.assertSignedOut()

    def test_the_server_going_away_while_waiting(self):
        self.product()
        fake = self.fake()
        outcome = self.quick(wait=4., poll=.1, on_code=lambda _code: fake.stop())
        self.fakes.remove(fake)
        self.assertIsNotNone(outcome.error)
        self.assertEqual(in_words(outcome.error), '')
        self.assertSignedOut()


class PasswordFailures(Case):
    def login(self, user, password):
        try:
            online.jellyfin_login(user, password)
        except online.ConnectionError as refused:
            return str(refused)
        return None

    def test_an_unknown_user_is_told_in_words_not_as_http_500(self):
        fake = self.fake()
        error = self.login(SSO_NAME, 'a-password-the-sso-account-does-not-have')
        self.assertEqual(fake.count(BY_NAME), 1, 'premise: Jellyfin answered 500')
        self.assertIsNotNone(error)
        self.assertEqual(in_words(error, 'rejected'), '',
                         NOT_YET + 'HTTP 500 says the account or password was not accepted, or points to Quick Connect')
        self.assertSignedOut()

    def test_a_wrong_password_names_the_account_or_password(self):
        self.fake()
        error = self.login(PASSWORD_NAME, 'wrong-password')
        self.assertEqual(in_words(error, 'rejected'), '')
        self.assertSignedOut()

    def test_forbidden_names_the_account_or_password(self):
        self.fake(faults={'by_name': (403, b'')})
        self.assertEqual(in_words(self.login(PASSWORD_NAME, PASSWORD), 'rejected'), '')
        self.assertSignedOut()

    def test_no_address_and_a_plain_http_address(self):
        self.assertEqual(in_words(self.login(PASSWORD_NAME, PASSWORD), 'address'), '')
        online.save_connection('jellyfin', {'endpoint': 'http://jellyfin.invalid'})
        self.assertEqual(in_words(self.login(PASSWORD_NAME, PASSWORD), 'https'), '')
        self.assertSignedOut()

    def test_network_errors_and_malformed_answers(self):
        online.save_connection('jellyfin', {'endpoint': closed_port()})
        self.assertEqual(in_words(self.login(PASSWORD_NAME, PASSWORD), 'network'), '')
        for body in (b'<html>', {'User': {'Id': USER_ID}}, {'AccessToken': TOKEN}, [1]):
            with self.subTest(repr(body)):
                wipe()
                self.fake(faults={'by_name': (200, body)})
                self.assertEqual(in_words(self.login(PASSWORD_NAME, PASSWORD)), '')
                self.assertSignedOut()


# ------------------------------------------------------------------------------------------------ criterion 5

class Secrets(Case):
    def test_the_secret_and_the_token_reach_no_log_and_no_file_but_the_token_file(self):
        self.product()
        fake = self.fake(approve_after=2)
        with Captured() as captured:
            outcome = self.quick()
            if outcome.error is None:
                online.test_connection('jellyfin')
        self.assertIsNone(outcome.error)
        self.assertTrue(fake.secrets, 'premise: a secret was issued')
        for needle in canaries(fake):
            self.assertNotIn(needle, captured.text, 'a secret was logged or printed')
            self.assertNotIn(needle, ' '.join(outcome.codes))
        self.assertEqual(leaks(_home.name, canaries(fake), skip=[saved()['token_file']]), [])
        self.assertEqual(leaks(_home.name, [SECRET_MARK]), [], 'the secret is kept nowhere')

    def test_a_failed_flow_logs_no_secret_either(self):
        self.product()
        fake = self.fake(approve_after=1, faults={'quick_auth': (500, b'')})
        with Captured() as captured:
            outcome = self.quick(wait=3.)
        self.assertIsNotNone(outcome.error)
        for needle in canaries(fake):
            self.assertNotIn(needle, captured.text)
            self.assertNotIn(needle, outcome.error)
        self.assertEqual(leaks(_home.name, canaries(fake)), [])

    def test_every_request_carries_the_mediabrowser_authorization_header(self):
        self.product()
        fake = self.fake(approve_after=2)
        outcome = self.quick()
        self.assertIsNone(outcome.error)
        online.test_connection('jellyfin')
        self.assertIn('/Users/Me', fake.paths(), 'premise: the check ran')
        self.assertEqual(wire_faults(fake.log), [])

    def test_the_secret_goes_only_to_the_saved_server(self):
        self.product()
        fake = self.fake(approve_after=1, faults={'enabled': (302, b'')})
        # A redirecting or odd answer to the optional "is it on" question must not send the flow elsewhere.
        outcome = self.quick(wait=3.)
        if outcome.error is None:
            self.assertEqual(token_faults(), [])
        else:
            self.assertEqual(in_words(outcome.error), '')
            self.assertSignedOut()
        self.assertEqual(wire_faults(fake.log), [])


# ------------------------------------------------------------------------------------------------ criterion 6

class PasswordStillWorks(Case):
    def test_an_account_with_a_password_signs_in_and_reads_its_library(self):
        fake = self.fake()
        online.jellyfin_login(PASSWORD_NAME, PASSWORD)
        self.assertEqual((saved()['user_id'], saved()['username']), (USER_ID, PASSWORD_NAME))
        self.assertEqual(token_faults(), [])
        self.assertEqual(online.test_connection('jellyfin')['state'], 'working')
        self.assertEqual(wire_faults(fake.log), [])
        self.assertEqual(leaks(_home.name, [PASSWORD]), [], 'the password is kept nowhere')

    def test_password_sign_in_does_not_send_a_stale_token(self):
        self.fake()
        online.save_token('jellyfin', STALE_TOKEN)
        online.jellyfin_login(PASSWORD_NAME, PASSWORD)
        self.assertEqual(token_faults(), [])


# ------------------------------------------------------------------------------------------------ criterion 8

class Addresses(Case):
    def save(self, service, typed):
        """(the saved address, None) or (None, the refusal)."""
        try:
            online.save_connection(service, {'endpoint': typed})
        except online.ConnectionError as refused:
            return None, str(refused)
        return online.config()[service]['endpoint'], None

    def check(self, service):
        try:
            online.test_connection(service)
        except online.ConnectionError as refused:
            return str(refused)
        return None

    def test_an_address_without_a_scheme_is_saved_as_https_on_every_connection(self):
        for service in ADDRESSED:
            for typed, expected in BARE.items():
                with self.subTest(service=service, typed=typed):
                    wipe()
                    self.assertEqual(self.save(service, typed), (expected, None),
                                     NOT_YET + 'a bare host or host:port is accepted as https://')
                    raw = json.loads((state_folders()[0] / 'connections.json').read_text())
                    self.assertEqual(raw[service]['endpoint'], expected, 'and that is what connections.json holds')

    def test_a_typed_scheme_is_kept_and_http_is_never_guessed(self):
        for service in ADDRESSED:
            for typed in KEPT:
                with self.subTest(service=service, typed=typed):
                    self.assertEqual(self.save(service, typed), (typed, None))
        for typed, expected in BARE.items():
            self.assertTrue(expected.startswith('https://'), 'oracle: no bare address is expected as http')

    def test_an_invalid_address_is_refused_with_what_is_wrong_with_it(self):
        for service in ('home_assistant', 'jellyfin', 'presenter_voice'):
            for typed, (mentions, has_details) in INVALID.items():
                with self.subTest(service=service, typed=typed):
                    wipe()
                    online.save_connection(service, {'endpoint': 'https://kept.example.org'})
                    saved_as, error = self.save(service, typed)
                    self.assertIsNone(saved_as, 'refused')
                    self.assertEqual(in_words(error), '')
                    self.assertRegex(error, mentions, NOT_YET + 'the message says what is wrong with this address')
                    if not has_details:
                        self.assertNotRegex(error, MISLEADING, NOT_YET + 'the message blames something the address does not have')
                    self.assertEqual(online.config()[service]['endpoint'], 'https://kept.example.org', 'the saved address is untouched')

    def test_a_schemeless_address_that_cannot_be_reached_suggests_http(self):
        plain = FakeHomeAssistant()   # answers HTTP only, as a server without HTTPS does
        self.fakes.append(plain)
        for name, address in (('a server that speaks only HTTP', '127.0.0.1:%d' % plain.port),
                              ('nothing listening', closed_port().split('//')[1])):
            for service in ('home_assistant', 'music_assistant', 'jellyfin'):
                with self.subTest(service=service, server=name):
                    wipe()
                    saved_as, error = self.save(service, address)
                    self.assertEqual((saved_as, error), ('https://' + address, None),
                                     NOT_YET + 'a bare host:port is accepted as https://')
                    online.save_token(service, HA_TOKEN)
                    if service == 'jellyfin':
                        with self.assertRaises(online.ConnectionError) as raised:
                            online.jellyfin_login(PASSWORD_NAME, PASSWORD)
                        message = str(raised.exception)
                    else:
                        message = self.check(service)
                    self.assertEqual(in_words(message, 'try_http'), '',
                                     NOT_YET + 'the error suggests typing http:// for a server without HTTPS')
                    self.assertEqual(online.config()[service]['endpoint'], 'https://' + address, 'http is suggested, never switched to')

    def test_quick_connect_on_a_schemeless_unreachable_address_suggests_http(self):
        self.product()
        address = closed_port().split('//')[1]
        online.save_connection('jellyfin', {'endpoint': address})
        outcome = self.quick(wait=3., poll=.05)
        self.assertEqual(in_words(outcome.error, 'try_http'), '')
        self.assertSignedOut()

    def test_a_home_assistant_with_a_typed_http_address_is_checked(self):
        fake = FakeHomeAssistant()
        self.fakes.append(fake)
        self.assertEqual(self.save('home_assistant', fake.url), (fake.url, None))
        online.save_token('home_assistant', HA_TOKEN)
        self.assertIsNone(self.check('home_assistant'))
        self.assertEqual([entry['path'] for entry in fake.log], ['/api/states'])
        fake.status = 401
        self.assertEqual(in_words(self.check('home_assistant'), 'access'), '')


# ------------------------------------------------------------------------------------------------ criterion 7

class Documented(unittest.TestCase):
    def test_readme_tells_sso_accounts_to_use_quick_connect(self):
        text = (ROOT / 'README.md').read_text()
        parts = re.split(r'(?m)^## ([^\n]+)\n', text)
        sections = dict(zip(parts[1::2], parts[2::2]))
        counted = [sections.get('Optional providers', ''), sections.get('FAQ', '')]
        self.assertTrue(any(re.search(r'Quick Connect', s) and re.search(r'(?i)\bSSO\b|single sign-on', s) for s in counted),
                        NOT_YET + 'README "Optional providers" or "FAQ" mentions Quick Connect for SSO accounts')

    def test_changelog(self):
        text = (ROOT / 'CHANGELOG.md').read_text()
        parts = re.split(r'(?m)^## \[([^\]]+)\][^\n]*\n', text)
        order, sections = parts[1::2], dict(zip(parts[1::2], parts[2::2]))

        def ships_it(name):   # [Unreleased], or any release after 2.14.0 (the last one without it)
            m = re.match(r'(\d+)\.(\d+)\.(\d+)$', name)
            return name == 'Unreleased' or bool(m) and tuple(map(int, m.groups())) > (2, 14, 0)
        counted = [sections[name] for name in order if ships_it(name)]
        self.assertTrue(any(re.search(r'Quick Connect', s) and re.search(r'(?i)\bSSO\b|single sign-on', s) for s in counted),
                        NOT_YET + 'CHANGELOG [Unreleased] or a release after 2.14.0 mentions Quick Connect for SSO accounts')

    def test_the_plan_travels_with_the_oracles(self):
        self.assertTrue(PLAN.is_file())
        self.assertEqual(len(re.findall(r'(?m)^\d\. \*\*', PLAN.read_text())), 9, 'nine numbered criteria')


if __name__ == '__main__':
    unittest.main()
