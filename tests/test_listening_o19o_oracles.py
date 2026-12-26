"""Independent acceptance oracles for O19O (the public MCP route for claude.ai and ChatGPT).

Owned by the O19O acceptance author, written from docs/plans/listening-room-public-mcp.md (criteria 2-16) and the
shipped O18M service, without an implementation. Two kinds of test live here:

* ORACLE self-tests: the fake authorization server (RFC 7662 introspection, its recorder and its failure modes) and
  the challenge reader. Each has a negative control. They pass before the feature exists.
* PRODUCT checks: the real `src/mcp_service.py serve` with both listeners on 127.0.0.1 (`--listen` for the LAN,
  `--public-listen` with `--public-config` for the public route), the real `token` and `identity` commands, the fake
  authorization server, O18M's fake Jellyfin and fake desktops. These FAIL (cleanly: the service exits on the
  unknown option and the message says so) until the implementation exists.

Everything runs on loopback (tests/netguard.py). The tunnel, the WAF, DNS, Authentik itself and the real claude.ai
and ChatGPT connectors are the deployed probe's (docs/plans/listening-room-public-mcp-probe.md), run only after
the operator confirms the exposure.

The fake authorization server is a worst case on purpose: it answers `active: true` for any token it issued,
whichever client asks. So issuer, audience, expiry and subject are the service's own checks, not the server's.

Author-set numbers (the plan states each; the oracles pin them):
  FAILED_PER_MINUTE 10     default failed-token budget per client address
  INTROSPECT_S 10 (+5)     a hanging authorization server is given up on within 10 s (+5 s scheduling)
  STARTUP_REFUSAL_S 10     an unsafe configuration is refused within 10 s of start
  (revision 2026-12-07)    introspection calls that end in a refusal, for one client address in one minute, number at
                           most `failed_auth_per_minute`, whatever the reason for the refusal

Revision 2026-12-07 (source: the independent security review of feat/o19o at caaff78; the plan's Revisions log has
the findings): `Forwarded.test_introspection_is_not_amplified`, `Audience.test_client_secret_with_reserved_characters`
and `Nothing.test_answers_that_are_not_a_live_access_token`. The fake authorization server now reads HTTP Basic
client credentials as RFC 6749 section 2.3.1 says (form-urlencoded inside the header) and can answer raw JSON.

Revision 2026-12-07b (source: the follow-up security review; Authentik introspects refresh tokens and sets no
`token_type`): `Nothing.test_bearer_shape_is_checked_before_introspection` and
`Forwarded.test_a_refusal_without_an_introspection_call_draws_on_no_budget`. Like Authentik, the fake now issues
JWT-shaped tokens and sets no `token_type`; a token type other than Bearer, `access_token` included, is refused.

Revision 2026-12-26 (hardening): `list_history` and `list_taste` are withheld from the public listener, and a token
accepted recently is still introspected while its address is over the failed budget.
"""
import base64
import http.server
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.error
import urllib.parse
import urllib.request

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parent
sys.path.insert(0, str(TESTS))
import test_listening_o18m_oracles as lan   # noqa: E402  (helpers and fakes only; that suite does not run here)

SERVICE = lan.SERVICE
PLAN = ROOT / 'docs/plans/listening-room-public-mcp.md'
GRANTS = lan.GRANTS
PUBLIC_GRANTS = ('read', 'compose', 'perform')        # configure is never offered on the public route
GRANT_META = lan.GRANT_META
WELL_KNOWN = '/.well-known/oauth-protected-resource'
PUBLIC_ORIGIN = 'https://listen.example.test'
INTROSPECT_PATH = '/application/o/introspect/'
FAILED_PER_MINUTE = 10
INTROSPECT_S = 10
STARTUP_REFUSAL_S = 10
GENEROUS = {'failed_auth_per_minute': 100000, 'requests_per_minute': 100000, 'anonymous_per_minute': 100000}
DROP = object()
WITHHELD = ('list_history', 'list_taste')            # never public: what a desktop's listener played and likes
STATION_CANARY = 'Canary Station O19O'
SECRET_ALPHA, SECRET_BETA = 'client-secret-canary-alpha-7c1e', 'client-secret-canary-beta-9d42'
ENV_ALPHA, ENV_BETA, ENV_UNSET = 'LISTENING_O19O_SECRET_ALPHA', 'LISTENING_O19O_SECRET_BETA', 'LISTENING_O19O_SECRET_UNSET'
INITIALIZE = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
    'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 'o19o-oracle', 'version': '1'}}}


def missing(path):
    return 'O19O is not implemented yet: %s does not exist' % path


def challenge(headers):
    """The parameters of a `WWW-Authenticate: Bearer ...` header as a dict; None when it is not a Bearer challenge."""
    value = headers.get('www-authenticate') or ''
    if not value.lower().startswith('bearer'):
        return None
    return dict(re.findall(r'([A-Za-z_]+)="([^"]*)"', value))


def jwt_shaped(label=None):
    """A bearer of a JWT's shape (three base64url segments). It is not a real JWT: the service never verifies one,
    it only asks the authorization server. With a label it is a fixed token that server never issued."""
    if label is None:
        return 'eyJ%s.%s.%s' % (secrets.token_urlsafe(9), secrets.token_urlsafe(24), secrets.token_urlsafe(32))
    return 'eyJub3QiOiJpc3N1ZWQifQ.%s.c2lnbmF0dXJl' % re.sub(r'[^A-Za-z0-9_-]', '-', label)


def metadata_path(resource_url):
    """RFC 9728 section 3.1: the well-known segment goes between the host and the resource's path."""
    return WELL_KNOWN + urllib.parse.urlsplit(resource_url).path


# ------------------------------------------------------------------------------------------------- the fake authorization server

class FakeAuthorizationServer:
    """RFC 7662 introspection on loopback, shaped like Authentik's (`/application/o/introspect/`, an issuer per
    provider). It records every call. It deliberately does NOT check that a token belongs to the asking client."""

    def __init__(self, clients):
        owner = self
        self.clients, self.tokens, self.calls, self.mode = dict(clients), {}, [], 'ok'
        self.release = threading.Event()

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def answer(self, status, body, content_type='application/json'):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(data)))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(data)
                self.close_connection = True

            def do_GET(self):
                owner.calls.append({'method': 'GET', 'path': self.path, 'token': None, 'client_id': None,
                                    'authenticated': False})
                self.answer(405, {'error': 'invalid_request'})

            def do_POST(self):
                try:
                    length = int(self.headers.get('Content-Length') or 0)
                except ValueError:
                    length = 0
                form = urllib.parse.parse_qs(self.rfile.read(length).decode('utf-8', 'replace'))
                path, _, query = self.path.partition('?')
                client_id = secret = via = None
                basic = self.headers.get('Authorization') or ''
                if basic.lower().startswith('basic '):
                    try:
                        # RFC 6749 section 2.3.1: each part is form-urlencoded before it is joined and encoded.
                        # Read as Authentik reads it, with percent-decoding only: a '+' stays a '+'. So a space must
                        # travel as %20, the one encoding that this reading and a strict form decoder both accept.
                        client_id, _, secret = base64.b64decode(basic[6:]).decode().partition(':')
                        client_id, secret = urllib.parse.unquote(client_id), urllib.parse.unquote(secret)
                        via = 'basic'
                    except ValueError:
                        pass
                elif 'client_id' in form:
                    client_id, secret, via = form['client_id'][0], (form.get('client_secret') or [''])[0], 'post'
                authenticated = client_id in owner.clients and owner.clients[client_id] == secret
                token = (form.get('token') or [None])[0]
                owner.calls.append({'method': 'POST', 'path': path, 'query': query, 'token': token, 'via': via,
                                    'client_id': client_id, 'authenticated': authenticated,
                                    'content_type': self.headers.get('Content-Type') or ''})
                if owner.mode == 'hang':
                    owner.release.wait(60)
                    self.close_connection = True
                    return
                if owner.mode == 'garbage':
                    return self.answer(200, b'<html>not json</html>', 'text/html')
                if owner.mode == 'error':
                    return self.answer(500, {'error': 'server_error'})
                if path != INTROSPECT_PATH:
                    return self.answer(404, {'error': 'not_found'})
                if not authenticated:
                    return self.answer(401, {'error': 'invalid_client'})
                self.answer(200, owner.tokens.get(token, {'active': False}))

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.url = 'http://127.0.0.1:%d' % self.port
        self.introspection = self.url + INTROSPECT_PATH
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def issuer(self, slug):
        return '%s/application/o/%s/' % (self.url, slug)

    def issue(self, issuer, audience, subject, **changes):
        """A fresh opaque access token whose introspection answer is these claims (DROP removes one)."""
        token = changes.pop('token', None) or jwt_shaped()
        claims = {'active': True, 'iss': issuer, 'aud': audience, 'sub': subject, 'client_id': 'client-of-' + subject,
                  'exp': int(time.time()) + 3600, 'iat': int(time.time()), 'scope': 'openid'}
        claims.update(changes)
        self.tokens[token] = {key: value for key, value in claims.items() if value is not DROP}
        return token

    def issue_raw(self, body):
        """A fresh token whose introspection answer is exactly these bytes (for what a JSON library would hide)."""
        token = jwt_shaped()
        self.tokens[token] = body if isinstance(body, bytes) else body.encode()
        return token

    def revoke(self, token):
        self.tokens[token] = {'active': False}

    def introspections(self, token=None):
        return [call for call in self.calls if call['method'] == 'POST' and (token is None or call['token'] == token)]

    def stop(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


# ------------------------------------------------------------------------------------------------- requests

def send(port, path, payload=None, token=None, authorization=None, forwarded='198.51.100.10', extra=None, raw=None,
         method='POST', timeout=20):
    headers = {'Accept': 'application/json, text/event-stream', 'MCP-Protocol-Version': '2025-06-18'}
    if method == 'POST':
        headers['Content-Type'] = 'application/json'
    if authorization is not None:
        headers['Authorization'] = authorization
    elif token is not None:
        headers['Authorization'] = 'Bearer ' + token
    if forwarded is not None:
        headers['X-Forwarded-For'] = forwarded
    headers.update(extra or {})
    body = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else None)
    status, response_headers, data = lan.http_request(port, method, path, body, headers, timeout=timeout)
    return status, response_headers, lan.parse_body(response_headers, data), data


class Remote:
    """One connector (claude.ai or ChatGPT) as the service sees it: a resource path, an access token and the
    address the tunnel reports."""

    def __init__(self, port, path, token, forwarded='198.51.100.10'):
        self.port, self.path, self.token, self.forwarded, self.counter = port, path, token, forwarded, 100

    def rpc(self, method, params=None):
        self.counter += 1
        payload = {'jsonrpc': '2.0', 'id': self.counter, 'method': method}
        if params is not None:
            payload['params'] = params
        status, _, body, _ = send(self.port, self.path, payload, self.token, forwarded=self.forwarded)
        return status, body

    def call(self, name, arguments=None):
        return self.rpc('tools/call', {'name': name, 'arguments': arguments or {}})

    def tools(self):
        status, body = self.rpc('tools/list')
        if status != 200 or not isinstance(body, dict) or 'result' not in body:
            raise AssertionError('tools/list with a valid access token failed: HTTP %s %r' % (status, body))
        return body['result'].get('tools', [])


class Deployment:
    """The running service with both listeners, and the commands around it."""

    def __init__(self, service, public_port, resources):
        self.service, self.lan, self.public, self.resources = service, service.port, public_port, resources

    def path(self, name):
        return urllib.parse.urlsplit(self.resources[name]['resource']).path

    def identity(self, action, *args, check=True):
        result = subprocess.run([sys.executable, str(SERVICE), 'identity', action, *args[:1], '--state',
                                 str(self.service.state), *args[1:]], capture_output=True, text=True, timeout=30,
                                env=self.service.environment)
        if check and result.returncode != 0:
            raise AssertionError('mcp_service.py identity %s %s failed: %s' % (action, ' '.join(args), result.stderr[-2000:]))
        return result

    def enrol(self, name, resource, subject, grants=(), targets=()):
        extra = ['--resource', resource, '--subject', subject, '--grants', ','.join(grants)]
        for target in targets:
            extra += ['--target', target]
        return self.identity('add', name, *extra)


class PublicCase(unittest.TestCase):
    def setUp(self):
        if not SERVICE.is_file():
            self.fail(missing(SERVICE))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.jellyfin = lan.FakeJellyfin()
        self.addCleanup(self.jellyfin.stop)
        self.server = FakeAuthorizationServer({'client-alpha': SECRET_ALPHA, 'client-beta': SECRET_BETA})
        self.addCleanup(self.server.stop)
        # The service reads each client secret from the environment variable its configuration names.
        patch = unittest.mock.patch.dict(os.environ, {ENV_ALPHA: SECRET_ALPHA, ENV_BETA: SECRET_BETA})
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop(ENV_UNSET, None)

    def resources(self):
        """alpha: Authentik-style (the audience is the client id), no `grants` key, so the default ceiling applies.
        beta: an RFC 8707 audience (the resource URL) and the widest ceiling the public route allows."""
        return {
            'alpha': {'name': 'alpha', 'resource': PUBLIC_ORIGIN + '/alpha/mcp', 'issuer': self.server.issuer('alpha'),
                      'introspection_endpoint': self.server.introspection, 'client_id': 'client-alpha',
                      'client_secret_env': ENV_ALPHA},
            'beta': {'name': 'beta', 'resource': PUBLIC_ORIGIN + '/beta/mcp', 'issuer': self.server.issuer('beta'),
                     'introspection_endpoint': self.server.introspection, 'client_id': 'client-beta',
                     'client_secret_env': ENV_BETA,
                     'audience': PUBLIC_ORIGIN + '/beta/mcp', 'scopes': ['openid'],
                     'grants': list(PUBLIC_GRANTS)},
        }

    def write_config(self, resources, limits=GENEROUS, name='public.json'):
        config = {'resources': list(resources.values())}
        if limits is not None:
            config['limits'] = limits
        path = self.dir / name
        path.write_text(json.dumps(config))
        return path

    def start(self, limits=GENEROUS, args=('--trusted-proxy', '127.0.0.1/32'), resources=None):
        resources = resources or self.resources()
        public_port = lan.free_port()
        service = lan.RunningService(self.dir, [*args, '--public-listen', '127.0.0.1:%d' % public_port,
                                                '--public-config', str(self.write_config(resources, limits))],
                                     jellyfin=self.jellyfin.url)
        self.addCleanup(service.stop)

        def listening():
            try:
                with socket.create_connection(('127.0.0.1', public_port), timeout=.2):
                    return True
            except OSError:
                return service.process.poll() is not None
        lan.wait_until(listening, lan.STARTUP_S)
        if service.process.poll() is not None:
            self.fail('mcp_service.py serve exited (%s): %s' % (service.process.returncode, service.output()[-2000:]))
        return Deployment(service, public_port, resources)

    def token(self, deployment, resource, subject, **changes):
        item = deployment.resources[resource]
        return self.server.issue(item['issuer'], item.get('audience', item['client_id']), subject, **changes)

    def member(self, deployment, resource, subject='subject-full', grants=PUBLIC_GRANTS, targets=('desktop:alpha',),
               forwarded='198.51.100.10'):
        """An enrolled identity with a valid access token for `resource`."""
        deployment.enrol('%s-%s' % (resource, subject), resource, subject, grants, targets)
        token = self.token(deployment, resource, subject)
        return Remote(deployment.public, deployment.path(resource), token, forwarded), token

    def lan_client(self, deployment, name='lan-full', grants=GRANTS, targets=('desktop:alpha',)):
        token = deployment.service.token(name, grants, targets)
        return lan.McpClient(deployment.lan, token), token

    def seed_station(self, client):
        status, body = client.call('create_station', {'name': STATION_CANARY, 'sources': [
            {'source_id': 'library', 'reference': lan.station_definition()['sources'][0]['reference']}]})
        self.assertTrue(lan.succeeded(status, body), 'fixture: the LAN token creates a station: %r' % body)
        return lan.tool_value(body)['id']

    def view(self, client):
        view = {}
        for tool in ('list_stations', 'list_rooms'):
            status, body = client.call(tool, {})
            self.assertTrue(lan.succeeded(status, body), '%s over the LAN: %r' % (tool, body))
            view[tool] = lan.tool_value(body)
        return json.dumps(view, sort_keys=True)

    def assert_nothing(self, raw, catalogue, label):
        text = raw.decode('utf-8', 'replace') if isinstance(raw, bytes) else json.dumps(raw)
        for word in [STATION_CANARY, lan.LIBRARY_NAME, 'Fixture room', lan.JELLYFIN_SECRET, SECRET_ALPHA, SECRET_BETA] \
                + [name for name in catalogue if '_' in name]:
            self.assertNotIn(word, text, '%s: the refusal reveals %r' % (label, word))


# ------------------------------------------------------------------------------------------------- oracle self-tests

class AuthorizationServerOracle(unittest.TestCase):
    """The fake answers as RFC 7662 says, records what it was asked, and its failure modes are real."""

    def setUp(self):
        self.server = FakeAuthorizationServer({'client-alpha': SECRET_ALPHA})
        self.addCleanup(self.server.stop)

    def ask(self, token, client='client-alpha', secret=SECRET_ALPHA, timeout=5):
        basic = base64.b64encode(('%s:%s' % (client, secret)).encode()).decode()
        request = urllib.request.Request(self.server.introspection, urllib.parse.urlencode({'token': token}).encode(),
                                         {'Authorization': 'Basic ' + basic,
                                          'Content-Type': 'application/x-www-form-urlencoded'})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, error.read()

    def test_issued_unknown_revoked_and_recorded(self):
        token = self.server.issue(self.server.issuer('alpha'), 'client-alpha', 'someone', scope=DROP)
        status, raw = self.ask(token)
        claims = json.loads(raw)
        self.assertEqual((status, claims['active'], claims['aud'], claims['sub']), (200, True, 'client-alpha', 'someone'))
        self.assertEqual(claims['iss'], self.server.issuer('alpha'))
        self.assertNotIn('scope', claims, 'DROP removes a claim')
        self.assertEqual(json.loads(self.ask('never-issued')[1]), {'active': False})
        self.server.revoke(token)
        self.assertEqual(json.loads(self.ask(token)[1]), {'active': False})
        calls = self.server.introspections(token)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0]['authenticated'] and calls[0]['via'] == 'basic' and calls[0]['query'] == '')

    def test_wrong_client_secret_is_refused_and_recorded(self):
        token = self.server.issue(self.server.issuer('alpha'), 'client-alpha', 'someone')
        self.assertEqual(self.ask(token, secret='wrong')[0], 401)
        self.assertFalse(self.server.introspections(token)[0]['authenticated'])

    def test_basic_credentials_are_read_as_rfc6749_says_and_raw_answers_are_sent_as_given(self):
        secret = 'p+l%2Bus:co lon'
        self.server.clients['client-alpha'] = secret
        token = self.server.issue_raw('{"active": false, "active": true, "exp": 1e999}')
        encoded = urllib.parse.quote(secret, safe='')
        self.assertNotEqual(encoded, secret)
        status, raw = self.ask(token, secret=encoded)
        self.assertEqual((status, raw), (200, b'{"active": false, "active": true, "exp": 1e999}'))
        self.assertTrue(self.server.introspections(token)[-1]['authenticated'])
        self.assertEqual(self.ask(token, secret=secret)[0], 401, 'negative control: the secret sent raw is another secret')
        self.assertEqual(self.ask(token, secret=urllib.parse.quote_plus(secret))[0], 401,
                         'negative control: a space sent as + is read as a +')
        request = urllib.request.Request(self.server.introspection, urllib.parse.urlencode({
            'token': token, 'client_id': 'client-alpha', 'client_secret': secret}).encode(),
            {'Content-Type': 'application/x-www-form-urlencoded'})
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 200, 'the same secret in the form body')
        self.assertEqual(self.server.introspections(token)[-1]['via'], 'post')

    def test_failure_modes(self):
        token = self.server.issue(self.server.issuer('alpha'), 'client-alpha', 'someone')
        self.server.mode = 'garbage'
        self.assertRaises(ValueError, json.loads, self.ask(token)[1])
        self.server.mode = 'error'
        self.assertEqual(self.ask(token)[0], 500)
        self.server.mode = 'hang'
        started = time.monotonic()
        self.assertRaises(OSError, self.ask, token, timeout=1)
        self.assertGreaterEqual(time.monotonic() - started, .9, 'a hanging server does not answer')
        self.server.release.set()


class ChallengeOracle(unittest.TestCase):
    def test_reads_bearer_parameters_only(self):
        value = 'Bearer error="invalid_token", resource_metadata="https://h.example.test/.well-known/x/mcp", scope="a b"'
        self.assertEqual(challenge({'www-authenticate': value}), {
            'error': 'invalid_token', 'resource_metadata': 'https://h.example.test/.well-known/x/mcp', 'scope': 'a b'})
        self.assertEqual(challenge({'www-authenticate': 'Bearer realm="listening-room"'}), {'realm': 'listening-room'})
        self.assertIsNone(challenge({'www-authenticate': 'Basic realm="x"'}))
        self.assertIsNone(challenge({}))

    def test_metadata_path_inserts_the_well_known_segment(self):
        self.assertEqual(metadata_path('https://h.example.test/alpha/mcp'), WELL_KNOWN + '/alpha/mcp')


class PlanOracle(unittest.TestCase):
    def test_plan_states_the_contract(self):
        if not PLAN.is_file():
            self.fail(missing(PLAN))
        text = PLAN.read_text()
        for word in ('--public-listen', '--public-config', 'oauth-protected-resource', 'introspection', 'audience',
                     'identity add', 'X-Forwarded-For', 'Operator confirmation', 'Rollback', 'Revisions'):
            self.assertIn(word, text, 'the plan states ' + word)


# ------------------------------------------------------------------------------------------------- product: discovery

class Discovery(PublicCase):
    """Criteria 3 and 4: protected resource metadata, the challenge that points at it, and nothing else served."""

    def test_protected_resource_metadata(self):
        deployment = self.start()
        for name, item in deployment.resources.items():
            path = metadata_path(item['resource'])
            for host in (None, 'evil.example.test', '127.0.0.1:%d' % deployment.lan):
                status, headers, body, raw = send(deployment.public, path, method='GET',
                                                  extra={'Host': host} if host else None)
                self.assertEqual(status, 200, '%s metadata without a token (Host %s): %r' % (name, host, raw[:200]))
                self.assertIn('application/json', headers.get('content-type', ''))
                self.assertIsInstance(body, dict)
                self.assertEqual(body.get('resource'), item['resource'], 'the resource is the configured URL, never the Host header')
                self.assertEqual(body.get('authorization_servers'), [item['issuer']], 'exactly one issuer: claude.ai uses only the first')
                self.assertEqual(body.get('bearer_methods_supported'), ['header'])
                self.assertEqual(body.get('scopes_supported'), item.get('scopes'), 'scopes_supported is the configured list, or absent')
                self.assertNotIn('evil.example.test', raw.decode('utf-8', 'replace'))
            self.assertNotEqual(send(deployment.lan, path, method='GET', forwarded=None)[0], 200,
                                'the LAN listener serves no public metadata')
        self.assertEqual(send(deployment.public, WELL_KNOWN, method='GET')[0], 404,
                         'with several resources there is no metadata at the root')
        self.assertEqual(send(deployment.public, WELL_KNOWN + '/gamma/mcp', method='GET')[0], 404)

    def test_challenge_points_at_the_metadata(self):
        deployment = self.start()
        for name, item in deployment.resources.items():
            expected = PUBLIC_ORIGIN + metadata_path(item['resource'])
            for host in (None, 'evil.example.test'):
                extra = {'Host': host} if host else None
                status, headers, _, _ = send(deployment.public, deployment.path(name), INITIALIZE, extra=extra)
                self.assertEqual(status, 401)
                params = challenge(headers)
                self.assertIsNotNone(params, 'a 401 carries WWW-Authenticate: Bearer: %r' % headers.get('www-authenticate'))
                self.assertEqual(params.get('resource_metadata'), expected, 'the pointer comes from the configuration, not the Host header')
                self.assertNotIn('error', params, 'no token was sent, so there is no error attribute (RFC 6750 3.1)')
                status, headers, _, _ = send(deployment.public, deployment.path(name), INITIALIZE, token=jwt_shaped('unknown'), extra=extra)
                self.assertEqual(status, 401)
                params = challenge(headers) or {}
                self.assertEqual(params.get('resource_metadata'), expected)
                self.assertEqual(params.get('error'), 'invalid_token')

    def test_nothing_else_is_served_on_the_public_listener(self):
        deployment = self.start()
        _, lan_token = self.lan_client(deployment)
        desktop_token = deployment.service.token('alpha-desktop', desktop='alpha')
        _, access = self.member(deployment, 'beta')
        paths = ('/', '/mcp', '/healthz', '/desktop/link', '/desktop/play?station=svc-station-0000000000000000',
                 '/.well-known/oauth-authorization-server', '/.well-known/openid-configuration', '/register', '/token',
                 '/authorize', '/alpha', '/alpha/mcp/', '/beta/mcp/extra', '/ALPHA/MCP')
        for path in paths:
            for credential in (None, lan_token, desktop_token, access):
                for method in ('GET', 'POST'):
                    status, _, _, raw = send(deployment.public, path, INITIALIZE if method == 'POST' else None,
                                             token=credential, method=method)
                    self.assertEqual(status, 404, '%s %s on the public listener (credential %s): %r' % (
                        method, path, 'none' if credential is None else credential[:6], raw[:200]))
        desktop = lan.FakeDesktop(deployment.public, desktop_token)
        self.addCleanup(desktop.close)
        self.assertNotEqual(desktop.status, 101, 'the public listener accepts no desktop link')
        status, _, _, _ = send(deployment.public, deployment.path('beta'), token=access, method='GET')
        self.assertEqual(status, 405, 'GET on a resource with a valid token: no event stream')


# ------------------------------------------------------------------------------------------------- product: nothing without a valid token

class Nothing(PublicCase):
    """Criteria 5, 6 and 8: without a valid access token for an enrolled identity, a public request gets nothing."""

    def test_without_a_valid_access_token_nothing(self):
        deployment = self.start()
        client, _ = self.lan_client(deployment)
        self.seed_station(client)
        catalogue = [tool['name'] for tool in client.tools()]
        remote, good = self.member(deployment, 'beta')
        status, body = remote.call('list_stations')
        self.assertTrue(lan.succeeded(status, body), 'positive control: an enrolled identity with a valid token reads: %r' % body)
        self.assertIn(STATION_CANARY, json.dumps(body))
        deployment.enrol('beta-ghost', 'beta', 'subject-ghost', PUBLIC_GRANTS)
        before = self.view(client)
        bad = {
            'never issued': self.server.issue(self.server.issuer('beta'), 'x', 'x')[:-4] + 'zzzz',
            'inactive': self.token(deployment, 'beta', 'subject-full', active=False),
            'active as a string': self.token(deployment, 'beta', 'subject-full', active='true'),
            'active as 1': self.token(deployment, 'beta', 'subject-full', active=1),
            'active missing': self.token(deployment, 'beta', 'subject-full', active=DROP),
            'expired': self.token(deployment, 'beta', 'subject-full', exp=int(time.time()) - 5),
            'no expiry': self.token(deployment, 'beta', 'subject-full', exp=DROP),
            'expiry as text': self.token(deployment, 'beta', 'subject-full', exp='never'),
            'no subject': self.token(deployment, 'beta', 'subject-full', sub=DROP),
            'empty subject': self.token(deployment, 'beta', 'subject-full', sub=''),
            'subject as a list': self.token(deployment, 'beta', 'subject-full', sub=['subject-full']),
            'no issuer': self.token(deployment, 'beta', 'subject-full', iss=DROP),
        }
        credentials = {'no header': None, 'Basic': 'Basic ' + base64.b64encode(b'subject-full:x').decode(),
                       'empty Bearer': 'Bearer ', 'two words': 'Bearer %s extra' % good, 'token scheme': 'Token ' + good}
        credentials.update({label: 'Bearer ' + token for label, token in bad.items()})
        create = {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'create_station', 'arguments': {
            'name': 'Must not exist', 'sources': [{'source_id': 'library', 'reference': lan.station_definition()['sources'][0]['reference']}]}}}
        requests = {'initialize': INITIALIZE, 'tools/list': {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
                    'list_stations': {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'list_stations', 'arguments': {}}},
                    'create_station': create}
        path = deployment.path('beta')
        for label, authorization in credentials.items():
            for name, payload in requests.items():
                status, headers, _, raw = send(deployment.public, path, payload, authorization=authorization)
                self.assertEqual(status, 401, '%s with %s: %r' % (name, label, raw[:200]))
                self.assertIsNotNone(challenge(headers), '%s with %s carries a Bearer challenge' % (name, label))
                self.assert_nothing(raw, catalogue, '%s with %s' % (name, label))
            for method in ('GET', 'DELETE'):
                status, _, _, raw = send(deployment.public, path, authorization=authorization, method=method)
                self.assertEqual(status, 401, '%s with %s' % (method, label))
                self.assert_nothing(raw, catalogue, '%s with %s' % (method, label))
            for junk in (b'{"jsonrpc":', b'[]', b'\xff\xfe', b''):
                status, _, _, raw = send(deployment.public, path, authorization=authorization, raw=junk)
                self.assertEqual(status, 401, 'authentication comes before parsing (%s, body %r)' % (label, junk))
        status, _, _, raw = send(deployment.public, path + '?access_token=' + good, create)
        self.assertEqual(status, 401, 'an access token in the query string is not a credential')
        status, _, _, raw = send(deployment.public, path, create, extra={'X-Access-Token': good, 'Cookie': 'access_token=' + good})
        self.assertEqual(status, 401, 'only the Authorization header carries the token')
        self.assertEqual(self.view(client), before, 'refused requests changed nothing')
        for call in self.server.calls:
            self.assertEqual(call['method'], 'POST', 'the token is never sent to the authorization server in a URL')
            self.assertEqual(call.get('query'), '')
            self.assertNotIn(good, call['path'])

    def test_answers_that_are_not_a_live_access_token(self):
        """Revision 2026-12-07 (criterion 5): a refresh token, an expiry that is no finite number, a doubled key and a
        token that is not valid yet are all refused."""
        deployment = self.start()
        client, _ = self.lan_client(deployment)
        self.seed_station(client)
        catalogue = [tool['name'] for tool in client.tools()]
        remote, good = self.member(deployment, 'beta')
        self.assertTrue(lan.succeeded(*remote.call('list_stations')), 'positive control')
        item, now = deployment.resources['beta'], int(time.time())

        def raw(template, **values):
            fields = {'iss': json.dumps(item['issuer']), 'aud': json.dumps(item['audience']), 'exp': str(now + 3600)}
            fields.update(values)
            return self.server.issue_raw(template % fields)

        whole = '{"active": true, "iss": %(iss)s, "aud": %(aud)s, "sub": "subject-full", "exp": %(exp)s, "token_type": "Bearer"}'
        bad = {
            'a refresh token': self.token(deployment, 'beta', 'subject-full', token_type='refresh_token'),
            'a refresh token, capitalised': self.token(deployment, 'beta', 'subject-full', token_type='Refresh_Token'),
            'a refresh token, as a URN': self.token(deployment, 'beta', 'subject-full',
                                                    token_type='urn:ietf:params:oauth:token-type:refresh_token'),
            'an id token': self.token(deployment, 'beta', 'subject-full', token_type='id_token'),
            'token type access_token': self.token(deployment, 'beta', 'subject-full', token_type='access_token'),
            'token type N_A': self.token(deployment, 'beta', 'subject-full', token_type='N_A'),
            'an empty token type': self.token(deployment, 'beta', 'subject-full', token_type=''),
            'a token type that is no text': self.token(deployment, 'beta', 'subject-full', token_type=['Bearer']),
            'expiry 1e999': raw(whole, exp='1e999'),
            'expiry Infinity': raw(whole, exp='Infinity'),
            'expiry NaN': raw(whole, exp='NaN'),
            'active twice, false then true': raw('{"active": false, ' + whole[1:]),
            'active twice, true then false': raw(whole[:-1] + ', "active": false}'),
            'audience twice, wrong then right': raw('{"aud": "other-app", ' + whole[1:]),
            'issuer twice, wrong then right': raw('{"iss": "https://evil.example.test/", ' + whole[1:]),
            'subject twice': raw('{"sub": "subject-other", ' + whole[1:]),
            'not valid yet': self.token(deployment, 'beta', 'subject-full', nbf=now + 600),
            'not-before that is no number': self.token(deployment, 'beta', 'subject-full', nbf='soon'),
        }
        before = self.view(client)
        create = {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'create_station', 'arguments': {
            'name': 'Must not exist', 'sources': [{'source_id': 'library', 'reference': lan.station_definition()['sources'][0]['reference']}]}}}
        for label, token in bad.items():
            for payload in (INITIALIZE, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}, create):
                status, _, _, body = send(deployment.public, deployment.path('beta'), payload, token=token)
                self.assertIn(status, (401, 503), '%s, %s: HTTP %s %r' % (label, payload['method'], status, body[:200]))
                self.assert_nothing(body, catalogue, label)
            self.assertTrue(self.server.introspections(token), 'fixture: %s reached the authorization server' % label)
        self.assertEqual(self.view(client), before, 'refused requests changed nothing')
        fine = {
            'no token type': self.token(deployment, 'beta', 'subject-full', token_type=DROP),
            'token type Bearer': self.token(deployment, 'beta', 'subject-full', token_type='Bearer'),
            'token type bearer in lower case': self.token(deployment, 'beta', 'subject-full', token_type='bearer'),
            'not-before in the past': self.token(deployment, 'beta', 'subject-full', nbf=now - 60),
            'a fractional expiry': self.token(deployment, 'beta', 'subject-full', exp=now + 3600.5),
            'the raw answer itself': raw(whole),
        }
        for label, token in fine.items():
            status, _, body, _ = send(deployment.public, deployment.path('beta'), INITIALIZE, token=token)
            self.assertEqual(status, 200, 'positive control, %s: %r' % (label, body))

    def test_bearer_shape_is_checked_before_introspection(self):
        """Revision 2026-12-07b (criterion 5): with `bearer_shape` jwt, the default, a bearer that is not three
        base64url segments is refused without a call to the authorization server, even when that server would call
        it active. Authentik's refresh tokens are such bearers. `any` turns the check off for one resource."""
        resources = self.resources()
        resources['beta']['bearer_shape'] = 'jwt'                  # stated; alpha relies on the default
        resources['gamma'] = dict(resources['beta'], name='gamma', resource=PUBLIC_ORIGIN + '/gamma/mcp',
                                  audience=PUBLIC_ORIGIN + '/gamma/mcp', bearer_shape='any')
        deployment = self.start(resources=resources)
        client, _ = self.lan_client(deployment)
        self.seed_station(client)
        catalogue = [tool['name'] for tool in client.tools()]
        for name in resources:
            deployment.enrol(name + '-subject-full', name, 'subject-full', ('read',))
        part = secrets.token_urlsafe(16)
        shapes = {
            'opaque': secrets.token_urlsafe(40),
            'opaque, as a refresh token': 'rt-' + secrets.token_hex(32),
            'two segments': 'eyJ%s.%s' % (part, part),
            'four segments': 'eyJ%s.%s.%s.%s' % (part, part, part, part),
            'an empty first segment': '.%s.%s' % (part, part),
            'an empty middle segment': 'eyJ%s..%s' % (part, part),
            'an empty last segment': 'eyJ%s.%s.' % (part, part),
            'plus in a segment': 'eyJ%s.%s+%s.%s' % (part, part, part, part),
            'slash in a segment': 'eyJ%s.%s/%s.%s' % (part, part, part, part),
            'padding in a segment': 'eyJ%s.%s==.%s' % (part, part, part),
            'a tilde in a segment': 'eyJ%s.%s~.%s' % (part, part, part),
        }
        list_call = {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'list_stations', 'arguments': {}}}
        for name in ('alpha', 'beta'):
            item = deployment.resources[name]
            for index, (label, token) in enumerate(shapes.items()):
                # The server would answer `active: true` for every one of these, as Authentik does for a refresh token.
                self.server.issue(item['issuer'], item.get('audience', item['client_id']), 'subject-full', token=token)
                forwarded = '203.0.113.%d' % (index + 1)           # whether a shape refusal draws on a budget is open
                for payload in (INITIALIZE, list_call):
                    status, headers, _, raw = send(deployment.public, deployment.path(name), payload, token=token, forwarded=forwarded)
                    self.assertEqual(status, 401, '%s on %s: %r' % (label, name, raw[:200]))
                    self.assertEqual((challenge(headers) or {}).get('error'), 'invalid_token')
                    self.assert_nothing(raw, catalogue, label)
                self.assertEqual(self.server.introspections(token), [], '%s on %s caused an introspection call' % (label, name))
            shaped = self.token(deployment, name, 'subject-full')
            status, _, body, _ = send(deployment.public, deployment.path(name), list_call, token=shaped)
            self.assertTrue(lan.succeeded(status, body), 'positive control: a JWT-shaped bearer on %s: %r' % (name, body))
            self.assertEqual(len(self.server.introspections(shaped)), 1, 'a JWT-shaped bearer is introspected')
            unknown = jwt_shaped('nobody-issued-%s' % name)
            self.assertEqual(send(deployment.public, deployment.path(name), INITIALIZE, token=unknown)[0], 401)
            self.assertEqual(len(self.server.introspections(unknown)), 1, 'the shape proves nothing: the server is still asked')
        gamma = deployment.resources['gamma']
        for label in ('opaque', 'two segments', 'plus in a segment'):
            token = shapes[label]
            self.server.issue(gamma['issuer'], gamma['audience'], 'subject-full', token=token)
            status, _, body, _ = send(deployment.public, deployment.path('gamma'), list_call, token=token)
            self.assertTrue(lan.succeeded(status, body), 'bearer_shape any serves %s: %r' % (label, body))
            self.assertEqual(len(self.server.introspections(token)), 1)
        opaque = secrets.token_urlsafe(40)
        self.server.issue(gamma['issuer'], gamma['audience'], 'subject-full', token=opaque, active=False)
        self.assertEqual(send(deployment.public, deployment.path('gamma'), INITIALIZE, token=opaque)[0], 401,
                         'with any, the answer still decides')

    def test_authorization_server_trouble_fails_closed(self):
        deployment = self.start()
        client, _ = self.lan_client(deployment)
        self.seed_station(client)
        catalogue = [tool['name'] for tool in client.tools()]
        remote, good = self.member(deployment, 'beta')
        self.assertTrue(lan.succeeded(*remote.call('list_stations')), 'positive control')
        for mode in ('garbage', 'error'):
            self.server.mode = mode
            status, _, _, raw = send(deployment.public, deployment.path('beta'), INITIALIZE, token=good)
            self.assertIn(status, (401, 503), 'authorization server in mode %s: %r' % (mode, raw[:200]))
            self.assert_nothing(raw, catalogue, mode)
        self.server.mode = 'ok'
        self.server.clients['client-beta'] = 'rotated-on-the-server'
        status, _, _, raw = send(deployment.public, deployment.path('beta'), INITIALIZE, token=good)
        self.assertIn(status, (401, 503), 'the server refuses the service\'s client secret: %r' % raw[:200])
        self.server.clients['client-beta'] = SECRET_BETA
        self.assertTrue(lan.succeeded(*remote.call('list_stations')), 'the service recovers when the server does')
        self.server.mode = 'hang'
        started = time.monotonic()
        answered = {}

        def over_the_lan():
            began = time.monotonic()
            answered['status'] = client.call('list_stations')[0]
            answered['seconds'] = time.monotonic() - began
        time.sleep(.2)
        worker = threading.Thread(target=over_the_lan)
        hanging = threading.Thread(target=lambda: answered.update(public=send(
            deployment.public, deployment.path('beta'), INITIALIZE, token=good, timeout=INTROSPECT_S + 8)[0]))
        hanging.start()
        time.sleep(.5)
        worker.start()
        worker.join(10)
        hanging.join(INTROSPECT_S + 10)
        self.assertEqual(answered.get('status'), 200, 'the LAN is served while the authorization server hangs')
        self.assertLess(answered.get('seconds', 99), 3)
        self.assertIn(answered.get('public'), (401, 503), 'a hanging authorization server ends in a refusal')
        self.assertLess(time.monotonic() - started, INTROSPECT_S + 5 + 1, 'within %d s (+5 s)' % INTROSPECT_S)
        self.server.release.set()
        self.server.mode = 'ok'
        self.server.stop()
        status, _, _, raw = send(deployment.public, deployment.path('beta'), INITIALIZE, token=good)
        self.assertIn(status, (401, 503), 'authorization server unreachable: %r' % raw[:200])
        self.assert_nothing(raw, catalogue, 'unreachable')

    def test_a_valid_token_of_an_unenrolled_subject_gets_nothing(self):
        deployment = self.start()
        client, _ = self.lan_client(deployment)
        self.seed_station(client)
        catalogue = [tool['name'] for tool in client.tools()]
        self.member(deployment, 'beta')                         # enrolled on beta only
        stranger = self.token(deployment, 'beta', 'subject-stranger')
        same_subject_other_resource = self.token(deployment, 'alpha', 'subject-full')
        for label, path, token in (('a subject nobody enrolled', deployment.path('beta'), stranger),
                                   ('a subject enrolled on another resource', deployment.path('alpha'), same_subject_other_resource)):
            for payload in (INITIALIZE, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'},
                            {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'list_stations', 'arguments': {}}}):
                status, _, _, raw = send(deployment.public, path, payload, token=token)
                self.assertEqual(status, 403, '%s, %s: %r' % (label, payload['method'], raw[:200]))
                self.assert_nothing(raw, catalogue, label)


# ------------------------------------------------------------------------------------------------- product: LAN tokens stay on the LAN

class LanStaysLan(PublicCase):
    """Criteria 2 and 7: the two listeners share no credential, in either direction."""

    def test_lan_tokens_are_refused_on_the_public_route(self):
        deployment = self.start(args=('--trusted-proxy', '127.0.0.1/32', '--allow', '192.0.2.0/24', '--allow', '127.0.0.0/8'))
        client, lan_token = self.lan_client(deployment)
        self.seed_station(client)
        catalogue = [tool['name'] for tool in client.tools()]
        desktop_token = deployment.service.token('alpha-desktop', desktop='alpha')
        status, body = client.call('list_stations')
        self.assertTrue(lan.succeeded(status, body), 'positive control: the LAN token works on the LAN listener')
        before = len(self.server.calls)
        for label, token in (('client token', lan_token), ('desktop token', desktop_token)):
            for name in deployment.resources:
                for forwarded in ('198.51.100.10', '192.0.2.5', '127.0.0.1', '192.0.2.5, 198.51.100.10',
                                  '198.51.100.10, 192.0.2.5', None):
                    for payload in (INITIALIZE, {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {
                            'name': 'list_stations', 'arguments': {}}}):
                        status, _, _, raw = send(deployment.public, deployment.path(name), payload, token=token, forwarded=forwarded)
                        self.assertEqual(status, 401, 'a LAN %s on %s (X-Forwarded-For %r): %r' % (label, name, forwarded, raw[:200]))
                        self.assert_nothing(raw, catalogue, 'LAN %s' % label)
                    self.assertEqual(send(deployment.public, deployment.path(name), token=token, forwarded=forwarded,
                                          method='GET')[0], 401)
        for call in self.server.calls[before:]:
            self.assertNotIn(call['token'], (lan_token, desktop_token),
                             'a LAN token is not sent to the authorization server (it is recognisable locally)')

    def test_access_tokens_are_refused_on_the_lan_listener(self):
        deployment = self.start()
        remote, access = self.member(deployment, 'beta')
        self.assertTrue(lan.succeeded(*remote.call('list_stations')), 'positive control')
        status, _, _, _ = lan.mcp_post(deployment.lan, INITIALIZE, token=access)
        self.assertEqual(status, 401, 'an access token is no LAN token')
        desktop = lan.FakeDesktop(deployment.lan, access)
        self.addCleanup(desktop.close)
        self.assertEqual(desktop.status, 401, 'an access token opens no desktop link')
        self.assertEqual(send(deployment.lan, '/desktop/play?station=svc-station-0000000000000000', token=access,
                              forwarded=None, method='GET')[0], 401)
        for name in deployment.resources:
            status, _, _, raw = send(deployment.lan, deployment.path(name), INITIALIZE, token=access, forwarded=None)
            self.assertEqual(status, 404, 'the LAN listener has no public resource path: %r' % raw[:200])

    def test_tunnel_marks_still_close_the_lan_listener_and_not_the_public_one(self):
        deployment = self.start()
        client, lan_token = self.lan_client(deployment)
        remote, access = self.member(deployment, 'beta')
        marks = {'Cf-Connecting-Ip': '203.0.113.9', 'Cf-Ray': '8f00000000000000-HEL', 'CDN-Loop': 'cloudflare'}
        for header, value in marks.items():
            for forwarded in (None, '127.0.0.1', '192.0.2.5'):
                extra = {header: value}
                if forwarded:
                    extra['X-Forwarded-For'] = forwarded
                self.assertEqual(lan.mcp_post(deployment.lan, INITIALIZE, token=lan_token, extra=extra)[0], 403,
                                 'a request through the tunnel on the LAN listener (%s, X-Forwarded-For %s)' % (header, forwarded))
        status, _, body, _ = send(deployment.public, deployment.path('beta'), INITIALIZE, token=access, extra=marks)
        self.assertEqual(status, 200, 'the public listener expects the tunnel\'s headers: %r' % body)
        status, _, _, _ = send(deployment.public, deployment.path('beta'), INITIALIZE, token=access,
                               extra={'Origin': 'https://evil.example.test'})
        self.assertEqual(status, 403, 'an Origin that is not allowed is refused on the public listener too')


# ------------------------------------------------------------------------------------------------- product: audience

class Audience(PublicCase):
    """Criterion 5: a token is accepted only for the resource it was issued for, by that resource's issuer."""

    def test_wrong_audience_or_issuer_is_refused(self):
        deployment = self.start()
        client, _ = self.lan_client(deployment)
        self.seed_station(client)
        catalogue = [tool['name'] for tool in client.tools()]
        for name in deployment.resources:
            deployment.enrol(name + '-subject-full', name, 'subject-full', PUBLIC_GRANTS)
        alpha, beta = deployment.resources['alpha'], deployment.resources['beta']
        issue = self.server.issue
        wrong = {
            'alpha': {
                'another application': issue(alpha['issuer'], 'other-app', 'subject-full'),
                'a list without it': issue(alpha['issuer'], ['other-app', 'client-beta'], 'subject-full'),
                'no audience': issue(alpha['issuer'], DROP, 'subject-full'),
                'null audience': issue(alpha['issuer'], None, 'subject-full'),
                'the client id only in client_id': issue(alpha['issuer'], 'other-app', 'subject-full', client_id='client-alpha'),
                'a longer audience': issue(alpha['issuer'], 'client-alpha-extra', 'subject-full'),
                'another case': issue(alpha['issuer'], 'CLIENT-ALPHA', 'subject-full'),
                'beta\'s token': issue(beta['issuer'], beta['audience'], 'subject-full'),
                'beta\'s audience from alpha\'s issuer': issue(alpha['issuer'], beta['audience'], 'subject-full'),
                'alpha\'s audience from beta\'s issuer': issue(beta['issuer'], 'client-alpha', 'subject-full'),
                'a foreign issuer': issue('https://evil.example.test/application/o/alpha/', 'client-alpha', 'subject-full'),
                'the issuer without its slash': issue(alpha['issuer'].rstrip('/'), 'client-alpha', 'subject-full'),
            },
            'beta': {
                'alpha\'s token': issue(alpha['issuer'], 'client-alpha', 'subject-full'),
                'the client id instead of the resource': issue(beta['issuer'], 'client-beta', 'subject-full'),
                'the resource with a slash': issue(beta['issuer'], beta['audience'] + '/', 'subject-full'),
                'the origin only': issue(beta['issuer'], PUBLIC_ORIGIN, 'subject-full'),
                'alpha\'s resource URL': issue(beta['issuer'], alpha['resource'], 'subject-full'),
            },
        }
        right = {
            'alpha': {'the audience': issue(alpha['issuer'], 'client-alpha', 'subject-full'),
                      'a list with it': issue(alpha['issuer'], ['account', 'client-alpha'], 'subject-full')},
            'beta': {'the audience': issue(beta['issuer'], beta['audience'], 'subject-full')},
        }
        before = self.view(client)
        list_call = {'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'list_stations', 'arguments': {}}}
        for name, tokens in wrong.items():
            for label, token in tokens.items():
                for payload in (INITIALIZE, list_call):
                    status, headers, _, raw = send(deployment.public, deployment.path(name), payload, token=token)
                    self.assertEqual(status, 401, '%s on %s: %r' % (label, name, raw[:200]))
                    self.assertEqual((challenge(headers) or {}).get('error'), 'invalid_token')
                    self.assert_nothing(raw, catalogue, label)
        for name, tokens in right.items():
            for label, token in tokens.items():
                status, _, body, _ = send(deployment.public, deployment.path(name), list_call, token=token)
                self.assertTrue(lan.succeeded(status, body), 'positive control, %s on %s: %r' % (label, name, body))
        self.assertEqual(self.view(client), before)
        for name, tokens in list(wrong.items()) + list(right.items()):
            for token in tokens.values():
                for call in self.server.introspections(token):
                    self.assertTrue(call['authenticated'], 'the service authenticates its introspection call')
                    self.assertEqual(call['client_id'], deployment.resources[name]['client_id'],
                                     'with the client of the resource the token was presented to')
                    self.assertIn('application/x-www-form-urlencoded', call['content_type'])
                    self.assertEqual(call['path'], INTROSPECT_PATH)


    def test_client_secret_with_reserved_characters(self):
        """Revision 2026-12-07 (criterion 5): a secret with '+', '%' or ':' reaches the authorization server as it is,
        form-urlencoded inside HTTP Basic (RFC 6749 section 2.3.1) or sent in the form body."""
        pairs = (('plus+plus', 'per%cent'), ('co:lon', 'a%2Bb'), ('+%:', 'sp ace&and=eq/sl?q#h%3A:+'))
        for index, (first, second) in enumerate(pairs):
            self.server.clients.update({'client-alpha': first, 'client-beta': second})
            with unittest.mock.patch.dict(os.environ, {ENV_ALPHA: first, ENV_BETA: second}):
                deployment = self.start()
            for name, secret in (('alpha', first), ('beta', second)):
                remote, token = self.member(deployment, name, 'subject-%d' % index, ('read',))
                status, body = remote.call('list_stations')
                calls = self.server.introspections(token)
                self.assertTrue(calls, 'fixture: the token reached the authorization server')
                self.assertTrue(all(call['authenticated'] for call in calls),
                                'the secret %r reached the authorization server as another secret (sent by %s)' % (
                                    secret, calls[-1]['via']))
                self.assertTrue(lan.succeeded(status, body), 'a client secret %r: HTTP %s %r' % (secret, status, body))
                self.assertNotIn(secret, deployment.service.output(), 'the secret is not logged')
            deployment.service.stop()


# ------------------------------------------------------------------------------------------------- product: grants

class PublicGrants(PublicCase):
    """Criteria 9-12: the public catalogue, grants per tool, perform targets and revocation."""

    ARGUMENTS = {'target': 'desktop:alpha', 'name': 'Changed', 'action': 'pause', 'query': 'Canary',
                 'room_id': lan.ROOM_TEMPLATE,
                 'sources': [{'source_id': 'library', 'reference': lan.station_definition()['sources'][0]['reference']}]}

    def fixture(self):
        deployment = self.start()
        client, _ = self.lan_client(deployment)
        station = self.seed_station(client)
        desktop = lan.FakeDesktop(deployment.lan, deployment.service.token('alpha-desktop', desktop='alpha'))
        self.addCleanup(desktop.close)
        other = lan.FakeDesktop(deployment.lan, deployment.service.token('beta-desktop', desktop='beta'))
        self.addCleanup(other.close)
        self.assertEqual((desktop.status, other.status), (101, 101), 'fixture: both desktops link over the LAN listener')
        return deployment, client, station, desktop, other

    def test_public_catalogue_is_within_the_ceiling(self):
        deployment, client, _, _, _ = self.fixture()
        catalogue = {tool['name']: (tool.get('_meta') or {}).get(GRANT_META) for tool in client.tools()}
        ceilings = {'alpha': ('read',), 'beta': PUBLIC_GRANTS}
        for name, ceiling in ceilings.items():
            remote, _ = self.member(deployment, name, grants=GRANTS)
            listed = {tool['name']: (tool.get('_meta') or {}).get(GRANT_META) for tool in remote.tools()}
            for tool, grant in listed.items():
                self.assertEqual(grant, catalogue.get(tool), '%s declares the grant the LAN catalogue declares' % tool)
                self.assertIn(grant, ceiling, '%s lists %s, whose grant %s is outside its ceiling' % (name, tool, grant))
            for tool, grant in catalogue.items():
                if tool in WITHHELD:
                    self.assertNotIn(tool, listed, '%s withholds %s' % (name, tool))
                elif grant in ceiling:
                    self.assertIn(tool, listed, '%s offers %s (%s is in its ceiling)' % (name, tool, grant))
            self.assertNotIn('configure', listed.values(), 'no configure tool is offered publicly')
        self.assertEqual(sorted(g for g in set(catalogue.values())), sorted(GRANTS), 'fixture: the LAN catalogue has all four grants')

    def test_every_tool_against_every_grant(self):
        deployment, client, station, desktop, other = self.fixture()
        tools = {tool['name']: (tool.get('_meta') or {}).get(GRANT_META) for tool in client.tools()}
        arguments = dict(self.ARGUMENTS, station_id=station, id=station)
        ceilings = {'alpha': ('read',), 'beta': PUBLIC_GRANTS}
        members = {}
        for name in ceilings:
            members[name] = {'none': self.member(deployment, name, 'subject-none', ())[0],
                             'all': self.member(deployment, name, 'subject-all', GRANTS)[0]}
            for grant in GRANTS:
                members[name][grant] = self.member(deployment, name, 'subject-' + grant, (grant,))[0]
        before, sent = self.view(client), len(desktop.requests)
        for name, ceiling in ceilings.items():
            for tool, grant in tools.items():
                for label, remote in members[name].items():
                    held = GRANTS if label == 'all' else () if label == 'none' else (label,)
                    if grant in held and grant in ceiling and tool not in WITHHELD:
                        continue
                    for args in ({}, arguments):
                        status, body = remote.call(tool, args)
                        text = lan.refusal_text(status, body)
                        self.assertIsNotNone(text, '%s on %s as %s was not refused' % (tool, name, label))
                        if grant in ceiling and tool not in WITHHELD:
                            self.assertIn(grant, text.lower(), '%s on %s as %s: the refusal names the %s grant: %s' % (
                                tool, name, label, grant, text))
        time.sleep(.3)
        self.assertEqual(self.view(client), before, 'refused calls changed no station or room')
        self.assertEqual(len(desktop.requests), sent, 'refused calls sent nothing to the desktop')
        self.assertEqual(other.requests, [])
        status, body = members['alpha']['read'].call('search_library', {'query': 'Canary'})
        self.assertTrue(lan.succeeded(status, body) and lan.LIBRARY_NAME in json.dumps(body), 'read on alpha: %r' % body)
        status, body = members['beta']['compose'].call('create_station', dict(arguments, name='Composed publicly'))
        self.assertTrue(lan.succeeded(status, body), 'compose on beta: %r' % body)
        self.assertTrue(str((lan.tool_value(body) or {}).get('play_here', '')).startswith('listening-room://play?'))
        self.assertIn('Composed publicly', self.view(client))
        self.assertEqual(len(desktop.requests), sent, 'composing plays nothing')
        status, body = members['beta']['perform'].call('transport', {'target': 'desktop:alpha', 'action': 'pause'})
        self.assertTrue(lan.succeeded(status, body), 'perform on beta: %r' % body)
        self.assertTrue(lan.wait_until(lambda: len(desktop.requests) == sent + 1, 5), 'the granted desktop received it')
        status, body = members['beta']['all'].call('delete_station', {'id': station})
        self.assertIsNotNone(lan.refusal_text(status, body), 'configure is never public, whatever the identity holds')
        self.assertIn(STATION_CANARY, self.view(client))

    def test_perform_reaches_only_the_named_target(self):
        deployment, client, station, desktop, other = self.fixture()
        remote, _ = self.member(deployment, 'beta', grants=('read', 'perform'), targets=('desktop:alpha',))
        nobody, _ = self.member(deployment, 'beta', 'subject-untargeted', ('read', 'perform'), ())
        for tool, args in (('play', {'station_id': station}), ('transport', {'action': 'pause'}), ('session_status', {})):
            for who, target in ((remote, 'desktop:beta'), (nobody, 'desktop:alpha'), (nobody, 'desktop:beta')):
                status, body = who.call(tool, dict(args, target=target))
                self.assertIsNotNone(lan.refusal_text(status, body), '%s on %s without that target is refused' % (tool, target))
                self.assertNotIn('Fixture room', json.dumps(body))
        time.sleep(.3)
        self.assertEqual((desktop.requests, other.requests), ([], []), 'no desktop received anything')
        status, body = remote.call('play', {'target': 'desktop:alpha', 'station_id': station})
        self.assertTrue(lan.succeeded(status, body), 'positive control: %r' % body)
        self.assertTrue(lan.wait_until(lambda: len(desktop.requests) == 1, 5))
        self.assertEqual(other.requests, [])

    def test_revocation_takes_effect_on_the_next_request(self):
        deployment, client, station, desktop, _ = self.fixture()
        remote, token = self.member(deployment, 'beta', grants=('read', 'compose'))
        for _ in range(3):
            self.assertTrue(lan.succeeded(*remote.call('list_stations')), 'positive control, repeated')
        deployment.enrol('beta-subject-full', 'beta', 'subject-full', ('read',))
        status, body = remote.call('create_station', dict(self.ARGUMENTS, name='After narrowing'))
        self.assertIn('compose', lan.refusal_text(status, body) or '', 'a narrowed identity loses compose on the next request')
        self.assertTrue(lan.succeeded(*remote.call('list_stations')))
        deployment.identity('revoke', 'beta-subject-full')
        self.assertEqual(remote.rpc('tools/list')[0], 403, 'a revoked identity is refused on the next request')
        deployment.enrol('beta-subject-full', 'beta', 'subject-full', ('read',))
        self.assertTrue(lan.succeeded(*remote.call('list_stations')), 'enrolled again')
        self.server.revoke(token)
        self.assertEqual(remote.rpc('tools/list')[0], 401, 'a token revoked at the authorization server is refused on the next request')
        self.assertNotIn('After narrowing', self.view(client))
        listed = deployment.identity('list').stdout
        self.assertIn('beta-subject-full', listed)


# ------------------------------------------------------------------------------------------------- product: X-Forwarded-For and limits

class Forwarded(PublicCase):
    """Criteria 13 and 14: the client address cannot be chosen by the client, and it buys nothing."""

    def burn(self, deployment, forwarded, count=FAILED_PER_MINUTE + 2, vary=None):
        statuses = []
        for index in range(count):
            value = vary(index) if vary else forwarded
            statuses.append(send(deployment.public, deployment.path('beta'), INITIALIZE, token=jwt_shaped('wrong-%d' % index),
                                 forwarded=value)[0])
        return statuses

    def test_failed_tokens_are_limited_by_the_rightmost_untrusted_hop(self):
        deployment = self.start(limits=None)                                   # the default limits
        remote, good = self.member(deployment, 'beta', forwarded='203.0.113.80')
        self.assertTrue(lan.succeeded(*remote.rpc('ping')), 'positive control')
        before = len(self.server.calls)
        statuses = self.burn(deployment, None, vary=lambda index: '192.0.2.%d, 10.9.8.%d, 203.0.113.50' % (index + 1, index + 1))
        self.assertEqual(statuses[:FAILED_PER_MINUTE], [401] * FAILED_PER_MINUTE, 'the first %d failures are plain refusals' % FAILED_PER_MINUTE)
        self.assertEqual(statuses[FAILED_PER_MINUTE:], [429] * 2,
                         'rotating the left of X-Forwarded-For does not escape the limit: %r' % statuses)
        self.assertLessEqual(len(self.server.calls) - before, FAILED_PER_MINUTE, 'a limited address causes no introspection')
        asked = len(self.server.calls)
        status, headers, _, _ = send(deployment.public, deployment.path('beta'), INITIALIZE, token=jwt_shaped('again'), forwarded='203.0.113.50')
        self.assertEqual(status, 429)
        self.assertTrue(headers.get('retry-after', '').isdigit(), 'a 429 carries Retry-After in seconds')
        for forwarded in ('203.0.113.51, 203.0.113.50', '203.0.113.50, 127.0.0.1', '203.0.113.50,127.0.0.1, 127.0.0.1'):
            self.assertEqual(send(deployment.public, deployment.path('beta'), INITIALIZE, token=jwt_shaped('again'), forwarded=forwarded)[0],
                             429, 'the limited address is the right-most hop that is not a trusted proxy: %r' % forwarded)
        unseen = self.token(deployment, 'beta', 'subject-full')
        self.assertEqual(send(deployment.public, deployment.path('beta'), INITIALIZE, token=unseen, forwarded='203.0.113.50')[0], 429,
                         'while limited, the address gets no introspection for a token not accepted before')
        self.assertEqual(len(self.server.calls), asked)
        self.assertEqual(send(deployment.public, deployment.path('beta'), INITIALIZE, token=jwt_shaped('other'), forwarded='203.0.113.50, 203.0.113.51')[0],
                         401, 'another right-most address is not limited')
        self.assertTrue(lan.succeeded(*remote.rpc('ping')), 'another address with a valid token is served')
        asked = len(self.server.calls)
        for forwarded in ('not-an-address', '203.0.113.80, unknown', '203.0.113.80, ::ffff:999.1.1.1'):
            status, _, _, raw = send(deployment.public, deployment.path('beta'), INITIALIZE, token=good, forwarded=forwarded)
            self.assertIn(status, (400, 403), 'an unreadable right-most hop is refused: %r %r' % (forwarded, raw[:120]))
        self.assertEqual(len(self.server.calls), asked, 'and causes no introspection')

    def test_forwarded_for_from_an_untrusted_peer_is_ignored(self):
        deployment = self.start(limits=None, args=())                          # no trusted proxy: the peer is the client
        statuses = self.burn(deployment, None, vary=lambda index: '203.0.113.%d' % (index + 1))
        self.assertEqual(statuses[:FAILED_PER_MINUTE], [401] * FAILED_PER_MINUTE)
        self.assertEqual(statuses[FAILED_PER_MINUTE:], [429] * 2,
                         'a peer that is no trusted proxy cannot name its own address: %r' % statuses)

    def test_introspection_is_not_amplified(self):
        """Revision 2026-12-07 (criterion 14): a token that will be refused anyway cannot be turned into one call
        to the authorization server per request. For one client address in one minute, the introspection calls that
        end in a refusal (401, 403 or 429) number at most `failed_auth_per_minute`, whatever the reason."""
        failed, budget, flood = 5, 20, 30
        deployment = self.start(limits={'failed_auth_per_minute': failed, 'requests_per_minute': budget,
                                        'anonymous_per_minute': 100000})
        client, _ = self.lan_client(deployment)
        before = self.view(client)
        path = deployment.path('beta')
        # An enrolled identity over its requests budget.
        busy, busy_token = self.member(deployment, 'beta', 'subject-busy', forwarded='203.0.113.10')
        self.assertEqual([busy.rpc('ping')[0] for _ in range(budget)], [200] * budget, 'the budget itself is served')
        self.assertEqual(len(self.server.introspections(busy_token)), budget, 'fixture: one call per served request')
        statuses = [busy.call('create_station', dict(PublicGrants.ARGUMENTS, name='Over budget'))[0] for _ in range(flood)]
        self.assertEqual(statuses, [429] * flood, 'over the budget every request is limited')
        extra = len(self.server.introspections(busy_token)) - budget
        self.assertLessEqual(extra, failed, '%d requests over the budget caused %d introspection calls; at most %d' % (
            flood, extra, failed))
        # A valid token of a subject nobody enrolled.
        stranger = self.token(deployment, 'beta', 'subject-stranger')
        statuses = [send(deployment.public, path, INITIALIZE, token=stranger, forwarded='203.0.113.20')[0] for _ in range(flood)]
        self.assertTrue(set(statuses) <= {403, 429}, 'an unenrolled subject is refused every time: %r' % statuses)
        self.assertEqual(statuses[0], 403)
        asked = len(self.server.introspections(stranger))
        self.assertLessEqual(asked, failed, '%d requests of an unenrolled subject caused %d introspection calls; at most %d' % (
            flood, asked, failed))
        # Tokens that fail for different reasons share the one bound for their address.
        mixed = [self.token(deployment, 'beta', 'subject-stranger'), self.token(deployment, 'beta', 'subject-busy', aud='other-app'),
                 self.token(deployment, 'beta', 'subject-busy', active=False), jwt_shaped('never-issued'), busy_token]
        calls = len(self.server.calls)
        statuses = [send(deployment.public, path, INITIALIZE, token=mixed[index % len(mixed)], forwarded='203.0.113.30')[0]
                    for index in range(flood)]
        self.assertNotIn(200, statuses, 'fixture: every one of these is refused')
        self.assertLessEqual(len(self.server.calls) - calls, failed,
                             'refusals of mixed kinds from one address caused %d introspection calls; at most %d' % (
                                 len(self.server.calls) - calls, failed))
        # None of this is remembered as authority or as its absence, and nobody else is limited.
        calm, _ = self.member(deployment, 'beta', 'subject-calm', forwarded='203.0.113.40')
        self.assertEqual(calm.rpc('ping')[0], 200, 'another identity at another address is served')
        deployment.enrol('beta-subject-stranger', 'beta', 'subject-stranger', ('read',))
        status, _, body, _ = send(deployment.public, path, INITIALIZE, token=stranger, forwarded='203.0.113.50')
        self.assertEqual(status, 200, 'once enrolled, the same token is served on its next request from an address '
                                      'that is not limited: %r' % body)
        self.assertEqual(self.view(client), before, 'nothing was created')

    def test_a_refusal_without_an_introspection_call_draws_on_no_budget(self):
        """Revision 2026-12-07b (criterion 14): the service may refuse to start one more introspection call while many
        are in flight. Such a refusal is a 503 with Retry-After, and it is not a failed token: it leaves the
        address's failed budget alone. A service that never refuses this way passes on the first part alone."""
        failed, storm, after = 100, 60, 150
        deployment = self.start(limits={'failed_auth_per_minute': failed, 'requests_per_minute': 100000,
                                        'anonymous_per_minute': 100000})
        path, address = deployment.path('beta'), '203.0.113.70'
        remote, _ = self.member(deployment, 'beta', forwarded=address)
        self.assertEqual(remote.rpc('ping')[0], 200, 'positive control')
        tokens = [self.token(deployment, 'beta', 'subject-full') for _ in range(storm)]
        answers = {}

        def ask(token):
            try:
                status, headers, _, _ = send(deployment.public, path, INITIALIZE, token=token, forwarded=address,
                                             timeout=INTROSPECT_S + 10)
            except OSError as error:
                status, headers = error.__class__.__name__, {}
            answers[token] = (status, headers)
        # First, many at once while the authorization server hangs: whatever cap the service has is now full.
        self.server.mode = 'hang'
        threads = [threading.Thread(target=ask, args=(token,)) for token in tokens]
        for thread in threads:
            thread.start()
        lan.wait_until(lambda: len(answers) + len(self.server.calls) >= storm + 1, 6)   # +1: the positive control's call
        capped = bool(answers)
        # Then one at a time, more than the failed budget holds. Each is refused without a call, or the cap has room.
        unasked = []
        for _ in range(after if capped else 0):
            token = self.token(deployment, 'beta', 'subject-full')
            ask(token)
            if self.server.introspections(token):
                break
            status, headers = answers.pop(token)
            self.assertEqual(status, 503, 'a request refused without asking the authorization server')
            self.assertTrue(headers.get('retry-after', '').isdigit(), 'it carries Retry-After in seconds: %r' % headers)
            unasked.append(token)
        self.server.mode = 'ok'
        self.server.release.set()
        for thread in threads:
            thread.join(INTROSPECT_S + 12)
        self.assertTrue(all(token in answers for token in tokens), 'every request of the storm was answered')
        asked = [token for token in tokens if self.server.introspections(token)]
        for token in tokens:
            status, headers = answers[token]
            if token in asked:
                self.assertIn(status, (401, 503), 'a request whose introspection call never got an answer')
            else:
                # At once, an address's budget may be held by calls still in flight, so 429 is allowed here.
                self.assertIn(status, (429, 503), 'a request of the storm refused without a call')
                self.assertTrue(headers.get('retry-after', '').isdigit(), 'it carries Retry-After in seconds: %r' % headers)
        if capped and len(unasked) > failed and len(asked) < failed:
            fresh = self.token(deployment, 'beta', 'subject-full')
            status, _, body, _ = send(deployment.public, path, INITIALIZE, token=fresh, forwarded=address)
            self.assertEqual(status, 200, '%d refusals without an introspection call (and %d with one) left the address '
                                          'limited; its failed budget is %d: %r' % (len(unasked), len(asked), failed, body))

    def test_identity_and_anonymous_budgets(self):
        deployment = self.start(limits={'failed_auth_per_minute': 100000, 'requests_per_minute': 20, 'anonymous_per_minute': 15})
        client, _ = self.lan_client(deployment)
        busy, busy_token = self.member(deployment, 'beta', 'subject-busy')
        calm, _ = self.member(deployment, 'beta', 'subject-calm')
        before = self.view(client)
        statuses = [busy.rpc('ping')[0] for _ in range(20)]
        self.assertEqual(statuses, [200] * 20, 'the budget itself is served')
        status, body = busy.call('create_station', dict(PublicGrants.ARGUMENTS, name='Over budget'))
        self.assertEqual(status, 429, 'the request after the identity\'s budget: %r' % body)
        elsewhere = Remote(deployment.public, deployment.path('beta'), busy_token, forwarded='203.0.113.99')
        self.assertEqual(elsewhere.rpc('ping')[0], 429, 'the budget follows the identity, not the address')
        self.assertEqual(self.view(client), before, 'a limited call has no effect')
        self.assertEqual(calm.rpc('ping')[0], 200, 'another identity at the same address is served')
        path = metadata_path(deployment.resources['alpha']['resource'])
        statuses = [send(deployment.public, path, method='GET', forwarded='7.7.7.7, 203.0.113.60')[0] for _ in range(15)]
        self.assertEqual(statuses, [200] * 15)
        self.assertEqual(send(deployment.public, deployment.path('alpha'), INITIALIZE, forwarded='203.0.113.60')[0], 429,
                         'requests without a token share one budget per address')
        self.assertEqual(send(deployment.public, path, method='GET', forwarded='203.0.113.60')[0], 429)
        self.assertEqual(send(deployment.public, path, method='GET', forwarded='203.0.113.60, 203.0.113.61')[0], 200)


# ------------------------------------------------------------------------------------------------- product: configuration and secrets

class Configuration(PublicCase):
    """Criteria 15 and 16: an unsafe configuration does not start, and no credential reaches a log or the state."""

    def refused(self, label, args):
        process = subprocess.Popen([sys.executable, str(SERVICE), 'serve', '--listen', '127.0.0.1:%d' % lan.free_port(),
                                    '--state', str(self.dir / ('state-' + re.sub(r'\W', '-', label))), *args],
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=self.dir)
        try:
            output, _ = process.communicate(timeout=STARTUP_REFUSAL_S)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            self.fail('%s: the service started instead of refusing its configuration' % label)
        self.assertNotEqual(process.returncode, 0, '%s: %s' % (label, output[-500:]))
        self.assertNotIn('Traceback', output, '%s is refused with a message, not a crash: %s' % (label, output[-800:]))
        return output

    def test_unsafe_configuration_does_not_start(self):
        self.start()                                           # positive control: the fixture configuration starts
        listen = ['--public-listen', '127.0.0.1:%d' % lan.free_port()]
        base = self.resources()

        def variant(name, **changes):
            resources = {key: dict(value) for key, value in base.items()}
            for key, value in changes.items():
                if value is DROP:
                    resources['beta'].pop(key, None)
                else:
                    resources['beta'][key] = value
            return ['--public-config', str(self.write_config(resources, name=name + '.json'))]

        cases = {
            'configure in a ceiling': (variant('configure', grants=['read', 'configure']), 'configure'),
            'an unknown grant': (variant('unknown-grant', grants=['read', 'admin']), 'admin'),
            'a secret variable that is not set': (variant('unset-secret', client_secret_env=ENV_UNSET), ENV_UNSET),
            'no secret variable': (variant('no-secret', client_secret_env=DROP), 'client_secret_env'),
            'a secret written into the configuration': (variant('inline-secret', client_secret=SECRET_BETA), 'client_secret'),
            'plain-http introspection off loopback': (variant('http', introspection_endpoint='http://192.0.2.1/application/o/introspect/'), 'https'),
            'a plain-http resource': (variant('http-resource', resource='http://listen.example.test/beta/mcp'), 'https'),
            'two resources on one path': (variant('same-path', resource=PUBLIC_ORIGIN + '/alpha/mcp'), '/alpha/mcp'),
            'a resource without a path': (variant('no-path', resource=PUBLIC_ORIGIN), 'path'),
            'no issuer': (variant('no-issuer', issuer=DROP), 'issuer'),
            'an unknown bearer shape': (variant('shape', bearer_shape='opaque'), 'bearer_shape'),
        }
        for label, (config, word) in cases.items():
            output = self.refused(label, listen + config)
            self.assertIn(word, output, '%s: the message names the problem: %s' % (label, output[-500:]))
        self.refused('a public listener without a configuration', listen)
        self.refused('a configuration without a public listener', variant('lonely'))
        empty = self.dir / 'empty.json'
        empty.write_text(json.dumps({'resources': []}))
        self.refused('no resources', listen + ['--public-config', str(empty)])

    def test_no_credential_in_logs_or_state(self):
        deployment = self.start()
        client, lan_token = self.lan_client(deployment)
        remote, good = self.member(deployment, 'beta')
        self.assertTrue(lan.succeeded(*remote.call('list_stations')))
        wrong = self.token(deployment, 'beta', 'subject-full', aud='other-app')
        stranger = self.token(deployment, 'beta', 'subject-stranger')
        for token in (wrong, stranger, lan_token):
            send(deployment.public, deployment.path('beta'), INITIALIZE, token=token)
        send(deployment.public, deployment.path('beta') + '?access_token=' + good, INITIALIZE)
        lan.mcp_post(deployment.lan, INITIALIZE, token=good)
        self.server.mode = 'error'
        send(deployment.public, deployment.path('beta'), INITIALIZE, token=good)
        time.sleep(.3)
        haystacks = {'the log': deployment.service.output()}
        for path in deployment.service.state.rglob('*'):
            if path.is_file():
                haystacks[str(path)] = path.read_text(errors='replace')
        for where, text in haystacks.items():
            for label, needle in (('an access token', good), ('a refused access token', wrong), ('an unenrolled token', stranger),
                                  ('a client secret', SECRET_ALPHA), ('a client secret', SECRET_BETA), ('a LAN token', lan_token)):
                self.assertNotIn(needle, text, '%s holds %s' % (where, label))


if __name__ == '__main__':
    unittest.main()
