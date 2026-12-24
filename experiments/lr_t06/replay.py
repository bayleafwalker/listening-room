"""Reproduce the two-listener visual recovery evidence, entirely offline."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[2] / 'src'
sys.path.insert(0, str(SRC))
import scene_room

ORIGIN = 1_798_000_000_000


def verify(ok, reason):
    if not ok:
        raise ValueError(reason)


def compare(first, second, when):
    left, a = first.sample(ORIGIN+when)
    right, b = second.sample(ORIGIN+when)
    verify(left == right and a == b, 'Native state or frame mismatch')
    return dict(at_ms=when, elapsed_ms=left['elapsed_ms'], revision=left['revision'],
                state_sha256=sha256(json.dumps(left['state'], sort_keys=True).encode()).hexdigest(),
                frame_sha256=left['frame_sha256'])


def exercise(root, name, branch, when):
    pack = SRC / 'pixel_scenes' / name
    db, a, b = (root / f for f in ('room', 'first', 'second'))
    room = scene_room.Room.create(db, pack, ORIGIN)
    token = room.issue(branch, 60_000)
    first = room.sync(branch, a)
    change = dict(op='sample', axis='weather', at_ms=0, value=.1, end_value=.3, until_ms=960000)
    room.append(branch, token, 0, 'weather', change)
    room.append(branch, token, 1, 'faster', dict(op='rate', at_ms=when+100, milli=1250))
    late = scene_room.Room(db, pack).sync(branch, b)
    joined = compare(room.sync(branch, a), late, when)
    verify(first.revision == 0, 'Disconnected state mutated')
    before = b.read_bytes()
    room.append(branch, token, 2, 'correction', dict(change, value=.95, end_value=.8), replace=1)
    first = room.sync(branch, a)
    with patch.object(scene_room.os, 'replace', side_effect=InterruptedError):
        try:
            room.sync(branch, b)
        except InterruptedError:
            pass
        else:
            raise ValueError('Expected interrupted refresh')
    verify(b.read_bytes() == before and scene_room.Client.load(b, pack).revision == 2,
           'Lost previous checkpoint')
    room.revoke(branch, token)
    restored = scene_room.Client.load(a, pack)
    try:
        room.append(branch, token, restored.revision, 'denied', change)
    except PermissionError:
        pass
    else:
        raise ValueError('Revoked grant accepted')
    second = scene_room.Room(db, pack).sync(branch, b)
    samples = [compare(first, second, t) for t in (when, 960001, 0, when+2500)]
    verify(samples[0]['frame_sha256'] != joined['frame_sha256'], 'Correction not visible')
    verify(second.revision == 3, 'Unexpected revision')
    return dict(branch=branch, pack_sha256=room.digest, late_join=joined, restored=samples,
                interrupted_revision_preserved=2, revoked_write_rejected=True)


if __name__ == '__main__':
    data = {}
    for case in [('talvisatama', 'crossing', 138000), ('kipinakoski', 'unattended', 690000)]:
        with tempfile.TemporaryDirectory() as tmp:
            data[case[0]] = exercise(Path(tmp), *case)
    print(json.dumps(data, sort_keys=True, indent=2))
