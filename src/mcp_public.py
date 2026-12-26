"""The public listener's configuration, access-token check and rate budgets
(docs/plans/listening-room-public-mcp.md). The listener itself is PublicHandler in mcp_service.py.

A public resource is one MCP endpoint for one pre-registered OAuth client (claude.ai, ChatGPT). Its access tokens
are checked by RFC 7662 introspection at the authorization server on every request, and no answer is cached: issuer,
audience, expiry and subject are compared here, whatever the server says about `active`. (The digests of tokens that
were recently accepted are remembered only so that others' bad tokens do not crowd them out; each is still
introspected every time.) Client secrets come from
the environment variables the configuration names; the file itself holds none.
"""
import base64
import collections
import hashlib
import http.client
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import threading
import time
import urllib.parse

from mcp_store import GRANTS, NAME

WELL_KNOWN = '/.well-known/oauth-protected-resource'
PUBLIC_GRANTS = ('read', 'compose', 'perform')      # configure is never offered on the public route
INTROSPECT_SECONDS = 10                             # the authorization server's whole answer must arrive within this
MAX_INTROSPECTIONS = 16                             # at once, over all resources; more are refused, not queued
RESERVED_INTROSPECTIONS = 4                         # of those, kept for tokens that were accepted recently
RECENT_SECONDS = 3600                               # how long an accepted token is remembered for that
MAX_RECENT = 256                                    # and how many are, at most (by digest)
MAX_REMEMBERED = 4096                               # over-budget tokens remembered (by digest) to refuse them unasked
BEARER_SHAPES = ('jwt', 'any')
JWT = re.compile(r'[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+')   # three base64url segments
MAX_ANSWER = 64 * 1024
MAX_TOKEN = 4096
WINDOW_SECONDS = 60
# failed_auth_total_per_minute bounds the failed introspections of all addresses together; a configuration that
# leaves it out gets TOTAL_PER_ADDRESS_LIMIT times failed_auth_per_minute.
TOTAL_PER_ADDRESS_LIMIT = 12
LIMITS = {'failed_auth_total_per_minute': 120, 'failed_auth_per_minute': 10, 'requests_per_minute': 120, 'anonymous_per_minute': 60}
RESOURCE_KEYS = {'name', 'resource', 'issuer', 'introspection_endpoint', 'client_id', 'client_secret_env',
                 'audience', 'scopes', 'grants', 'bearer_shape'}
HOST = re.compile(r'[A-Za-z0-9.-]+(:[0-9]{1,5})?')
PATH = re.compile(r'(/[A-Za-z0-9._~-]+)+')
TOKEN = re.compile(r'[\x21-\x7e]+')


class ConfigError(ValueError):
    """A public configuration the service refuses to start with."""


class Refused(Exception):
    """An access token that is not accepted: 401 when the answer says so, 503 when there was no clear answer."""

    def __init__(self, status, reason, asked=True):
        """`asked` is False when the authorization server was not asked at all (the local cap)."""
        super().__init__(reason)
        self.status, self.reason, self.asked = status, reason, asked


# ================================================================================================ configuration

def _text(item, key, where):
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError('%s: %s is required (a non-empty string)' % (where, key))
    return value


def _loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == 'localhost'


def _url(value, what, loopback_http=True):
    """A split https URL without credentials or fragment; plain http only for a loopback host, if at all."""
    try:
        parts = urllib.parse.urlsplit(value)
        host, _ = parts.hostname, parts.port
    except ValueError:
        raise ConfigError('%s is not a URL' % what) from None
    plain = parts.scheme == 'http' and loopback_http and host and _loopback(host)
    if not (parts.scheme == 'https' or plain) or not host or parts.username is not None or parts.fragment \
            or '"' in value or '\\' in value or not value.isprintable() or ' ' in value:
        raise ConfigError('%s must be an https URL%s' % (
            what, ' (plain http only for a loopback host)' if loopback_http else ''))
    return parts


class Resource:
    """One configured resource: where it is served, how its tokens are checked and what it may offer."""

    def __init__(self, item, where, environ):
        if not isinstance(item, dict):
            raise ConfigError('%s is not an object' % where)
        if 'client_secret' in item:
            raise ConfigError('%s: client_secret must not be in the file; name the environment variable that '
                              'holds it in client_secret_env' % where)
        unknown = sorted(set(item) - RESOURCE_KEYS)
        if unknown:
            raise ConfigError('%s: unknown key %s' % (where, ', '.join(unknown)))
        self.name = _text(item, 'name', where)
        if not NAME.fullmatch(self.name):
            raise ConfigError('%s: name is 1-64 letters, digits, dots, dashes or underscores' % where)
        where = 'resource %s' % self.name

        self.url = _text(item, 'resource', where)
        parts = _url(self.url, where + ': resource', loopback_http=False)
        if parts.path in ('', '/'):
            raise ConfigError('%s: resource must have a path (the path the listener serves)' % where)
        if parts.query or not HOST.fullmatch(parts.netloc) or not PATH.fullmatch(parts.path) \
                or parts.path.startswith('/.well-known/'):
            raise ConfigError('%s: resource is https://host/path, with a plain path outside /.well-known/ and '
                              'no query' % where)
        self.path = parts.path
        self.metadata_path = WELL_KNOWN + parts.path

        self.issuer = _text(item, 'issuer', where)
        _url(self.issuer, where + ': issuer')
        self.endpoint = _url(_text(item, 'introspection_endpoint', where), where + ': introspection_endpoint')
        if self.endpoint.query:
            raise ConfigError('%s: introspection_endpoint must carry no query' % where)
        self.client_id = _text(item, 'client_id', where)
        variable = _text(item, 'client_secret_env', where)
        self.secret = environ.get(variable) or ''
        if not self.secret:
            raise ConfigError('%s: the environment variable %s (client_secret_env) is not set' % (where, variable))
        self.audience = item.get('audience', self.client_id)
        if not isinstance(self.audience, str) or not self.audience:
            raise ConfigError('%s: audience is a non-empty string' % where)

        grants = item.get('grants', ['read'])
        if not isinstance(grants, list) or not all(isinstance(grant, str) for grant in grants):
            raise ConfigError('%s: grants is a list from %s' % (where, ', '.join(PUBLIC_GRANTS)))
        if 'configure' in grants:
            raise ConfigError('%s: configure is never offered on the public route; remove it from grants' % where)
        unknown = sorted(set(grants) - set(GRANTS))
        if unknown:
            raise ConfigError('%s: unknown grant %s; choose from %s' % (where, ', '.join(unknown),
                                                                         ', '.join(PUBLIC_GRANTS)))
        self.grants = tuple(grant for grant in PUBLIC_GRANTS if grant in grants)

        # Authentik's access tokens are JWTs and its refresh tokens are opaque, and its introspection answers
        # active for both without a token_type. The shape is what keeps a refresh token from working as a bearer.
        self.bearer_shape = item.get('bearer_shape', 'jwt')
        if self.bearer_shape not in BEARER_SHAPES:
            raise ConfigError('%s: bearer_shape is jwt (the default) or any' % where)

        scopes = item.get('scopes')
        if scopes is not None and (not isinstance(scopes, list) or not all(
                isinstance(scope, str) and TOKEN.fullmatch(scope) and '"' not in scope for scope in scopes)):
            raise ConfigError('%s: scopes is a list of scope names' % where)
        self.metadata = {'resource': self.url, 'authorization_servers': [self.issuer],
                         'bearer_methods_supported': ['header']}
        if scopes:
            self.metadata['scopes_supported'] = scopes
        # RFC 9728 section 5.1: where a client that was refused finds the metadata. From the configuration only.
        self.challenge = 'resource_metadata="%s://%s%s"' % (parts.scheme, parts.netloc, self.metadata_path)
        self.tls = ssl.create_default_context() if self.endpoint.scheme == 'https' else None

    def shaped(self, token):
        """True when `token` looks like this resource's access tokens; others are refused without being asked about."""
        return self.bearer_shape == 'any' or JWT.fullmatch(token) is not None


class Public:
    """Everything the public listener serves: resources by path, their metadata documents, and the budgets."""

    def __init__(self, resources, limits):
        self.resources = {resource.path: resource for resource in resources}
        self.documents = {resource.metadata_path: resource.metadata for resource in resources}
        self.failed = Budget(limits['failed_auth_per_minute'])
        self.requests = Budget(limits['requests_per_minute'])
        self.anonymous = Budget(limits['anonymous_per_minute'])
        self.failed_total = Budget(limits['failed_auth_total_per_minute'])
        self.asking = threading.BoundedSemaphore(MAX_INTROSPECTIONS)
        self.unknown = threading.BoundedSemaphore(MAX_INTROSPECTIONS - RESERVED_INTROSPECTIONS)
        self.over, self.over_lock = {}, threading.Lock()
        self.recent, self.recent_lock = collections.OrderedDict(), threading.Lock()

    def introspect(self, resource, token, recent=False):
        """introspect(), at most MAX_INTROSPECTIONS at once: a flood gets 503 rather than a queue at the server.
        Tokens not accepted recently leave RESERVED_INTROSPECTIONS of those free."""
        busy = Refused(503, 'too many tokens are being checked at once', asked=False)
        if not recent and not self.unknown.acquire(blocking=False):
            raise busy
        try:
            if not self.asking.acquire(blocking=False):
                raise busy
            try:
                return introspect(resource, token)
            finally:
                self.asking.release()
        finally:
            if not recent:
                self.unknown.release()

    # A token accepted a moment ago skips the failed budgets and may use the reserved slots. It grants nothing: the
    # token is introspected and its identity read on every request, and either refusal forgets it.

    def accepted(self, resource, token):
        key = resource.name, hashlib.sha256(token.encode()).digest()
        with self.recent_lock:
            self.recent[key] = time.monotonic()
            self.recent.move_to_end(key)
            while len(self.recent) > MAX_RECENT:
                self.recent.popitem(last=False)

    def recently_accepted(self, resource, token):
        key = resource.name, hashlib.sha256(token.encode()).digest()
        with self.recent_lock:
            seen = self.recent.get(key)
            if seen is not None and time.monotonic() - seen >= RECENT_SECONDS:
                del self.recent[key]
                return False
            return seen is not None

    def forget(self, resource, token):
        with self.recent_lock:
            self.recent.pop((resource.name, hashlib.sha256(token.encode()).digest()), None)

    def remember_over(self, resource, token, subject):
        """Remember that `token` on `resource` belongs to `subject`, who is over budget. Only refusals come of it."""
        with self.over_lock:
            if len(self.over) >= MAX_REMEMBERED:
                self.over.clear()
            self.over[resource.name, hashlib.sha256(token.encode()).digest()] = subject

    def still_over(self, resource, token):
        """The seconds to wait when `token` was last seen on `resource` over its identity's budget and that budget
        is still full, else 0. It spares the authorization server a call for each request that would get 429."""
        remembered = resource.name, hashlib.sha256(token.encode()).digest()
        with self.over_lock:
            subject = self.over.get(remembered)
        if subject is None:
            return 0
        wait = self.requests.wait((resource.name, subject))
        if not wait:
            with self.over_lock:
                self.over.pop(remembered, None)
        return wait


def load(path, environ=None):
    """The checked configuration in the file at `path`, or ConfigError naming what is wrong with it."""
    environ = os.environ if environ is None else environ
    try:
        with open(path, encoding='utf-8') as source:
            config = json.load(source)
    except (OSError, ValueError) as error:
        raise ConfigError('--public-config %s cannot be read: %s' % (path, error)) from None
    if not isinstance(config, dict) or sorted(set(config) - {'resources', 'limits'}):
        raise ConfigError('the public configuration is an object with resources and, optionally, limits')
    items = config.get('resources')
    if not isinstance(items, list) or not items:
        raise ConfigError('the public configuration names no resources')
    resources = []
    for index, item in enumerate(items):
        resource = Resource(item, 'resource %d' % (index + 1), environ)
        for other in resources:
            if other.name == resource.name:
                raise ConfigError('two resources are named %s' % resource.name)
            if other.path == resource.path:
                raise ConfigError('resources %s and %s share the path %s' % (other.name, resource.name, resource.path))
        resources.append(resource)
    limits = dict(LIMITS)
    given = config.get('limits', {})
    if not isinstance(given, dict) or set(given) - set(LIMITS):
        raise ConfigError('limits may set %s' % ', '.join(LIMITS))
    for key, value in given.items():
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ConfigError('limits: %s is a positive whole number' % key)
        limits[key] = value
    if 'failed_auth_total_per_minute' not in given:
        limits['failed_auth_total_per_minute'] = TOTAL_PER_ADDRESS_LIMIT * limits['failed_auth_per_minute']
    return Public(resources, limits)


# ================================================================================================ introspection

def _abort(connection):
    try:
        if connection.sock is not None:
            connection.sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _reject_constant(name):
    raise ValueError(name)


def _no_duplicates(pairs):
    """An answer that names a claim twice is not read: the last one would silently win."""
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError('duplicate key')
    return dict(pairs)


def _ask(resource, token):
    """(HTTP status, body) of one RFC 7662 request, within INTROSPECT_SECONDS overall. The token travels in the
    form body and the client's credentials in the Authorization header; no redirect is followed and no proxy used."""
    endpoint = resource.endpoint
    if endpoint.scheme == 'https':
        connection = http.client.HTTPSConnection(endpoint.hostname, endpoint.port or 443, timeout=INTROSPECT_SECONDS,
                                                 context=resource.tls)
    else:
        connection = http.client.HTTPConnection(endpoint.hostname, endpoint.port or 80, timeout=INTROSPECT_SECONDS)
    # The socket timeout bounds each read; the timer bounds the whole exchange against a server that drips.
    timer = threading.Timer(INTROSPECT_SECONDS, _abort, [connection])
    timer.daemon = True
    timer.start()
    try:
        # RFC 6749 section 2.3.1: the id and the secret are encoded before they are joined. A space goes as %20,
        # not '+': Authentik decodes with unquote.
        basic = base64.b64encode(('%s:%s' % (urllib.parse.quote(resource.client_id, safe=''),
                                             urllib.parse.quote(resource.secret, safe=''))).encode()).decode()
        connection.request('POST', endpoint.path or '/',
                           urllib.parse.urlencode({'token': token, 'token_type_hint': 'access_token'}),
                           {'Authorization': 'Basic ' + basic, 'Content-Type': 'application/x-www-form-urlencoded',
                            'Accept': 'application/json', 'Connection': 'close', 'User-Agent': 'listening-mcp'})
        response = connection.getresponse()
        return response.status, response.read(MAX_ANSWER + 1)
    finally:
        timer.cancel()
        connection.close()


def introspect(resource, token):
    """The subject of `token` when the authorization server answers that it is a live access token of this
    resource's issuer and audience. Raises Refused for every other outcome."""
    try:
        status, body = _ask(resource, token)
    except (OSError, http.client.HTTPException) as error:
        raise Refused(503, 'the authorization server did not answer (%s)' % error.__class__.__name__) from None
    if status != 200:
        raise Refused(503, 'the authorization server answered HTTP %d' % status)
    try:
        if len(body) > MAX_ANSWER:
            raise ValueError
        claims = json.loads(body.decode('utf-8'), parse_constant=_reject_constant, object_pairs_hook=_no_duplicates)
        if not isinstance(claims, dict):
            raise ValueError
    except (ValueError, RecursionError):
        raise Refused(503, 'the authorization server\'s answer is not an introspection response') from None
    if claims.get('active') is not True:
        raise Refused(401, 'not active')
    kind = claims.get('token_type')
    if kind is not None and not (isinstance(kind, str) and kind.lower() == 'bearer'):
        raise Refused(401, 'not an access token')        # a refresh token must never work as a bearer
    if claims.get('iss') != resource.issuer or not isinstance(claims.get('iss'), str):
        raise Refused(401, 'another issuer')
    audience = claims.get('aud')
    if not (audience == resource.audience if isinstance(audience, str)
            else isinstance(audience, list) and any(isinstance(a, str) and a == resource.audience for a in audience)):
        raise Refused(401, 'another audience')
    expiry = claims.get('exp')
    now = time.time()
    if not _number(expiry) or not expiry > now:
        raise Refused(401, 'expired or without expiry')
    if 'nbf' in claims and not (_number(claims['nbf']) and claims['nbf'] <= now):
        raise Refused(401, 'not valid yet')
    subject = claims.get('sub')
    if not isinstance(subject, str) or not subject:
        raise Refused(401, 'no subject')
    return subject


def _number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value)


def resource_names(path):
    """The names of the resources in the configuration at `path`, without checking it (no secret is needed)."""
    try:
        with open(path, encoding='utf-8') as source:
            items = json.load(source)['resources']
        return [item['name'] for item in items]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise ConfigError('--public-config %s cannot be read: %s' % (path, error.__class__.__name__)) from None


# ================================================================================================ budgets

def budget_key(address):
    """The key of a client address in the budgets: an IPv6 address counts with its whole /64, which one host can
    usually choose from freely."""
    if address.version == 6:
        return str(ipaddress.IPv6Network((int(address), 64), strict=False))
    return str(address)


class Budget:
    """At most `limit` counted requests per key in any WINDOW_SECONDS, kept in memory."""

    def __init__(self, limit):
        self.limit, self.lock, self.times, self.swept = limit, threading.Lock(), {}, time.monotonic()

    def take(self, key):
        """Count one request of `key`: 0 when it is within the budget, otherwise the seconds until it is again
        (and the request is not counted, so waiting is enough)."""
        now = time.monotonic()
        with self.lock:
            if now - self.swept > WINDOW_SECONDS:
                self.swept = now
                for stale in [k for k, times in self.times.items() if times[-1] <= now - WINDOW_SECONDS]:
                    del self.times[stale]
            times = self.times.setdefault(key, collections.deque())
            while times and times[0] <= now - WINDOW_SECONDS:
                times.popleft()
            if len(times) >= self.limit:
                return max(1, math.ceil(times[0] + WINDOW_SECONDS - now))
            times.append(now)
            return 0

    def wait(self, key):
        """The seconds until `key` is within the budget again (0 when it is), counting nothing."""
        now = time.monotonic()
        with self.lock:
            times = self.times.get(key) or ()
            live = [t for t in times if t > now - WINDOW_SECONDS]
            return max(1, math.ceil(live[0] + WINDOW_SECONDS - now)) if len(live) >= self.limit else 0

    def give_back(self, key):
        """Uncount the latest request of `key` (a token that turned out to be valid was no failure)."""
        with self.lock:
            times = self.times.get(key)
            if times:
                times.pop()
                if not times:
                    del self.times[key]
