"""The MCP service's state directory: hashed tokens, and the stations and rooms composed on the service.

Every file is JSON, written whole to a temporary file and renamed, under an exclusive lock on `.lock`, so the
`token` commands (run beside a live service) and the service's own writes never interleave. Readers take no lock:
a rename is atomic. The service reads the token store on every request, so a revocation applies to the next one.

Only a SHA-256 of each token is kept. `add_token` returns the token once; nothing here writes or prints it.
"""
import contextlib
import copy
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time
import urllib.parse

import room_catalogue
import station_engine

GRANTS = ('read', 'compose', 'perform', 'configure')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')
TARGET = re.compile(r'(desktop:[A-Za-z0-9][A-Za-z0-9._-]{0,63}|station:[A-Za-z0-9][A-Za-z0-9._-]{0,99})')
ITEM_ID = re.compile(r'svc-(station|room)-[0-9a-f]{16}')
ROOM_TEMPLATES = {recipe['id']: recipe for recipe in room_catalogue.RECIPES}
# The source ids a station composed on the service may use, and the hosts their links must name.
LINK_HOSTS = {'youtube-video': ('youtube.com', 'youtu.be'), 'twitch-channel': ('twitch.tv',)}


class StoreError(ValueError):
    pass


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def play_here(kind, identity):
    return 'listening-room://play?%s=%s' % (kind, identity)


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._lock = threading.Lock()

    # ------------------------------------------------------------------------------------------- files

    def _load(self, name, default):
        try:
            value = json.loads((self.directory / name).read_text())
        except FileNotFoundError:
            return copy.deepcopy(default)
        except (OSError, ValueError) as error:
            raise StoreError('%s in the state directory is unreadable: %s' % (name, error)) from None
        return value if isinstance(value, type(default)) else copy.deepcopy(default)

    @contextlib.contextmanager
    def _write(self, name, default):
        """Yield the file's value for changes, then write it back atomically under the lock."""
        with self._lock, open(self.directory / '.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            value = self._load(name, default)
            yield value
            handle, temporary = tempfile.mkstemp(dir=self.directory, prefix='.' + name)
            try:
                with os.fdopen(handle, 'w') as output:
                    json.dump(value, output, indent=1, sort_keys=True)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, self.directory / name)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(temporary)
                raise

    # ------------------------------------------------------------------------------------------- tokens

    def add_token(self, name, grants=(), targets=(), desktop=None):
        """Issue a token for `name`, replacing any earlier one of that name. Returns (token, public record)."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise StoreError('a token name is 1-64 letters, digits, dots, dashes or underscores')
        if desktop is not None:
            if grants or targets:
                raise StoreError('a desktop token carries no grants or targets')
            if not NAME.fullmatch(desktop):
                raise StoreError('a desktop session name is 1-64 letters, digits, dots, dashes or underscores')
            record = {'name': name, 'kind': 'desktop', 'session': desktop}
        else:
            unknown = sorted(set(grants) - set(GRANTS))
            if unknown:
                raise StoreError('unknown grant %s; choose from %s' % (', '.join(unknown), ', '.join(GRANTS)))
            bad = [target for target in targets if not TARGET.fullmatch(target)]
            if bad:
                raise StoreError('a target is desktop:<session> or station:<id>, not %r' % bad[0])
            record = {'name': name, 'kind': 'client', 'grants': [g for g in GRANTS if g in grants],
                      'targets': sorted(set(targets))}
        token = secrets.token_urlsafe(32)
        record['created'] = int(time.time())
        with self._write('tokens.json', {}) as tokens:
            tokens[name] = dict(record, sha256=digest(token), revoked=None)
        return token, record

    def revoke_token(self, name):
        with self._write('tokens.json', {}) as tokens:
            if name not in tokens:
                raise StoreError('no token named %r' % name)
            tokens[name]['revoked'] = int(time.time())

    def list_tokens(self):
        return [{key: value for key, value in record.items() if key != 'sha256'}
                for _, record in sorted(self._load('tokens.json', {}).items())]

    def token(self, value, kind):
        """The live record of a token of `kind` ('client' or 'desktop'), or None. Read from disk every time."""
        if not value:
            return None
        wanted = digest(value)
        found = None
        for record in self._load('tokens.json', {}).values():
            if isinstance(record, dict) and hmac.compare_digest(str(record.get('sha256', '')), wanted):
                found = record
        if not found or found.get('revoked') or found.get('kind') != kind:
            return None
        return found

    def live(self, sha256):
        """True while the token with this digest is still issued and not revoked (a link stays only that long)."""
        return any(isinstance(record, dict) and record.get('sha256') == sha256 and not record.get('revoked')
                   for record in self._load('tokens.json', {}).values())

    # ------------------------------------------------------------------------------------------- stations and rooms

    @staticmethod
    def _source(value):
        """A source in the app's own vocabulary: library with a Jellyfin reference, or a YouTube or Twitch link."""
        if not isinstance(value, dict):
            raise StoreError('each source is an object with a source_id')
        source_id = value.get('source_id')
        if source_id == 'library':
            if not isinstance(value.get('reference'), dict):
                raise StoreError('a library source needs a Jellyfin reference (from search_library)')
            source = {'source_id': 'library', 'reference': value.get('reference')}
        elif source_id in LINK_HOSTS:
            url = value.get('url')
            host = (urllib.parse.urlsplit(url).hostname or '') if isinstance(url, str) else ''
            if not any(host == name or host.endswith('.' + name) for name in LINK_HOSTS[source_id]):
                raise StoreError('a %s source needs a %s link' % (source_id, LINK_HOSTS[source_id][0]))
            source = {'source_id': source_id, 'id': source_id, 'url': url, 'kind': 'radio', 'resolver': True,
                      'name': value.get('name') or ('YouTube audio' if source_id == 'youtube-video' else 'Twitch channel')}
        else:
            raise StoreError('source_id is library, youtube-video or twitch-channel')
        return source

    def _station(self, identity, name, sources):
        """A normalized station from sources in the app's vocabulary (see _source)."""
        try:
            return station_engine.normalize({'id': identity, 'name': name, 'sources': sources})
        except (ValueError, TypeError) as error:
            raise StoreError(str(error)) from None

    def _sources(self, values):
        if not isinstance(values, list) or not values:
            raise StoreError('choose one or more sources')
        return [self._source(value) for value in values]

    @staticmethod
    def describe_station(station):
        sources = [dict(source, may_leave=station_engine.may_leave(source)) for source in station['sources']]
        return {'id': station['id'], 'name': station['name'], 'sources': sources,
                'play_here': play_here('station', station['id'])}

    def stations(self):
        result = []
        for value in self._load('stations.json', []):
            try:
                result.append(station_engine.normalize(value))
            except (ValueError, TypeError):
                continue
        return result

    def station(self, identity):
        return next((s for s in self.stations() if s['id'] == identity), None)

    def create_station(self, name, sources):
        station = self._station('svc-station-' + secrets.token_hex(8), name, self._sources(sources))
        with self._write('stations.json', []) as stations:
            stations.append(station)
        return station

    def update_station(self, identity, name=None, sources=None):
        with self._write('stations.json', []) as stations:
            index = next((i for i, s in enumerate(stations) if isinstance(s, dict) and s.get('id') == identity), None)
            if index is None:
                raise StoreError('no station %r' % identity)
            old = stations[index]
            station = self._station(identity, old.get('name') if name is None else name,
                                    old.get('sources') if sources is None else self._sources(sources))
            stations[index] = station
        return station

    def delete_station(self, identity):
        with self._write('stations.json', []) as stations:
            kept = [s for s in stations if not (isinstance(s, dict) and s.get('id') == identity)]
            if len(kept) == len(stations):
                raise StoreError('no station %r' % identity)
            stations[:] = kept
        with self._write('rooms.json', []) as rooms:
            for room in rooms:
                if room.get('station_id') == identity:
                    room['station_id'] = None

    def rooms(self):
        return [room for room in self._load('rooms.json', [])
                if isinstance(room, dict) and isinstance(room.get('id'), str) and room.get('room_id') in ROOM_TEMPLATES]

    def room(self, identity):
        return next((r for r in self.rooms() if r['id'] == identity), None)

    def create_room(self, name, room_id, station_id=None):
        name = station_engine.hub.clean(name) if isinstance(name, str) else ''
        if not name:
            raise StoreError('name the room')
        if room_id not in ROOM_TEMPLATES:
            raise StoreError('room_id is one of the built-in rooms: ' + ', '.join(ROOM_TEMPLATES))
        if station_id is not None and not self.station(station_id):
            raise StoreError('no station %r' % station_id)
        room = {'id': 'svc-room-' + secrets.token_hex(8), 'name': name, 'room_id': room_id, 'station_id': station_id}
        with self._write('rooms.json', []) as rooms:
            rooms.append(room)
        return room

    def describe_room(self, room):
        template = ROOM_TEMPLATES[room['room_id']]
        return dict(room, template_name=template['name'], play_here=play_here('room', room['id']))

    def play_definition(self, station_id=None, room_id=None):
        """The `play` request a desktop receives: {"station": definition} or {"room": definition}."""
        if station_id is not None:
            station = self.station(station_id)
            if not station:
                raise StoreError('no station %r' % station_id)
            return {'station': station}
        room = self.room(room_id)
        if not room:
            raise StoreError('no room %r' % room_id)
        station = self.station(room['station_id']) if room.get('station_id') else None
        return {'room': {'id': room['id'], 'name': room['name'], 'room_id': room['room_id'], 'station': station}}
