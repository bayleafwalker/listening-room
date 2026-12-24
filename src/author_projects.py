"""Private, append-only scene projects. No player or service access.

Checksums detect mismatched artefacts, not the identity of an author.
Every publication reopens and audits the actual editable scene.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4
from time import perf_counter_ns
from hashlib import sha256

import authoring as author
import pixel_catalogue as catalogue
from pixel_catalogue import _number, _require, _slug
import pixel_corrections as reviews
import pixel_documents as documents
import pixel_world

PROJECT = 'listening-room.author-project/v1'
RUN = 'listening-room.author-run/v1'
DECISION = 'listening-room.author-decision/v1'


def _dir(path):
    path = Path(path)
    _require(path.is_dir() and not path.is_symlink(), 'Choose a regular folder for ' + path.name)
    return path


def _work(path):
    path = _dir(path)
    _require(all(not path.resolve().is_relative_to(root.resolve()) for root in
                 (catalogue.ROOT, catalogue.personal_root())), 'Keep the project outside scene catalogues')
    return path


def _slug_path(parent, name):
    _require(_slug(name), 'Use a lowercase slug with hyphens for the run name')
    return _dir(parent) / name


@contextmanager
def _create(path):
    """Only make a fresh, complete directory visible on success."""
    _require(not os.path.lexists(path), 'Already exists: ' + path.name)
    with tempfile.TemporaryDirectory(dir=_dir(path.parent), prefix='.stage-') as tmp:
        stage = Path(tmp) / 'new'
        stage.mkdir(mode=0o700)
        yield stage
        _require(not os.path.lexists(path), 'Already exists: ' + path.name)
        stage.rename(path)


def _signed(path, data):
    return author.write_json(path, dict(data, sha256=reviews._digest(data)))


def _check(path, schema):
    raw = author.read_json(path, 8*1024*1024)
    _require(isinstance(raw, dict) and raw.get('schema') == schema, 'Wrong document schema')
    key = raw.pop('sha256', None)
    _require(key == reviews._digest(raw), 'Document checksum mismatch in ' + path.name)
    return dict(raw, sha256=key)


def _snapshot(source, world):
    return dict(source=source, world=world)


def _read(pack):
    source, scene = documents.open_scene(pack)
    return _snapshot(source, scene.world.spec if scene.world else None), scene


def _save(pack, base, snapshot):
    """Write an exact snapshot. In particular keep the ID for correction replay."""
    pack.mkdir(mode=0o700)
    for name in ('plate.png', 'ARTWORK.md', 'artwork.json'):
        item = base / name
        if name == 'plate.png' or os.path.lexists(item):
            _require(item.is_file() and not item.is_symlink(), 'Expected a regular ' + name)
            shutil.copyfile(item, pack / name)
    source, world = snapshot['source'], snapshot['world']
    spec = documents.compile_spec(source)
    (pack / 'scene.json').write_bytes(reviews._encode(spec) + b'\n')
    if spec != source:
        (pack / 'strokes.json').write_bytes(reviews._encode(source) + b'\n')
    if world is not None:
        (pack / 'world.json').write_bytes(pixel_world.encode(world))
    check, scene = _read(pack)
    _require(reviews._digest(check) == reviews._digest(snapshot), 'Reopened scene differs from drawing')
    return scene


def create(root, image, brief, *, title=None, credit=''):
    """Copy the registered image or scene once. All runs share this baseline."""
    root, image = Path(root), Path(image)
    _work(root.parent)
    _require(not image.is_dir() or not root.resolve().is_relative_to(image.resolve()),
             'Keep the project outside its source scene')
    reviews._text(credit, 'Artwork credit', 1000)
    with _create(root) as stage:
        base = stage / 'painting'
        if image.is_dir():
            snapshot, _ = _read(image)
            source = snapshot['source']
            source.update(id='painting', title=source['title'] if title is None else title)
            _save(base, image, snapshot)
        else:
            author.new(base, image, title if title is not None else image.stem, 'Registered for motion authoring.')
        if credit:
            with (base / 'ARTWORK.md').open('a', encoding='utf-8') as stream:
                stream.write('\n' + credit + '\n')
        spec = author.read_brief(brief, _read(base)[0]['source']['size'])
        data = _register(stage, spec)
    return data


def _register(stage, spec):
    base = stage / 'painting'
    initial, engine = _read(base)
    author.save_brief(stage / 'brief.json', spec)
    author.request(stage / 'request.json', engine, spec)
    for folder in ('runs', 'decisions'):
        (stage / folder).mkdir(mode=0o700)
    data = dict(schema=PROJECT, id=uuid4().hex, **author._identity(engine, spec),
                baseline_sha256=reviews._digest(initial), credit_sha256=_credit(base))
    _signed(stage / 'project.json', data)
    return _check(stage / 'project.json', PROJECT)


def _credit(base):
    path = base / 'ARTWORK.md'
    if not os.path.lexists(path):
        return None
    _require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 1024*1024,
             'Artwork notes must be a regular file up to 1 MiB')
    return sha256(path.read_bytes()).hexdigest()


def _open(root):
    root = _work(root)
    meta = _check(root / 'project.json', PROJECT)
    base = _dir(root / 'painting')
    baseline, scene = _read(base)
    brief = author.read_brief(root / 'brief.json', [scene.width, scene.height])
    _require(all(meta[k] == value for k, value in author._identity(scene, brief).items())
             and reviews._digest(baseline) == meta['baseline_sha256'] and _credit(base) == meta['credit_sha256'],
             'Project inputs changed. Start a new project for a different painting or brief')
    _require(author.read_json(root / 'request.json') == author.model_request(scene, brief),
             'Model request changed. Recreate it from the registered brief')
    return meta, brief, baseline, scene


def _capture(folder, result, scene, method):
    """Imported machine records always have zero human time. Decisions are separate."""
    capture = reviews.Capture(*result.first, method='automatic-'+method, brief=result.brief['intent'], imported=True)
    for source, world, action in result.revisions:
        capture.record(source, world, action)
    status = 'accepted' if result.report['passed'] else 'rejected'
    path = capture.write(folder, scene, outcome=status, note='Technical verdict only. No human decision.')
    target = folder / 'machine.json'
    path.rename(target)
    return reviews.verify(target, scene)['sha256']


def build(root, name, *, method='layout', proposal=None, reference=None, max_passes=3,
          drawing=None, cost_micros=None, model=None, port=None):
    """Freeze first and reviewed scenes, diagnostics, input and measured execution effort."""
    root = Path(root)
    meta, brief, baseline, scene = _open(root)
    run = _slug_path(root / 'runs', name)
    _require(cost_micros is None or _number(cost_micros, 0, 10**12, True), 'Use nonnegative micro-euros')
    if drawing is not None:
        _require(method == 'current', 'An edited pack requires the current method')
        baseline, edited = _read(drawing)
        _require(reviews._plate(edited) == meta['plate_sha256'], 'Edited pack has a different painting')
        baseline['source']['id'] = 'painting'
    with _create(run) as stage:
        provider = None
        if model is not None or port is not None:
            _require(method == 'direct' and proposal is None and reference is None and model and port
                     and _number(max_passes, 0, 3, True),
                     'Use --method direct with both --model and --port, without a proposal or reference')
            # Only command-line arguments can enable inference. Requests
            # never contain a destination, file path, token or executable.
            import author_model
            start = perf_counter_ns()
            proposal, usage = author_model.propose(scene, brief, port=port, model=model)
            provider = dict(model=model, usage=usage, wall_ms=round((perf_counter_ns()-start)/1e6, 3))
        result = author.run(baseline['source'], baseline['world'], scene, brief, method=method,
                            proposal=proposal, reference=reference, max_passes=max_passes)
        return _freeze(stage, name, root, meta, scene, result, cost_micros, provider)


def _freeze(stage, name, root, meta, scene, result, cost_micros=None, provider=None):
    if result.proposal is not None:
        raw = reviews._encode(result.proposal)
        _require(len(raw) <= 2*1024*1024, 'Model response exceeds 2 MiB')
        (stage / 'proposal.json').write_bytes(raw)
    pack = result.first[0]['id']
    for label, pair in [('first', result.first), ('final', result.final)]:
        (stage / label).mkdir()
        opened = _save(stage / label / pack, root / 'painting', _snapshot(*pair))
        _require(reviews._plate(opened) == meta['plate_sha256'], 'Plate changed during authoring')
        _require(_credit(stage / label / pack) == meta['credit_sha256'], 'Artwork notes changed')
    record = _capture(stage, result, scene, result.method)
    data = dict(schema=RUN, project=meta['sha256'], name=name, pack=pack, method=result.method,
                provider=provider,
                max_passes=result.max_passes, proposal_sha256=reviews._digest(result.proposal),
                machine_sha256=record, effort=dict(result.effort, cost_eur_micros=cost_micros),
                diagnostics=result.diagnostics, report=result.report)
    _signed(stage / 'run.json', data)
    return data


def save_study(parent, directory, source, world, engine, result):
    """Persist an in-memory editor run, preserving its IDs for subsequent reviews."""
    parent = _work(parent)
    _require(not parent.resolve().is_relative_to(Path(directory).resolve()), 'Save outside the source scene')
    root = parent / ('study-' + uuid4().hex[:12])
    with _create(root) as stage:
        current = _snapshot(dict(source, id='painting'), world)
        original = _save(stage / 'painting', directory, current)
        _require(reviews._plate(original) == reviews._plate(engine), 'Painting changed during the review')
        meta = _register(stage, result.brief)
        run = stage / 'runs' / 'draft'
        run.mkdir()
        _freeze(run, 'draft', stage, meta, engine, result)
    return root


def _audit(snapshot, scene, brief):
    checked = author.run(**snapshot, engine=scene, brief=brief, method='current', max_passes=0)
    return checked.report


def _verified(root, name):
    meta, brief, _, scene = _open(root)
    folder = _dir(_slug_path(root / 'runs', name))
    data = _check(folder / 'run.json', RUN)
    _require(data['project'] == meta['sha256'] and data['name'] == name, 'Run belongs to another project or name')
    proposal = author.read_json(folder / 'proposal.json', 2*1024*1024) if data['method'] == 'direct' else None
    _require(reviews._digest(proposal) == data['proposal_sha256'], 'Proposal changed')
    record = reviews.verify(folder / 'machine.json', scene)
    _require(record['sha256'] == data['machine_sha256'], 'Wrong machine correction record')
    for label, endpoint in [('first', 'proposal'), ('final', 'final')]:
        pack = _slug_path(folder / label, data['pack'])
        snapshot, opened = _read(pack)
        _require(reviews._digest(snapshot) == reviews._digest(record[endpoint])
                 and reviews._plate(opened) == meta['plate_sha256'] and _credit(pack) == meta['credit_sha256'],
                 'Changed scene or artwork in ' + label)
    report = _audit(record['final'], scene, brief)
    _require(report['final'] == data['report']['final'] and report['audit'] == data['report']['audit']
             and report['passed'] == data['report']['passed'], 'A fresh audit disagrees with this run')
    return data, record['final'], scene, brief


def _human(path, scene, baseline, outcome):
    capture = reviews.verify(path, scene)
    _require(capture['origin'] == 'editor' and not reviews.is_fixture(capture)
             and capture['outcome'] == outcome, 'Expected a matching editor review')
    _require(reviews._digest(capture['proposal']) == reviews._digest(baseline),
             'Start review from this exact final painting')
    return capture


def decide(root, name, outcome, *, note='', review=None):
    """A signed-off editor revision must pass the same checks as any other program."""
    root = Path(root)
    _require(outcome in ('accepted', 'rejected'), 'Choose accepted or rejected')
    reviews._text(note, 'Decision note', 2000)
    data, snapshot, scene, brief = _verified(root, name)
    with _create(_slug_path(root / 'decisions', name)) as stage:
        record = None
        report = data['report']
        if review is not None:
            record = _human(review, scene, snapshot, outcome)
            # Preserve the compact encoding required by the 16 MiB review limit.
            (stage / 'review.json').write_bytes(reviews._encode(record) + b'\n')
            snapshot = record['final']
            report = _audit(snapshot, scene, brief)
        _require(outcome == 'rejected' or report['passed'], 'Resolve technical failures before acceptance')
        decision = dict(schema=DECISION, run=data['sha256'], outcome=outcome, note=note,
                        review_sha256=record['sha256'] if record else None,
                        human_ms=reviews.human_elapsed_ms(record) if record else None,
                        final_sha256=reviews._digest(snapshot))
        _signed(stage / 'decision.json', decision)
    return decision


def verify(root, name):
    root = Path(root)
    data, snapshot, scene, brief = _verified(root, name)
    folder = _slug_path(root / 'decisions', name)
    decision = None
    if os.path.lexists(folder):
        decision = _check(_dir(folder) / 'decision.json', DECISION)
        _require(decision['run'] == data['sha256'] and decision['outcome'] in ('accepted', 'rejected'),
                 'Decision does not match run')
        if decision['review_sha256'] is not None:
            record = _human(folder / 'review.json', scene, snapshot, decision['outcome'])
            _require(record['sha256'] == decision['review_sha256'] and
                     decision['human_ms'] == reviews.human_elapsed_ms(record), 'Editor capture changed')
            snapshot = record['final']
        _require(reviews._digest(snapshot) == decision['final_sha256'], 'Reviewed scene changed')
        if decision['outcome'] == 'accepted':
            _require(_audit(snapshot, scene, brief)['passed'], 'Accepted drawing failed a fresh audit')
    return data, snapshot, decision


def publish(root, name, parent, title):
    """A verified decision allows one new copy, never replacement of a previous version."""
    root, parent = Path(root), Path(parent)
    _require(not parent.resolve().is_relative_to(root.resolve()), 'Export outside the project')
    data, snapshot, decision = verify(root, name)
    _require(decision and decision['outcome'] == 'accepted', 'Explicit acceptance is required for publication')
    # Take the last read of mutable inputs before checking their identities.
    meta = _check(root / 'project.json', PROJECT)
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / snapshot['source']['id']
        scene = _save(stage, root / 'painting', snapshot)
        _require(meta['sha256'] == data['project'] and reviews._plate(scene) == meta['plate_sha256']
                 and _credit(stage) == meta['credit_sha256'], 'Painting or attribution changed before publication')
        return documents.export_copy(stage, snapshot['source'], title, parent, world=snapshot['world'])
