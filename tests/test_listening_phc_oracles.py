"""Independent acceptance oracles for PHC (phone continuation): a station handed to the phone keeps playing similar
music, and the desktop can see and control it.

Owned by the PHC acceptance author, written from docs/plans/listening-room-phone-continuation.md alone, before the
implementation. Two kinds of test live here:

* ORACLE self-tests (class Oracle): the fake Jellyfin answers Instant Mix and item lookups as Jellyfin 10.10 does and
  refuses an unauthenticated request; the fake AudioMuse answers /api/similar_tracks as AudioMuse-AI v0.8.8 does, and
  each of its failure modes really fails; the aired-sequence reader and the silence measure have negative controls.
  They pass on any build.
* PRODUCT checks: everything else. The real `src/mcp_service.py serve` on 127.0.0.1 with real `token` commands, a
  desktop token for session `den`, the fakes above, and a listener that opens the handoff's links as a phone does.
  On main they FAIL with a message that starts with NOT_YET and names what is missing (the handoff refuses a
  station's `generation`; there is no `GET /desktop/handoff`), never with an error. Class Unchanged holds what main
  already does right and passes before and after.

What runs: scenarios (one service each) in threads side by side, as in the O18S oracles; a test asserts the findings
of one criterion. Everything is loopback (tests/netguard.py). ffmpeg must be on PATH (the dev shell has it).

What the checks bind in the product is the plan's section "What the oracles bind", nothing else.

Author-set numbers (the plan lists them):
  GAP_S 1.0             silence at the change from the last listed track to the continuation (O18S criterion 9)
  CHANGE_S 3            the continuation track is on air within 3 s of the last listed track's end
  AUDIOMUSE_GIVE_UP_S 10  AudioMuse that does not answer is given up within 10 s (the fallback then still makes the
                        change gapless for a 24 s last track)
  CONTINUE_LIMIT_S 30   from the last listed track's end, either a continuation airs or the station has ended with a
                        reason, within 30 s
  END_S 5               a stopped or ended station's streams end within 5 s (O18S)
  STATUS_S 3            GET /desktop/handoff reflects a change (a track, a listener, the end) within 3 s
  REPEAT_WINDOW 40      no track airs twice within 40 aired tracks (station_engine.MAX_RECENT)
  SIMILAR_N 100 / MIX_LIMIT 200  the most AudioMuse results (`n`) and Instant Mix items (`Limit`) one request asks for
  NEXT_S 8              after Next, a track is on air within 8 s (after the continuation's own sources answered)
"""
import hashlib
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
import unittest
import urllib.parse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_listening_o18s_oracles as o18s   # noqa: E402  (helpers: the listener, the scenario runner, fixture audio)

o18m = o18s.o18m
ROOT = HERE.parents[0]
SERVICE = o18m.SERVICE
SOURCE = SERVICE.parent
PLAN = ROOT / 'docs/plans/listening-room-phone-continuation.md'
sys.path.insert(0, str(SOURCE))

NOT_YET = 'NOT IMPLEMENTED YET (PHC): '
GAP_S, CHANGE_S, AUDIOMUSE_GIVE_UP_S, CONTINUE_LIMIT_S, END_S, STATUS_S = 1.0, 3, 10, 30, 5, 3
REPEAT_WINDOW, SIMILAR_N, MIX_LIMIT, NEXT_S = 40, 100, 200, 8
AUDIOMUSE_TOKEN = 'phcAUDIOMUSEcanary4e1f'          # a fixture value, never a real credential
SESSION = 'den'
FAILURE = r'(?i)\bnot\b|could|fail|invalid|unexpected|error|unavailable|no |nothing|ran out|refus|reach|down|empty'


# ================================================================================================= the library

def tid(name):
    """A Jellyfin-shaped item id (32 hex digits) for a fixture name."""
    return hashlib.md5(name.encode()).hexdigest()


def _track(name, seconds, base, genres=('Ambient',), kind='Audio'):
    return {'id': tid(name), 'name': name, 'seconds': seconds, 'base': base, 'slope': 20, 'genres': list(genres),
            'type': kind}


SEED_LONG = _track('Long seed', 24, 400)
SEED = _track('Seed', 6, 420)
SIMILAR = [_track('Similar %d' % (i + 1), 6, 300 + 13 * i) for i in range(14)]     # what AudioMuse finds
MIX = [_track('Mix %d' % (i + 1), 6, 700 + 17 * i) for i in range(5)]              # what Instant Mix adds
ALBUM_TRACKS = [_track('Album piece %d' % (i + 1), 5, 950 + 20 * i) for i in range(2)]
VIDEO = _track('A concert film', 60, 1000, kind='Video')
LONE = _track('Lone song', 6, 1100, genres=())          # no genre: Jellyfin's Instant Mix is the song alone
ALBUM = {'id': tid('Album'), 'name': 'Phone album', 'tracks': ALBUM_TRACKS}
ITEMS = {item['id']: item for item in [SEED_LONG, SEED, LONE, VIDEO] + SIMILAR + MIX + ALBUM_TRACKS}
HOSTILE_IDS = ['../../System/Info', 'https://www.youtube.com/watch?v=Zq8CanaryYT1', 'a' * 300, '', None, 17,
               tid('not in this library'), VIDEO['id']]

_AUDIO, _AUDIO_LOCK = {}, threading.Lock()


def audio(identity):
    with _AUDIO_LOCK:
        if identity not in _AUDIO:
            _AUDIO[identity] = o18s.wav_bytes(o18s.track_samples(ITEMS[identity]), o18s.RATE)
        return _AUDIO[identity]


def row(item):
    value = {'Id': item['id'], 'Name': item['name'], 'Type': item['type'], 'MediaType': 'Video' if item['type'] == 'Video' else 'Audio',
             'RunTimeTicks': item['seconds'] * 10000000, 'Genres': item['genres']}
    if item['type'] == 'Audio':
        value.update({'Artists': ['Fixture Ensemble'], 'AlbumArtist': 'Fixture Ensemble', 'Container': 'wav',
                      'Album': ALBUM['name'] if item in ALBUM_TRACKS else 'Singles'})
    return value


class FakeLibrary:
    """A Jellyfin 10.10 that holds the fixture items. 401 without `Authorization: MediaBrowser ..., Token=` (as
    o18m.jellyfin_refuses). Instant Mix (`/Songs|Items|Albums|Playlists|Artists/<id>/InstantMix`) answers Jellyfin's
    QueryResult `{Items, TotalRecordCount, StartIndex}`: for a song, the song first and then the songs of its genres
    (MusicManager.GetInstantMixFromSong), cut to `Limit`; 404 for an unknown id. `mix` sets what follows the seed
    (None: MIX; 'empty': nothing). Every request is recorded as (monotonic time, path, query dict, headers)."""

    def __init__(self, mix=None):
        owner = self
        self.requests, self.mix, self.lock = [], mix, threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def send(self, status, body, kind='application/json'):
                self.send_response(status)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                if self.command != 'HEAD':
                    try:
                        self.wfile.write(body)
                    except OSError:
                        pass

            def json(self, value, status=200):
                self.send(status, json.dumps(value).encode())

            def do_GET(self):
                path, _, query = self.path.partition('?')
                params = {key.lower(): value[0] for key, value in urllib.parse.parse_qs(query).items()}
                with owner.lock:
                    owner.requests.append((time.monotonic(), path, params, dict(self.headers)))
                if o18m.jellyfin_refuses(self, o18m.JELLYFIN_SECRET):
                    return
                parts = [part for part in path.split('/') if part]
                lower = [part.lower() for part in parts]
                if lower and lower[0] == 'audio':
                    item = ITEMS.get(parts[1]) if len(parts) > 1 else None
                    if item is None or item['type'] != 'Audio':
                        return self.send(404, b'{}')
                    return self.send(200, audio(item['id']), 'audio/wav')
                if lower and 'system' in lower:
                    return self.json({'ServerName': 'fixture', 'Version': '10.10.7', 'Id': 'fixture'})
                if len(parts) == 3 and lower[2] == 'instantmix':
                    return self.instant_mix(parts[1], params)
                if lower and lower[-1] == 'items' or (len(lower) >= 2 and lower[-2] == 'items' and parts[-1] in ITEMS):
                    return self.items(parts, lower, params)
                if parts and parts[-1] in ITEMS:
                    return self.json(row(ITEMS[parts[-1]]))
                if parts and parts[-1] == ALBUM['id']:
                    return self.json({'Id': ALBUM['id'], 'Name': ALBUM['name'], 'Type': 'MusicAlbum'})
                return self.send(404, b'{}')

            do_HEAD = do_GET

            def instant_mix(self, identity, params):
                if identity in ITEMS:
                    seed = ITEMS[identity]
                    rows = [row(seed)] if seed['type'] == 'Audio' else []
                elif identity == ALBUM['id']:
                    rows = [row(track) for track in ALBUM_TRACKS]
                else:
                    return self.send(404, b'')
                if owner.mix != 'empty' and (identity not in ITEMS or ITEMS[identity]['genres']):
                    rows += [row(track) for track in (owner.mix or MIX) if track['id'] != identity]
                total = len(rows)
                try:
                    limit = int(params.get('limit', '0'))
                except ValueError:
                    limit = 0
                if 0 < limit < len(rows):
                    rows = rows[:limit]
                self.json({'Items': rows, 'TotalRecordCount': total, 'StartIndex': 0})

            def items(self, parts, lower, params):
                if parts[-1] in ITEMS:
                    return self.json(row(ITEMS[parts[-1]]))
                if params.get('ids'):
                    wanted = [value for value in params['ids'].split(',') if value in ITEMS]
                    rows = [row(ITEMS[value]) for value in wanted]
                    kinds = [kind.strip().lower() for kind in params.get('includeitemtypes', '').split(',') if kind.strip()]
                    if kinds:
                        rows = [value for value in rows if value['Type'].lower() in kinds]
                elif params.get('parentid') == ALBUM['id'] or (len(parts) >= 3 and parts[-2] == ALBUM['id']):
                    rows = [row(track) for track in ALBUM_TRACKS]
                else:
                    rows = []
                self.json({'Items': rows, 'TotalRecordCount': len(rows), 'StartIndex': 0})

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def log(self):
        with self.lock:
            return list(self.requests)

    def mixes(self):
        return [entry for entry in self.log() if entry[1].lower().endswith('/instantmix')]

    def fetched(self):
        """[(time, item id)] of every audio fetch, in order."""
        return [(at, path.split('/')[2]) for at, path, _, _ in self.log() if path.lower().startswith('/audio/')
                and len(path.split('/')) > 2]

    def looked_up(self, identity, before):
        """True when the library was asked about `identity` (by Ids, by its path, or as an Instant Mix item) before."""
        for at, path, params, _ in self.log():
            if at > before:
                break
            if identity in (params.get('ids') or '').split(',') or path.rstrip('/').endswith('/' + identity):
                return True
        return False

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


# ================================================================================================= AudioMuse

class FakeAudioMuse:
    """AudioMuse-AI v0.8.8's `GET /api/similar_tracks` (app_voyager.py): `item_id` (or title and artist) and `n`
    (default 10); answers a JSON array of `{item_id, title, author, album, distance}`, 400 without an item, 404
    `{"error": ...}` when the track is not in its index or nothing is similar. It has no authentication of its own;
    a deployment may put a bearer in front of it, so this fake records the Authorization header and accepts any.

    Modes: 'ok' (SIMILAR), 'slow' (`delay` seconds, then 'ok'), 'notfound' (404, v0.8.8's own error), 'error' (500),
    'text' (200, not JSON), 'object' (200, a JSON object without a list), 'huge' (200, 4 MiB of JSON), 'hostile'
    (ids with paths, URLs, a video, ids not in the library), 'loop' (the seed and two tracks, always), 'empty' ([])."""

    def __init__(self, mode='ok', delay=0., similar=None):
        owner = self
        self.mode, self.delay, self.similar = mode, delay, similar or SIMILAR
        self.requests, self.lock = [], threading.Lock()

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def send(self, status, body, kind='application/json'):
                try:
                    self.send_response(status)
                    self.send_header('Content-Type', kind)
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

            def do_GET(self):
                path, _, query = self.path.partition('?')
                params = {key: value[0] for key, value in urllib.parse.parse_qs(query).items()}
                with owner.lock:
                    owner.requests.append((time.monotonic(), path, params, dict(self.headers)))
                if path != '/api/similar_tracks':
                    return self.send(404, b'{"error": "not found"}')
                identity = params.get('item_id')
                if not identity:
                    return self.send(400, json.dumps({'error': "Request must include either 'item_id' or both 'title' "
                                                               "and 'artist'."}).encode())
                if owner.mode == 'slow':
                    time.sleep(owner.delay)
                mode = owner.mode
                if mode == 'notfound':
                    return self.send(404, b'{"error": "Target track not found in index or no similar tracks found."}')
                if mode == 'error':
                    return self.send(500, b'{"error": "An unexpected error occurred."}')
                if mode == 'text':
                    return self.send(200, b'<html>AudioMuse is starting</html>', 'text/html')
                if mode == 'object':
                    return self.send(200, b'{"status": "ok"}')
                if mode == 'huge':
                    return self.send(200, b'[' + b','.join([b'{"item_id": "%s", "title": "x"}' % (b'f' * 32)] * 100000) + b']')
                if mode == 'empty':
                    return self.send(200, b'[]')
                if mode == 'hostile':
                    rows = [{'item_id': value, 'title': 'hostile', 'author': 'x', 'album': 'unknown', 'distance': .1}
                            for value in HOSTILE_IDS] + ['not a row', 5]
                    return self.send(200, json.dumps(rows).encode())
                tracks = [SEED] + SIMILAR[:2] if mode == 'loop' else owner.similar
                try:
                    count = max(1, int(params.get('n', '10')))
                except ValueError:
                    count = 10
                rows = [{'item_id': item['id'], 'title': item['name'], 'author': 'Fixture Ensemble', 'album': 'unknown',
                         'distance': round(.05 * (index + 1), 3)}
                        for index, item in enumerate(track for track in tracks if mode == 'loop' or track['id'] != identity)]
                self.send(200, json.dumps(rows[:count]).encode())

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def log(self):
        with self.lock:
            return list(self.requests)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def closed_url():
    port = o18m.free_port()
    return 'http://127.0.0.1:%d' % port


# ================================================================================================= the service

class PhcService(o18m.RunningService):
    """`mcp_service.py serve` with the library, and AudioMuse when `audiomuse` is a URL. No inherited AudioMuse or
    presenter environment, no XDG_RUNTIME_DIR (as in the cluster)."""

    def __init__(self, directory, jellyfin, audiomuse=None, token=True, args=()):
        self.directory = Path(directory)
        self.state = self.directory / 'state'
        self.port = o18m.free_port()
        self.log = self.directory / ('service-%d.log' % self.port)
        environment = dict(os.environ, PYTHONUNBUFFERED='1', JELLYFIN_URL=jellyfin, JELLYFIN_TOKEN=o18m.JELLYFIN_SECRET,
                           JELLYFIN_USER_ID=o18s.USER_ID)
        for name in ('XDG_RUNTIME_DIR', 'AUDIOMUSE_URL', 'AUDIOMUSE_TOKEN', 'PRESENTER_LLM_URL', 'PRESENTER_VOICE_URL',
                     'PRESENTER_LLM_TOKEN', 'PRESENTER_VOICE_TOKEN'):
            environment.pop(name, None)
        if audiomuse:
            environment['AUDIOMUSE_URL'] = audiomuse
            if token:
                environment['AUDIOMUSE_TOKEN'] = AUDIOMUSE_TOKEN
        self.environment = environment
        with open(self.log, 'ab') as output:
            self.process = subprocess.Popen(
                [sys.executable, str(SERVICE), 'serve', '--listen', '127.0.0.1:%d' % self.port, '--state',
                 str(self.state), *args], stdout=output, stderr=subprocess.STDOUT, env=environment, cwd=self.directory)

        def ready():
            if self.process.poll() is not None:
                return True
            try:
                with socket.create_connection(('127.0.0.1', self.port), timeout=.2):
                    return True
            except OSError:
                return False
        o18m.wait_until(ready, o18m.STARTUP_S)
        if self.process.poll() is not None:
            raise AssertionError('mcp_service.py serve exited (%s): %s' % (self.process.returncode, self.output()[-600:]))


RIGS = []


class Rig:
    """One service with its own library, AudioMuse (or none, or a closed port), state and desktop token."""

    def __init__(self, audiomuse='ok', delay=0., mix=None, token=True):
        self.dir = Path(tempfile.mkdtemp(prefix='phc-'))
        self.library = FakeLibrary(mix)
        self.audiomuse = FakeAudioMuse(audiomuse, delay) if audiomuse not in (None, 'none', 'down') else None
        url = self.audiomuse.url if self.audiomuse else closed_url() if audiomuse == 'down' else None
        self.listeners = []
        RIGS.append(self)
        self.service = PhcService(self.dir, self.library.url, url, token)
        self.port = self.service.port
        self.desktop = self.service.token('den-desktop', desktop=SESSION)

    def close(self):
        for listener in self.listeners:
            listener.stop()
        self.service.stop()
        self.library.stop()
        if self.audiomuse:
            self.audiomuse.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def request(self, method, path, body=None, token=None, headers=None):
        send = {'Accept': 'application/json'}
        token = self.desktop if token is None else token
        if token:
            send['Authorization'] = 'Bearer ' + token
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            send['Content-Type'] = 'application/json'
        elif method in ('POST', 'PUT'):
            data = b''
        send.update(headers or {})
        status, response_headers, raw = o18m.http_request(self.port, method, path, data, send)
        try:
            answer = o18m.parse_body(response_headers, raw)
        except ValueError:
            answer = raw[:300]
        return status, answer

    def handoff(self, body, token=None):
        return self.request('POST', '/desktop/handoff', body, token)

    def handed(self, body):
        """A handoff that must start: (answer, the moment it was asked). Fails with NOT_YET when the service refuses
        what PHC adds (a station's generation)."""
        asked = time.monotonic()
        status, answer = self.handoff(body)
        links = answer.get('links') if isinstance(answer, dict) else None
        if status != 200 or not isinstance(links, dict) or not links.get('full'):
            said = json.dumps(answer)[:300] if isinstance(answer, (dict, list)) else repr(answer)
            if status == 400 and 'generation' in json.dumps(body) and re.search(r'(?i)carries|only|generation', said):
                raise AssertionError(NOT_YET + 'the handoff refuses a station\'s generation: HTTP 400 %s' % said)
            raise AssertionError('the handoff did not start: HTTP %s %s' % (status, said))
        return answer, asked

    def state(self, token=None):
        """GET /desktop/handoff: (HTTP status, answer)."""
        return self.request('GET', '/desktop/handoff', token=token)

    def status(self):
        """The handoff's state, or an AssertionError with NOT_YET when the route does not exist."""
        status, answer = self.state()
        if status == 404 and isinstance(answer, dict) and answer.get('error') == 'not found':
            raise AssertionError(NOT_YET + 'GET /desktop/handoff (the handoff\'s state, for its desktop) answered 404 '
                                           '"not found"')
        if status != 200 or not isinstance(answer, dict):
            raise AssertionError('GET /desktop/handoff answered HTTP %s %r' % (status, answer))
        return answer

    def next(self, token=None):
        status, answer = self.request('POST', '/desktop/handoff/next', {}, token)
        return status, answer

    def stop(self, token=None):
        return self.request('DELETE', '/desktop/handoff', token=token)

    def follow(self, link):
        parts = urllib.parse.urlsplit(link)
        listener = o18s.Listener(self.port, parts.path + ('?' + parts.query if parts.query else ''))
        self.listeners.append(listener)
        return listener


def _close_rigs():
    for rig in RIGS:
        try:
            rig.close()
        except Exception:     # noqa: BLE001  (cleanup)
            pass


import atexit  # noqa: E402
atexit.register(_close_rigs)


def station(sources, generation='audiomuse', end_policy='stop', name='Phone station'):
    value = {'name': name, 'sources': sources, 'end_policy': end_policy}
    if generation:
        value['generation'] = {'kind': generation}
    return value


def track_source(item):
    return {'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': item['id'], 'type': 'Audio',
                                                  'name': item['name']}}


def album_source():
    return {'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': ALBUM['id'], 'type': 'MusicAlbum',
                                                  'name': ALBUM['name']}}


def body(seed=SEED, generation='audiomuse', end_policy='stop', item=None, position=None, sources=None):
    value = {'station': station(sources or [track_source(seed)], generation, end_policy)}
    if item is not None:
        value['item'] = {'provider': 'jellyfin', 'id': item}
    if position is not None:
        value['position'] = position
    return value


class Watch:
    """Polls GET /desktop/handoff every 0.3 s and keeps (time, answer). `aired()` is the sequence of tracks on air."""

    def __init__(self, rig):
        self.rig, self.seen, self.stopped = rig, [], False
        self.failure = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        while not self.stopped:
            try:
                self.seen.append((time.monotonic(), self.rig.status()))
            except AssertionError as error:
                self.failure = str(error)
                return
            except OSError:
                pass
            time.sleep(.3)

    def close(self):
        self.stopped = True
        self.thread.join(2)

    def check(self):
        if self.failure:
            raise AssertionError(self.failure)

    def aired(self):
        return aired(answer for _, answer in self.seen)

    def first(self, predicate, after=0.):
        return next(((at, answer) for at, answer in list(self.seen) if at >= after and predicate(answer)), (None, None))

    def latest(self):
        return self.seen[-1][1] if self.seen else {}


def aired(answers):
    """The tracks on air, in order, from a sequence of GET /desktop/handoff answers (a change of `status.item`)."""
    order = []
    for answer in answers:
        item = ((answer or {}).get('status') or {}).get('item') if (answer or {}).get('available') else None
        if item and (not order or order[-1] != item):
            order.append(item)
    return order


def repeats(order, window=REPEAT_WINDOW):
    return [item for index, item in enumerate(order) if item in order[max(0, index - window):index]]


def on_air(answer):
    return bool((answer or {}).get('available')) and bool(((answer or {}).get('status') or {}).get('item'))


def ended(answer):
    return isinstance(answer, dict) and answer.get('available') is False


def words(text, *patterns):
    """Why `text` is not a sentence of at least three words that matches every pattern, or ''."""
    if not isinstance(text, str) or len(re.findall(r'[A-Za-z]{3,}', text)) < 3:
        return 'not a sentence: %r' % (text,)
    missing = [pattern for pattern in patterns if not re.search(pattern, text)]
    return '%r does not match %s' % (text, missing) if missing else ''


def wait_for(predicate, seconds, step=.2):
    return o18m.wait_until(predicate, seconds, step)


# ================================================================================================= scenarios

def scenario_continues(s):
    """Criteria 1-3, 9: a one-track AudioMuse station (Stop) continues with AudioMuse's similar tracks, gaplessly."""
    rig = Rig('ok')
    answer, asked = rig.handed(body(SEED_LONG))
    s.note('handoff accepted with generation', True)
    listener = rig.follow(answer['links']['full'])
    watch = Watch(rig)
    time.sleep(2)
    watch.check()
    seed_end = asked + SEED_LONG['seconds']
    wait_for(lambda: len(watch.aired()) >= 3, SEED_LONG['seconds'] + 2 * 6 + 12)
    order = watch.aired()
    similar = {item['id'] for item in SIMILAR}
    at, first = watch.first(lambda a: on_air(a) and a['status']['item'] in similar)
    s.note('continues with AudioMuse', order[:1] == [SEED_LONG['id']] and len(order) >= 3 and all(i in similar for i in order[1:]),
           'aired %s' % [ITEMS.get(i, {'name': i})['name'] for i in order])
    s.note('change on time', at is not None and at - seed_end <= CHANGE_S,
           'the first similar track was on air %s s after the last listed track\'s end (bound %d s)'
           % (None if at is None else round(at - seed_end, 1), CHANGE_S))
    capture = o18s.Capture(listener)
    s.note('no gap', listener.ended is None and capture.raw and capture.silence <= GAP_S
           and listener.longest_wait() <= o18s.STALL_S,
           'stream open: %s; longest silence %.2f s (bound %.1f); longest wait %.1f s'
           % (listener.ended is None, capture.silence, GAP_S, listener.longest_wait()))
    asks = rig.audiomuse.log()
    good = [entry for entry in asks if entry[1] == '/api/similar_tracks']
    seeds = {entry[2].get('item_id') for entry in good}
    sizes = [entry[2].get('n') for entry in good]
    s.note('AudioMuse asked as v0.8.8 answers', good and seeds <= set(order) | {SEED_LONG['id']}
           and all(str(n).isdigit() and 1 <= int(n) <= SIMILAR_N for n in sizes)
           and all(entry[3].get('Authorization') == 'Bearer ' + AUDIOMUSE_TOKEN for entry in good),
           'requests %r' % [(entry[1], entry[2], 'Authorization' in entry[3]) for entry in asks][:5])
    fetched = rig.library.fetched()
    unverified = [identity for at, identity in fetched if identity in similar and not rig.library.looked_up(identity, at)]
    s.note('AudioMuse ids verified in the library first', fetched and not unverified,
           'fetched without a library lookup first: %s' % unverified)
    s.note('AudioMuse first, no Instant Mix while it answers', not rig.library.mixes(),
           [entry[1] for entry in rig.library.mixes()])
    s.note('no repeats', not repeats(order), order)
    latest = watch.latest()
    status = latest.get('status') or {}
    current = ITEMS.get(status.get('item'), {})
    s.note('state while on air', latest.get('available') is True and status.get('station') == 'Phone station'
           and status.get('title') == current.get('name') and status.get('listeners') == 1
           and latest.get('station') == 'handoff-' + SESSION, latest)
    other = rig.follow(answer['links']['music'])
    two = wait_for(lambda: ((watch.latest().get('status') or {}).get('listeners') == 2), STATUS_S + 1)
    s.note('two listeners', two and other.status == 200, watch.latest())
    other.stop()
    watch.close()


def scenario_instant_mix(s, audiomuse):
    """Criteria 1, 4: Instant Mix carries on when AudioMuse is not configured ('none'), down, answers 500 or 404."""
    rig = Rig(audiomuse, token=False)
    answer, asked = rig.handed(body(SEED))
    listener = rig.follow(answer['links']['full'])
    watch = Watch(rig)
    mix = {item['id'] for item in MIX}
    wait_for(lambda: len(watch.aired()) >= 3, SEED['seconds'] + 6 + CONTINUE_LIMIT_S)
    watch.check()
    order = watch.aired()
    at, _ = watch.first(lambda a: on_air(a) and a['status']['item'] in mix)
    s.note('continues with Instant Mix', order[:1] == [SEED['id']] and len(order) >= 2 and all(i in mix for i in order[1:]),
           'aired %s' % [ITEMS.get(i, {'name': i})['name'] for i in order])
    seed_end = asked + SEED['seconds']
    bound = CHANGE_S + (AUDIOMUSE_GIVE_UP_S if audiomuse != 'none' else 0)
    s.note('Instant Mix on time', at is not None and at - seed_end <= bound,
           'first Instant Mix track %s s after the seed\'s end (bound %d s)' % (None if at is None else round(at - seed_end, 1), bound))
    mixes = rig.library.mixes()
    limits = [entry[2].get('limit') for entry in mixes]
    s.note('Instant Mix asked as Jellyfin answers', mixes and all(str(n).isdigit() and 1 <= int(n) <= MIX_LIMIT for n in limits)
           and all(o18m.jellyfin_authenticated(entry[3], o18m.JELLYFIN_SECRET) for entry in mixes)
           and all(entry[1].split('/')[2] in set(order) | {SEED['id']} for entry in mixes),
           [(entry[1], entry[2]) for entry in mixes][:4])
    s.note('no repeats', not repeats(order) and order.count(SEED['id']) == 1, order)
    s.note('stream open', listener.ended is None and listener.alive(3), '')
    if audiomuse in ('down', 'error', 'notfound'):
        problems = ' '.join(str(p) for _, a in watch.seen for p in ((a.get('status') or {}).get('problems') or []))
        s.note('AudioMuse failure said', re.search(r'(?i)audiomuse', problems) and not words(problems),
               'status.problems said %r' % problems[:300])
    watch.close()


def scenario_garbage(s):
    """Criteria 4, 5: AudioMuse answers garbage (one handoff per kind): nothing but verified library audio airs, the
    service fetches nothing it was not sure of, and Instant Mix carries on."""
    rig = Rig('text')
    mix = {item['id'] for item in MIX}
    for mode in ('text', 'object', 'huge', 'hostile', 'empty'):
        rig.audiomuse.mode = mode
        answer, asked = rig.handed(body(SEED))
        listener = rig.follow(answer['links']['full'])
        watch = Watch(rig)
        wait_for(lambda: len(watch.aired()) >= 2 or ended(watch.latest()), SEED['seconds'] + CONTINUE_LIMIT_S)
        watch.check()
        order = watch.aired()
        s.note('%s: Instant Mix carries on' % mode, len(order) >= 2 and order[1] in mix,
               'aired %s' % [ITEMS.get(i, {'name': i})['name'] for i in order])
        s.note('%s: stream open' % mode, listener.ended is None and rig.service.process.poll() is None, '')
        watch.close()
        listener.stop()
    paths = [path for _, path, _, _ in rig.library.log()]
    fetched = {identity for _, identity in rig.library.fetched()}
    s.note('only verified library audio', VIDEO['id'] not in fetched and tid('not in this library') not in fetched
           and not any('system/info' in p.lower() and '..' in p for p in paths)
           and not any('youtube' in p.lower() or 'a' * 300 in p for p in paths),
           'fetched %s' % sorted(ITEMS.get(i, {'name': i})['name'] for i in fetched))


def scenario_ends(s, case):
    """Criteria 1, 6: what cannot continue ends with a reason in words, never in silence.
    'stop': a Stop station that is not generated ends after its last track, asking nothing about similar music.
    'nothing': AudioMuse finds nothing (v0.8.8's 404) and Instant Mix has only the seed (a song with no genre).
    'loop': every source offers only tracks that already aired (the repeat window)."""
    rig = Rig({'stop': 'ok', 'nothing': 'notfound', 'loop': 'loop'}[case], mix='empty' if case != 'stop' else None)
    seed = LONE if case == 'nothing' else SEED
    answer, asked = rig.handed(body(seed, generation='collection' if case == 'stop' else 'audiomuse'))
    listener = rig.follow(answer['links']['full'])
    watch = Watch(rig)
    over = wait_for(lambda: ended(watch.latest()), SEED['seconds'] * 4 + CONTINUE_LIMIT_S + 5)
    watch.check()
    order = watch.aired()
    final = watch.latest()
    at, _ = watch.first(ended)
    reason = final.get('reason')
    if case == 'stop':
        said = words(reason, r'(?i)last track|ran out|no more|end of')
        quiet = not rig.audiomuse.log() and not rig.library.mixes()
        s.note('stop ends after its last track', over and order == [SEED['id']] and not said and quiet,
               'aired %s; reason %r (%s); asked AudioMuse %d times, Instant Mix %d times'
               % (order, reason, said, len(rig.audiomuse.log()), len(rig.library.mixes())))
    else:
        said = words(reason, r'(?i)similar|continu', FAILURE)
        limit = asked + seed['seconds'] * (3 if case == 'loop' else 1) + CONTINUE_LIMIT_S
        s.note('%s: ends with a reason' % case, over and not said and at is not None and at <= limit,
               'aired %s; ended: %s; reason %r (%s)' % ([ITEMS.get(i, {'name': i})['name'] for i in order], over, reason, said))
        s.note('%s: no repeats' % case, order and not repeats(order), order)
    s.note('%s: listeners hear the end' % case, o18s.ends_within(listener, END_S), '')
    watch.close()


def scenario_album(s):
    """Criteria 1, 5: an album station continues after its last track; AudioMuse is seeded by a track that aired,
    never by the album."""
    rig = Rig('ok')
    answer, _ = rig.handed(body(sources=[album_source()], item=ALBUM_TRACKS[0]['id'], position=0))
    rig.follow(answer['links']['full'])
    watch = Watch(rig)
    wait_for(lambda: len(watch.aired()) >= 3, 5 * 2 + 6 + 15)
    watch.check()
    order = watch.aired()
    similar = {item['id'] for item in SIMILAR}
    s.note('album continues', order[:2] == [t['id'] for t in ALBUM_TRACKS] and len(order) >= 3 and order[2] in similar,
           [ITEMS.get(i, {'name': i})['name'] for i in order])
    seeds = [entry[2].get('item_id') for entry in rig.audiomuse.log()]
    s.note('seeded by an aired track', seeds and ALBUM['id'] not in seeds and all(seed in set(order) for seed in seeds), seeds)
    watch.close()


def scenario_ended_station(s):
    """Criterion 12 on the service: a one-track AudioMuse station handed with its track at a position past the end
    (a station that already ended on the desktop) starts with a similar track, not the seed again."""
    rig = Rig('ok')
    answer, _ = rig.handed(body(SEED, item=SEED['id'], position=9999))
    starts = (answer.get('starts') or {}).get('item')
    s.note('an ended station resumes after its last track', starts in {item['id'] for item in SIMILAR}, answer.get('starts'))


def scenario_interrupted(s, how):
    """Criterion 7: the station is stopped ('delete') or its link revoked ('revoke') while the continuation is being
    fetched (AudioMuse answers 8 s late). Nothing comes back."""
    rig = Rig('slow', delay=8)
    answer, asked = rig.handed(body(SEED))
    listener = rig.follow(answer['links']['full'])
    watch = Watch(rig)
    wait_for(lambda: rig.audiomuse.log(), SEED['seconds'] + 3)
    watch.check()
    asked_at = rig.audiomuse.log()[0][0] if rig.audiomuse.log() else None
    s.note('%s: the continuation was being fetched' % how, asked_at is not None, 'AudioMuse was never asked')
    time.sleep(1)
    at = time.monotonic()
    if how == 'delete':
        status, _ = rig.stop()
        s.note('delete: stopped', status in (200, 204), status)
    else:
        rig.service.cli('revoke', 'handoff-' + SESSION, check=False)
    s.note('%s: the stream ends' % how, o18s.ends_within(listener, END_S), '')
    time.sleep(8 + 4)
    late = [entry for entry in rig.library.log() if entry[0] > at + 1 and entry[1].lower().startswith('/audio/')]
    if how == 'delete':
        state = watch.latest()
        s.note('delete: nothing airs after the stop', not late and ended(state) and not words(state.get('reason'), r'(?i)stop|ended|off'),
               'audio fetched after the stop: %s; state %r' % ([entry[1] for entry in late], state))
    parts = urllib.parse.urlsplit(answer['links']['full'])
    refused = o18s.ask(rig.port, parts.path + '?' + parts.query)[0]
    s.note('%s: the link stays dead' % how, refused in (401, 403, 404), 'HTTP %s' % refused)
    watch.close()


def scenario_next(s):
    """Criteria 8, 10: Next, pressed ten times in two seconds and while the continuation is still being fetched."""
    rig = Rig('ok')
    answer, asked = rig.handed(body(SEED))
    listener = rig.follow(answer['links']['full'])
    watch = Watch(rig)
    wait_for(lambda: len(watch.aired()) >= 2, SEED['seconds'] + 10)
    watch.check()
    before_am, before_audio = len(rig.audiomuse.log()), len(rig.library.fetched())
    statuses = []
    for _ in range(10):
        statuses.append(rig.next()[0])
        time.sleep(.2)
    pressed = time.monotonic()
    s.note('next answers', statuses and all(status == 200 for status in statuses), statuses)
    back = wait_for(lambda: on_air(watch.latest()) and watch.seen[-1][0] > pressed + .5, NEXT_S)
    order = watch.aired()
    s.note('next, ten times: still on air', back and rig.service.process.poll() is None and listener.ended is None
           and listener.alive(3), watch.latest())
    s.note('next, ten times: bounded requests', len(rig.audiomuse.log()) - before_am <= 13
           and len(rig.library.fetched()) - before_audio <= 13,
           'AudioMuse %d, audio fetches %d for 10 presses' % (len(rig.audiomuse.log()) - before_am,
                                                              len(rig.library.fetched()) - before_audio))
    s.note('next, ten times: no repeats', not repeats(order), order)
    watch.close()
    # Next while the continuation is still being fetched: AudioMuse takes 6 s.
    rig.audiomuse.mode, rig.audiomuse.delay = 'slow', 6
    fresh = [item for item in SIMILAR if item['id'] not in order][:4]
    rig.audiomuse.similar = fresh
    answer, asked = rig.handed(body(SEED_LONG))
    listener = rig.follow(answer['links']['full'])
    watch = Watch(rig)
    time.sleep(1.5)
    status, said = rig.next()
    pressed = time.monotonic()
    got = wait_for(lambda: on_air(watch.latest()) and watch.latest()['status']['item'] in {t['id'] for t in fresh}, 6 + NEXT_S)
    s.note('next while fetching', status == 200 and got and listener.ended is None and listener.longest_wait() <= o18s.STALL_S,
           'HTTP %s %r; a similar track on air: %s; stream open: %s; longest wait %.1f s'
           % (status, said, bool(got), listener.ended is None, listener.longest_wait()))
    waiting = [a for at, a in watch.seen if pressed < at < pressed + 5]
    s.note('next while fetching: still on air meanwhile', waiting and all(a.get('available') is True for a in waiting),
           waiting[:2])
    watch.close()


def scenario_access(s):
    """Criterion 11: the desktop's state and Next are its own handoff's, for a desktop token only."""
    rig = Rig('ok')
    answer, _ = rig.handed(body(SEED_LONG))
    minted = urllib.parse.parse_qs(urllib.parse.urlsplit(answer['links']['full']).query).get('token', [''])[0]
    client = rig.service.token('client', ('read', 'perform'), ['station:handoff-' + SESSION])
    other = rig.service.token('study-desktop', desktop='study')
    status, state = rig.state()
    if status == 404:
        raise AssertionError(NOT_YET + 'GET /desktop/handoff answered 404 %r' % (state,))
    refused = {}
    for label, token in (('no token', ''), ('listener token', minted), ('client token', client)):
        refused[label] = (rig.state(token)[0], rig.next(token)[0])
    refused['token in the query'] = (o18m.http_request(rig.port, 'GET', '/desktop/handoff?token=' + rig.desktop)[0],)
    s.note('only a desktop token', all(code == 401 for codes in refused.values() for code in codes), refused)
    before = (rig.status().get('status') or {}).get('item')
    code, theirs = rig.state(other)
    next_code = rig.next(other)[0]
    time.sleep(1.5)
    after = (rig.status().get('status') or {}).get('item')
    s.note('another session sees and skips only its own', code in (200, 404) and not on_air(theirs if isinstance(theirs, dict) else {})
           and next_code in (404, 409) and after == before,
           'GET %s %r; next %s; den\'s track before %s, after %s' % (code, theirs, next_code, before, after))
    listing = rig.service.cli('list', check=False).stdout
    s.note('no token in answers or logs', rig.desktop not in json.dumps(state) and minted not in rig.service.output()
           and AUDIOMUSE_TOKEN not in rig.service.output() and minted not in listing, '')


def scenario_unchanged(s):
    """Criterion 13: what O18S already does stays: a collection Repeat station repeats; a handoff without a
    generation still starts; a definition with another unknown key is still refused; local-only sources are skipped."""
    rig = Rig('ok')
    status, answer = rig.handoff({'station': {'name': 'Old desktop', 'sources': [track_source(SEED)], 'end_policy': 'repeat'}})
    s.note('a handoff without generation starts', status == 200 and isinstance(answer, dict) and answer.get('links'), (status, answer))
    status, answer = rig.handoff({'station': dict(station([track_source(SEED)]), fallbacks=[]), 'item': None})
    s.note('another key is refused', status == 400, (status, answer))
    mixed = [track_source(SEED), {'source_id': 'youtube-video', 'name': 'A video', 'url': o18s.YT_URL}]
    status, answer = rig.handoff({'station': {'name': 'Mixed', 'sources': mixed, 'end_policy': 'stop'}})
    skipped = (answer or {}).get('skipped') if isinstance(answer, dict) else None
    s.note('local-only sources skipped', status in (200, 409) and isinstance(skipped, list) and skipped
           and not any('youtube' in path.lower() for _, path, _, _ in rig.library.log()), (status, answer))


SCENARIOS = {
    'continues': o18s.Scenario(scenario_continues),
    'mix none': o18s.Scenario(scenario_instant_mix, 'none'),
    'mix down': o18s.Scenario(scenario_instant_mix, 'down'),
    'mix error': o18s.Scenario(scenario_instant_mix, 'error'),
    'mix notfound': o18s.Scenario(scenario_instant_mix, 'notfound'),
    'garbage': o18s.Scenario(scenario_garbage),
    'end stop': o18s.Scenario(scenario_ends, 'stop'),
    'end nothing': o18s.Scenario(scenario_ends, 'nothing'),
    'end loop': o18s.Scenario(scenario_ends, 'loop'),
    'album': o18s.Scenario(scenario_album),
    'ended station': o18s.Scenario(scenario_ended_station),
    'delete': o18s.Scenario(scenario_interrupted, 'delete'),
    'revoke': o18s.Scenario(scenario_interrupted, 'revoke'),
    'next': o18s.Scenario(scenario_next),
    'access': o18s.Scenario(scenario_access),
    'unchanged': o18s.Scenario(scenario_unchanged),
}
_STARTED = threading.Lock()


def run_scenarios():
    with _STARTED:
        if not SCENARIOS['continues'].thread.ident:
            o18s.need_ffmpeg()
            for identity, item in ITEMS.items():
                if item['type'] == 'Audio':
                    audio(identity)
            for scenario in SCENARIOS.values():
                scenario.thread.start()


class ProductCase(unittest.TestCase):
    def verdicts(self, name, *keys):
        run_scenarios()
        failed = []
        for key in keys:
            ok, detail = SCENARIOS[name].verdict(key)
            if not ok:
                failed.append('%s: %s' % (key, detail))
        if failed:
            self.fail('\n'.join(failed))


# ================================================================================================= ORACLE self-tests

class Oracle(unittest.TestCase):
    def get(self, base, path, authorised=True):
        import urllib.request
        headers = {'Authorization': 'MediaBrowser Client="phc", Device="phc", DeviceId="phc", Version="1", Token="%s"'
                                    % o18m.JELLYFIN_SECRET} if authorised else {}
        request = urllib.request.Request(base + path, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            body = error.read()
            error.close()
            return error.code, body

    def test_the_fake_library_answers_instant_mix_as_jellyfin_does(self):
        library = FakeLibrary()
        self.addCleanup(library.stop)
        status, raw = self.get(library.url, '/Songs/%s/InstantMix?UserId=%s&Limit=3' % (SEED['id'], o18s.USER_ID))
        mix = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual(set(mix), {'Items', 'TotalRecordCount', 'StartIndex'})
        self.assertEqual([r['Id'] for r in mix['Items']], [SEED['id'], MIX[0]['id'], MIX[1]['id']])   # the seed first
        self.assertEqual(mix['TotalRecordCount'], 1 + len(MIX))
        self.assertEqual(self.get(library.url, '/Items/%s/InstantMix' % LONE['id'])[0], 200)
        self.assertEqual([r['Id'] for r in json.loads(self.get(library.url, '/Items/%s/InstantMix' % LONE['id'])[1])['Items']],
                         [LONE['id']])          # no genre: the song alone
        self.assertEqual(self.get(library.url, '/Songs/%s/InstantMix' % tid('unknown'))[0], 404)
        self.assertEqual(self.get(library.url, '/Songs/%s/InstantMix' % SEED['id'], authorised=False)[0], 401)
        rows = json.loads(self.get(library.url, '/Items?Ids=%s,%s&IncludeItemTypes=Audio' % (SEED['id'], VIDEO['id']))[1])
        self.assertEqual([r['Id'] for r in rows['Items']], [SEED['id']])
        rows = json.loads(self.get(library.url, '/Items?Ids=%s' % VIDEO['id'])[1])
        self.assertEqual(rows['Items'][0]['Type'], 'Video')
        self.assertEqual(self.get(library.url, '/Audio/%s/stream?static=true' % VIDEO['id'])[0], 404)
        status, raw = self.get(library.url, '/Audio/%s/stream?static=true' % SEED['id'])
        self.assertEqual((status, raw[:4]), (200, b'RIFF'))
        empty = FakeLibrary(mix='empty')
        self.addCleanup(empty.stop)
        self.assertEqual([r['Id'] for r in json.loads(self.get(empty.url, '/Songs/%s/InstantMix' % SEED['id'])[1])['Items']],
                         [SEED['id']])
        self.assertTrue(library.looked_up(VIDEO['id'], time.monotonic()))
        self.assertFalse(library.looked_up(MIX[3]['id'], time.monotonic()))

    def test_the_fake_audiomuse_answers_as_v0_8_8_and_fails_as_asked(self):
        muse = FakeAudioMuse()
        self.addCleanup(muse.stop)
        status, raw = self.get(muse.url, '/api/similar_tracks?item_id=%s&n=3' % SEED['id'], authorised=False)
        rows = json.loads(raw)
        self.assertEqual(status, 200)
        self.assertEqual([r['item_id'] for r in rows], [item['id'] for item in SIMILAR[:3]])
        self.assertEqual(set(rows[0]), {'item_id', 'title', 'author', 'album', 'distance'})
        self.assertEqual(self.get(muse.url, '/api/similar_tracks?n=3')[0], 400)
        expected = {'notfound': 404, 'error': 500}
        for mode in ('notfound', 'error', 'text', 'object', 'huge', 'hostile', 'empty', 'loop'):
            muse.mode = mode
            status, raw = self.get(muse.url, '/api/similar_tracks?item_id=%s' % SEED['id'])
            self.assertEqual(status, expected.get(mode, 200), mode)
            if mode in ('text', 'object'):
                self.assertFalse(isinstance(json.loads(raw) if mode == 'object' else None, list))
            if mode == 'huge':
                self.assertGreater(len(raw), 4 * 1024 * 1024)
            if mode == 'hostile':
                self.assertTrue(all(not isinstance(r, dict) or r.get('item_id') not in ITEMS or r['item_id'] == VIDEO['id']
                                    for r in json.loads(raw)))
            if mode == 'loop':
                self.assertEqual(json.loads(raw)[0]['item_id'], SEED['id'])
        muse.mode, muse.delay = 'slow', 1.
        started = time.monotonic()
        self.assertEqual(self.get(muse.url, '/api/similar_tracks?item_id=%s' % SEED['id'])[0], 200)
        self.assertGreaterEqual(time.monotonic() - started, 1.)
        with self.assertRaises(OSError):
            import urllib.request
            urllib.request.urlopen(closed_url() + '/api/similar_tracks?item_id=x', timeout=3)

    def test_the_readers(self):
        def answer(item, available=True):
            return {'available': available, 'status': {'item': item}}
        sequence = [answer('a'), answer('a'), answer(None), answer('b'), answer('b', False), answer('c'), answer('a')]
        self.assertEqual(aired(sequence), ['a', 'b', 'c', 'a'])
        self.assertEqual(repeats(['a', 'b', 'c', 'a']), ['a'])
        self.assertEqual(repeats(['a', 'b', 'c', 'a'], window=2), [])
        self.assertFalse(words('the station played its last track', r'last track'))
        self.assertTrue(words('the station played its LAST TRACK', r'last track'))
        self.assertTrue(words('AudioMuse', r'(?i)audiomuse'))
        self.assertFalse(words('no similar tracks could be found', r'(?i)similar|continu', FAILURE))
        self.assertTrue(words('the station played its last track', r'(?i)similar|continu', FAILURE))

    def test_the_silence_measure_sees_a_gap_and_no_gap(self):
        import numpy as np
        one = o18s.track_samples(SEED, 0, 3)
        two = o18s.track_samples(MIX[0], 0, 3)
        pcm = lambda samples: (np.interp(np.arange(int(len(samples) * o18s.AR / o18s.RATE)) * o18s.RATE / o18s.AR,
                                         np.arange(len(samples)), samples) * 32767).astype('<i2')
        self.assertLessEqual(o18s.longest_silence(pcm(np.concatenate([one, two]))), .1)
        gap = np.zeros(int(1.5 * o18s.RATE))
        self.assertGreater(o18s.longest_silence(pcm(np.concatenate([one, gap, two]))), GAP_S)

    def test_the_plan_names_the_oracle_interface(self):
        if not PLAN.is_file():
            self.skipTest('the plan is not in this tree')
        text = PLAN.read_text()
        for needle in ('GET /desktop/handoff', 'POST /desktop/handoff/next', 'AUDIOMUSE_URL', '/api/similar_tracks',
                       'InstantMix', 'generation', 'REPEAT_WINDOW'):
            self.assertIn(needle, text)


# ================================================================================================= the desktop's request

class DesktopRequest(unittest.TestCase):
    """Criteria 1, 14: what `desktop_link.handoff_body(snapshot)` sends. A station's generation goes with it; library
    music that plays without a station becomes a generated station; radio and other local-only music sends nothing."""

    def snapshot(self, definition, current=SEED, position=42.):
        reference = {'provider': 'jellyfin', 'id': current['id'], 'type': 'Audio', 'name': current['name']}
        return {'station': {'definition': definition, 'current': reference, 'upcoming': [], 'recent': [reference]},
                'active': {'music': {'reference': reference, 'station': definition, 'name': current['name']}},
                'layers': {'music': {'status': 'Playing', 'item': current['id'], 'position': position}}}

    def definition(self, generation, sources=None):
        return {'id': 'station-x', 'name': 'Phone station', 'sources': sources or [track_source(SEED)], 'fallbacks': [],
                'preferences': {}, 'end_policy': 'stop', 'arc': 'none', 'generation': {'kind': generation},
                'presenter': {'enabled': False}, 'speech': False}

    def test_the_generation_goes_with_the_station(self):
        """Revision 2026-12-11 (source: STS implementer escalation, feat/sts 88ba605; the coordinator's decision that
        STS criterion 15 supersedes PHC decision D1(a)): a collection station of a song, an album or a playlist goes on
        with related music on the desktop, so it is handed off as continuing (`audiomuse`). The first version expected
        a one-song collection station to go as `collection` (or with no generation); with the handoff following STS 15
        it failed: "{'kind': 'audiomuse'} not found in ({'kind': 'collection'}, None)". A station the desktop does not
        continue (a genre: an Instant Mix already, STS) still goes as collection, and the service still ends such a
        stream after its last track (scenario 'end stop')."""
        import desktop_link
        album = {'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': ALBUM['id'], 'type': 'MusicAlbum',
                                                       'name': ALBUM['name']}}
        playlist = {'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': tid('Playlist'), 'type': 'Playlist',
                                                          'name': 'Evening'}}
        genre = {'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': tid('Ambient'), 'type': 'MusicGenre',
                                                       'name': 'Ambient'}}
        cases = (('an AudioMuse station', 'audiomuse', None, {'kind': 'audiomuse'}),
                 ('a song station', 'collection', [track_source(SEED)], {'kind': 'audiomuse'}),
                 ('an album station', 'collection', [album], {'kind': 'audiomuse'}),
                 ('a playlist station', 'collection', [playlist], {'kind': 'audiomuse'}),
                 ('a genre station (not continued by the desktop)', 'collection', [genre], {'kind': 'collection'}))
        for label, generation, sources, wanted in cases:
            sent, _ = desktop_link.handoff_body(self.snapshot(self.definition(generation, sources)))
            got = ((sent or {}).get('station') or {}).get('generation')
            if got is None and wanted == {'kind': 'audiomuse'}:
                self.fail(NOT_YET + 'handoff_body sends %s without a continuing generation: %r' % (label, sent))
            self.assertIn(got, (wanted, None) if wanted == {'kind': 'collection'} else (wanted,), label)

    def controller(self):
        from unittest import mock
        import room_session
        import test_listening_session
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        environment = mock.patch.dict(os.environ, {key: str(Path(folder.name) / key.lower()) for key in
                                                   ('XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME')})
        environment.start()
        self.addCleanup(environment.stop)
        controller = room_session.Controller(test_listening_session.FakeBackend(), folder.name)
        self.addCleanup(controller.close)
        for patch in (mock.patch.object(controller, '_home_action'), mock.patch.object(controller, '_route_preferred')):
            patch.start()
            self.addCleanup(patch.stop)
        return controller

    def settle(self, controller):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (controller.transition or not controller.active):
            time.sleep(.05)
        time.sleep(.3)

    def test_library_music_without_a_station_becomes_a_generated_station(self):
        import desktop_link
        tracks = [{'provider': 'jellyfin', 'id': item['id'], 'type': 'Audio', 'name': item['name']} for item in ALBUM_TRACKS]
        album = {'provider': 'jellyfin', 'id': ALBUM['id'], 'type': 'MusicAlbum', 'name': ALBUM['name']}
        for label, music, wanted in (
                ('a track', {'reference': tracks[0], 'source_id': 'jellyfin-' + tracks[0]['id'], 'name': tracks[0]['name'],
                             'queue': tracks[:1], 'queue_index': 0}, tracks[0]['id']),
                ('an album', {'reference': tracks[1], 'source_id': 'jellyfin-' + tracks[1]['id'], 'name': ALBUM['name'],
                              'queue': tracks, 'queue_index': 1, 'collection_reference': album}, ALBUM['id'])):
            controller = self.controller()
            controller.enter({'music': music})
            self.settle(controller)
            snapshot = controller.snapshot()
            self.assertIsNone(snapshot.get('station'), 'premise: %s plays without a station' % label)
            sent, _ = desktop_link.handoff_body(snapshot)
            if sent is None:
                self.fail(NOT_YET + 'handoff_body sends nothing for %s playing without a station' % label)
            sources = (sent.get('station') or {}).get('sources') or []
            ids = [((source or {}).get('reference') or {}).get('id') for source in sources]
            self.assertEqual(ids, [wanted], '%s: the station is made of what plays' % label)
            self.assertEqual((sent.get('station') or {}).get('generation'), {'kind': 'audiomuse'}, label)
            self.assertEqual(sent.get('item'), {'provider': 'jellyfin', 'id': music['reference']['id']}, label)
            self.assertIsInstance(sent.get('position'), (int, float), label)
            self.assertEqual(controller.stations(), [], '%s: no station is saved on the desktop' % label)
            raw = json.dumps(sent)
            self.assertNotIn('url', json.loads(raw)['station']['sources'][0], label)

    def test_radio_sends_nothing(self):
        import desktop_link
        controller = self.controller()
        controller.enter({'music': {'source_id': 'groove', 'name': 'Groove Salad', 'kind': 'radio',
                                    'url': 'https://somafm.example.test/groove.pls'}})
        self.settle(controller)
        sent, _ = desktop_link.handoff_body(controller.snapshot())
        self.assertIsNone(sent)


# ================================================================================================= PRODUCT checks

class C1Continuation(ProductCase):
    def test_c01_a_generated_one_track_station_continues_with_audiomuse(self):
        self.verdicts('continues', 'handoff accepted with generation', 'continues with AudioMuse', 'change on time', 'no gap')

    def test_c01_an_album_station_continues_after_its_last_track(self):
        self.verdicts('album', 'album continues')

    def test_c02_audiomuse_is_asked_as_v0_8_8_answers_and_first(self):
        self.verdicts('continues', 'AudioMuse asked as v0.8.8 answers', 'AudioMuse first, no Instant Mix while it answers')


class C3OnlyLibrary(ProductCase):
    def test_c03_audiomuse_ids_are_verified_in_the_library_before_they_air(self):
        self.verdicts('continues', 'AudioMuse ids verified in the library first')

    def test_c03_garbage_and_hostile_ids_never_air_or_reach_a_request(self):
        self.verdicts('garbage', 'only verified library audio')

    def test_c03_seeded_by_an_aired_track_not_an_album(self):
        self.verdicts('album', 'seeded by an aired track')


class C4Fallback(ProductCase):
    def test_c04_instant_mix_when_audiomuse_is_not_configured(self):
        self.verdicts('mix none', 'continues with Instant Mix', 'Instant Mix on time', 'Instant Mix asked as Jellyfin answers',
                      'no repeats', 'stream open')

    def test_c04_instant_mix_when_audiomuse_is_down(self):
        self.verdicts('mix down', 'continues with Instant Mix', 'Instant Mix on time', 'AudioMuse failure said', 'stream open')

    def test_c04_instant_mix_when_audiomuse_fails(self):
        self.verdicts('mix error', 'continues with Instant Mix', 'Instant Mix on time', 'AudioMuse failure said')
        self.verdicts('mix notfound', 'continues with Instant Mix', 'Instant Mix on time', 'AudioMuse failure said')

    def test_c04_instant_mix_when_audiomuse_answers_garbage(self):
        modes = ('text', 'object', 'huge', 'hostile', 'empty')
        self.verdicts('garbage', *['%s: Instant Mix carries on' % m for m in modes], *['%s: stream open' % m for m in modes])


class C5Ends(ProductCase):
    def test_c05_a_stop_station_that_is_not_generated_ends_after_its_last_track(self):
        self.verdicts('end stop', 'stop ends after its last track', 'stop: listeners hear the end')

    def test_c05_nothing_similar_ends_with_a_reason(self):
        self.verdicts('end nothing', 'nothing: ends with a reason', 'nothing: listeners hear the end')

    def test_c06_no_repeats_within_the_window(self):
        self.verdicts('end loop', 'loop: ends with a reason', 'loop: no repeats', 'loop: listeners hear the end')
        self.verdicts('continues', 'no repeats')


class C7Interrupted(ProductCase):
    def test_c07_stopped_while_the_continuation_is_fetched(self):
        self.verdicts('delete', 'delete: the continuation was being fetched', 'delete: stopped', 'delete: the stream ends',
                      'delete: nothing airs after the stop', 'delete: the link stays dead')

    def test_c07_revoked_while_the_continuation_is_fetched(self):
        self.verdicts('revoke', 'revoke: the continuation was being fetched', 'revoke: the stream ends',
                      'revoke: the link stays dead')


class C8Next(ProductCase):
    def test_c08_next_pressed_ten_times(self):
        self.verdicts('next', 'next answers', 'next, ten times: still on air', 'next, ten times: bounded requests',
                      'next, ten times: no repeats')

    def test_c08_next_while_the_continuation_is_fetched(self):
        self.verdicts('next', 'next while fetching', 'next while fetching: still on air meanwhile')


class C9State(ProductCase):
    def test_c09_the_desktop_reads_the_handoff_state(self):
        self.verdicts('continues', 'state while on air', 'two listeners')

    def test_c09_an_ended_handoff_says_why(self):
        self.verdicts('end nothing', 'nothing: ends with a reason')


class C11Access(ProductCase):
    def test_c11_only_its_own_desktop_token(self):
        self.verdicts('access', 'only a desktop token', 'another session sees and skips only its own',
                      'no token in answers or logs')


class C12EndedStation(ProductCase):
    def test_c12_an_ended_station_resumes_after_its_last_track(self):
        self.verdicts('ended station', 'an ended station resumes after its last track')


class Unchanged(ProductCase):
    def test_c13_o18s_handoff_behaviour_stays(self):
        self.verdicts('unchanged', 'a handoff without generation starts', 'another key is refused', 'local-only sources skipped')


if __name__ == '__main__':
    unittest.main()
