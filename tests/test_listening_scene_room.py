"""Visual history transaction, clock and recovery oracles. No service access."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(SRC))
import scene_room as room
import scene_room_cli

PACK = SRC / 'pixel_scenes/talvisatama'
START = 1_798_000_000_000
B = 'crossing'
WEATHER = dict(op='sample', axis='weather', at_ms=100, until_ms=200, value=0., end_value=1.)


class SharedScene(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.db = self.work / 'authority'
        self.cache = self.work / 'client'
        self.room = room.Room.create(self.db, PACK, START)
        self.grant = self.room.issue(B, 60_000)

    def write(self, rev, change, key=None, replace=None):
        return self.room.append(B, self.grant, rev, key or f'edit-{rev}', change, replace)

    def test_native_clocks_and_environment(self):
        native = self.room.scene
        client = self.room.sync(B, self.cache)
        for t in (138_000, 960_001, 1):
            data, frame = client.sample(START+t)
            self.assertEqual(data['state'], native.world.at(t, B).as_dict())
            self.assertTrue(frame == native.rgba_at(t, branch=B))
        self.write(0, WEATHER)
        self.write(1, dict(op='override', at_ms=120, until_ms=150, axis='weather', value=0))
        self.write(2, dict(op='sample', at_ms=130, until_ms=140, axis='weather', value=1))
        self.write(3, dict(op='rate', at_ms=105, milli=500))
        self.write(4, dict(op='rate', at_ms=110, milli=1500))
        self.write(5, dict(op='rate', at_ms=200, milli=0))
        current = self.room.sync(B, self.cache)
        for t, elapsed, weather in [(100, 100, 0), (135, 145, 0), (150, 167, .5),
                                    (111, 109, .11), (200, 242, .8), (900, 242, .8)]:
            data, pixels = current.sample(START+t)
            self.assertEqual(data['elapsed_ms'], elapsed)
            self.assertEqual(data['state']['axes']['weather'], weather)
            self.assertTrue(pixels == native.rgba_at(elapsed, branch=B, weather=weather))
        with self.assertRaises(ValueError):
            current.sample(START-1)
        self.assertEqual(client.revision, 0)

    def test_suffix_replay_and_branch_local_invalidation(self):
        other = 'cancelled'
        token = self.room.issue(other, 60_000)
        for i in range(room.INTERVAL):
            self.write(i, WEATHER)
            self.room.append(other, token, i, f'sibling-{i}', WEATHER)
        stale = self.room.sync(B, self.cache)
        sibling = self.work / 'sibling'
        self.room.sync(other, sibling)
        before = sibling.read_bytes()
        self.write(room.INTERVAL, dict(op='event', id='pass', at_ms=130_000))
        with patch.object(self.room, '_apply', wraps=self.room._apply) as apply:
            late = self.room.sync(B, self.work / 'late')
            self.assertEqual(apply.call_count, 1)
        self.assertEqual(late.sample(START+138_000)[0]['state']['ages']['pass'], 8000)
        self.write(room.INTERVAL+1, dict(WEATHER, until_ms=150_000, value=0, end_value=0), replace=1)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute('SELECT branch FROM checkpoints').fetchall(), [(other,)])
        self.room.sync(other, sibling)
        self.assertEqual(before, sibling.read_bytes())
        replay = room.Room(self.db, PACK).sync(B, self.work / 'fresh')
        rejoined = self.room.sync(B, self.cache)
        self.assertEqual(replay.sample(START+138_000)[0], rejoined.sample(START+138_000)[0])
        self.assertNotEqual(stale.sample(START+138_000)[0]['frame_sha256'],
                            replay.sample(START+138_000)[0]['frame_sha256'])
        self.assertEqual(replay.sample(START+138_000)[0]['state']['axes']['weather'], 0)

    def test_duplicate_and_invalid_appends(self):
        self.assertEqual(self.write(0, WEATHER), 1)
        self.assertEqual(self.write(0, WEATHER), 1)
        with self.assertRaisesRegex(ValueError, 'Idempotency'):
            self.write(0, dict(WEATHER, value=1))
        with self.assertRaisesRegex(ValueError, 'Stale'):
            self.write(0, WEATHER, 'other')
        for change in (dict(WEATHER, until_ms=100), dict(WEATHER, axis='time'),
                       dict(WEATHER, value=True), dict(WEATHER, value=float('nan')),
                       dict(WEATHER, grant=True), dict(op='event', at_ms=10, id='last-watch'),
                       dict(op='rate', at_ms=True, milli=0), dict(op='event', at_ms=960000, id='open')):
            with self.assertRaises(ValueError):
                self.write(1, change)
        self.write(1, WEATHER, replace=1)
        with self.assertRaises(ValueError):
            self.write(2, WEATHER, replace=2)
        self.assertEqual(self.room.sync(B, self.cache).revision, 2)

    def test_grants_never_follow_state(self):
        self.write(0, WEATHER)
        self.room.sync(B, self.cache)
        original = self.cache.read_bytes()
        self.assertNotIn(self.grant.encode(), original)
        self.assertNotIn(b'grant', original)
        self.room.revoke(B, self.grant)
        with self.assertRaises(PermissionError):
            self.write(0, WEATHER)  # Even a successful retry needs a live grant.
        with self.assertRaises(PermissionError):
            self.room.append('cancelled', self.room.issue(B, 1000), 0, 'bad', WEATHER)
        with patch.object(room, '_clock', return_value=2000):
            self.grant = self.room.issue(B, 10)
        with patch.object(room, '_clock', side_effect=[2009, 2010]):
            with self.assertRaises(PermissionError):
                self.write(1, WEATHER)
        with patch.object(room, '_clock', return_value=2010):
            room.Client.load(self.cache, PACK)
            with self.assertRaises(PermissionError):
                self.write(1, WEATHER)
        self.assertEqual(self.room.sync(B, self.cache).revision, 1)
        self.assertEqual(original, self.cache.read_bytes())

    def test_concurrent_append_and_cache_refresh(self):
        def race(key):
            try:
                return self.write(0, WEATHER, key)
            except ValueError:
                return 0
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(race, ('first', 'second')), [0, 1])
            ready, go = threading.Event(), threading.Event()
            original = room._save

            def pause(path, state):
                if state['revision'] == 1:
                    ready.set()
                    self.assertTrue(go.wait(10))
                original(path, state)

            with patch.object(room, '_save', side_effect=pause):
                slow = pool.submit(self.room.sync, B, self.cache)
                self.assertTrue(ready.wait(10))
                self.write(1, WEATHER)
                fast = pool.submit(self.room.sync, B, self.cache)
                go.set()
                self.assertEqual(slow.result().revision, 1)
                self.assertEqual(fast.result().revision, 2)
        self.assertEqual(room.Client.load(self.cache, PACK).revision, 2)

    def test_interruption_and_stale_pack_preserve_last_good(self):
        prior = self.room.sync(B, self.cache)
        self.write(0, WEATHER)
        with patch.object(room.os, 'replace', side_effect=OSError('power loss')):
            with self.assertRaises(OSError):
                self.room.sync(B, self.cache)
        self.assertEqual(room.Client.load(self.cache, PACK).revision, 0)
        with self.assertRaises(ValueError):
            self.room.sync('cancelled', self.cache)
        altered = self.work / PACK.name
        shutil.copytree(PACK, altered)
        with (altered / 'world.json').open('ab') as stream:
            stream.write(b'\n')
        with self.assertRaises(ValueError):
            room.Client.load(self.cache, altered)
        self.assertEqual(prior.sample(START)[0]['revision'], 0)
        with self.assertRaises(ValueError):
            room.Room(self.db, altered)
        self.assertEqual(self.room.sync(B, self.cache).revision, 1)

    def test_tampered_checkpoint_and_log(self):
        self.write(0, WEATHER)
        self.room.sync(B, self.cache)
        state = room._read_cache(self.cache)
        state['changes']['1']['value'] = 1
        room._save(self.cache, state)
        with self.assertRaisesRegex(ValueError, 'divergent'):
            self.room.sync(B, self.cache)
        room._save(self.cache, {})
        with self.assertRaises(ValueError):
            self.room.sync(B, self.cache)
        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute('UPDATE actions SET result=?', ('changed',))
            conn.commit()
        with self.assertRaisesRegex(ValueError, 'replay mismatch'):
            self.room.sync(B, self.work / 'new')

    def test_grant_file_permissions(self):
        file = self.work / 'grant'
        file.write_text(self.grant)
        file.chmod(0o644)
        with self.assertRaises(ValueError):
            scene_room_cli._grant(file)
        with self.assertRaises(FileExistsError):
            room.Room.create(self.db, PACK, START)
        with self.assertRaises(ValueError):
            self.room.issue(B, 0)


if __name__ == '__main__':
    unittest.main()
