#!/usr/bin/env python3
"""Listening Room's MCP service: read the library, compose stations and rooms, and play on a desktop session.

    mcp_service.py serve --listen HOST:PORT --state DIR [--allow CIDR]... [--trusted-proxy CIDR]... [--allow-origin O]...
                         [--public-listen HOST:PORT --public-config FILE]
    mcp_service.py token add NAME --state DIR (--grants LIST [--target T]... | --desktop SESSION)
    mcp_service.py token revoke NAME --state DIR
    mcp_service.py token list --state DIR
    mcp_service.py identity add NAME --state DIR --resource RESOURCE --subject SUB --grants LIST [--target T]...
    mcp_service.py identity revoke NAME --state DIR
    mcp_service.py identity list --state DIR
    mcp_service.py bridge --service BASE_URL --token-file F

`serve` speaks MCP Streamable HTTP on POST /mcp (plain JSON answers, no sessions) and accepts desktop links on
GET /desktop/link (a WebSocket). The order of checks on every request is the point of the design:

  1. reach: a Cloudflare header, a client outside the allowlist (loopback only by default) or an Origin that is not
     allowed gets 403;
  2. authentication: the bearer token's SHA-256 is looked up in the state directory, read again on every request,
     and a missing, unknown, revoked or wrong-kind token gets 401 before the body is parsed;
  3. the body: at most 64 KiB, one JSON-RPC 2.0 object (no batch, duplicate key or NaN);
  4. a tool call: the token must carry the tool's grant (TOOLS below), and a perform target must be named in the
     token; only then are the arguments read.

`--public-listen` adds a second listener for claude.ai and ChatGPT (PublicHandler below, mcp_public.py and
docs/plans/listening-room-public-mcp.md). It shares the state and the desktop links with the first and no
credential: it serves only the configured resources and their RFC 9728 metadata, and accepts only an OAuth access
token that the authorization server confirms on every request, of a subject enrolled with `identity add`.

Jellyfin comes from JELLYFIN_URL, JELLYFIN_TOKEN and JELLYFIN_USER_ID. No answer or log line contains a token.
"""
import argparse
import http.server
import ipaddress
import json
import logging
import os
from pathlib import Path
import signal
import socket
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request

import link_protocol as protocol
import mcp_public
import mcp_store
from mcp_store import GRANTS, StoreError

VERSION = '2.12.0'
PROTOCOL_VERSIONS = ('2025-06-18', '2025-03-26')
MAX_BODY = 64 * 1024
DRAIN_LIMIT = 256 * 1024      # after a refusal, at most this much of an unread body is discarded (never parsed)
LINGER_SECONDS = 2
REQUEST_TIMEOUT = 30          # socket timeout before a link upgrade
BODY_SECONDS = 10             # a whole request body must arrive within this
HEAD_BODY_SECONDS = 30        # a request's head and body must both arrive within this of its start
MAX_CONNECTIONS = 1024        # concurrent connections, desktop links included; more are closed at once
DESKTOP_TIMEOUT = 8           # a connected desktop that does not answer is unavailable after this (plan: 10 s)
HELLO_TIMEOUT = 10
STATUS_KEYS = ('available', 'room', 'room_id', 'playing', 'music', 'atmosphere', 'title', 'station')

log = logging.getLogger('listening-mcp')


class ToolError(Exception):
    """A tool's refusal or failure, returned as a result with isError."""


class InvalidRequest(ValueError):
    pass


# ================================================================================================ the desktop links

class Link:
    """One connected desktop session. Requests wait for their response, at most DESKTOP_TIMEOUT seconds."""

    def __init__(self, session, sha256, connection):
        self.session, self.sha256, self.connection = session, sha256, connection
        # Writes go through a duplicate with a short timeout, so a desktop that stops reading holds a writer (and
        # the lock) for at most DESKTOP_TIMEOUT; reads keep the long silence timeout on the original.
        # The service itself speaks plain TCP (TLS ends at the Gateway); a TLS socket cannot be duplicated, so one
        # handed in by a TLS front end is written directly and its writes keep the read timeout.
        if isinstance(connection, ssl.SSLSocket):
            self.writer = connection
        else:
            self.writer = connection.dup()
            self.writer.settimeout(DESKTOP_TIMEOUT)
        self.status = {'available': False}
        self.pending = {}
        self.lock = threading.Lock()          # pending and counter
        self.write_lock = threading.Lock()    # one frame at a time on the wire
        self.closed = threading.Event()
        self.counter = 0

    def send(self, opcode, payload):
        if not self.write_lock.acquire(timeout=DESKTOP_TIMEOUT):
            raise TimeoutError('the desktop link is not taking writes')
        try:
            self.writer.sendall(protocol.frame(opcode, payload, mask=False))
        finally:
            self.write_lock.release()

    def request(self, op, args):
        with self.lock:
            self.counter += 1
            identity = 'q%d' % self.counter
            waiter = self.pending[identity] = [threading.Event(), None]
        try:
            self.send(protocol.TEXT, json.dumps({'type': 'request', 'id': identity, 'op': op, 'args': args}))
        except OSError:
            self.close()
        try:
            if not waiter[0].wait(DESKTOP_TIMEOUT) or waiter[1] is None:
                raise ToolError('desktop:%s is unavailable: it did not answer within %d s' % (self.session, DESKTOP_TIMEOUT))
            return waiter[1]
        finally:
            with self.lock:
                self.pending.pop(identity, None)

    def answered(self, message):
        with self.lock:
            waiter = self.pending.get(message.get('id'))
        if waiter:
            waiter[1] = message
            waiter[0].set()

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        try:
            self.send(protocol.CLOSE, b'\x03\xe8')
        except OSError:
            pass
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        if self.writer is not self.connection:
            self.writer.close()
        with self.lock:
            waiters = list(self.pending.values())
        for waiter in waiters:
            waiter[0].set()


class Links:
    def __init__(self, store):
        self.store, self.lock, self.by_session = store, threading.Lock(), {}

    def register(self, link):
        with self.lock:
            older, self.by_session[link.session] = self.by_session.get(link.session), link
        if older:
            older.close()          # a newer link for the same session replaces the older one

    def remove(self, link):
        with self.lock:
            if self.by_session.get(link.session) is link:
                del self.by_session[link.session]

    def get(self, session):
        """The live link of `session`, or None. A link whose desktop token was revoked is closed here."""
        with self.lock:
            link = self.by_session.get(session)
        try:
            live = link is not None and self.store.live(link.sha256)
        except StoreError:
            live = False
        if link and (link.closed.is_set() or not live):
            link.close()
            self.remove(link)
            return None
        return link


# ================================================================================================ tools

class Tool:
    def __init__(self, name, grant, description, properties, required, handler):
        self.name, self.grant, self.handler = name, grant, handler
        self.listing = {'name': name, 'description': description,
                        'inputSchema': {'type': 'object', 'properties': properties, 'required': list(required)},
                        '_meta': {'listening-room/grant': grant}}


def _text(arguments, key, required=True, limit=300):
    value = arguments.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ToolError('%s must be a non-empty string' % key)
    return value.strip()


def _target(context, arguments):
    """The perform or status target, which the token must name. Checked after the grant, before anything else."""
    target = arguments.get('target')
    if not isinstance(target, str) or not mcp_store.TARGET.fullmatch(target):
        raise ToolError('target must be desktop:<session> or station:<id> and granted to this token')
    if target not in context.entry.get('targets', []):
        raise ToolError('target %s is not granted to this token' % target)
    return target


def _desktop(context, target):
    if target.startswith('station:'):
        raise ToolError('%s is unavailable: station streams are not provided yet (O18S)' % target)
    link = context.links.get(target.split(':', 1)[1])
    if not link or not link.status.get('available', False):
        raise ToolError('%s is unavailable: the desktop is off, its link is not connected or its session is not '
                        'running' % target)
    return link


def _perform(context, link, op, args):
    answer = link.request(op, args)
    if not answer.get('ok'):
        raise ToolError('desktop:%s did not %s: %s' % (link.session, op, str(answer.get('error') or 'refused')[:300]))
    result = answer.get('result') if isinstance(answer.get('result'), dict) else {}
    return {'target': 'desktop:' + link.session, 'done': op,
            'status': {k: v for k, v in result.items() if k in STATUS_KEYS and _scalar(v)}}


def _scalar(value):
    return value is None or isinstance(value, (str, bool, int, float))


def list_stations(context, arguments):
    return {'stations': [context.store.describe_station(s) for s in context.store.stations()]}


def list_rooms(context, arguments):
    return {'rooms': [context.store.describe_room(r) for r in context.store.rooms()],
            'built_in': [{'room_id': r['id'], 'name': r['name'], 'subtitle': r['subtitle'],
                          'description': r['description']} for r in mcp_store.ROOM_TEMPLATES.values()]}


def search_library(context, arguments):
    query = _text(arguments, 'query', limit=200)
    base, token, user = (os.environ.get(key, '').strip() for key in ('JELLYFIN_URL', 'JELLYFIN_TOKEN', 'JELLYFIN_USER_ID'))
    if not (base.startswith(('http://', 'https://')) and token and user):
        raise ToolError('the library is not configured on the service (JELLYFIN_URL, JELLYFIN_TOKEN, JELLYFIN_USER_ID)')
    import http_fetch
    import online_services
    params = {'UserId': user, 'SearchTerm': query, 'IncludeItemTypes': 'MusicAlbum,Playlist,Audio',
              'Recursive': 'true', 'Limit': 30, 'Fields': 'Genres,RunTimeTicks', 'EnableTotalRecordCount': 'false'}
    request = urllib.request.Request(base.rstrip('/') + '/Items?' + urllib.parse.urlencode(params),
                                     headers={'X-Emby-Token': token, 'Accept': 'application/json',
                                              'User-Agent': 'listening-mcp/' + VERSION})
    try:
        data = http_fetch.fetch_json(request, 8, 4 * 1024 * 1024, direct=True)
        rows = data['Items']
        if not isinstance(rows, list):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise ToolError('the library cannot be reached; try again later') from None
    items = []
    for row in rows[:30]:
        reference = online_services._jf_item(row)
        if reference and reference['type'] in ('MusicAlbum', 'Playlist', 'Audio'):
            short = {key: reference[key] for key in ('provider', 'id', 'type', 'name', 'artist', 'album')
                     if reference.get(key)}
            items.append(dict(short, duration=reference.get('duration'),
                              source={'source_id': 'library', 'reference': short}))
    return {'items': items}


def session_status(context, arguments):
    target = _target(context, arguments)
    if target.startswith('station:'):
        return {'target': target, 'available': False, 'reason': 'station streams are not provided yet (O18S)'}
    link = context.links.get(target.split(':', 1)[1])
    if not link:
        return {'target': target, 'available': False, 'reason': 'the desktop is off or its link is not connected'}
    status = {k: v for k, v in link.status.items() if k in STATUS_KEYS and _scalar(v)}
    return {'target': target, 'available': bool(link.status.get('available', False)), 'status': status}


def create_station(context, arguments):
    station = context.store.create_station(_text(arguments, 'name'), arguments.get('sources'))
    return context.store.describe_station(station)


def create_room(context, arguments):
    room = context.store.create_room(_text(arguments, 'name'), _text(arguments, 'room_id', limit=100),
                                     _text(arguments, 'station_id', required=False, limit=100))
    return context.store.describe_room(room)


def update_station(context, arguments):
    station = context.store.update_station(_text(arguments, 'id', limit=100), _text(arguments, 'name', required=False),
                                           arguments.get('sources'))
    return context.store.describe_station(station)


def delete_station(context, arguments):
    identity = _text(arguments, 'id', limit=100)
    context.store.delete_station(identity)
    return {'deleted': identity}


def play(context, arguments):
    target = _target(context, arguments)
    station_id = _text(arguments, 'station_id', required=False, limit=100)
    room_id = _text(arguments, 'room_id', required=False, limit=100)
    if (station_id is None) == (room_id is None):
        raise ToolError('give station_id or room_id')
    definition = context.store.play_definition(station_id, room_id)
    return _perform(context, _desktop(context, target), 'play', definition)


def transport(context, arguments):
    target = _target(context, arguments)
    action = arguments.get('action')
    if action not in protocol.TRANSPORT_ACTIONS:
        raise ToolError('action is one of ' + ', '.join(protocol.TRANSPORT_ACTIONS))
    return _perform(context, _desktop(context, target), 'transport', {'action': action})


TARGET_PROPERTY = {'type': 'string', 'description': 'desktop:<session> (or station:<id>, unavailable until station '
                                                    'streams exist); the token must name it'}
TOOLS = {tool.name: tool for tool in (
    Tool('list_stations', 'read', 'The stations saved on the service, each with its sources and a Play here link.',
         {}, (), list_stations),
    Tool('list_rooms', 'read', 'The rooms composed on the service, and the built-in rooms a room can start from.',
         {}, (), list_rooms),
    Tool('search_library', 'read', 'Search the music library (Jellyfin) for albums, playlists and tracks. Each item '
         'carries a ready station source.', {'query': {'type': 'string'}}, ('query',), search_library),
    Tool('session_status', 'read', 'Whether a desktop session is connected and what it plays. Starts nothing.',
         {'target': TARGET_PROPERTY}, ('target',), session_status),
    Tool('create_station', 'compose', 'Save a new station. Sources use the app\'s ids: library with a Jellyfin '
         'reference (from search_library), youtube-video or twitch-channel with a url. Each source reports '
         'may_leave (only library sources may reach a stream others hear). Plays nothing.',
         {'name': {'type': 'string'}, 'sources': {'type': 'array', 'items': {'type': 'object'}}},
         ('name', 'sources'), create_station),
    Tool('create_room', 'compose', 'Save a new room from a built-in room (room_id from list_rooms), optionally with '
         'a saved station as its music. Plays nothing.',
         {'name': {'type': 'string'}, 'room_id': {'type': 'string'}, 'station_id': {'type': 'string'}},
         ('name', 'room_id'), create_room),
    Tool('play', 'perform', 'Play a saved station or room on a granted desktop session.',
         {'target': TARGET_PROPERTY, 'station_id': {'type': 'string'}, 'room_id': {'type': 'string'}},
         ('target',), play),
    Tool('transport', 'perform', 'Pause, resume, skip to the next track or stop on a granted desktop session.',
         {'target': TARGET_PROPERTY, 'action': {'type': 'string', 'enum': list(protocol.TRANSPORT_ACTIONS)}},
         ('target', 'action'), transport),
    Tool('update_station', 'configure', 'Rename a saved station or replace its sources.',
         {'id': {'type': 'string'}, 'name': {'type': 'string'}, 'sources': {'type': 'array', 'items': {'type': 'object'}}},
         ('id',), update_station),
    Tool('delete_station', 'configure', 'Remove a saved station.', {'id': {'type': 'string'}}, ('id',), delete_station),
)}
assert all(tool.grant in GRANTS for tool in TOOLS.values())


class Context:
    """One authenticated request: `entry` carries its grants and targets, `tools` is the catalogue it may see."""

    def __init__(self, store, links, entry, tools=TOOLS):
        self.store, self.links, self.entry, self.tools = store, links, entry, tools


# ================================================================================================ JSON-RPC

def _no_duplicates(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise InvalidRequest('duplicate key')
    return dict(pairs)


def _no_constant(name):
    raise InvalidRequest('%s is not JSON' % name)


def _error(identity, code, message):
    return {'jsonrpc': '2.0', 'id': identity, 'error': {'code': code, 'message': message}}


def handle_rpc(raw, context):
    """(HTTP status, JSON answer or None) for one authenticated body."""
    try:
        message = json.loads(raw.decode('utf-8'), object_pairs_hook=_no_duplicates, parse_constant=_no_constant)
    except InvalidRequest as error:
        return 400, _error(None, -32600, 'Invalid Request: ' + str(error))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return 400, _error(None, -32700, 'Parse error')
    if not isinstance(message, dict):
        return 400, _error(None, -32600, 'Invalid Request: one JSON-RPC object, no batch')
    identity = message.get('id')
    if message.get('jsonrpc') != '2.0' or ('id' in message and (isinstance(identity, bool)
                                                                or not isinstance(identity, (str, int)))):
        return 400, _error(None, -32600, 'Invalid Request')
    if 'method' not in message:
        if 'id' in message and ('result' in message or 'error' in message):
            return 202, None          # a client's answer; this server asks nothing
        return 400, _error(None, -32600, 'Invalid Request')
    method, params = message['method'], message.get('params', {})
    if not isinstance(method, str) or not isinstance(params, dict):
        return 400, _error(identity, -32600, 'Invalid Request')
    if 'id' not in message:
        return 202, None              # notifications need nothing
    if method == 'initialize':
        asked = params.get('protocolVersion')
        result = {'protocolVersion': asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                  'capabilities': {'tools': {'listChanged': False}},
                  'serverInfo': {'name': 'listening-room', 'title': 'Listening Room', 'version': VERSION},
                  'instructions': 'Read the library and compose stations and rooms (Play here links start nothing); '
                                  'play only on desktop sessions this token names. Each tool states its grant.'}
    elif method == 'ping':
        result = {}
    elif method == 'tools/list':
        result = {'tools': [tool.listing for tool in context.tools.values()]}
    elif method == 'tools/call':
        result = call_tool(params, context)
        if result is None:
            return 200, _error(identity, -32602, 'Unknown tool: no tool of that name, so no grant allows it')
    else:
        return 200, _error(identity, -32601, 'Method not found')
    return 200, {'jsonrpc': '2.0', 'id': identity, 'result': result}


def call_tool(params, context):
    tool = context.tools.get(params.get('name')) if isinstance(params.get('name'), str) else None
    if tool is None:
        return None
    if tool.grant not in context.entry.get('grants', []):
        return _tool_error('no %s grant: %s needs the %s grant' % (tool.grant, tool.name, tool.grant))
    arguments = params.get('arguments') or {}
    if not isinstance(arguments, dict):
        return _tool_error('arguments must be an object')
    try:
        value = tool.handler(context, arguments)
    except (ToolError, StoreError) as error:
        return _tool_error(str(error))
    except Exception:
        log.exception('%s failed', tool.name)
        return _tool_error('%s failed on the service' % tool.name)
    return {'content': [{'type': 'text', 'text': json.dumps(value, ensure_ascii=False)}], 'structuredContent': value}


def _tool_error(text):
    return {'content': [{'type': 'text', 'text': text}], 'isError': True}


# ================================================================================================ HTTP

class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'listening-mcp'
    sys_version = ''
    timeout = REQUEST_TIMEOUT       # every read and write before the link upgrade

    def log_message(self, form, *args):
        log.info('%s %s', self.address_string(), form % args)

    def log_request(self, code='-', size='-'):
        # The path only: no header (the token lives there) and no query string.
        log.info('%s %s %s %s', self.address_string(), self.command, self.path.split('?', 1)[0], code)

    # ------------------------------------------------------------------------------------- answers

    def reply(self, status, body=None, headers=(), close=False):
        data = b'' if body is None else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        if body is not None:
            self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        for name, value in headers:
            self.send_header(name, value)
        if close:
            self.send_header('Connection', 'close')
            self.close_connection = True
        self.end_headers()
        self.wfile.write(data)

    def handle_one_request(self):
        # A request has HEAD_BODY_SECONDS overall to arrive, whatever the pace of its bytes (a per-read timeout alone
        # lets a client drip one byte at a time); the server's reaper closes the connection when it runs out.
        self.server.watch(self.connection, HEAD_BODY_SECONDS)
        try:
            super().handle_one_request()
        finally:
            self.server.unwatch(self.connection)

    def arrived(self):
        """The whole request is in: the head-and-body deadline no longer applies."""
        self.server.unwatch(self.connection)

    def refuse(self, status, text, headers=(), body=None):
        """A refusal before the body is read: answer and close. The unread body is never parsed; it is discarded
        for at most LINGER_SECONDS after the answer is sent (a lingering close), so the client's TCP stack does not
        reset the connection before the client reads the answer."""
        self.reply(status, body if body is not None else {'error': text}, headers, close=True)
        try:
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_WR)
            deadline, discarded = time.monotonic() + LINGER_SECONDS, 0
            while discarded < DRAIN_LIMIT and (left := deadline - time.monotonic()) > 0:
                self.connection.settimeout(left)
                chunk = self.connection.recv(65536)
                if not chunk:
                    break
                discarded += len(chunk)
        except OSError:
            pass

    def body(self, length):
        """Exactly `length` bytes within BODY_SECONDS overall, or None."""
        deadline, chunks, left = time.monotonic() + BODY_SECONDS, [], length
        try:
            while left > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self.connection.settimeout(remaining)
                chunk = self.rfile.read1(min(left, 65536))
                if not chunk:
                    return None
                chunks.append(chunk)
                left -= len(chunk)
        except OSError:
            return None
        finally:
            self.connection.settimeout(self.timeout)
        return b''.join(chunks)

    # ------------------------------------------------------------------------------------- reach and authentication

    def client(self):
        """The client's address: the peer, or behind a trusted proxy the right-most X-Forwarded-For hop that is not
        a trusted proxy. None when a hop is not an address."""
        peer = _address(self.client_address[0])
        trusted = self.server.trusted
        if peer is None or not any(peer in net for net in trusted):
            return peer
        hops = [hop.strip() for value in self.headers.get_all('X-Forwarded-For') or [] for hop in value.split(',')]
        hops = [hop for hop in hops if hop]
        for hop in reversed(hops):
            address = _address(hop)
            if address is None or not any(address in net for net in trusted):
                return address
        return _address(hops[0]) if hops else peer

    def reachable(self):
        if any(name.lower().startswith('cf-') for name in self.headers.keys()) or \
                'cloudflare' in (self.headers.get('CDN-Loop') or '').lower():
            self.refuse(403, 'requests through the public tunnel are refused')
            return False
        client = self.client()
        allowed = self.server.allow
        if client is None or not (any(client in net for net in allowed) if allowed else client.is_loopback):
            self.refuse(403, 'this address may not use the service')
            return False
        origin = self.headers.get('Origin')
        if origin is not None and origin not in self.server.origins:
            self.refuse(403, 'origin not allowed')
            return False
        return True

    def authenticated(self, kind):
        """The live token record of `kind`, or None after answering 401."""
        value = self.headers.get('Authorization') or ''
        scheme, _, token = value.partition(' ')
        try:
            entry = self.server.store.token(token, kind) if scheme.lower() == 'bearer' and token and ' ' not in token else None
        except StoreError:
            log.error('the token store is unreadable')
            self.refuse(500, 'the service cannot read its token store')
            return None
        if entry is None:
            self.refuse(401, 'a valid %s token is required' % kind, [('WWW-Authenticate', 'Bearer realm="listening-room"')])
        return entry

    def gate(self, kind):
        return self.authenticated(kind) if self.reachable() else None

    # ------------------------------------------------------------------------------------- routes

    def framed(self):
        """Refuse a body whose length a proxy and this server could read differently (request smuggling)."""
        if self.headers.get('Transfer-Encoding') is not None or len(self.headers.get_all('Content-Length') or []) > 1:
            self.refuse(400, 'send one Content-Length and no Transfer-Encoding')
            return False
        return True

    def do_POST(self):
        path = self.path.split('?', 1)[0]
        if not self.framed():
            return
        if path != '/mcp':
            return self.refuse(404, 'not found')
        entry = self.gate('client')
        if entry is not None:
            self.rpc(Context(self.server.store, self.server.links, entry))

    def rpc(self, context):
        """Read and answer the JSON-RPC body of a request that is already authenticated."""
        version = self.headers.get('MCP-Protocol-Version')
        if version is not None and version not in PROTOCOL_VERSIONS:
            return self.refuse(400, 'unsupported MCP-Protocol-Version')
        try:
            length = int(self.headers.get('Content-Length', ''))
        except ValueError:
            return self.refuse(411, 'Content-Length is required')
        if length > MAX_BODY or length < 0:
            return self.refuse(413, '', body=_error(None, -32600, 'Invalid Request: the body is over 64 KiB'))
        raw = self.body(length)
        if raw is None:
            self.close_connection = True
            return
        self.arrived()
        status, answer = handle_rpc(raw, context)
        self.reply(status, answer)

    def do_GET(self):
        path, _, query = self.path.partition('?')
        if not self.framed():
            return
        self.arrived()
        if path == '/desktop/link':
            entry = self.gate('desktop')
            if entry is not None:
                self.desktop_link(entry)
        elif path == '/desktop/play':
            entry = self.gate('desktop')
            if entry is not None:
                self.play_here(query)
        elif path == '/mcp':
            if self.gate('client') is not None:
                self.refuse(405, 'POST JSON-RPC to /mcp; this service opens no event stream', [('Allow', 'POST')])
        elif path == '/healthz':
            self.reply(200, {'ok': True})
        else:
            self.refuse(404, 'not found')

    def do_DELETE(self):
        if self.framed() and self.gate('client') is not None:
            self.refuse(405, 'this service keeps no MCP sessions', [('Allow', 'POST')])

    do_PUT = do_PATCH = do_DELETE

    def play_here(self, query):
        """A Play here link's definition, for the desktop session that opened it. Starts nothing anywhere."""
        values = urllib.parse.parse_qs(query)
        station, room = values.get('station', [None])[0], values.get('room', [None])[0]
        if (station is None) == (room is None):
            return self.reply(400, {'error': 'give station or room'})
        try:
            self.reply(200, self.server.store.play_definition(station, room))
        except StoreError as error:
            self.reply(404, {'error': str(error)})

    # ------------------------------------------------------------------------------------- the desktop link

    def desktop_link(self, entry):
        key = self.headers.get('Sec-WebSocket-Key', '')
        if ('websocket' not in (self.headers.get('Upgrade') or '').lower()
                or self.headers.get('Sec-WebSocket-Version') != '13' or len(key) != 24):
            return self.refuse(400, 'a WebSocket upgrade (version 13) is required')
        self.send_response(101)
        self.send_header('Upgrade', 'websocket')
        self.send_header('Connection', 'Upgrade')
        self.send_header('Sec-WebSocket-Accept', protocol.accept_key(key))
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        connection = self.connection
        link = Link(entry['session'], entry['sha256'], connection)   # the session comes from the token, never the hello
        registered = False
        try:
            connection.settimeout(HELLO_TIMEOUT)
            while True:
                opcode, payload = protocol.read_message(self.rfile, True, lambda data: link.send(protocol.PONG, data))
                if opcode == protocol.CLOSE:
                    break
                if opcode != protocol.TEXT:
                    continue
                message = json.loads(payload)
                if not isinstance(message, dict):
                    continue
                kind = message.get('type')
                if not registered:
                    if kind != 'hello' or message.get('protocol') != protocol.PROTOCOL:
                        break
                    link.status = _status(message.get('status'))
                    self.server.links.register(link)
                    registered = True
                    connection.settimeout(protocol.SILENCE_SECONDS)
                    threading.Thread(target=self.pinger, args=(link,), daemon=True).start()
                    log.info('desktop:%s linked from %s', link.session, self.address_string())
                elif kind == 'status':
                    link.status = _status(message.get('status'))
                elif kind == 'response':
                    link.answered(message)
        except (EOFError, OSError, ValueError):
            pass
        finally:
            self.server.links.remove(link)
            link.close()
            if registered:
                log.info('desktop:%s link closed', link.session)

    @staticmethod
    def pinger(link):
        while not link.closed.wait(protocol.PING_SECONDS):
            try:
                link.send(protocol.PING, b'')
            except OSError:
                link.close()


class PublicHandler(Handler):
    """The public listener (O19O). Every path but the configured resources and their metadata is 404, whatever
    the credential. On a resource the order is: the client address (rate limits and logs only, never a
    permission), the Origin, the access token (introspected on every request; a LAN token is refused here without
    being sent anywhere), the identity enrolled for that subject, and only then the method and the body."""

    seen = None

    def address_string(self):
        return self.seen or super().address_string()

    def do_GET(self):
        path = self.path.split('?', 1)[0]
        if not self.framed():
            return
        public = self.server.public
        resource, document = public.resources.get(path), public.documents.get(path)
        if resource is None and document is None:
            return self.refuse(404, 'not found')
        client = self.client()
        if client is None:
            return self.refuse(400, 'the forwarded client address is not an address')
        self.seen = str(client)
        if not self.server.first_logged:
            # Once, so the operator can check --trusted-proxy against a request whose origin is known.
            self.server.first_logged = True
            log.info('first public request: client address %s, peer %s', self.seen, self.client_address[0])
        origin = self.headers.get('Origin')
        if origin is not None and origin not in self.server.origins:
            return self.refuse(403, 'origin not allowed')
        if document is not None:
            if self.within(public.anonymous, self.seen):
                if self.command == 'GET':
                    self.refuse(200, '', body=document)      # answered and closed: a body sent along is never read
                else:
                    self.refuse(405, 'GET the metadata document', [('Allow', 'GET')])
            return
        entry = self.identified(resource)
        if entry is None:
            return
        if self.command != 'POST':
            return self.refuse(405, 'POST JSON-RPC to this resource; it opens no event stream and keeps no '
                                    'session', [('Allow', 'POST')])
        self.rpc(Context(self.server.store, self.server.links, entry, self.server.catalogues[resource.name]))

    do_POST = do_PUT = do_PATCH = do_DELETE = do_GET

    def do_HEAD(self):
        if self.framed():
            self.refuse(404, 'not found')

    do_OPTIONS = do_TRACE = do_CONNECT = do_HEAD

    def within(self, budget, key):
        """Count this request against `budget`; False after answering 429."""
        wait = budget.take(key)
        if wait:
            self.refuse(429, 'too many requests; try again later', [('Retry-After', str(wait))])
        return not wait

    def identified(self, resource):
        """The grants and targets this request holds on `resource`, or None after refusing it."""
        public, store = self.server.public, self.server.store
        scheme, _, token = (self.headers.get('Authorization') or '').partition(' ')
        if scheme.lower() != 'bearer' or not token.strip():
            if self.within(public.anonymous, self.seen):
                self.refuse(401, 'an access token is required', [('WWW-Authenticate', 'Bearer ' + resource.challenge)])
            return None
        # The failed budget is taken before the authorization server is asked and given back only when the token
        # is valid and its subject enrolled. So an address over it causes no introspection call, also under
        # concurrent requests, and a valid token of an account nobody enrolled cannot ask without limit either.
        if not self.within(public.failed, self.seen):
            return None
        try:
            if len(token) > mcp_public.MAX_TOKEN or not mcp_public.TOKEN.fullmatch(token):
                raise mcp_public.Refused(401, 'not a bearer token')
            if store.known_token(token):
                raise mcp_public.Refused(401, 'a LAN token')
            if not resource.shaped(token):
                raise mcp_public.Refused(401, 'not the shape of an access token (bearer_shape)')
            wait = public.still_over(resource, token)
            if wait:                     # over its identity's budget a moment ago and still: refused unasked
                public.failed.give_back(self.seen)
                self.refuse(429, 'too many requests; try again later', [('Retry-After', str(wait))])
                return None
            subject = public.introspect(resource, token)
            identity = store.identity(resource.name, subject)
            if identity is not None:
                public.failed.give_back(self.seen)
                if not self.within(public.requests, (resource.name, subject)):
                    public.remember_over(resource, token, subject)
                    return None
        except mcp_public.Refused as error:
            log.info('%s: token refused on %s: %s', self.seen, resource.name, error.reason)
            if not error.asked:          # the local cap: nothing was asked, so nothing failed for this address
                public.failed.give_back(self.seen)
                self.refuse(503, 'the service is busy; try again shortly', [('Retry-After', '1')])
            elif error.status == 503:
                self.refuse(503, 'the access token cannot be checked now; try again later')
            else:
                self.refuse(401, 'a valid access token for this resource is required',
                            [('WWW-Authenticate', 'Bearer error="invalid_token", ' + resource.challenge)])
            return None
        except StoreError:
            log.error('the state directory is unreadable')
            self.refuse(500, 'the service cannot read its state')
            return None
        if identity is None:
            log.info('%s: subject %r is not enrolled on %s', self.seen, subject, resource.name)
            self.refuse(403, 'this account is not enrolled for this resource')
            return None
        return {'name': identity.get('name'), 'targets': identity.get('targets') or [],
                'grants': [grant for grant in identity.get('grants') or [] if grant in resource.grants]}


def _status(value):
    value = value if isinstance(value, dict) else {}
    status = {k: v for k, v in value.items() if k in STATUS_KEYS and _scalar(v)}
    status['available'] = value.get('available') is True
    return status


def _address(text):
    try:
        address = ipaddress.ip_address(str(text).strip().strip('[]'))
    except ValueError:
        return None
    return address.ipv4_mapped or address if address.version == 6 else address


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address, store, allow, trusted, origins, public=None, links=None):
        """The LAN listener, or with `public` (and the LAN listener's `links`) the public one."""
        host, port = address
        self.address_family = socket.AF_INET6 if ':' in host else socket.AF_INET
        self.store, self.allow, self.trusted, self.origins = store, allow, trusted, set(origins)
        self.links = links if links is not None else Links(store)
        self.public, self.first_logged = public, False
        if public:
            self.catalogues = {resource.name: {name: tool for name, tool in TOOLS.items() if tool.grant in resource.grants}
                               for resource in public.resources.values()}
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.deadlines, self.deadlines_lock = {}, threading.Lock()
        super().__init__((host, port), PublicHandler if public else Handler)
        threading.Thread(target=self.reap, name='deadlines', daemon=True).start()

    def watch(self, connection, seconds):
        with self.deadlines_lock:
            self.deadlines[connection] = time.monotonic() + seconds

    def unwatch(self, connection):
        with self.deadlines_lock:
            self.deadlines.pop(connection, None)

    def reap(self):
        while True:
            time.sleep(.5)
            now = time.monotonic()
            with self.deadlines_lock:
                late = [c for c, deadline in self.deadlines.items() if deadline <= now]
                for connection in late:
                    del self.deadlines[connection]
            for connection in late:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)          # full: close at once rather than start another thread
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        log.warning('a request from %s failed: %s', client_address[0], sys.exc_info()[1].__class__.__name__)


# ================================================================================================ the stdio bridge

def bridge(service, token_file):
    """Relay JSON-RPC lines from stdin to POST /mcp with the token, and the answers to stdout (Claude Desktop)."""
    import http.client
    import ssl
    parts = protocol.service_url(service)
    if parts.scheme not in ('http', 'https'):
        raise protocol.ConfigError('--service must be an https:// URL')
    token = protocol.read_token(token_file)
    path = parts.path.rstrip('/') + '/mcp'
    context = ssl.create_default_context() if parts.scheme == 'https' else None
    for line in sys.stdin.buffer:
        line = line.strip()
        if not line:
            continue
        try:
            identity = json.loads(line).get('id')
        except (ValueError, AttributeError):
            identity = None
        headers = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream',
                   'Authorization': 'Bearer ' + token}
        try:
            if context:
                connection = http.client.HTTPSConnection(parts.hostname, parts.port or 443, context=context, timeout=30)
            else:
                connection = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=30)
            try:
                connection.request('POST', path, line, headers)
                response = connection.getresponse()
                status, body = response.status, response.read()
            finally:
                connection.close()
        except (OSError, http.client.HTTPException) as error:
            print('listening-mcp bridge: the service cannot be reached: %s' % error.__class__.__name__, file=sys.stderr)
            _answer(identity, -32000, 'the Listening Room service cannot be reached')
            continue
        if status == 401:
            print('listening-mcp bridge: the service refused the token (HTTP 401)', file=sys.stderr)
            _answer(identity, -32001, 'the service refused the token (HTTP 401)')
            continue
        try:
            message = json.loads(body) if body.strip() else None
        except ValueError:
            message = None
        if isinstance(message, dict) and ('result' in message or 'error' in message):
            sys.stdout.write(json.dumps(message, ensure_ascii=False) + '\n')
            sys.stdout.flush()
        elif status >= 300:
            _answer(identity, -32000, 'the service answered HTTP %d' % status)
    return 0


def _answer(identity, code, text):
    if identity is not None:
        sys.stdout.write(json.dumps(_error(identity, code, text)) + '\n')
        sys.stdout.flush()


# ================================================================================================ command line

def _networks(values, option):
    try:
        return [ipaddress.ip_network(value, strict=False) for value in values]
    except ValueError as error:
        raise SystemExit('%s: %s' % (option, error))


def _listen(value, option='--listen'):
    host, _, port = value.rpartition(':')
    host = host.strip('[]')
    if not host or not port.isdigit():
        raise SystemExit('%s is HOST:PORT' % option)
    return host, int(port)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='listening-mcp', description='Listening Room MCP service')
    commands = parser.add_subparsers(dest='command', required=True)
    serve = commands.add_parser('serve', help='run the service')
    serve.add_argument('--listen', required=True, help='HOST:PORT')
    serve.add_argument('--state', required=True, help='the state directory (tokens, stations, rooms)')
    serve.add_argument('--allow', action='append', default=[], help='client CIDR (repeat); default loopback only')
    serve.add_argument('--trusted-proxy', action='append', default=[], help='proxy CIDR whose X-Forwarded-For counts')
    serve.add_argument('--allow-origin', action='append', default=[], help='an Origin header value to accept')
    serve.add_argument('--public-listen', metavar='HOST:PORT', help='a second listener for claude.ai and ChatGPT: '
                       'OAuth access tokens only, and only the resources of --public-config')
    serve.add_argument('--public-config', metavar='FILE', help='the public resources (JSON, no secret in it)')
    token = commands.add_parser('token', help='manage tokens')
    token_commands = token.add_subparsers(dest='action', required=True)
    add = token_commands.add_parser('add', help='issue a token (prints it once, as JSON)')
    add.add_argument('name')
    add.add_argument('--state', required=True)
    kind = add.add_mutually_exclusive_group(required=True)
    kind.add_argument('--grants', help='a client token: comma-separated from ' + ','.join(GRANTS) + ' (may be empty)')
    kind.add_argument('--desktop', metavar='SESSION', help='a desktop token for this session')
    add.add_argument('--target', action='append', default=[], help='desktop:<session> or station:<id> (repeat)')
    for name in ('revoke', 'list'):
        sub = token_commands.add_parser(name)
        if name == 'revoke':
            sub.add_argument('name')
        sub.add_argument('--state', required=True)
    identity = commands.add_parser('identity', help='manage who may use the public listener')
    identity_commands = identity.add_subparsers(dest='action', required=True)
    enrol = identity_commands.add_parser('add', help='enrol an OAuth subject of one public resource')
    enrol.add_argument('name')
    enrol.add_argument('--state', required=True)
    enrol.add_argument('--resource', required=True, help='the resource\'s name in the public configuration')
    enrol.add_argument('--subject', required=True, help='the sub of the account\'s access tokens')
    enrol.add_argument('--grants', required=True, help='comma-separated from ' + ','.join(GRANTS) + ' (may be '
                       'empty); the resource\'s ceiling still applies')
    enrol.add_argument('--target', action='append', default=[], help='desktop:<session> or station:<id> (repeat)')
    enrol.add_argument('--public-config', metavar='FILE', help='the service\'s public configuration: refuse a '
                       'resource it does not name')
    for name in ('revoke', 'list'):
        sub = identity_commands.add_parser(name)
        if name == 'revoke':
            sub.add_argument('name')
        sub.add_argument('--state', required=True)
    relay = commands.add_parser('bridge', help='stdio to the service, for Claude Desktop')
    relay.add_argument('--service', required=True)
    relay.add_argument('--token-file', required=True)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s', stream=sys.stderr)
    try:
        if args.command == 'bridge':
            return bridge(args.service, args.token_file)
        store = mcp_store.Store(args.state)
        if args.command == 'token':
            return token_command(store, args)
        if args.command == 'identity':
            return identity_command(store, args)
        if (args.public_listen is None) != (args.public_config is None):
            raise mcp_public.ConfigError('--public-listen and --public-config are given together or not at all')
        public = mcp_public.load(args.public_config) if args.public_config else None
        if public:
            names = {resource.name for resource in public.resources.values()}
            for record in store.list_identities():
                if isinstance(record, dict) and not record.get('revoked') and record.get('resource') not in names:
                    log.warning('identity %s is enrolled on %r, which the public configuration does not name',
                                record.get('name'), record.get('resource'))
        trusted = _networks(args.trusted_proxy, '--trusted-proxy')
        server = Server(_listen(args.listen), store, _networks(args.allow, '--allow'), trusted, args.allow_origin)
        if public:
            outside = Server(_listen(args.public_listen, '--public-listen'), store, [], trusted, args.allow_origin,
                             public, server.links)
    except protocol.ConfigError as error:
        print('listening-mcp: ' + error.message, file=sys.stderr)
        return 2
    except (mcp_public.ConfigError, OSError) as error:
        print('listening-mcp: %s' % error, file=sys.stderr)
        return 2
    except StoreError as error:
        print('listening-mcp: %s' % error, file=sys.stderr)
        return 1
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    log.info('serving MCP on %s (state %s, allow %s)', args.listen, Path(args.state),
             ', '.join(args.allow) or 'loopback only')
    if public:
        log.info('serving the public resources %s on %s', ', '.join(sorted(public.resources)), args.public_listen)
        threading.Thread(target=outside.serve_forever, name='public', daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def token_command(store, args):
    if args.action == 'add':
        grants = [] if args.grants is None else [g.strip() for g in args.grants.split(',') if g.strip()]
        if args.desktop is not None and args.target:
            raise StoreError('a desktop token carries no targets')
        token, record = store.add_token(args.name, grants, args.target, args.desktop)
        print(json.dumps(dict(record, token=token)))
    elif args.action == 'revoke':
        store.revoke_token(args.name)
        print(json.dumps({'revoked': args.name}))
    else:
        for record in store.list_tokens():
            print(json.dumps(record))
    return 0


def identity_command(store, args):
    if args.action == 'add':
        grants = [g.strip() for g in args.grants.split(',') if g.strip()]
        if args.public_config is None:
            print('listening-mcp: note: --public-config was not given, so %r is not checked against the '
                  'service\'s resources' % args.resource, file=sys.stderr)
        elif args.resource not in mcp_public.resource_names(args.public_config):
            raise StoreError('the public configuration names no resource %r' % args.resource)
        print(json.dumps(store.add_identity(args.name, args.resource, args.subject, grants, args.target)))
    elif args.action == 'revoke':
        store.revoke_identity(args.name)
        print(json.dumps({'revoked': args.name}))
    else:
        for record in store.list_identities():
            print(json.dumps(record))
    return 0


if __name__ == '__main__':
    sys.exit(main())
