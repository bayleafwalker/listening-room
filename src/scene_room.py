"""One private visual authority, durable branch logs and disconnected listeners.

Only the authority owns SQLite. Listeners receive visual snapshots, never a
database handle or grant. No thread, network access or clocks in frame sampling.
"""
from bisect import bisect_right
from contextlib import contextmanager, closing
from copy import deepcopy
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import sqlite3
import tempfile
import time

from pixel_catalogue import _keys, _number, _require, _slug, _unique
from pixel_timeline import AXES, Timeline
import pixel_scene

SCHEMA = 'listening-room.visual-history/v1'
MAX_MS = 2**53-1
LIMIT = 4096
INTERVAL = 8


def _encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _hash(obj):
    return sha256(_encode(obj)).hexdigest()


def _digest(pack):
    files = {}
    for name in ('scene.json', 'plate.png', 'world.json', 'artwork.json'):
        path = Path(pack) / name
        _require(not path.is_symlink(), 'Linked visual input')
        if path.exists():
            files[name] = sha256(path.read_bytes()).hexdigest()
    return _hash(files)


def _load(pack):
    digest = _digest(pack)
    scene = pixel_scene.load(pack)
    _require(scene.world is not None, 'Shared time requires a world')
    _require(_digest(pack) == digest, 'Pack changed while loading')
    return scene, digest


def _clock():
    return time.time_ns() // 1_000_000


def _check(change):
    _require(isinstance(change, dict), 'Expected a visual change')
    op = change.get('op')
    base = {'op', 'at_ms'}
    at = change.get('at_ms')
    _require(_number(at, 0, MAX_MS, True), 'Invalid time')
    if op in ('sample', 'override'):
        _keys(change, base | {'axis', 'value', 'until_ms'}, op, {'end_value'})
        _require(change['axis'] in AXES and _number(change['value'], 0, 1)
                 and _number(change.get('end_value', 0), 0, 1)
                 and _number(change['until_ms'], at+1, MAX_MS, True), 'Invalid environment interval')
    elif op == 'rate':
        _keys(change, base | {'milli'}, op)
        _require(_number(change['milli'], 0, 4000, True), 'Invalid rate')
    elif op == 'event':
        _keys(change, base | {'id'}, op)
        _require(_slug(change['id']), 'Invalid event')
    else:
        raise ValueError('Unknown visual operation')


def _compile(scene, state):
    """Compile the effective operations only. Rates anchor in microseconds."""
    schedule = deepcopy(scene.world.spec['timeline'])
    events = {event['id']: event for event in schedule['events']
              if state['branch'] in event.get('branches', schedule['branches'])}
    anchors = [(0, 0, 1000)]
    intervals = []
    for seq, change in sorted(state['changes'].items(), key=lambda item: int(item[0])):
        _require(str(int(seq)) == seq and 1 <= int(seq) <= state['revision'], 'Invalid sequence')
        _check(change)
        at = change['at_ms']
        if change['op'] == 'event':
            _require(change['id'] in events, 'Event absent from this branch')
            events[change['id']]['at_ms'] = at
        elif change['op'] == 'rate':
            start, phase, speed = anchors[-1]
            _require(at >= start, 'Out-of-order rate anchor')
            anchors.append((at, phase+(at-start)*speed, change['milli']))
        else:
            intervals.append((change['op'] == 'override', at, int(seq), change))
    return Timeline(schedule), anchors, sorted(intervals)


def _read_cache(path):
    _require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 2_000_000,
             'Invalid visual checkpoint')
    data = json.loads(path.read_bytes(), object_pairs_hook=_unique)
    _keys(data, {'state', 'sha256'}, 'checkpoint')
    _require(_hash(data['state']) == data['sha256'], 'Checkpoint changed')
    return data['state']


def _save(path, state):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / 'checkpoint'
        with staged.open('xb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(_encode(dict(state=state, sha256=_hash(state))))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(staged, path)


class Client:
    """Hold one complete snapshot. A failed refresh cannot alter the held scene."""
    def __init__(self, scene, digest, state):
        _keys(state, {'schema', 'room', 'origin_ms', 'pack_sha256', 'seed', 'branch',
                      'revision', 'changes', 'anchors'}, 'visual state')
        _require(state['schema'] == SCHEMA and state['pack_sha256'] == digest
                 and state['seed'] == scene.spec['seed'], 'Wrong pack or visual schema')
        _require(isinstance(state['branch'], str) and state['branch'] in scene.world.branches
                 and _number(state['origin_ms'], 0, MAX_MS, True)
                 and _number(state['revision'], 0, LIMIT, True)
                 and isinstance(state['changes'], dict), 'Invalid branch or clock')
        self._scene, self._state = scene, state
        self._timeline, self._anchors, self._intervals = _compile(scene, state)
        _require(state['anchors'] == [list(a) for a in self._anchors], 'Invalid phase anchors')

    @classmethod
    def load(cls, cache, pack):
        return cls(*_load(pack), _read_cache(Path(cache)))

    @property
    def size(self):
        return self._scene.width, self._scene.height

    @property
    def revision(self):
        return self._state['revision']

    def sample(self, utc_ms):
        """UTC controls sample expiry. Integrated phase controls both native clocks."""
        state = self._state
        _require(_number(utc_ms, state['origin_ms'], MAX_MS, True), 'Invalid UTC or before room origin')
        wall = utc_ms-state['origin_ms']
        anchor = bisect_right(self._anchors, (wall+1,))-1
        start, phase, speed = self._anchors[anchor]
        elapsed = (phase+(wall-start)*speed)//1000
        axes = {}
        for _, when, _, change in self._intervals:
            end = change['until_ms']
            if when <= wall < end:
                value = change['value']
                weight = (wall-when)/(end-when)
                axes[change['axis']] = value + weight*(change.get('end_value', value)-value)
        visual = self._timeline.at(elapsed, state['branch'], **axes)
        tick = self._scene.frame_at(elapsed)
        pixels = self._scene._render(tick, True, (), visual)
        return dict(pack_sha256=state['pack_sha256'], branch=state['branch'], revision=self.revision,
                    elapsed_ms=elapsed, local_tick=tick, state=visual.as_dict(),
                    frame_sha256=sha256(pixels).hexdigest()), pixels


class Room:
    """Trusted operator API. Never expose the database or issue/revoke to listeners."""
    def __init__(self, db, pack):
        self.db = Path(db)
        self.scene, self.digest = _load(pack)
        with self._transaction() as conn:
            self.identity = json.loads(conn.execute('SELECT identity FROM room').fetchone()[0])
        _require(self.identity['pack_sha256'] == self.digest, 'Wrong pack for room')

    @classmethod
    def create(cls, db, pack, origin_ms):
        _require(_number(origin_ms, 0, MAX_MS, True), 'Invalid UTC origin')
        db = Path(db)
        scene, digest = _load(pack)
        identity = dict(schema=SCHEMA, room=secrets.token_hex(16), pack_sha256=digest,
                        origin_ms=origin_ms, seed=scene.spec['seed'])
        with tempfile.TemporaryDirectory(dir=db.parent) as tmp:
            stage = Path(tmp) / 'room'
            with closing(sqlite3.connect(stage)) as conn:
                conn.executescript("""
                    CREATE TABLE room(identity TEXT NOT NULL);
                    CREATE TABLE grants(digest TEXT PRIMARY KEY, branch TEXT, issued INTEGER, expires INTEGER);
                    CREATE TABLE actions(branch TEXT, seq INTEGER, key TEXT, request TEXT, result TEXT,
                        PRIMARY KEY(branch, seq), UNIQUE(branch, key));
                    CREATE TABLE checkpoints(branch TEXT, seq INTEGER, state BLOB, PRIMARY KEY(branch, seq));
                """)
                conn.execute('INSERT INTO room VALUES (?)', (_encode(identity),))
                conn.commit()
            stage.chmod(0o600)
            db.hardlink_to(stage)
        return cls(db, pack)

    @contextmanager
    def _transaction(self, write=False):
        _require(self.db.is_file() and not self.db.is_symlink(), 'Missing or linked authority database')
        mode = 'rw' if write else 'ro'
        with closing(sqlite3.connect(self.db.resolve().as_uri()+'?mode='+mode, uri=True)) as conn:
            with conn:
                conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                if hasattr(self, 'identity'):
                    _require(conn.execute('SELECT identity FROM room').fetchone()[0] == _encode(self.identity),
                             'Authority changed')
                yield conn

    def _branch(self, branch):
        _require(isinstance(branch, str) and branch in self.scene.world.branches, 'Unknown room branch')

    def issue(self, branch, ttl_ms):
        self._branch(branch)
        _require(_number(ttl_ms, 1, 86_400_000, True), 'Invalid grant lifetime')
        token = secrets.token_hex(32)
        with self._transaction(True) as conn:
            now = _clock()
            conn.execute('INSERT INTO grants VALUES (?,?,?,?)', (_hash(token), branch, now, now+ttl_ms))
        return token

    def revoke(self, branch, grant):
        with self._transaction(True) as conn:
            cursor = conn.execute('DELETE FROM grants WHERE digest=? AND branch=?', (_hash(grant), branch))
            _require(cursor.rowcount == 1, 'Unknown grant')

    @staticmethod
    def _authorise(conn, grant, branch):
        row = conn.execute('SELECT issued, expires FROM grants WHERE digest=? AND branch=?',
                           (_hash(grant), branch)).fetchone()
        if not row or not row[0] <= _clock() < row[1]:
            raise PermissionError('Missing, revoked or expired visual grant')

    def _empty(self, branch):
        return dict(self.identity, branch=branch, revision=0, changes={}, anchors=[[0, 0, 1000]])

    def _apply(self, state, seq, request):
        _keys(request, {'expected', 'replace', 'change'}, 'request')
        _require(seq == state['revision']+1 and request['expected'] == state['revision'],
                 'Visual sequence gap')
        target = request['replace']
        if target is not None:
            _require(_number(target, 1, seq-1, True) and str(target) in state['changes'],
                     'Replace an existing original sequence')
        state['changes'][str(target or seq)] = request['change']
        state['revision'] = seq

    def _finish(self, state):
        _, anchors, _ = _compile(self.scene, state)
        state['anchors'] = [list(a) for a in anchors]

    def _restore(self, conn, branch, prior=None):
        """Resume a valid prefix, otherwise recover the newest surviving checkpoint."""
        if prior is not None:
            n = prior['revision']
            _require(all(prior[k] == v for k, v in self.identity.items()) and prior['branch'] == branch,
                     'Client belongs to another branch or room')
            if n:
                row = conn.execute('SELECT result FROM actions WHERE branch=? AND seq=?', (branch, n)).fetchone()
                _require(row and row[0] == _hash(prior), 'Stale authority or divergent client')
            else:
                _require(prior == self._empty(branch), 'Wrong initial snapshot')
        row = conn.execute('SELECT seq,state FROM checkpoints WHERE branch=? ORDER BY seq DESC LIMIT 1',
                           (branch,)).fetchone()
        state = prior or self._empty(branch)
        if row and row[0] > state['revision']:
            state = json.loads(row[1])
            expected = conn.execute('SELECT result FROM actions WHERE branch=? AND seq=?', (branch, row[0]))
            _require(state['revision'] == row[0] and _hash(state) == expected.fetchone()[0],
                     'Authority checkpoint changed')
        tail = conn.execute('SELECT seq,request,result FROM actions WHERE branch=? AND seq>? ORDER BY seq',
                            (branch, state['revision']))
        result = None
        for seq, request, result in tail:
            self._apply(state, seq, json.loads(request))
        if result is not None:
            self._finish(state)
            _require(_hash(state) == result, 'History replay mismatch')
        return state

    def append(self, branch, grant, expected, key, change, replace=None):
        self._branch(branch)
        _require(_slug(key) and _number(expected, 0, LIMIT, True), 'Invalid request key or revision')
        _check(change)
        request = dict(expected=expected, replace=replace, change=change)
        raw = _encode(request)
        with self._transaction(True) as conn:
            self._authorise(conn, grant, branch)
            existing = conn.execute('SELECT seq,request FROM actions WHERE branch=? AND key=?',
                                    (branch, key)).fetchone()
            if existing:
                _require(existing[1] == raw, 'Idempotency key already used')
                return existing[0]
            state = self._restore(conn, branch)
            _require(expected == state['revision'] and expected < LIMIT, 'Stale revision or full history')
            seq = expected+1
            self._apply(state, seq, request)
            self._finish(state)
            if replace is not None:
                conn.execute('DELETE FROM checkpoints WHERE branch=? AND seq>=?', (branch, replace))
            conn.execute('INSERT INTO actions VALUES (?,?,?,?,?)', (branch, seq, key, raw, _hash(state)))
            if seq % INTERVAL == 0:
                conn.execute('INSERT INTO checkpoints VALUES (?,?,?)', (branch, seq, _encode(state)))
            self._authorise(conn, grant, branch)
        return seq

    def sync(self, branch, cache):
        self._branch(branch)
        path = Path(cache)
        # Serialise read/refresh/rename, including concurrent first joins. A
        # directory lock survives replacement of the checkpoint inode.
        lock = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            prior = _read_cache(path) if os.path.lexists(path) else None
            if prior is not None:
                Client(self.scene, self.digest, prior)
            with self._transaction() as conn:
                state = self._restore(conn, branch, prior)
            client = Client(self.scene, self.digest, state)
            _save(path, state)
            os.fsync(lock)
            return client
        finally:
            os.close(lock)
