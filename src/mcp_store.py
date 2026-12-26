"""The MCP service's state directory: hashed tokens, the identities enrolled for the public route, and the
stations and rooms composed on the service.

Every file is JSON, written whole to a temporary file and renamed, under an exclusive lock on `.lock`, so the
`token` and `identity` commands (run beside a live service) and the service's own writes never interleave. Readers take no lock:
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
import stat
import tempfile
import threading
import time

import remote_sources
import room_catalogue
import station_engine

GRANTS = ('read', 'compose', 'perform', 'configure')
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')
TARGET = re.compile(r'(desktop:[A-Za-z0-9][A-Za-z0-9._-]{0,63}|station:[A-Za-z0-9][A-Za-z0-9._-]{0,99})')
STATION = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}')
ITEM_ID = re.compile(r'svc-(station|room)-[0-9a-f]{16}')
ROOM_TEMPLATES = {recipe['id']: recipe for recipe in room_catalogue.RECIPES}
# What may be composed. They bound what one `compose` caller can make the service keep and answer. They are checked
# when something is saved, never on load: data already over a limit still loads, lists and can be deleted.
MAX_STATIONS = 200
MAX_ROOMS = 200
MAX_NAME = 300                # characters of a station's, a room's or a source's name
MAX_URL = 2048
MAX_FILE = 4 * 1024 * 1024    # bytes of stations.json or rooms.json; a write may not grow one past this
PAIR_SECONDS = 600            # a pairing nobody approved and claimed is forgotten after this
PAIR_PENDING = 16             # pairings kept at once, however many are asked
PAIR_PER_ADDRESS = 4          # of those, from one address: a fifth replaces that address's oldest
PAIR_NAME = 64                # characters of a desktop's name
PAIR_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'      # no 0/O, 1/I/L: the code is read aloud and typed


class StoreError(ValueError):
    pass


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _bounded(value, limit, what):
    if isinstance(value, str) and len(value) > limit:
        raise StoreError('%s is at most %d characters' % (what, limit))


def _bounded_sources(sources):
    """The lengths of the sources a caller supplies; their shape is remote_sources' to check."""
    for source in sources if isinstance(sources, list) else ():
        if isinstance(source, dict):
            _bounded(source.get('name'), MAX_NAME, 'a source name')
            _bounded(source.get('artist'), MAX_NAME, 'a source artist')
            _bounded(source.get('url'), MAX_URL, 'a source url')


def play_here(kind, identity):
    return 'listening-room://play?%s=%s' % (kind, identity)


class Store:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._tighten()
        self._lock = threading.Lock()

    def _tighten(self):
        """The directory 0700 and its files 0600, also when they existed with wider modes; refuse what cannot be
        tightened (in the cluster, point --state at a directory of the volume, not at a root-owned mount point)."""
        for path, mode in [(self.directory, 0o700)] + [(f, 0o600) for f in self.directory.iterdir() if f.is_file()]:
            current = stat.S_IMODE(path.stat().st_mode)
            if current & ~mode:
                try:
                    os.chmod(path, current & mode)
                except OSError:
                    raise StoreError('%s has mode %04o and cannot be tightened to %04o; fix it or use another '
                                     'state directory' % (path, current, mode)) from None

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
    def _write(self, name, default, cap=None):
        """Yield the file's value for changes, then write it back atomically under the lock. With `cap`, a change
        that would grow the file past that many bytes is refused and nothing is written."""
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
                size = os.path.getsize(temporary)
                if cap is not None and size > cap:
                    path = self.directory / name
                    if size > (path.stat().st_size if path.exists() else 0):
                        raise StoreError('%s is full (at most %d bytes); delete something or shorten it' % (name, cap))
                os.replace(temporary, self.directory / name)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(temporary)
                raise

    # ------------------------------------------------------------------------------------------- tokens

    @staticmethod
    def _authority(grants, targets):
        """The grants and perform targets of a client token or an identity, checked and in a fixed order."""
        unknown = sorted(set(grants) - set(GRANTS))
        if unknown:
            raise StoreError('unknown grant %s; choose from %s' % (', '.join(unknown), ', '.join(GRANTS)))
        bad = [target for target in targets if not TARGET.fullmatch(target)]
        if bad:
            raise StoreError('a target is desktop:<session> or station:<id>, not %r' % bad[0])
        return {'grants': [g for g in GRANTS if g in grants], 'targets': sorted(set(targets))}

    def add_token(self, name, grants=(), targets=(), desktop=None, listener=None):
        """Issue a token for `name`, replacing any earlier one of that name. Returns (token, public record).
        `listener` is the list of station ids a listener token may play; an empty list is every station."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise StoreError('a token name is 1-64 letters, digits, dots, dashes or underscores')
        if listener is not None:
            if grants or targets or desktop is not None:
                raise StoreError('a listener token plays station streams and carries no grants, targets or session')
            bad = [station for station in listener if not isinstance(station, str) or not STATION.fullmatch(station)]
            if bad:
                raise StoreError('a station id is 1-100 letters, digits, dots, dashes or underscores, not %r' % bad[0])
            record = {'name': name, 'kind': 'listener', 'stations': sorted(set(listener))}
        elif desktop is not None:
            if grants or targets:
                raise StoreError('a desktop token carries no grants or targets')
            if not NAME.fullmatch(desktop):
                raise StoreError('a desktop session name is 1-64 letters, digits, dots, dashes or underscores')
            record = {'name': name, 'kind': 'desktop', 'session': desktop}
        else:
            record = dict(self._authority(grants, targets), name=name, kind='client')
        token = secrets.token_urlsafe(32)
        record['created'] = int(time.time())
        with self._write('tokens.json', {}) as tokens:
            tokens[name] = dict(record, sha256=digest(token), revoked=None)
        return token, record

    def revoke_token(self, name):
        with self._write('tokens.json', {}) as tokens:
            if name not in tokens:
                raise StoreError('no token named %r' % name)
            tokens[name]['revoked'] = tokens[name].get('revoked') or int(time.time())

    @staticmethod
    def handoff_name(session):
        """The name of a session's handoff token: handoff-<session>, or for a session too long for a token name its
        first characters and a hash of the whole, so two sessions never share one."""
        name = 'handoff-' + session
        return name if NAME.fullmatch(name) else 'handoff-%s-%s' % (session[:39], digest(session)[:16])

    def handoff_token(self, session, station):
        """Issue the listener token of `session`'s handoff, for `station` alone. It replaces that session's earlier
        handoff token and nothing else: a token of that name which is not this session's handoff token (an
        operator's client, desktop or listener token) is left as it is, and StoreError says so."""
        name, token = self.handoff_name(session), secrets.token_urlsafe(32)
        record = {'name': name, 'kind': 'listener', 'stations': [station], 'handoff': session,
                  'created': int(time.time())}
        with self._write('tokens.json', {}) as tokens:
            if name in tokens and not self._handoff(tokens[name], session):
                raise StoreError('a token named %s exists and is not this session\'s handoff token; revoke or '
                                 'rename it' % name)
            tokens[name] = dict(record, sha256=digest(token), revoked=None)
        return token, record

    def revoke_handoff(self, session, issued=None):
        """Revoke `session`'s handoff token, if it has one. Never touches a token that is not one. With `issued`
        (the digest of one token) only that token: not the one a later handoff of the session put in its place."""
        name = self.handoff_name(session)
        with self._write('tokens.json', {}) as tokens:
            if self._handoff(tokens.get(name), session) and not tokens[name].get('revoked') \
                    and issued in (None, tokens[name].get('sha256')):
                tokens[name]['revoked'] = int(time.time())

    @staticmethod
    def _handoff(record, session):
        return isinstance(record, dict) and record.get('kind') == 'listener' and record.get('handoff') == session

    def list_tokens(self):
        return [{key: value for key, value in record.items() if key != 'sha256'}
                for _, record in sorted(self._load('tokens.json', {}).items())]

    def token(self, value, kind):
        """The live record of a token of `kind` ('client', 'desktop' or 'listener'), or None. Read from disk every
        time."""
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

    def known_token(self, value):
        """True when `value` is or was a token of this store, of either kind, revoked or not."""
        wanted = digest(value)
        return any(isinstance(record, dict) and hmac.compare_digest(str(record.get('sha256', '')), wanted)
                   for record in self._load('tokens.json', {}).values())

    def live(self, sha256):
        """True while the token with this digest is still issued and not revoked (a link stays only that long)."""
        return any(isinstance(record, dict) and record.get('sha256') == sha256 and not record.get('revoked')
                   for record in self._load('tokens.json', {}).values())

    # ------------------------------------------------------------------------------------------- pairings

    # A desktop asks for a pairing over the network (ask_pairing: a code to read and a secret to claim with; this
    # grants nothing). Whoever can write this directory approves the code (approve_pairing: the `pair approve`
    # command, never a request). The desktop then claims once with its secret (claim_pairing), and only then is a
    # desktop token made: it exists in that one answer and, as every token, as a digest here. pairings.json keeps
    # a digest of the secret, never the secret.

    @staticmethod
    def pairing_code(text):
        """A code as it is kept (XXXX-XXXX), from what a person typed: any case, with or without the dash."""
        letters = re.sub(r'[^A-Z0-9]', '', str(text).upper())
        return letters[:4] + '-' + letters[4:] if len(letters) == 8 else str(text).strip().upper()

    @staticmethod
    def _current(pairings, now):
        for code in [code for code, entry in pairings.items()
                     if not isinstance(entry, dict) or not isinstance(entry.get('expires'), (int, float))
                     or entry['expires'] <= now]:
            del pairings[code]

    def ask_pairing(self, name, address=''):
        """Remember a pairing for the desktop `name`. Returns (code, secret, seconds until it expires), or None
        when PAIR_PENDING are already waiting."""
        name = ''.join(c for c in name if c.isprintable()).strip() or 'Desktop'
        secret, now = secrets.token_urlsafe(32), time.time()
        with self._write('pairings.json', {}) as pairings:
            self._current(pairings, now)
            own = sorted((entry['created'], code) for code, entry in pairings.items()
                         if entry.get('address') == address and not entry.get('approved'))
            for _, code in own[:max(0, len(own) - PAIR_PER_ADDRESS + 1)]:
                del pairings[code]
            if len(pairings) >= PAIR_PENDING:
                return None
            while True:
                letters = ''.join(secrets.choice(PAIR_ALPHABET) for _ in range(8))
                code = letters[:4] + '-' + letters[4:]
                if code not in pairings:
                    break
            pairings[code] = {'name': name[:PAIR_NAME], 'sha256': digest(secret), 'created': now,
                              'expires': now + PAIR_SECONDS, 'address': address, 'approved': None, 'session': None}
        return code, secret, PAIR_SECONDS

    def list_pairings(self):
        """The pairings that wait for an approval: code, the desktop's name, where it asked from, seconds left."""
        now = time.time()
        return [{'code': code, 'name': entry.get('name'), 'asked_from': entry.get('address'),
                 'expires_in': int(entry['expires'] - now)}
                for code, entry in sorted(self._load('pairings.json', {}).items())
                if isinstance(entry, dict) and isinstance(entry.get('expires'), (int, float))
                and entry['expires'] > now and not entry.get('approved')]

    def approve_pairing(self, code, session=None):
        """Approve the pending pairing `code`. Its desktop gets `session`, or one made from its name that no token
        ever had (so it never joins another desktop's session, live or revoked). Returns the public record."""
        if session is not None and not NAME.fullmatch(session):
            raise StoreError('a desktop session name is 1-64 letters, digits, dots, dashes or underscores')
        code = self.pairing_code(code)
        with self._write('pairings.json', {}) as pairings:
            self._current(pairings, time.time())
            entry = pairings.get(code)
            if entry is None:
                raise StoreError('no pairing with the code %s is waiting: it was never asked, or it expired; '
                                 'press Pair on the desktop again' % code)
            if entry.get('approved'):
                raise StoreError('the pairing %s is approved already' % code)
            if session is None:
                tokens = self._load('tokens.json', {})
                taken = {record.get('session') for record in tokens.values() if isinstance(record, dict)}
                taken |= {other.get('session') for other in pairings.values()}
                base = re.sub(r'[^a-z0-9]+', '-', str(entry.get('name', '')).lower()).strip('-')[:40] or 'desktop'
                session, count = base, 1
                while session in taken or self._pair_name(session) in tokens:
                    count += 1
                    session = '%s-%d' % (base, count)
            entry.update(approved=int(time.time()), session=session)
        return {'approved': code, 'name': entry.get('name'), 'session': session}

    @staticmethod
    def _pair_name(session):
        name = 'paired-' + session
        return name if NAME.fullmatch(name) else 'paired-%s-%s' % (session[:40], digest(session)[:16])

    def claim_pairing(self, secret):
        """What the holder of `secret` gets: None (no such pairing waits), 'pending', or once (token, session)."""
        if not isinstance(secret, str) or not secret:
            return None
        wanted = digest(secret)

        def found(pairings):
            self._current(pairings, time.time())
            return next((code for code, entry in pairings.items()
                         if hmac.compare_digest(str(entry.get('sha256', '')), wanted)), None)
        # A desktop asks every few seconds while it waits: those questions read, and write nothing.
        waiting = self._load('pairings.json', {})
        code = found(waiting)
        if code is None:
            return None
        if not waiting[code].get('approved'):
            return 'pending'
        with self._write('pairings.json', {}) as pairings:
            code = found(pairings)
            if code is None or not pairings[code].get('approved'):
                return None                     # another claim took it in between
            session = pairings.pop(code)['session']
        name, token = self._pair_name(session), secrets.token_urlsafe(32)
        with self._write('tokens.json', {}) as tokens:
            old = tokens.get(name)
            if isinstance(old, dict) and (old.get('kind'), old.get('session')) != ('desktop', session):
                raise StoreError('a token named %s exists and is not a paired desktop of that session' % name)
            tokens[name] = {'name': name, 'kind': 'desktop', 'session': session, 'paired': True,
                            'created': int(time.time()), 'sha256': digest(token), 'revoked': None}
        return token, session

    def withdraw_pairing(self, secret):
        """Forget the pairing whose secret is `secret`, approved or not, unless it was claimed: the desktop gave it up,
        so its code no longer approves anything. Returns whether one was waiting."""
        if not isinstance(secret, str) or not secret:
            return False
        wanted = digest(secret)
        if not any(hmac.compare_digest(str(entry.get('sha256', '')), wanted)
                   for entry in self._load('pairings.json', {}).values() if isinstance(entry, dict)):
            return False                # nothing to forget: written only when there is
        with self._write('pairings.json', {}) as pairings:
            self._current(pairings, time.time())
            code = next((code for code, entry in pairings.items()
                         if hmac.compare_digest(str(entry.get('sha256', '')), wanted)), None)
            if code is None:
                return False
            del pairings[code]
        return True

    # ------------------------------------------------------------------------------------------- identities

    def add_identity(self, name, resource, subject, grants=(), targets=()):
        """Enrol the OAuth subject `subject` of the public resource `resource` under `name`, replacing any earlier
        identity of that name. No credential is involved: the authorization server vouches for the subject."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise StoreError('an identity name is 1-64 letters, digits, dots, dashes or underscores')
        if not isinstance(resource, str) or not NAME.fullmatch(resource):
            raise StoreError('a resource is named as in the public configuration: 1-64 letters, digits, dots, '
                             'dashes or underscores')
        if not isinstance(subject, str) or not 0 < len(subject) <= 255 or not subject.isprintable():
            raise StoreError('a subject is the token\'s sub: 1-255 printable characters')
        record = dict(self._authority(grants, targets), name=name, resource=resource, subject=subject,
                      created=int(time.time()), revoked=None)
        with self._write('identities.json', {}) as identities:
            for other in identities.values():
                if isinstance(other, dict) and other.get('name') != name and not other.get('revoked') \
                        and (other.get('resource'), other.get('subject')) == (resource, subject):
                    raise StoreError('identity %r already holds that subject on %s; revoke it first'
                                     % (other.get('name'), resource))
            identities[name] = record
        return record

    def revoke_identity(self, name):
        with self._write('identities.json', {}) as identities:
            if name not in identities:
                raise StoreError('no identity named %r' % name)
            record = identities[name] if isinstance(identities[name], dict) else {'name': name}
            identities[name] = dict(record, revoked=int(time.time()))

    def list_identities(self):
        return [record for _, record in sorted(self._load('identities.json', {}).items())]

    def identity(self, resource, subject):
        """The live identity of `subject` on `resource`, or None. Read from disk every time. More than one live
        match (a file edited by hand) is no match."""
        found = [record for record in self._load('identities.json', {}).values()
                 if isinstance(record, dict) and not record.get('revoked')
                 and record.get('resource') == resource and record.get('subject') == subject]
        return found[0] if len(found) == 1 else None

    # ------------------------------------------------------------------------------------------- stations and rooms

    @staticmethod
    def _station(identity, name, sources, presenter=None, end_policy=None):
        """A normalized station in the shared vocabulary (remote_sources): what the desktop will accept."""
        try:
            return remote_sources.station(identity, name, sources, presenter, end_policy)
        except (ValueError, TypeError) as error:
            raise StoreError(str(error)) from None

    @staticmethod
    def describe_station(station):
        sources = [dict(source, may_leave=station_engine.may_leave(source)) for source in station['sources']]
        result = {'id': station['id'], 'name': station['name'], 'sources': sources,
                  'plays_in_order': station_engine.in_order(station),
                  'presenter': station['presenter'], 'end_policy': station['end_policy'],
                  'play_here': play_here('station', station['id'])}
        leaving = sum(source['may_leave'] for source in sources)
        if not leaving:
            result['note'] = 'This station plays only on the desktop: none of its sources may reach a stream others hear.'
        elif leaving < len(sources):
            result['note'] = ('On the desktop this station plays whole; a stream others hear carries %d of its %d sources.'
                              % (leaving, len(sources)))
        return result

    def stations(self):
        result = []
        for value in self._load('stations.json', []):
            try:
                result.append(remote_sources.ordered(station_engine.normalize(value)))
            except (ValueError, TypeError):
                continue
        return result

    def station(self, identity):
        return next((s for s in self.stations() if s['id'] == identity), None)

    def stations_index(self):
        """One short row per saved station, for a desktop that keeps a copy: `revision` changes with the definition."""
        records = {value.get('id'): value for value in self._load('stations.json', []) if isinstance(value, dict)
                   and isinstance(value.get('id'), str)}
        return [{'id': station['id'], 'name': station['name'], 'created': records.get(station['id'], {}).get('created'),
                 'maker': records.get(station['id'], {}).get('maker'),
                 'revision': digest(json.dumps(station, sort_keys=True))[:32]} for station in self.stations()]

    def create_station(self, name, sources, presenter=None, end_policy=None, maker=None):
        _bounded(name, MAX_NAME, 'a station name')
        _bounded_sources(sources)
        station = self._station('svc-station-' + secrets.token_hex(8), name, sources, presenter, end_policy)
        with self._write('stations.json', [], MAX_FILE) as stations:
            if len(stations) >= MAX_STATIONS:
                raise StoreError('the service keeps at most %d stations; delete one first' % MAX_STATIONS)
            # Who made it and when stay beside the definition: a desktop refuses fields it does not know.
            stations.append(dict(station, created=int(time.time()), **({'maker': maker} if maker else {})))
        return station

    def update_station(self, identity, name=None, sources=None, presenter=None, end_policy=None):
        _bounded(name, MAX_NAME, 'a station name')
        _bounded_sources(sources)
        with self._write('stations.json', [], MAX_FILE) as stations:
            index = next((i for i, s in enumerate(stations) if isinstance(s, dict) and s.get('id') == identity), None)
            if index is None:
                raise StoreError('no station %r' % identity)
            old = stations[index]
            station = self._station(identity, old.get('name') if name is None else name,
                                    old.get('sources') if sources is None else sources,
                                    old.get('presenter') if presenter is None else presenter,
                                    old.get('end_policy') if end_policy is None else end_policy)
            stations[index] = dict(station, **{key: old[key] for key in ('created', 'maker') if key in old})
        return station

    def delete_station(self, identity):
        with self._write('stations.json', []) as stations:
            kept = [s for s in stations if not (isinstance(s, dict) and s.get('id') == identity)]
            if len(kept) == len(stations):
                raise StoreError('no station %r' % identity)
            stations[:] = kept
        with self._write('rooms.json', []) as rooms:
            for room in rooms:
                if isinstance(room, dict) and room.get('station_id') == identity:
                    room['station_id'] = None

    def rooms(self):
        return [room for room in self._load('rooms.json', [])
                if isinstance(room, dict) and isinstance(room.get('id'), str) and room.get('room_id') in ROOM_TEMPLATES]

    def room(self, identity):
        return next((r for r in self.rooms() if r['id'] == identity), None)

    def create_room(self, name, room_id, station_id=None):
        _bounded(name, MAX_NAME, 'a room name')
        name = station_engine.hub.clean(name) if isinstance(name, str) else ''
        if not name:
            raise StoreError('name the room')
        if room_id not in ROOM_TEMPLATES:
            raise StoreError('room_id is one of the built-in rooms: ' + ', '.join(ROOM_TEMPLATES))
        if station_id is not None and not self.station(station_id):
            raise StoreError('no station %r' % station_id)
        room = {'id': 'svc-room-' + secrets.token_hex(8), 'name': name, 'room_id': room_id, 'station_id': station_id}
        with self._write('rooms.json', [], MAX_FILE) as rooms:
            if len(rooms) >= MAX_ROOMS:
                raise StoreError('the service keeps at most %d rooms' % MAX_ROOMS)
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
