"""Opt-in, local authoring records. A capture has no contact with the player.

Keep both editable endpoints, the ordered changes between them, and enough
evidence to compare them against the same indexed plate. Hashes detect drift
and accidental edits. They do not authenticate the reviewer.
"""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import time
from uuid import uuid4

import numpy as np

from pixel_catalogue import _keys, _number, _require, _slug, _unique
import pixel_documents
import pixel_scene
from pixel_timeline import AXES
import pixel_world

SCHEMA = 'listening-room.pixel-correction/v1'
MAX_EDITS = 4096
MAX_BYTES = 16 * 1024 * 1024
MAX_SAMPLES = 32


def _encode(data):
    # Keep authored object order, including the branch menu order.
    return json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')


def _digest(data):
    return sha256(_encode(data)).hexdigest()


def _plate(engine, *, include_artwork=True):
    # Ignore PNG encoder metadata. Preserve the actual indices, palette and size.
    identity = sha256(_encode([engine.width, engine.height]))
    identity.update(engine.indices.tobytes())
    identity.update(engine.palette.astype('<i2', copy=False).tobytes())
    if include_artwork and engine.artwork is not None:
        identity.update(engine.artwork.identity)
    return identity.hexdigest()


def _text(value, label, limit, required=False):
    _require(isinstance(value, str) and len(value) <= limit and
             (not required or value.strip()) and (not value or value.isprintable()),
             f'{label} must be a single line of at most {limit} characters')


def _changes(old, new, path):
    """Object fields and fixed-size arrays get sparse patches. A resized
    array is one change, so point/layer insertions cannot shift later paths.
    """
    if old is new:
        return
    if isinstance(old, dict) and isinstance(new, dict):
        retained = [key for key in old if key in new]
        added = [key for key in new if key not in old]
        if retained + added == list(new):
            for key, value in old.items():
                if key in new:
                    yield from _changes(value, new[key], path + [key])
                else:
                    yield dict(path=path + [key], before=value)
            for key in added:
                yield dict(path=path + [key], after=new[key])
            return
    if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for i, (a, b) in enumerate(zip(old, new)):
            yield from _changes(a, b, path + [i])
        return
    if type(old) is not type(new) or old != new or isinstance(old, dict):
        yield dict(path=path, before=old, after=new)


def _apply(snapshot, change):
    """Apply a checked before/after pair to a private, unshared snapshot."""
    _keys(change, {'path'}, 'change', {'before', 'after'})
    path = change['path']
    _require(isinstance(path, list) and 1 <= len(path) <= 24 and path[0] in ('source', 'world'),
             'invalid correction path')
    node = snapshot
    for i, key in enumerate(path):
        if isinstance(node, dict) and isinstance(key, str):
            present = key in node
        elif isinstance(node, list) and type(key) is int and 0 <= key < len(node):
            present = True
        else:
            raise ValueError('invalid correction path component')
        if i < len(path) - 1:
            _require(present, 'missing correction target')
            node = node[key]
    _require(present == ('before' in change) and
             (not present or _encode(node[key]) == _encode(change['before'])), 'correction baseline mismatch')
    if 'after' in change:
        node[key] = deepcopy(change['after'])
    else:
        _require(present and isinstance(node, dict) and len(path) > 1, 'invalid correction deletion')
        del node[key]


def revision(record, step=None):
    """Return a fresh editable snapshot. Step zero is the untouched proposal."""
    edits = record['edits']
    if step is None:
        step = len(edits)
    _require(_number(step, 0, len(edits), True), f'choose a step from 0 to {len(edits)}')
    result = deepcopy(record['proposal'])
    for edit in edits[:step]:
        for change in edit['changes']:
            _apply(result, change)
    return result


def _compile(snapshot, engine):
    source, world = snapshot['source'], snapshot['world']
    spec = pixel_documents.compile_spec(source)
    scene = pixel_scene.Scene(spec, engine.indices, engine.palette)
    if world is not None:
        pixel_world.encode(world)
        scene.world = pixel_world.World(world, scene)
    if engine.artwork is not None:
        engine.artwork.validate(scene.world)
        scene.artwork = engine.artwork.rebind(scene)
    return scene


def default_samples(first_world, final_world):
    """Sample both defaults, then the named branches at each marker."""
    branches, defaults, times = {}, set(), {0}
    for spec in (first_world, final_world):
        if spec is not None:
            timeline = spec['timeline']
            branches.update(timeline['branches'])
            defaults.add(timeline['default_branch'])
            times.update(marker['at_ms'] for marker in spec['markers'])
    if len(defaults) == 1:
        branches.pop(next(iter(defaults)))
    if not defaults:
        times.add(1000)
    requests = []
    for ms in sorted(times):
        requests.append(dict(elapsed_ms=ms))
        requests.extend(dict(elapsed_ms=ms, branch=b) for b in branches)
    if len(requests) > MAX_SAMPLES:
        return [requests[i*(len(requests)-1)//(MAX_SAMPLES-1)] for i in range(MAX_SAMPLES)]
    return requests


def _frame(scene, sample):
    ms = sample['elapsed_ms']
    options = {}
    if scene.world:
        options = {k: sample[k] for k in AXES if k in sample}
        requested = sample.get('branch')
        options['branch'] = requested if requested in scene.world.branches else scene.world.default_branch
        axes = dict(scene.world.at(ms, **options).axes)
    else:
        axes = {}
    pixels = scene.rgba_at(ms, **options)
    return dict(branch=options.get('branch'), axes=axes, rgba_sha256=sha256(pixels).hexdigest()), pixels


def _sample(sample):
    _keys(sample, {'elapsed_ms'}, 'proof request', {'branch', *AXES})
    _require(_number(sample['elapsed_ms'], 0, 2**63 - 1, True), 'invalid proof time')
    _require('branch' not in sample or _slug(sample['branch']), 'invalid proof branch')
    for axis in AXES:
        _require(axis not in sample or _number(sample[axis], 0, 1), 'invalid proof coordinate')


def render(snapshot, engine, request):
    """Render a review step with the same branch fallback as its endpoints."""
    _sample(request)
    return _frame(_compile(snapshot, engine), request)


def _proofs(record, engine, samples):
    before, after = (_compile(record[k], engine) for k in ('proposal', 'final'))
    requests = (default_samples(record['proposal']['world'], record['final']['world'])
                if samples is None else samples)
    _require(isinstance(requests, list) and 1 <= len(requests) <= MAX_SAMPLES, 'expected 1 to 32 proof samples')
    results = []
    for request in requests:
        _sample(request)
        branch = request.get('branch')
        if branch is not None:
            _require(any(s.world and branch in s.world.branches for s in (before, after)),
                     'proof branch is absent from both versions')
        first, a = _frame(before, request)
        last, b = _frame(after, request)
        changed = (np.frombuffer(a, '<u4') != np.frombuffer(b, '<u4')).reshape(engine.height, engine.width)
        count = np.count_nonzero(changed)
        bounds = None
        if count:
            x = np.flatnonzero(changed.any(axis=0))
            y = np.flatnonzero(changed.any(axis=1))
            bounds = [int(x[0]), int(y[0]), int(x[-1]), int(y[-1])]
        results.append(dict(request=request, proposal=first, final=last,
                            changed_pixels=int(count), changed_bounds=bounds))
    return results


class Capture:
    """Explicit session started by an author. Call record on document
    changes with immutable snapshots, including undo/redo, never on a render.
    """
    def __init__(self, source, world, *, method='manual', brief='', imported=False):
        _text(method, 'Method', 64, True)
        _text(brief, 'Brief', 2000)
        self.method, self.brief = method, brief
        self._proposal = deepcopy(dict(source=source, world=world))
        self._latest = self._proposal
        self._edits = []
        self._edit_bytes = 0
        self._start = None if imported else time.monotonic_ns()

    @property
    def elapsed_ms(self):
        return 0 if self._start is None else (time.monotonic_ns() - self._start) // 1_000_000

    def __len__(self):
        return len(self._edits)

    def record(self, source, world, action):
        _text(action, 'Action', 128, True)
        snapshot = dict(source=source, world=world)
        changes = list(_changes(self._latest, snapshot, []))
        if not changes:
            return
        _require(len(self) < MAX_EDITS, 'finish this capture before recording more changes')
        edit = dict(action=action, elapsed_ms=self.elapsed_ms, changes=changes)
        size = len(_encode(edit))
        _require(self._edit_bytes + size <= MAX_BYTES, 'correction changes exceed 16 MiB')
        self._edits.append(deepcopy(edit))
        self._edit_bytes += size
        self._latest = snapshot

    def write(self, directory, engine, *, outcome='accepted', note='', samples=None):
        """Freeze one review in a new private file, using a same-directory hard
        link for atomic visibility without replacing another author's record.
        """
        _text(note, 'Note', 2000)
        _require(outcome in ('accepted', 'rejected'), 'expected accepted or rejected')
        record = dict(schema=SCHEMA, method=self.method, brief=self.brief, outcome=outcome, note=note,
                      origin='import' if self._start is None else 'editor',
                      elapsed_ms=self.elapsed_ms, plate_sha256=_plate(engine),
                      proposal=self._proposal, edits=self._edits, final=self._latest)
        _require(len(_encode(record)) <= MAX_BYTES, 'correction record exceeds 16 MiB')
        _require(_encode(revision(record)) == _encode(record['final']), 'correction replay differs from final edit')
        record['proofs'] = _proofs(record, engine, samples)
        record['sha256'] = _digest(record)
        raw = _encode(record) + b'\n'
        _require(len(raw) <= MAX_BYTES, 'correction record exceeds 16 MiB')
        directory = Path(directory)
        _require(not directory.is_symlink(), 'choose a regular folder for corrections')
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = directory / f'correction-{uuid4().hex}.json'
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            staged = Path(tmp) / 'record'
            staged.write_bytes(raw)
            staged.chmod(0o600)
            target.hardlink_to(staged)
        return target


def _validate(record):
    _keys(record, {'schema', 'origin', 'plate_sha256', 'method', 'brief', 'outcome', 'note', 'elapsed_ms',
                   'proposal', 'final', 'edits', 'proofs', 'sha256'}, 'correction')
    _require(record['schema'] == SCHEMA, 'unknown correction schema')
    _require(isinstance(record['plate_sha256'], str) and len(record['plate_sha256']) == 64,
             'invalid plate identity')
    _require(record['sha256'] == _digest({k: v for k, v in record.items() if k != 'sha256'}),
             'correction checksum mismatch')
    _require(record['origin'] in ('import', 'editor') and
             (record['origin'] != 'import' or record['elapsed_ms'] == 0), 'invalid capture origin')
    _require(record['outcome'] in ('accepted', 'rejected'), 'invalid correction outcome')
    _text(record['method'], 'Method', 64, True)
    _text(record['brief'], 'Brief', 2000)
    _text(record['note'], 'Note', 2000)
    _require(_number(record['elapsed_ms'], 0, 2**63 - 1, True), 'invalid capture duration')
    for key in ('proposal', 'final'):
        _keys(record[key], {'source', 'world'}, key)
        _require(isinstance(record[key]['source'], dict), 'invalid drawing')
    edits = record['edits']
    _require(isinstance(edits, list) and len(edits) <= MAX_EDITS, 'invalid edit list')
    last = 0
    for edit in edits:
        _keys(edit, {'elapsed_ms', 'action', 'changes'}, 'edit')
        _require(_number(edit['elapsed_ms'], last, record['elapsed_ms'], True), 'invalid edit time')
        _text(edit['action'], 'Action', 128, True)
        _require(isinstance(edit['changes'], list) and edit['changes'], 'empty edit')
        last = edit['elapsed_ms']
    _require(_encode(revision(record)) == _encode(record['final']), 'correction replay differs from final edit')
    _require(isinstance(record['proofs'], list) and 1 <= len(record['proofs']) <= MAX_SAMPLES,
             'invalid proof count')
    for proof in record['proofs']:
        _keys(proof, {'request', 'proposal', 'final', 'changed_pixels', 'changed_bounds'}, 'proof')
        for side in ('proposal', 'final'):
            frame = proof[side]
            _keys(frame, {'branch', 'axes', 'rgba_sha256'}, 'proof frame')
            _require(frame['branch'] is None or _slug(frame['branch']), 'invalid proof branch')
            _keys(frame['axes'], set() if frame['branch'] is None else set(AXES), 'proof axes')
            _require(all(_number(a, 0, 1) for a in frame['axes'].values()), 'invalid proof axes')
            _require(isinstance(frame['rgba_sha256'], str) and len(frame['rgba_sha256']) == 64, 'invalid proof hash')
        bounds = proof['changed_bounds']
        _require(bounds is None or isinstance(bounds, list) and len(bounds) == 4 and
                 all(_number(v, 0, 4095, True) for v in bounds) and bounds[0] <= bounds[2] and
                 bounds[1] <= bounds[3], 'invalid change bounds')
        _sample(proof['request'])
        _require(_number(proof['changed_pixels'], 0, 4096*2160, True), 'invalid change count')


def read(path):
    """Check record integrity and replay without the original painting."""
    path = Path(path)
    _require(not path.is_symlink() and path.is_file(), 'choose a regular correction file')
    with path.open('rb') as stream:
        raw = stream.read(MAX_BYTES + 1)
    _require(len(raw) <= MAX_BYTES, 'correction record exceeds 16 MiB')
    try:
        record = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
        _validate(record)
        return record
    except RecursionError as exc:
        raise ValueError('correction nesting too deep') from exc


def verify(path, engine):
    """Additionally re-render all samples on the supplied plate."""
    record = read(path)
    _require(_plate(engine) == record['plate_sha256'], 'correction belongs to another plate')
    samples = [proof['request'] for proof in record['proofs']]
    _require(_encode(_proofs(record, engine, samples)) == _encode(record['proofs']), 'proof mismatch')
    return record


def replay(directory, path, parent, *, step=None, title=None):
    """Verify before creating a copy. Intermediate decisions can be inspected
    even when the final outcome was rejection.
    """
    engine = pixel_scene.load(directory)
    record = verify(path, engine)
    snapshot = revision(record, step)
    _compile(snapshot, engine)
    drawing = snapshot['source']
    return pixel_documents.export_copy(directory, drawing, title or drawing['title'] + ' study',
                                       parent, world=snapshot['world'])


def is_fixture(record):
    return record['method'].strip().casefold() in ('fixture', 'gtk-fixture')


def human_elapsed_ms(record):
    """Keep simulated sessions and imported endpoints out of timing comparisons."""
    if record['origin'] == 'editor' and not is_fixture(record):
        return record['elapsed_ms']
    return None


def summary(paths):
    """Aggregate unique reviews by proposal method, without including notes."""
    seen, methods, plates = set(), {}, {}
    for path in paths:
        record = read(path)
        if record['sha256'] in seen:
            continue
        seen.add(record['sha256'])
        method = record['method']
        plates.setdefault(method, set()).add(record['plate_sha256'])
        row = methods.setdefault(method, dict(accepted=0, rejected=0, timed=0, elapsed_ms=0, edits=0,
                                              proofs=0, changed_pixel_samples=0, targets={}))
        row['plates'] = len(plates[method])
        # Count a touched subsystem once per edit, independent of how many
        # vertices or slider fields changed in the same operation.
        for edit in record['edits']:
            targets = set()
            for change in edit['changes']:
                path = change['path']
                stop = 3 if path[:2] == ['world', 'timeline'] else 2
                targets.add('.'.join(str(k) for k in path[:stop]))
            for key in sorted(targets):
                row['targets'][key] = row['targets'].get(key, 0) + 1
        row[record['outcome']] += 1
        duration = human_elapsed_ms(record)
        row['timed'] += duration is not None
        row['edits'] += len(record['edits'])
        row['elapsed_ms'] += duration or 0
        row['proofs'] += len(record['proofs'])
        row['changed_pixel_samples'] += sum(p['changed_pixels'] for p in record['proofs'])
    return dict(records=len(seen), methods=methods)


def compare(directory, reviewed, parent, *, method='manual', brief='', outcome='accepted', note=''):
    """Import an offline pair. The two endpoints carry no authoring timer."""
    destination = Path(parent).resolve()
    _require(all(not destination.is_relative_to(Path(p).resolve()) for p in (directory, reviewed)),
             'choose a corrections folder outside the two scene packs')
    first, a = pixel_documents.open_scene(directory)
    last, b = pixel_documents.open_scene(reviewed)
    _require(_plate(a) == _plate(b), 'reviewed drawing uses a different plate')
    capture = Capture(first, a.world.spec if a.world else None, method=method, brief=brief, imported=True)
    capture.record(last, b.world.spec if b.world else None, 'Import reviewed drawing')
    return capture.write(parent, a, outcome=outcome, note=note)
