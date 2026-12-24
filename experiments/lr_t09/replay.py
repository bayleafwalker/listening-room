"""Model-free compiler and native replay oracle for frozen proposals."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile

from restraint import judge

SRC = Path(__file__).resolve().parents[2] / 'src'
sys.path.insert(0, str(SRC))
from scene_room import Room, Client, _digest

PACKS = {'talvisatama': ('crossing', 'cancelled'), 'kipinakoski': ('tended', 'unattended')}
ORIGIN = 1798000000000


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def revision(name, events):
    pack = SRC / 'pixel_scenes' / name
    return dict(pack=name, digest=_digest(pack), branch=PACKS[name][0],
                origin_ms=ORIGIN, events=events, schema='weather-hour/v1')


def compile_events(record):
    name, events = record['pack'], record['events']
    require(name in PACKS and revision(name, events) == record, 'wrong pack or branch')
    require(judge(events)['passed'], 'activity limit')
    world = json.loads((SRC / 'pixel_scenes' / name / 'world.json').read_text())
    require('sky' in world['regions'] and any(e.get('region') == 'sky'
            for e in world['effects']), 'missing sky')
    minute = 0
    changes = []
    for gap, _, _, level in [[0, 'START', 'sky', 0]] + events[:-1]:
        minute += gap
        changes.append(dict(op='override', at_ms=minute*60000, until_ms=3600001,
                            axis='weather', value=level/2))
    return changes


def exercise(record, root):
    changes = compile_events(record)
    pack = SRC / 'pixel_scenes' / record['pack']
    branch, other = PACKS[record['pack']]
    room = Room.create(root/'db', pack, ORIGIN)
    require(room.digest == record['digest'], 'stale pack')
    sibling = room.sync(other, root/'before')
    grant = room.issue(branch, 120000)
    times = {0, 960000, 1920000, 2880000, 3599999, 3600000, 3600001}
    for i, change in enumerate(changes):
        room.append(branch, grant, i, f'forecast-{i}', change)
        if not i:
            initial = room.sync(branch, root/'initial')
        else:
            times.update((change['at_ms']-1, change['at_ms']))
    room.revoke(branch, grant)
    client = room.sync(branch, root/'author')
    after = room.sync(other, root/'after')
    Room(root/'db', pack).sync(branch, root/'late')
    baseline = {t: client.sample(ORIGIN+t) for t in sorted(times)}
    offline = Client.load(root/'late', pack)
    proof = sha256()
    visible = 0
    for t in sorted(times, reverse=True):
        utc = ORIGIN+t
        meta, rgba = offline.sample(utc)
        require((meta, rgba) == baseline[t], 'seek mismatch')
        if t <= 3600000:
            expected = next(c['value'] for c in reversed(changes) if c['at_ms'] <= t)
            require(meta['state']['axes']['weather'] == expected, 'wrong weather level')
        require(after.sample(utc) == sibling.sample(utc), 'fork leak')
        old, pixels = initial.sample(utc)
        if len(changes) == 1 or t < changes[1]['at_ms'] or t > 3600000:
            require(old['state'] == meta['state'] and pixels == rgba, 'causal leak')
        visible += pixels != rgba
        proof.update(json.dumps([t, meta], sort_keys=True).encode())
        proof.update(rgba)
    require(len(changes) == 1 or visible, 'invisible intervention')
    return dict(seeks=len(times), changed_frames=visible, sha256=proof.hexdigest())


def replay(path):
    records = json.loads(path.read_bytes())
    proofs = {}
    for key, record in records.items():
        with tempfile.TemporaryDirectory() as root:
            proofs[key] = exercise(record, Path(root))
    return dict(frozen_sha256=sha256(path.read_bytes()).hexdigest(), proofs=proofs)


if __name__ == '__main__':
    print(json.dumps(replay(Path(sys.argv[1])), indent=2, sort_keys=True))
