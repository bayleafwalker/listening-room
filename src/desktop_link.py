#!/usr/bin/env python3
"""The desktop link: lets the MCP service on the LAN play on this desktop session, without listening anywhere.

    desktop_link.py [--service BASE_URL] [--token-file F] [--socket S]

It is a client on both sides. It opens one outbound WebSocket to BASE_URL/desktop/link with the desktop token in the
Authorization header, and it talks to the session through the session's own socket (session_client), whose
peer-credential check is unchanged. It owns no listening socket.

* The vocabulary is closed: it answers only `play`, `transport` (pause, resume, next, stop), `status` and `correct`
  (one correction to the play history or to a preference inferred from it). Any other op gets ok:false and nothing
  reaches the session, so a compromised service cannot change settings or credentials, open links or delete anything.
* Whatever the service starts is marked in the play history as started by someone else, whatever the service says.
* It sends the play history and the inferred preferences (a `history` message, after the hello and on change), each
  play with its mark; a play from a local-only source leaves without its title.
* What it sends is a short summary (room, layer states, a library title), never a snapshot: no URL or id of a
  local-only source (YouTube, Twitch; Decision 4), no setting, no credential and no session error text.
* It keeps retrying with jittered backoff (first retry within 2 s, doubling to 60 s, never more than once a second),
  and pings at least every 25 s; a link silent for 60 s is reconnected.

Without --service and --token-file it reads them from $XDG_CONFIG_HOME/listening-room/desktop-link.json
({"service": "https://…", "token_file": "…"}), which the window also uses to open Play here links.
"""
import argparse
import base64
import io
import json
import logging
import os
import queue
from pathlib import Path
import random
import re
import socket
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request

import link_protocol as protocol
import play_history
import remote_sources
import room_catalogue
import session_client
import station_engine

FIRST_RETRY, LONGEST_RETRY = 1., 60.
WRITE_SECONDS = 10       # a write to the service that takes longer drops the link
TICK_SECONDS = .2       # how soon a queued frame (a response, a status) goes out
MAX_REQUESTS = 4         # requests answered at once; more are refused as busy
SESSION_TIMEOUT = 5
HISTORY_PLAYS = 200      # the newest plays the service sees
ROOMS = {recipe['id'] for recipe in room_catalogue.RECIPES}
# transport action -> (session action, arguments). Pause and resume are the room's own Play/Pause (as MPRIS uses).
TRANSPORT = {'pause': ('transport', {'action': 'pause'}), 'resume': ('transport', {'action': 'play'}),
             'next': ('layer', {'layer': 'music', 'action': 'next'}), 'stop': ('stop', {})}

log = logging.getLogger('listening-desktop-link')


def config_path():
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'listening-room' / 'desktop-link.json'


def configured(service=None, token_file=None):
    """(service, token file) from the arguments, else from desktop-link.json."""
    if not (service and token_file):
        try:
            saved = json.loads(config_path().read_text())
        except FileNotFoundError:
            saved = {}
        except (OSError, ValueError) as error:
            raise protocol.ConfigError('%s is unreadable: %s' % (config_path(), error)) from None
        service = service or saved.get('service')
        token_file = token_file or saved.get('token_file')
    if not service or not token_file:
        raise protocol.ConfigError('give --service and --token-file, or write them to %s' % config_path())
    return service, os.path.expanduser(token_file)


# ---------------------------------------------------------------------------------------------- what may leave

def summary(snapshot):
    """The status the service may see: names and states only."""
    active = snapshot.get('active') if isinstance(snapshot.get('active'), dict) else {}
    layers = snapshot.get('layers') if isinstance(snapshot.get('layers'), dict) else {}
    music, atmosphere = (layers.get(name) if isinstance(layers.get(name), dict) else {} for name in ('music', 'atmosphere'))
    selected = active.get('music') if isinstance(active.get('music'), dict) else {}
    status = {'available': True, 'room': _name(active.get('name')), 'room_id': active.get('room_id') if active.get('room_id') in ROOMS else None,
              'music': _state(music.get('status')), 'atmosphere': _state(atmosphere.get('status'))}
    status['playing'] = status['music'] == 'Playing' or status['atmosphere'] == 'Playing'
    if station_engine.may_leave(selected) and isinstance(selected.get('reference'), dict):
        status['title'] = _name(music.get('title') or selected['reference'].get('name'))
    station = selected.get('station') if isinstance(selected.get('station'), dict) else None
    if station and all(station_engine.may_leave(source) for source in station.get('sources') or [{}]):
        status['station'] = _name(station.get('name'))
    return status


def _name(value):
    if not isinstance(value, str):
        return None
    value = ' '.join(value.split())[:120]
    return None if re.search(r'[a-z][a-z0-9+.-]*://|www\.|youtu|twitch', value, re.I) else value


def _state(value):
    return value if value in ('Playing', 'Paused', 'Stopped', 'Loading', 'Connecting') else None


def _scrub(text):
    """A session error as the service may see it: no URL, short."""
    return re.sub(r'\S*://\S*|\S*(youtu|twitch|token|key=)\S*', '[removed]', str(text), flags=re.I)[:200]


UNAVAILABLE = {'available': False}


def shared_history(plays, preferences):
    """The `history` message: plays as they may leave (play_history.outward) and the preferences without evidence."""
    rows = []
    for row in preferences.get('preferences') or []:
        name = _name(row.get('name'))
        if name:
            rows.append({'key': row.get('key'), 'kind': row.get('kind'), 'name': name, 'plays': row.get('plays'),
                         'verdict': row.get('verdict'), 'inferred': bool(row.get('inferred')),
                         'active': bool(row.get('active')), 'basis': 'chosen'})
    return {'plays': [play_history.outward(play) for play in plays.get('plays') or []],
            'counts': plays.get('counts') or {}, 'preferences': rows}


def correction(args):
    """The session action for a `correct` request: {"preference": key, "verdict": "keep"|"remove"|"clear"},
    {"play": id, "mark": mark} or {"play": id, "forget": true}. Nothing else is accepted."""
    if set(args) == {'preference', 'verdict'} and isinstance(args['preference'], str) \
            and args['verdict'] in play_history.VERDICTS + ('clear',):
        return 'preferences.correct', {'key': args['preference'], 'verdict': args['verdict']}
    if set(args) == {'play', 'mark'} and isinstance(args['play'], str) and args['mark'] in play_history.MARKS:
        return 'history.mark', {'id': args['play'], 'mark': args['mark']}
    if set(args) == {'play', 'forget'} and isinstance(args['play'], str) and args['forget'] is True:
        return 'history.forget', {'id': args['play']}
    raise ValueError('correct takes a preference and a verdict, or a play and a mark')


# ---------------------------------------------------------------------------------------------- the session side

class Desktop:
    """The session through its socket: the latest summary, and the three ops."""

    def __init__(self, socket_path):
        self.path = socket_path
        self.status = dict(UNAVAILABLE)
        self.first = threading.Event()
        self.changed = None        # set by the link: called with the new summary
        self.history = None        # the latest `history` message body, once the session answered
        self.history_revision = None
        self.history_changed = None   # set by the link: called with the new body
        self.subscription = session_client.Subscription(fields=['active', 'layers', 'history_revision'], path=socket_path)
        threading.Thread(target=self._follow, name='session-follow', daemon=True).start()

    def _follow(self):
        for update in self.subscription:
            status = summary(update.snapshot or {}) if update.connected else dict(UNAVAILABLE)
            if status != self.status:
                self.status = status
                if self.changed:
                    self.changed(status)
            revision = (update.snapshot or {}).get('history_revision') if update.connected else None
            if update.connected and (revision != self.history_revision or self.history is None):
                self.refresh_history(revision)
            self.first.set()

    def refresh_history(self, revision=None):
        try:    # a read: `inspect` is the only session action the link sends unasked
            answer = self._session('inspect', {'history': HISTORY_PLAYS}).get('history')
        except (ValueError, TypeError, OSError, AttributeError):
            answer = None
        if not isinstance(answer, dict):
            return        # an older session, or one that just went away: the next update tries again
        body = shared_history(answer, answer)
        self.history_revision = revision
        if body != self.history:
            self.history = body
            if self.history_changed:
                self.history_changed(body)

    def _session(self, action, args):
        return session_client.request(action, args, timeout=SESSION_TIMEOUT, start=False, path=self.path)

    def handle(self, op, args):
        """(ok, result or error text) for one request from the service."""
        args = args if isinstance(args, dict) else {}
        if op not in protocol.LINK_OPS:
            return False, 'this desktop answers only play, transport, status and correct'
        try:
            if op == 'status':
                return True, self.fresh()
            if op == 'transport':
                if args.get('action') not in TRANSPORT:
                    return False, 'transport action is pause, resume, next or stop'
                action, session_args = TRANSPORT[args['action']]
                if args['action'] == 'next':
                    session_args = dict(session_args, started_by=starter(args))
                self._session(action, session_args)
            elif op == 'correct':
                self._session(*correction(args))
                self.refresh_history()
            else:
                self._session('enter', dict(enter_args(args), started_by=starter(args)))
        except (ValueError, TypeError, OSError) as error:   # SessionUnavailable is a ValueError
            return False, _scrub(error) or 'the session refused'
        return True, self.fresh()

    def fresh(self):
        try:
            return summary(self._session('inspect', {'fields': ['active', 'layers']}))
        except (ValueError, OSError):
            return dict(UNAVAILABLE)


def starter(args):
    """The name the play history shows for a start that came over the link: the MCP client's, as the service gives
    it. It is never empty, so the session always marks such a play as started by someone else."""
    return _name(args.get('by')) or 'An MCP client'


def enter_args(args):
    """The session's `enter` arguments for a play request: {"station": definition} or {"room": definition}."""
    if isinstance(args.get('station'), dict) and 'room' not in args:
        return {'music': _station_music(args['station'])}
    room = args.get('room')
    if isinstance(room, dict) and 'station' not in args:
        if set(room) - {'id', 'name', 'room_id', 'station'}:
            raise ValueError('a room carries fields this desktop does not accept')
        if room.get('room_id') not in ROOMS:
            raise ValueError('play a built-in room')
        result = {'room_id': room['room_id']}
        if room.get('station') is not None:
            result['music'] = _station_music(room['station'])
        return result
    raise ValueError('play takes a station or a room')


def _station_music(definition):
    """The first source of a station, as the session's own station start builds it. The definition is re-checked
    here against the shared vocabulary (remote_sources): library, or a public YouTube or Twitch link, and nothing
    else of the sender's (no other URL, resolver flag, presenter clip or setting)."""
    station = remote_sources.received(definition)
    source = dict(station['sources'][0], station=station, station_source_index=0)
    source['source_id'] = source.get('source_id') or source.get('id') or 'library'
    return source


# ---------------------------------------------------------------------------------------------- the service side

class Refused(OSError):
    pass


class Link:
    """The link to the service. One thread (the session loop) owns the socket and does every read and write on it,
    so a TLS socket is never shared between threads. Others queue frames in `outbox`; the loop sends them within
    TICK_SECONDS, each write bounded by WRITE_SECONDS, pings every PING_SECONDS and gives up after
    SILENCE_SECONDS without a frame from the service."""

    def __init__(self, service, token, desktop):
        self.parts = protocol.service_url(service)
        self.token, self.desktop = token, desktop
        self.outbox = None
        self.slots = threading.BoundedSemaphore(MAX_REQUESTS)
        desktop.changed = self.status_changed
        desktop.history_changed = self.history_changed

    def run(self):
        delay = FIRST_RETRY
        self.desktop.first.wait(3)
        while True:
            self.linked = False
            try:
                self.session()
                error = 'the service closed the link'
            except Refused as refused:
                error = str(refused)
            except Exception as failure:      # anything at all: the link retries, it never exits (criterion 12)
                error = failure.__class__.__name__ + (': ' + failure.strerror if getattr(failure, 'strerror', None) else '')
            if self.linked:
                delay = FIRST_RETRY      # a link that was up is retried quickly again
            wait = max(FIRST_RETRY, delay * random.uniform(.8, 1.2))
            log.info('link down (%s); retrying in %.1f s', error, wait)
            time.sleep(wait)
            delay = min(delay * 2, LONGEST_RETRY)

    def connect(self):
        """The upgraded socket and any bytes that came after the HTTP head."""
        secure = self.parts.scheme in ('https', 'wss')
        port = self.parts.port or (443 if secure else 80)
        raw = socket.create_connection((self.parts.hostname, port), timeout=15)
        try:
            if secure:
                raw = ssl.create_default_context().wrap_socket(raw, server_hostname=self.parts.hostname)
            key = base64.b64encode(os.urandom(16)).decode()
            host = self.parts.hostname if ':' not in self.parts.hostname else '[%s]' % self.parts.hostname
            if self.parts.port:
                host += ':%d' % self.parts.port
            raw.sendall(('GET %s/desktop/link HTTP/1.1\r\nHost: %s\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                         'Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\nAuthorization: Bearer %s\r\n'
                         'User-Agent: listening-desktop-link\r\n\r\n'
                         % (self.parts.path.rstrip('/'), host, key, self.token)).encode())
            received = bytearray()
            while b'\r\n\r\n' not in received:
                chunk = raw.recv(4096)
                if not chunk:
                    raise EOFError('the connection closed before the HTTP head ended')
                received += chunk
                if len(received) > 65536:
                    raise protocol.ProtocolError('an HTTP head that is too long')
            head, _, rest = bytes(received).partition(b'\r\n\r\n')
            start, headers = protocol.read_head(io.BytesIO(head + b'\r\n\r\n'))
            if start.split()[1:2] != ['101']:
                raise Refused('the service refused the link: ' + ' '.join(start.split()[1:])[:80])
            if headers.get('sec-websocket-accept') != protocol.accept_key(key):
                raise Refused('the service answered the upgrade wrongly')
        except BaseException:
            raw.close()
            raise
        return raw, bytearray(rest)

    def session(self):
        connection, buffer = self.connect()
        self.linked = True
        outbox = self.outbox = queue.Queue()
        assembler = protocol.Assembler()
        try:
            self.send({'type': 'hello', 'protocol': protocol.PROTOCOL, 'status': self.desktop.status})
            if self.desktop.history is not None:
                self.history_changed(self.desktop.history)
            log.info('linked to %s', self.parts.hostname)
            heard = pinged = time.monotonic()
            while True:
                while True:                                   # writes, each bounded by WRITE_SECONDS
                    try:
                        data = outbox.get_nowait()
                    except queue.Empty:
                        break
                    connection.settimeout(WRITE_SECONDS)
                    connection.sendall(data)
                while True:                                   # every whole frame already received
                    stream = io.BytesIO(bytes(buffer))
                    try:
                        opcode, final, data = protocol.read_frame(stream, False, len(assembler.payload))
                    except EOFError:
                        break
                    del buffer[:stream.tell()]
                    if opcode == protocol.CLOSE:
                        return
                    if opcode == protocol.PING:
                        outbox.put(protocol.frame(protocol.PONG, data, mask=True))
                    elif opcode < 8 and (message := assembler.add(opcode, final, data)):
                        self.received(*message)
                now = time.monotonic()
                if now - heard > protocol.SILENCE_SECONDS:
                    raise TimeoutError('the service was silent for %d s' % protocol.SILENCE_SECONDS)
                if now - pinged >= protocol.PING_SECONDS:
                    pinged = now
                    outbox.put(protocol.frame(protocol.PING, b'', mask=True))
                if not outbox.empty():
                    continue
                connection.settimeout(TICK_SECONDS)
                try:
                    chunk = connection.recv(65536)
                except (TimeoutError, ssl.SSLWantReadError):
                    continue
                if not chunk:
                    return
                heard = time.monotonic()
                buffer += chunk
        finally:
            self.outbox = None
            try:
                connection.close()
            except OSError:
                pass

    def received(self, opcode, payload):
        if opcode != protocol.TEXT:
            return
        message = json.loads(payload)
        if not (isinstance(message, dict) and message.get('type') == 'request'):
            return
        if self.slots.acquire(blocking=False):
            threading.Thread(target=self.answer, args=(message,), daemon=True).start()
        else:
            self.respond(message, False, 'the desktop is busy; try again')

    def answer(self, message):
        try:
            self.respond(message, *self.desktop.handle(message.get('op'), message.get('args')))
        finally:
            self.slots.release()

    def respond(self, message, ok, value):
        reply = {'type': 'response', 'id': str(message.get('id'))[:100], 'ok': ok}
        reply['result' if ok else 'error'] = value
        self.send(reply)

    def send(self, message):
        outbox = self.outbox
        if outbox is not None:
            outbox.put(protocol.text(message, mask=True))

    def status_changed(self, status):
        self.send({'type': 'status', 'status': status})

    def history_changed(self, body):
        self.send(dict(body, type='history'))


# ---------------------------------------------------------------------------------------------- Play here

def resolve(uri, service=None, token_file=None):
    """What a listening-room://play?station=ID (or room=ID) link stands for, fetched from the service with the
    desktop token, as the session's `enter` arguments plus a name. Starts nothing."""
    parsed = urllib.parse.urlsplit(uri)
    query = urllib.parse.parse_qs(parsed.query)
    if parsed.scheme != 'listening-room' or parsed.netloc != 'play':
        raise ValueError('not a Play here link')
    kind = 'station' if 'station' in query else 'room' if 'room' in query else None
    identity = (query.get(kind) or [''])[0] if kind else ''
    if not re.fullmatch(r'[A-Za-z0-9._-]{1,100}', identity):
        raise ValueError('this Play here link names no station or room')
    service, token_file = configured(service, token_file)
    parts = protocol.service_url(service)
    scheme = 'https' if parts.scheme in ('https', 'wss') else 'http'
    base = urllib.parse.urlunsplit((scheme, parts.netloc, parts.path.rstrip('/'), '', ''))
    request = urllib.request.Request('%s/desktop/play?%s' % (base, urllib.parse.urlencode({kind: identity})),
                                     headers={'Authorization': 'Bearer ' + protocol.read_token(token_file),
                                              'Accept': 'application/json'})
    import http_fetch
    try:
        definition = http_fetch.fetch_json(request, 10, 1024 * 1024)
    except (OSError, ValueError) as error:
        if hasattr(error, 'close'):
            error.close()     # an HTTPError holds the response
        raise ValueError('the Listening Room service did not resolve this link (%s)'
                         % getattr(error, 'code', error.__class__.__name__)) from None
    name = (definition.get(kind) or {}).get('name') if isinstance(definition, dict) else None
    return {'name': station_engine.hub.clean(name) or 'Listening Room', 'enter': enter_args(definition)}


def main(argv=None):
    parser = argparse.ArgumentParser(prog='listening-desktop-link', description=__doc__.splitlines()[0])
    parser.add_argument('--service', help='the MCP service base URL (https://…)')
    parser.add_argument('--token-file', help='the desktop token, in a file of mode 0600')
    parser.add_argument('--socket', help='the session socket (default: the session\'s own)')
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s', stream=sys.stderr)
    try:
        service, token_file = configured(args.service, args.token_file)
        protocol.service_url(service)
        token = protocol.read_token(token_file)
        path = Path(args.socket) if args.socket else session_client.socket_path()
    except protocol.ConfigError as error:
        print('listening-desktop-link: ' + error.message, file=sys.stderr)
        return 2
    except session_client.SessionUnavailable as error:
        print('listening-desktop-link: %s' % error, file=sys.stderr)
        return 2
    try:
        Link(service, token, Desktop(path)).run()
    except KeyboardInterrupt:
        return 0


if __name__ == '__main__':
    sys.exit(main())
