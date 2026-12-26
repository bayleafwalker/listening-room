#!/usr/bin/env python3
"""The desktop link: lets the MCP service on the LAN play on this desktop session, without listening anywhere.

    desktop_link.py [--service BASE_URL] [--token-file F] [--socket S]

It is a client on both sides. It opens one outbound WebSocket to BASE_URL/desktop/link with the desktop token in the
Authorization header, and it talks to the session through the session's own socket (session_client), whose
peer-credential check is unchanged. It owns no listening socket.

* The vocabulary is closed: it answers only `play`, `transport` (pause, resume, next, stop), `status`, and the four
  history ops `history`, `taste`, `history.correct` and `taste.correct` (docs/plans/listening-room-history.md). Any
  other op gets ok:false and nothing reaches the session, so a compromised service cannot change settings or
  credentials, open links or delete anything; no op deletes a play.
* Whatever the service starts is recorded as someone else's play, whatever the request says.
* History and taste leave with programme Decision 4 applied: a play from a local-only source keeps its id, time and
  mark and loses its name, artist and station.
* What it sends is a short summary (room, layer states, a library title), never a snapshot: no URL or id of a
  local-only source (YouTube, Twitch; Decision 4), no setting, no credential and no session error text.
* It keeps retrying with jittered backoff (first retry within 2 s, doubling to 60 s, never more than once a second),
  and pings at least every 25 s; a link silent for 60 s is reconnected.

Without --service and --token-file it reads them from $XDG_CONFIG_HOME/listening-room/desktop-link.json
({"service": "https://…", "token_file": "…"}), which the window also uses to open Play here links. Preferences
writes that file when the desktop is paired (pair_ask, pair_claim and save_pairing below; docs/plans/
listening-room-ph.md), so nobody has to: started without the two options, the link waits for a pairing instead of
giving up, and reads the file again before every connection, so a new pairing or an Unpair takes effect by itself.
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
import urllib.error
import urllib.parse
import urllib.request

import link_protocol as protocol
import online_stations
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
PULL_TIMEOUT = 15        # one question about the online stations
PAST_THE_END = 24 * 3600.   # seconds: past the end of any track, when its length is not known
UNPAIRED_SECONDS = 5     # how often a link that waits for a pairing looks for one
FOLLOW_SECONDS = 1       # how often a link that waits to retry looks whether the pairing changed
PAIR_SECONDS = 8         # a pairing request or claim that takes longer has failed
HANDOFF_SECONDS = 20     # the service bounds a station's start at 12 s (station_stream.START_SECONDS) and then answers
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


# ---------------------------------------------------------------------------------------------- the session side

class Desktop:
    """The session through its socket: the latest summary, and the three ops."""

    def __init__(self, socket_path):
        self.path = socket_path
        self.status = dict(UNAVAILABLE)
        self.first = threading.Event()
        self.changed = None        # set by the link: called with the new summary
        self.subscription = session_client.Subscription(fields=['active', 'layers'], path=socket_path)
        threading.Thread(target=self._follow, name='session-follow', daemon=True).start()

    def _follow(self):
        for update in self.subscription:
            status = summary(update.snapshot or {}) if update.connected else dict(UNAVAILABLE)
            if status != self.status:
                self.status = status
                if self.changed:
                    self.changed(status)
            self.first.set()

    def _session(self, action, args):
        return session_client.request(action, args, timeout=SESSION_TIMEOUT, start=False, path=self.path)

    def handle(self, op, args):
        """(ok, result or error text) for one request from the service."""
        args = args if isinstance(args, dict) else {}
        if op not in protocol.LINK_OPS:
            return False, 'this desktop answers only play, transport, status, history, taste and their corrections'
        try:
            if op == 'status':
                return True, self.fresh()
            if op == 'transport':
                if args.get('action') not in TRANSPORT:
                    return False, 'transport action is pause, resume, next or stop'
                action, session_args = TRANSPORT[args['action']]
                self._session(action, session_args)
            elif op != 'play':
                action, session_args, shape = history_request(op, args)
                return True, shape(self._session(action, session_args))
            else:
                # `link` marks the play as someone else's in the session; nothing in the request can undo that.
                self._session('enter', dict(enter_args(args), link=True, client=play_history.client_name(args.get('client'))))
        except (ValueError, TypeError, OSError, KeyError, AttributeError) as error:   # SessionUnavailable is a ValueError
            return False, _scrub(error) or 'the session refused'
        return True, self.fresh()

    def fresh(self):
        try:
            return summary(self._session('inspect', {'fields': ['active', 'layers']}))
        except (ValueError, OSError):
            return dict(UNAVAILABLE)


ARTIST_KEYS = ('id', 'name', 'plays', 'removed', 'removed_by')


def history_request(op, args):
    """(session action, its arguments, a function that shapes the answer) for one of the four history ops. Types and
    values are checked here, before the session is asked; only the named fields travel on, and every answer is
    rebuilt from the contract's fields with Decision 5 applied."""
    client = play_history.client_name(args.get('client'))
    if op == 'history':
        limit = args.get('limit')
        if limit is None:
            limit = play_history.LINK_PLAYS      # every answer fits a link frame, whatever the history holds
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= play_history.LINK_PLAYS:
            raise ValueError('limit is a whole number from 1 to %d' % play_history.LINK_PLAYS)
        def plays(answer):
            # Bounded in bytes as well as in plays: the newest that fit one frame, and the answer says when some did not.
            shown = play_history.bounded({'plays': [play_history.public(play, leaving=True) for play in answer['plays'][:limit]],
                                          'total': answer['total']}, ('plays',))
            return dict(shown, truncated=shown['truncated'] or answer.get('truncated') is True)
        return 'history.list', {'limit': limit, 'leaving': True}, plays
    if op == 'taste':
        def taste(answer):
            shown = play_history.bounded({
                'artists': [{key: row.get(key) for key in ARTIST_KEYS} for row in answer['artists']],
                'from_chosen': [{key: row.get(key) for key in ('name', 'artist', 'play', 'may_leave')}
                                for row in answer['from_chosen'] if row.get('may_leave') is True],
                'counts': {mark: answer['counts'].get(mark, 0) for mark in play_history.MARKS}}, ('artists', 'from_chosen'))
            return dict(shown, truncated=shown['truncated'] or answer.get('truncated') is True)
        return 'taste.list', {'leaving': True}, taste
    if op == 'history.correct':
        if not isinstance(args.get('id'), str) or not isinstance(args.get('mark'), str) or args['mark'] not in play_history.MARKS:
            raise ValueError('history.correct takes a play id and a mark: ' + ', '.join(play_history.MARKS))
        return ('history.correct', {'id': args['id'][:100], 'mark': args['mark'], 'client': client, 'leaving': True},
                lambda answer: {'play': play_history.public(answer['play'], leaving=True)})
    if not isinstance(args.get('id'), str) or not isinstance(args.get('removed'), bool):
        raise ValueError('taste.correct takes an artist id and removed: true or false')
    # `leaving`: only an artist the link may name can be corrected, and the answer counts only what may leave.
    return ('taste.correct', {'id': args['id'][:100], 'removed': args['removed'], 'client': client, 'leaving': True},
            lambda answer: {'artist': {key: answer['artist'].get(key) for key in ARTIST_KEYS}})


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

    def __init__(self, service, token, desktop, follow=None, directory=None):
        """`follow`, when given, returns the (service, token) to use now, or None while the desktop is not
        paired; it is asked before every connection."""
        self.parts = protocol.service_url(service) if service else None
        self.token, self.desktop, self.follow = token, desktop, follow
        self.waiting = False
        self.outbox = None
        self.slots = threading.BoundedSemaphore(MAX_REQUESTS)
        desktop.changed = self.status_changed
        self.mirror = online_stations.Mirror(Path(directory or station_engine.hub.STATE), self.ask, self.service)

    def run(self):
        delay = FIRST_RETRY
        self.desktop.first.wait(3)
        self.mirror.start()
        self.mirror.want()
        while True:
            self.linked = False
            if self.follow:
                current = self.follow()
                if current is None:
                    if not self.waiting:
                        log.info('this desktop is not paired with a service; waiting for a pairing in Preferences')
                        self.mirror.want()
                    self.waiting = True
                    time.sleep(UNPAIRED_SECONDS)
                    continue
                if self.waiting or current != (self.parts, self.token):
                    delay = FIRST_RETRY      # a new pairing (or one after none) is tried at once, not after a backoff
                self.waiting = False
                self.parts, self.token = current
            try:
                self.session()
                error = 'the service closed the link'
            except Refused as refused:
                error = str(refused)
            except Exception as failure:      # anything at all: the link retries, it never exits (criterion 12)
                error = failure.__class__.__name__ + (': ' + failure.strerror if getattr(failure, 'strerror', None) else '')
            if self.linked:
                delay = FIRST_RETRY      # a link that was up is retried quickly again
            if self.linked:
                self.mirror.want()       # so an unreachable service is said, not guessed
            wait = max(FIRST_RETRY, delay * random.uniform(.8, 1.2))
            log.info('link down (%s); retrying in %.1f s', error, wait)
            if self.pause(wait):
                delay = FIRST_RETRY
            else:
                delay = min(delay * 2, LONGEST_RETRY)

    def pause(self, seconds):
        """Wait `seconds` before the next attempt, or less when the pairing changes meanwhile (Preferences paired
        again or unpaired): True then, so a new pairing is used within FOLLOW_SECONDS, not after the backoff."""
        if not self.follow:
            time.sleep(seconds)
            return False
        end = time.monotonic() + seconds
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return False
            time.sleep(min(left, FOLLOW_SECONDS))
            if time.monotonic() < end:
                try:
                    current = self.follow()
                except OSError:        # read while Preferences rewrote it: looked at again in a moment
                    continue
                if current != (self.parts, self.token):
                    return True

    def service(self):
        """The paired service's address, or None while this desktop is not paired."""
        if self.follow:
            try:
                current = self.follow()
            except OSError:
                current = (self.parts, self.token) if self.parts else None
            if current is None:
                return None
            self.asking = current
        else:
            self.asking = (self.parts, self.token)
        return _http_base(self.asking[0])

    def ask(self, path):
        parts, token = self.asking
        return _request(_http_base(parts), parts.hostname, 'GET', path, timeout=PULL_TIMEOUT, token=token)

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
            log.info('linked to %s', self.parts.hostname)
            self.mirror.want()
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
        if isinstance(message, dict) and message.get('type') == 'stations':
            self.mirror.want()
            return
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


def delete_online(identity, service=None, token_file=None, directory=None):
    """Remove a station the service keeps, for every desktop. ValueError in words when it could not be."""
    if not online_stations.is_online(identity):
        raise ValueError('That station is not one the service keeps.')
    status, answer = _desktop_request('DELETE', '/desktop/stations/' + identity, service=service, token_file=token_file)
    if status == 401:
        raise TokenRefused('The Listening Room service no longer accepts this desktop. Set up the phone again.')
    if status not in (200, 404) or (status == 404 and answer.get('error') != 'no such station'):
        raise Answered('The Listening Room service could not delete this station (%s).' % status)
    online_stations.drop(Path(directory or station_engine.hub.STATE), identity)      # already gone counts as deleted


# ---------------------------------------------------------------------------------------------- Continue on phone

def station_ended(snapshot):
    """Whether the room's station played its last track and stopped there (mpv paused at the end of the last one, or
    the session found no next track). The station stays in the snapshot: it is the room's last music."""
    station = (snapshot or {}).get('station')
    if not isinstance(station, dict):
        return False
    if ((snapshot or {}).get('errors') or {}).get('music') == 'Station queue exhausted':
        return True
    media = (snapshot or {}).get('media') or {}
    return media.get('eof_reached') is True and not station.get('can_next')


def _library_reference(reference):
    return {key: reference[key] for key in ('provider', 'id', 'type', 'name') if isinstance(reference.get(key), str)}


def _playing_music(snapshot):
    """(station definition, current reference) for library music that plays without a station (from Listen): a
    generated station of what plays, the album or playlist when it is one, else the track."""
    music = ((snapshot or {}).get('active') or {}).get('music') or {}
    current = music.get('reference') if isinstance(music.get('reference'), dict) else {}
    whole = music.get('collection_reference') if isinstance(music.get('collection_reference'), dict) else current
    source = {'source_id': 'library', 'reference': _library_reference(whole)}
    if not (station_engine.may_leave(source) and station_engine.may_leave({'reference': current})):
        return None, {}
    name = whole.get('name') or music.get('name') or 'Library music'
    return {'name': name, 'sources': [source], 'end_policy': 'stop', 'generation': {'kind': 'audiomuse'}}, current


def handoff_body(snapshot):
    """(request body, names of the sources left out) for "Continue on phone", from a session snapshot; the body is
    None when nothing that plays may leave this machine. Only library references are named: a local-only source
    (YouTube, Twitch, a stream), a setting or an account never enters the request.

    A station goes with its generation; library music without a station goes as a generated station of what plays.
    A station that ended resumes as PHC D2 says: a generated one after its last track (the service reads a position
    at its end as "start the next"), a collection one from its start."""
    station = (snapshot or {}).get('station') or {}
    definition = station.get('definition') or {}
    current = station.get('current') or {}
    sources, left = [], []
    if not station:
        definition, current = _playing_music(snapshot)
        if not definition:
            return None, left
    for source in definition.get('sources') or []:
        reference = source.get('reference') if isinstance(source, dict) else None
        if isinstance(source, dict) and station_engine.may_leave(source):
            sources.append({'source_id': 'library', 'reference': _library_reference(reference)})
        elif isinstance(source, dict):
            left.append(str(source.get('name') or (reference or {}).get('name') or 'a source'))
    if not sources:
        return None, left
    generation = (definition.get('generation') or {}).get('kind') if isinstance(definition.get('generation'), dict) else None
    # The phone's stream goes on after the listed tracks for a generated station; a song, album or playlist station
    # goes on here too (station_engine.goes_on, STS criterion 15), so it is handed off as one.
    if generation in (None, 'collection') and any(station_engine.goes_on({'generation': {'kind': 'collection'}}, s['reference'])
                                                  for s in sources):
        generation = 'audiomuse'
    body = {'station': {'name': str(definition.get('name') or 'Station'), 'sources': sources,
                        'end_policy': definition.get('end_policy') or 'stop',
                        'generation': {'kind': generation if generation in ('audiomuse', 'sequence') else 'collection'}}}
    presenter = definition.get('presenter')
    if isinstance(presenter, dict) and isinstance(presenter.get('enabled'), bool):
        body['station']['presenter'] = {'enabled': presenter['enabled']}
        if isinstance(presenter.get('budget'), dict):
            body['station']['presenter']['budget'] = {key: presenter['budget'][key] for key in ('every_tracks', 'max_seconds')
                                                      if key in presenter['budget']}
    ended = bool(station) and station_ended(snapshot)
    if ended and generation != 'audiomuse':
        return body, left           # it played its last track: the phone starts it again from the start
    music = ((snapshot or {}).get('layers') or {}).get('music') or {}
    if current.get('provider') == 'jellyfin' and isinstance(current.get('id'), str):
        body['item'] = {'provider': 'jellyfin', 'id': current['id']}
        position = music.get('position')
        if isinstance(position, (int, float)) and not isinstance(position, bool) and position >= 0:
            body['position'] = round(float(position), 1)
        elif ended:
            # A generated station that ended goes on after its last track: a position past that track's end is
            # "start the next" in the handoff contract, so the phone never replays it.
            duration = ((snapshot or {}).get('media') or {}).get('duration')
            body['position'] = round(float(duration), 1) if isinstance(duration, (int, float)) and not isinstance(
                duration, bool) and duration > 0 else PAST_THE_END
        else:
            body['position'] = 0.
    return body, left


def _music_source(snapshot):
    """What the room's music plays, with the address and kind of its station source or catalogue entry filled in
    when the session's own record leaves them out."""
    music = dict(((snapshot or {}).get('active') or {}).get('music') or {})
    source_id = music.get('source_id')
    if source_id and not (isinstance(music.get('url'), str) and music.get('kind')):
        definition = ((snapshot or {}).get('station') or {}).get('definition') or {}
        try:
            catalogue = list(station_engine.hub.sources())
        except (OSError, ValueError, station_engine.hub.HubError):
            catalogue = []
        for source in list(definition.get('sources') or []) + catalogue:
            if isinstance(source, dict) and source_id in (source.get('source_id'), source.get('id')):
                for key in ('url', 'kind'):
                    if not music.get(key) and isinstance(source.get(key), str):
                        music[key] = source[key]
                break
    return music


def _media_kind(music):
    """'youtube', 'twitch' or None, from the source's kind and id and its address's host (never from its name)."""
    url = music.get('url') if isinstance(music.get('url'), str) else ''
    name = remote_sources.host(url).rstrip('.')
    marks = {str(music.get('kind') or '').lower(), str(music.get('source_id') or '').lower()}
    if marks & {'youtube', 'youtube-video'} or any(name == h or name.endswith('.' + h)
                                                   for h in remote_sources.LINK_HOSTS['youtube-video']):
        return 'youtube'
    if marks & {'twitch', 'twitch-channel'} or any(name == h or name.endswith('.' + h)
                                                   for h in remote_sources.LINK_HOSTS['twitch-channel']):
        return 'twitch'
    return None


def public_radio(music):
    """The radio's own public address when it may go to a phone as it is (PHC D3), else None: a radio source (not a
    pasted stream or a resolver), an http(s) address on a public host, with no credential in it."""
    url = music.get('url')
    if (music.get('kind') == 'radio' and not music.get('resolver') and isinstance(url, str)
            and station_engine.hub.valid_url(url) and not remote_sources.non_public(url)
            and not station_engine.hub.private_favorite({'url': url})):
        return url
    return None


def phone_offer(snapshot):
    """What "Continue on phone" can do with what plays (PHC criteria 14, 15):
    ('handoff', body, left): library music, handed to the service;
    ('radio', address, name): public radio, which the phone opens at its own public address (no service, no token);
    ('stays', words): nothing may leave, and the words say why, naming the kind of source."""
    body, left = handoff_body(snapshot)
    if body is not None:
        return 'handoff', body, left
    music = _music_source(snapshot)
    if not music:
        return 'stays', 'Nothing plays in this room, so there is nothing to continue on a phone.'
    kind = _media_kind(music)
    if kind:
        return 'stays', ('%s plays only on this machine: it does not continue on a phone. Library music and public '
                         'radio can.' % ('YouTube' if kind == 'youtube' else 'Twitch'))
    address = public_radio(music)
    if address:
        return 'radio', address, str(music.get('name') or 'Radio')
    url = music.get('url') if isinstance(music.get('url'), str) else ''
    if url and remote_sources.non_public(url):
        return 'stays', ('This stream comes from this machine or your own network, so a phone elsewhere could not '
                         'open it; it stays here.')
    if music.get('kind') == 'radio' and url:
        return 'stays', 'This radio stream is private (its address carries a sign-in), so it stays on this machine.'
    if url:
        return 'stays', ('A stream you added yourself stays on this machine: only library music and public radio '
                         'continue on a phone.')
    return 'stays', ('This music plays from this machine only, so it stays here. Library music and public radio can '
                     'continue on a phone.')


class NotPaired(ValueError):
    """This desktop has no usable pairing with a service. The words are for a listener: they never name a file,
    an option or a command (the window offers "Set up phone" beside them)."""


def _http_base(parts):
    scheme = 'https' if parts.scheme in ('https', 'wss') else 'http'
    return urllib.parse.urlunsplit((scheme, parts.netloc, parts.path.rstrip('/'), '', ''))


def _base(service=None, token_file=None):
    """(service base URL, desktop token, host) from desktop-link.json; NotPaired in words when it is not set up."""
    try:
        service, token_file = configured(service, token_file)
    except protocol.ConfigError:
        raise NotPaired('This desktop is not connected to a Listening Room service yet, so the music cannot '
                        'continue on a phone. Set up the phone once, and it can.') from None
    try:
        parts = protocol.service_url(service)
        token = protocol.read_token(token_file)
    except protocol.ConfigError:
        raise NotPaired('This desktop\'s connection to the Listening Room service can no longer be read, so the '
                        'music cannot continue on a phone. Set up the phone again.') from None
    return _http_base(parts), token, parts.hostname


class Unreachable(ValueError):
    """The service could not be reached, or the connection broke before its answer was complete."""


class Unanswered(Unreachable):
    """The service was reached but did not answer in time."""


class Answered(ValueError):
    """The service answered, but not as the desktop needs: a refusal, another status, or an unreadable answer."""


class TokenRefused(Answered):
    """The service no longer accepts this desktop's token (revoked, or the service's state was reset)."""


def _desktop_request(method, path, body=None, timeout=HANDOFF_SECONDS, service=None, token_file=None, raw=None):
    """One request to the service's own-handoff routes with the desktop token in its header (never in the URL).
    Returns (HTTP status, answer); an HTTP error status is returned with its JSON answer, not raised."""
    base, token, host = _base(service, token_file)
    return _request(base, host, method, path, body, timeout, token, raw)


def _request(base, host, method, path, body=None, timeout=HANDOFF_SECONDS, token=None, raw=None):
    """One request to the service at `base`; with `token` in its header (never in the URL), without one for a
    pairing. `raw` is a body sent as it is (a picture). Returns (HTTP status, answer)."""
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    data = None
    if raw is not None:
        data, headers['Content-Type'] = raw[1], raw[0]
    elif body is not None:
        data, headers['Content-Type'] = json.dumps(body).encode(), 'application/json'
    request = urllib.request.Request(base + path, data=data, method=method, headers=headers)
    import http.client
    import http_fetch
    try:
        with http_fetch.open_url(request, timeout) as response:
            raw = http_fetch.read(response, 1024 * 1024)
            length = response.headers.get('Content-Length')
            if length and length.isdigit() and len(raw) < int(length):
                raise http.client.IncompleteRead(raw, int(length) - len(raw))      # the connection broke mid-answer
        answer = json.loads(raw)
    except urllib.error.HTTPError as error:
        try:
            said = json.loads(error.read(65536))
        except (ValueError, OSError, AttributeError, http.client.HTTPException):
            said = {}
        finally:
            error.close()
        return error.code, said if isinstance(said, dict) else {}
    except http_fetch.TooLarge:
        raise Answered('The Listening Room service answered with more than this desktop reads.') from None
    except (OSError, http.client.HTTPException) as error:     # IncompleteRead and other broken answers included
        if isinstance(error, TimeoutError) or isinstance(getattr(error, 'reason', None), TimeoutError):
            raise Unanswered('The Listening Room service was reached but did not answer within %d s.' % timeout) from None
        raise Unreachable('The Listening Room service at %s cannot be reached.' % host) from None
    except ValueError:
        raise Answered('The Listening Room service answered something this desktop cannot read.') from None
    if not isinstance(answer, dict):
        raise Answered('The Listening Room service answered something this desktop cannot read.')
    return 200, answer


def handoff(body, service=None, token_file=None, room=None, still=None):
    """POST the handoff to the service with the desktop token and return its answer ({station, name, links: {full,
    music}, page, starts, skipped}). Changes nothing on this machine. ValueError says in words why there is no link.

    `room` is the name of the room the music is handed over from, and `still` a function that returns its still
    picture as (media type, bytes) or None: they go to the page the phone opens (PH decision PD3), the name with
    the handoff and the picture after it, and only to a service that answers with a page. Nothing else about the
    room goes. A picture that cannot be made or sent leaves a page without one; it never fails the handoff."""
    if room:
        body = dict(body, room={'name': ' '.join(str(room).split())[:100]})
    try:
        status, answer = _desktop_request('POST', '/desktop/handoff', body, HANDOFF_SECONDS, service, token_file)
    except Answered as error:
        raise ValueError(str(error)[:-1] + ', so there is no link.') from None
    except Unanswered:
        raise ValueError('The Listening Room service was reached but did not answer within %d s, so there is no '
                             'link. Its library may be slow; try again in a moment.' % HANDOFF_SECONDS) from None
    except Unreachable as error:
        raise ValueError(str(error)[:-1] + ', so there is no link. Check that this desktop is on the home network '
                         'or WireGuard.') from None
    if status == 401:
        raise TokenRefused('The Listening Room service no longer accepts this desktop, so there is no link. Set up '
                           'the phone again to continue there.')
    if status != 200:
        raise ValueError('The Listening Room service did not start the station, so there is no link: %s'
                         % _scrub(str(answer.get('error') or 'HTTP %d' % status))[:300])
    links = answer.get('links') if isinstance(answer, dict) else None
    if not isinstance(links, dict) or not all(isinstance(links.get(name), str) and links[name].startswith(('https://', 'http://'))
                                              for name in ('full', 'music')):
        raise ValueError('The Listening Room service answered without stream links; it may be older than this app.')
    page = answer.get('page')
    if not (isinstance(page, str) and page.startswith(('https://', 'http://'))):
        answer.pop('page', None)            # an older service: the bare stream link, as before (PD6)
    elif still is not None:
        try:
            picture = still()
            if picture:
                _desktop_request('PUT', '/desktop/handoff/still', None, STILL_SECONDS, service, token_file, raw=picture)
        except Exception as error:          # the page then shows no picture
            log.info('the room\'s still did not reach the service: %s', error.__class__.__name__)
    return answer


STILL_SECONDS = 8


# ---------------------------------------------------------------------------------------------- pairing

def token_path():
    """Where a pairing keeps this desktop's token: beside desktop-link.json, in a file of mode 0600."""
    return config_path().with_name('desktop-token')


def desktop_name():
    """What the service's administrator reads beside the code: this computer's name."""
    return ('Listening Room on ' + (socket.gethostname() or 'a desktop'))[:64]


def pair_address(text):
    """The service's base address from what was typed (https:// is assumed when no scheme is given). ValueError
    in words when a token could not safely travel there; nothing is sent."""
    value = (text or '').strip()
    if not value:
        raise ValueError('Enter the address of your Listening Room service first.')
    if '://' not in value:
        value = 'https://' + value
    try:
        parts = urllib.parse.urlsplit(value)
        parts.port
    except ValueError:
        raise ValueError('That does not read as an address. It looks like https://listening.example.lan') from None
    if parts.scheme not in ('https', 'http') or not parts.hostname or parts.username or parts.password:
        raise ValueError('That does not read as an address. It looks like https://listening.example.lan')
    if parts.scheme == 'http' and not protocol.loopback(parts.hostname):
        raise ValueError('That address is not secure, so nothing was sent to it. Use the one that starts with '
                         'https: only a service on this computer may be reached without it.')
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip('/'), '', ''))


def _pair_request(service, path, body):
    base = pair_address(service)
    host = urllib.parse.urlsplit(base).hostname
    try:
        return _request(base, host, 'POST', path, body, PAIR_SECONDS)
    except Unanswered:
        raise Unreachable('The service at %s was reached but did not answer. Try again in a moment.' % host) from None
    except Unreachable:
        raise Unreachable('Nothing answers at %s. Check the address, and that this desktop is on the home network '
                          'or WireGuard.' % host) from None
    except Answered:
        raise Answered('Something answers at %s, but it is not a Listening Room service. Check the address.' % host) from None


def pair_ask(service, name=None):
    """Ask the service at `service` for a pairing, with this desktop's name and no token. Returns {'code',
    'pairing', 'expires_in'}: the code is for a person to read, the pairing secret is for pair_claim alone and is
    never shown. ValueError in words otherwise."""
    status, answer = _pair_request(service, '/desktop/pair', {'name': name or desktop_name()})
    host = urllib.parse.urlsplit(pair_address(service)).hostname
    if status in (404, 405, 501):
        raise ValueError('The Listening Room service at %s is too old to pair with from here. Once it is updated, '
                         'pair again.' % host)
    if status == 429:
        raise ValueError('The service has too many pairings waiting right now. Try again in a few minutes.')
    if status == 403:
        raise ValueError('The service at %s does not accept this desktop from where it is now. Check that it is on '
                         'the home network or WireGuard.' % host)
    code, secret, seconds = answer.get('code'), answer.get('pairing'), answer.get('expires_in')
    if status != 200 or not (isinstance(code, str) and re.fullmatch(r'[A-Z0-9-]{4,20}', code)
                             and isinstance(secret, str) and 16 <= len(secret) <= 200):
        raise ValueError('Something answers at %s, but it is not a Listening Room service that can pair. Check the '
                         'address.' % host)
    seconds = seconds if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 0 else 600
    return {'code': code, 'pairing': secret, 'expires_in': min(float(seconds), 3600.)}


class PairingOver(ValueError):
    """The pairing can no longer be claimed: it expired, or it was never approved."""


def pair_claim(service, pairing):
    """Ask whether the pairing was approved, with its secret in the body (never in the address). None while it
    waits; once approved, {'token', 'session'} - the only time the token exists outside the service. PairingOver
    when the service no longer has the pairing; Unreachable when it cannot be asked now (ask again)."""
    status, answer = _pair_request(service, '/desktop/pair/claim', {'pairing': pairing})
    if status == 200 and answer.get('state') == 'pending':
        return None
    token = answer.get('token')
    if status == 200 and answer.get('state') == 'approved' and isinstance(token, str) and token \
            and not any(c.isspace() or ord(c) < 33 or ord(c) > 126 for c in token):
        return {'token': token, 'session': str(answer.get('session') or '')}
    if 400 <= status < 500:
        raise PairingOver('The code was not approved in time, so this desktop is not paired. Pair again for a new code.')
    raise Answered('The service did not say whether the code was approved.')


def _write_private(path, text):
    """Write `text` to `path` as a file only its owner can read, whole or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_name('.%s.%d' % (path.name, os.getpid()))
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(handle, 'w') as output:
            os.fchmod(output.fileno(), 0o600)
            output.write(text)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def save_pairing(service, token, session=''):
    """Keep a claimed pairing: the token in its own file of mode 0600, and desktop-link.json naming the service
    and that file (never the token). After this `configured()` answers, as for a set-up written by hand."""
    base = pair_address(service)
    _write_private(token_path(), token + '\n')
    _write_private(config_path(), json.dumps({'service': base, 'token_file': str(token_path()), 'session': session,
                                              'paired': True}, indent=1) + '\n')
    return base


def _own_pairing():
    """True when desktop-link.json is the one save_pairing wrote: marked paired and naming token_path(). A set-up
    written by hand is the person's own, and Unpair leaves it alone (PD6)."""
    try:
        saved = json.loads(config_path().read_text())
    except (OSError, ValueError):
        return False
    return isinstance(saved, dict) and saved.get('paired') is True and saved.get('token_file') == str(token_path())


def pairing():
    """{'service', 'host', 'by_hand'} when this desktop names a service and a token file, else None. `by_hand` is
    True for a set-up this app did not make: it is used, never undone here. Reads no token."""
    try:
        service, _ = configured()
        parts = protocol.service_url(service)
    except protocol.ConfigError:
        return None
    return {'service': _http_base(parts), 'host': parts.hostname, 'by_hand': not _own_pairing()}


def pairing_accepted():
    """Whether the service still accepts this desktop's token: True, False (refused: pair again), or None when
    it cannot be asked now or the desktop is not paired."""
    try:
        status, _ = _desktop_request('GET', '/desktop/handoff', None, STATE_SECONDS)
    except ValueError:
        return None
    return False if status == 401 else True if status == 200 else None


def unpair():
    """Undo the pairing this app made: ask the service to revoke its token (DELETE /desktop/pair, the token in the
    header), then remove the token and desktop-link.json from this machine, also when the service cannot be reached
    or refuses. Returns whether the service confirmed. A set-up written by hand is not touched, here or on the
    service (None); no file is removed but the two save_pairing writes."""
    if not _own_pairing():
        return None
    confirmed = False
    try:
        status, _ = _desktop_request('DELETE', '/desktop/pair', None, PAIR_SECONDS, token_file=str(token_path()))
        confirmed = status == 200
    except ValueError:
        pass
    for path in (token_path(), config_path()):
        try:
            os.unlink(path)
        except OSError:
            pass
    return confirmed


def pair_withdraw(service, pairing):
    """Tell the service a pairing is given up, so its code can no longer be approved. Best effort: False when the
    service could not be told (the code then expires there by itself)."""
    try:
        status, _ = _pair_request(service, '/desktop/pair/cancel', {'pairing': pairing})
    except ValueError:
        return False
    return status == 200


def revoke(service, token):
    """Revoke a token claimed for a pairing that was given up meanwhile; it was never kept. Best effort."""
    base = pair_address(service)
    try:
        status, _ = _request(base, urllib.parse.urlsplit(base).hostname, 'DELETE', '/desktop/pair', None,
                             PAIR_SECONDS, token)
    except ValueError:
        return False
    return status == 200


STATE_SECONDS = 4


def handoff_state(service=None, token_file=None):
    """The phone stream's state from GET /desktop/handoff: {'available': True, 'station', 'status': {...}} while it is
    on air, else {'available': False, 'reason': words}. Unreachable when the service cannot be reached, Answered when it
    refused or answered otherwise."""
    status, answer = _desktop_request('GET', '/desktop/handoff', None, STATE_SECONDS, service, token_file)
    if status == 200 and answer.get('available') is True and isinstance(answer.get('status'), dict):
        return answer
    if status == 200 and answer.get('available') is False:
        return {'available': False, 'reason': _scrub(str(answer.get('reason') or 'it is no longer on air'))[:300]}
    if status == 404:
        return {'available': False, 'reason': _scrub(str(answer.get('error') or 'there is no phone stream'))[:300]}
    if status == 401:
        raise Answered('The Listening Room service refused this desktop\'s token.')
    raise Answered('The Listening Room service answered HTTP %d.' % status)


def handoff_next(service=None, token_file=None):
    """POST /desktop/handoff/next: the next track for everyone on the phone stream. Returns the answer's status (or
    None); ValueError in words when the service refused."""
    status, answer = _desktop_request('POST', '/desktop/handoff/next', {}, HANDOFF_SECONDS, service, token_file)
    if status != 200:
        raise ValueError('The phone stream did not skip: %s' % _scrub(str(answer.get('error') or 'HTTP %d' % status))[:300])
    return answer.get('status') if isinstance(answer.get('status'), dict) else None


def handoff_stop(service=None, token_file=None):
    """DELETE /desktop/handoff: end the phone stream for everyone listening."""
    status, answer = _desktop_request('DELETE', '/desktop/handoff', None, HANDOFF_SECONDS, service, token_file)
    if status not in (200, 404):
        raise ValueError('The phone stream did not stop: %s' % _scrub(str(answer.get('error') or 'HTTP %d' % status))[:300])
    return answer


def main(argv=None):
    parser = argparse.ArgumentParser(prog='listening-desktop-link', description=__doc__.splitlines()[0])
    parser.add_argument('--service', help='the MCP service base URL (https://…)')
    parser.add_argument('--token-file', help='the desktop token, in a file of mode 0600')
    parser.add_argument('--socket', help='the session socket (default: the session\'s own)')
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(name)s %(message)s', stream=sys.stderr)
    follow = None
    if not (args.service or args.token_file):
        def follow():
            """The pairing as it is now (Preferences may have written, replaced or removed it)."""
            try:
                found, file = configured()
                return protocol.service_url(found), protocol.read_token(file)
            except protocol.ConfigError:
                return None
    try:
        if follow:
            service = token = None
        else:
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
        Link(service, token, Desktop(path), follow).run()
    except KeyboardInterrupt:
        return 0


if __name__ == '__main__':
    sys.exit(main())
