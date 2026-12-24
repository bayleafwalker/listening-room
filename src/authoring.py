"""Portable authoring brief, provider handoff and review pipeline.

Native scene packs carry no dependency on this module. Inputs to the model
boundary are data only. The caller decides where a draft or review is saved.
"""
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from time import perf_counter_ns, process_time_ns

from PIL import Image, ImageOps

from pixel_catalogue import _keys, _number, _require, _rgb, _slug, _unique
import pixel_corrections as corrections
import pixel_documents as documents

SCHEMA = 'listening-room.author/v1'
REQUEST = 'listening-room.author-request/v1'
PROPOSAL = 'listening-room.author-proposal/v1'
COLORS = {'rain': [182, 223, 246], 'bubbles': [166, 242, 255], 'flow': [167, 224, 240],
          'embers': [255, 164, 64], 'chase-right': [97, 227, 255], 'chase-left': [97, 227, 255],
          'ripple': [23, 36, 48]}
KINDS = tuple(COLORS)
METHODS = ('layout', 'direct', 'reference', 'current')
CUE = dict(delta=[78, 42, 14], at_ms=4000, lag_ms=500, rise_ms=1000, hold_ms=4000,
           fade_ms=2000, duration_ms=16000)


def read_json(path, limit=256*1024):
    path = Path(path)
    _require(path.is_file() and not path.is_symlink(), 'Choose a regular file for ' + path.name)
    with path.open('rb') as stream:
        raw = stream.read(limit+1)
    _require(len(raw) <= limit, f'{path.name} exceeds {limit} bytes')
    try:
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique)
        # Reject NaN, infinity and unpaired surrogate escapes even in optional fields.
        corrections._encode(data)
    except (RecursionError, ValueError) as exc:
        raise ValueError(f'Invalid JSON in {path.name}: {exc}') from exc
    return data


def write_json(path, data):
    """Atomic no-clobber on the destination filesystem."""
    path = Path(path)
    raw = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        stage = Path(temp) / 'record'
        stage.write_bytes(raw)
        stage.chmod(0o600)
        path.hardlink_to(stage)
    return path


def _box(value, size, kind=None):
    _require(isinstance(value, list) and len(value) == 4 and
             all(_number(v, 0, dim-1, True) for v, dim in zip(value, size*2)),
             'Draw the rectangle entirely inside the painting')
    w, h = value[2]-value[0]+1, value[3]-value[1]+1
    minimum = (1, 1)
    if kind in KINDS:
        minimum = (32, 8) if kind.startswith('chase') else (8, 8 if kind == 'ripple' else 16)
    _require(w >= minimum[0] and h >= minimum[1],
             f'Expected a rectangle at least {minimum[0]} × {minimum[1]} pixels')
    return w, h


def validate(brief, size):
    _keys(brief, {'schema', 'size', 'intent', 'tracks'}, 'brief', {'protect', 'cue'})
    _require(brief['schema'] == SCHEMA, 'Unsupported authoring brief')
    dims = brief['size']
    _require(isinstance(dims, list) and len(dims) == 2 and
             all(_number(v, 2, limit, True) for v, limit in zip(dims, (4096, 2160))) and
             dims == list(size), 'The brief must fit this painting exactly')
    corrections._text(brief['intent'], 'Intent', 1000, True)
    tracks = brief['tracks']
    _require(isinstance(tracks, list) and 1 <= len(tracks) <= 8, 'Draw one to eight motion tracks')
    result = dict(schema=SCHEMA, size=dims[:], intent=brief['intent'], tracks=[],
                  protect=deepcopy(brief.get('protect', [])), cue=None)
    _require(isinstance(result['protect'], list) and len(result['protect']) <= 16,
             'Use up to sixteen protected rectangles')
    for rect in result['protect']:
        _box(rect, dims)
    seen = set()
    for raw in tracks:
        _keys(raw, {'id', 'kind', 'box'}, 'track', {'cycles', 'count', 'color', 'opacity'})
        kind, name = raw['kind'], raw['id']
        _require(kind in KINDS, 'Unknown motion material')
        _require(_slug(name) and name[0].isalpha() and len(name) <= 32 and name not in seen,
                 'Track IDs must be unique lowercase slugs starting with a letter, up to 32 characters')
        seen.add(name)
        width, _ = _box(raw['box'], dims, kind)
        track = deepcopy(dict({'count': 16, 'cycles': 4, 'opacity': .65, 'color': COLORS[kind]}, **raw))
        _require(_rgb(track['color']) and _number(track['count'], 3, 64, True) and
                 _number(track['cycles'], 1, 8, True) and _number(track['opacity'], .05, 1),
                 name + ' needs RGB colour, 3–64 elements, 1–8 cycles and 5–100% opacity')
        if kind.startswith('chase'):
            track['count'] = min(track['count'], width//6)
        result['tracks'].append(track)
    if brief.get('cue') is not None:
        _keys(brief['cue'], {'source', 'spill'}, 'cue', CUE)
        cue = deepcopy(dict(CUE, **brief['cue']))
        source, spill = cue['source'], cue['spill']
        _box(source, dims)
        _box(spill, dims)
        _require(any(a[i+2] < b[i] for i in (0, 1) for a, b in ((source, spill), (spill, source))),
                 'Draw separate rectangles for the emitter and its reflection')
        _require(_rgb(cue['delta']) and any(cue['delta']), 'Choose a nonzero RGB light gain')
        minimum = dict(at_ms=500, lag_ms=100, rise_ms=250, hold_ms=250, fade_ms=250)
        for key, low in {**minimum, 'duration_ms': 1}.items():
            _require(_number(cue[key], low, 3600000, True), f'{key} needs {low}–3600000 milliseconds')
        _require(sum(cue[k] for k in minimum) + 500 <= cue['duration_ms'],
                 'Leave at least 500 ms after the reflection fades')
        result['cue'] = cue
    return result


def read_brief(path, size):
    return validate(read_json(path), size)


def save_brief(path, brief):
    return write_json(path, validate(brief, brief.get('size', [])))


def new(directory, plate, title, description):
    """Register a single still without resizing, cropping or preserving private metadata."""
    directory, plate = Path(directory), Path(plate)
    _require(not os.path.lexists(directory) and _slug(directory.name), 'Choose a new scene folder')
    _require(plate.is_file() and not plate.is_symlink(), 'Choose a regular PNG or JPEG')
    with tempfile.TemporaryDirectory(dir=directory.parent) as tmp:
        tmp = Path(tmp)
        with Image.open(plate, formats=['PNG', 'JPEG']) as im:
            _require(not getattr(im, 'is_animated', False) and im.width*im.height <= 4096*2160,
                     'Choose one still up to 4096 × 2160')
            image = ImageOps.exif_transpose(im)
            _require(2 <= image.width <= 4096 and 2 <= image.height <= 2160,
                     'Painting dimensions must be 2 × 2 through 4096 × 2160')
            if 'transparency' in image.info or 'A' in image.getbands():
                _require(image.convert('RGBA').getchannel('A').getextrema() == (255, 255),
                         'Flatten the painting onto an opaque background first')
            if image.mode != 'P':
                image = image.convert('RGB').quantize(colors=256, method=Image.Quantize.MEDIANCUT)
            image.info.clear()
            indexed = tmp / 'registered.png'
            image.save(indexed, format='PNG')
        stage = tmp / directory.name
        result = documents.new(stage, indexed, title, description)
        _require(not os.path.lexists(directory), 'Scene folder already exists')
        stage.rename(directory)
        return result


def compile_scene(source, world, engine):
    return corrections._compile(dict(source=source, world=world), engine)


def _identity(engine, brief):
    return dict(plate_sha256=corrections._plate(engine),
                brief_sha256=sha256(json.dumps(brief, sort_keys=True, ensure_ascii=False,
                                               separators=(',', ':')).encode()).hexdigest())


def model_request(engine, brief):
    brief = validate(brief, [engine.width, engine.height])
    return dict(schema=REQUEST, brief=brief, instructions=[
        'Use the accompanying indexed plate. Return only the response JSON object.',
        'Include each track once, in order. For an automatic track use id, mode="recipe" and '
        'optionally box, count, cycles, opacity and color. Bounds are inclusive. Respect protect.',
        'For a hand-drawn cycle use id, mode="strokes", colors, cycles, opacity and strokes. '
        'Each stroke is a list of [phase,x,y,width] with increasing integer phase and strictly '
        'rising or falling y. One palette step per phase. Or use mode="path" and path of distinct '
        '[x,y] pairs in phase order. 2–32 RGB colours. cycles × palette length <= 96.',
        'For ripples use recipe. The editor owns the light cue, history and protected areas. '
        'No paths to files, commands, comments or markup.'],
        response=dict(schema=PROPOSAL, **_identity(engine, brief),
                      tracks=[dict(id=t['id'], mode='recipe') for t in brief['tracks']]))


def request(path, engine, brief):
    return write_json(path, model_request(engine, brief))


def _drawing(track, item):
    mode, name = item['mode'], item['id']
    _require(mode in ('path', 'strokes') and track['kind'] != 'ripple',
             name + ' needs recipe, path or strokes')
    _keys(item, {'id', 'mode', 'colors', 'cycles', 'opacity', mode}, name)
    colors, points = item['colors'], item[mode]
    _require(isinstance(colors, list) and 2 <= len(colors) <= 32 and all(map(_rgb, colors)) and
             _number(item['cycles'], 1, 96//len(colors), True) and _number(item['opacity'], .05, 1),
             name + ' needs a legal palette, cycle count and opacity')
    _require(isinstance(points, list) and 1 <= len(points) <= (256 if mode == 'strokes' else 16000),
             name + ' exceeds the drawing budget or lacks points')
    if mode == 'strokes':
        # Limit the expanded area before the native rasteriser allocates a path.
        budget = 0
        for line in points:
            _require(isinstance(line, list) and 2 <= len(line) <= 128 and
                     all(isinstance(p, list) and len(p) == 4 and
                         all(_number(v, -100000, 100000, True) for v in p) and p[3] > 0 for p in line),
                     name + ' needs integer [phase, x, y, width] strokes')
            budget += sum((abs(a[2]-b[2])+1)*max(a[3], b[3]) for a, b in zip(line, line[1:]))
        _require(budget <= 16000, name + ' exceeds 16000 expanded addresses')
    return dict(kind='cycle', **{k: v for k, v in item.items() if k != 'mode'})


def _direct(source, engine, brief, proposal):
    """Let a model specify material recipes or an actual sparse drawing.

    Protected areas, target motion and audit thresholds are never taken from
    the response. A proposal is judged against the author's original brief.
    """
    import author_score
    _keys(proposal, {'schema', 'plate_sha256', 'brief_sha256', 'tracks'}, 'proposal')
    _require(proposal['schema'] == PROPOSAL and all(proposal[k] == value for k, value in
             _identity(engine, brief).items()), 'Proposal belongs to a different painting or brief')
    items = proposal['tracks']
    _require(isinstance(items, list) and len(items) == len(brief['tracks']),
             'Propose one layer for every motion track')
    plan = deepcopy(brief)
    drawn, recipes = {}, []
    for track, item in zip(plan['tracks'], items):
        _require(isinstance(item, dict) and item.get('id') == track['id'] and 'mode' in item,
                 'Keep the registered track order and IDs')
        if item['mode'] == 'recipe':
            _keys(item, {'id', 'mode'}, track['id'], {'box', 'count', 'cycles', 'opacity', 'color'})
            track.update({k: v for k, v in item.items() if k != 'mode'})
            recipes.append(track)
        else:
            drawn[track['id']] = _drawing(track, item)
    if recipes:
        plan = validate(dict(plan, tracks=recipes), source['size'])
        candidate, world, info = author_score.propose(source, engine, plan)
        drawn.update({layer['id']: layer for layer in candidate['layers']})
    else:
        candidate = dict(source, fps=24, frames=96, motion=brief['intent'], signals={})
        world, info = author_score.world(brief, engine), {}
    ordered = [drawn[t['id']] for t in brief['tracks']]
    return dict(candidate, layers=ordered), world, dict(generated=info, modes=[t['mode'] for t in items])


@dataclass(frozen=True)
class Result:
    brief: dict
    first: tuple
    final: tuple
    revisions: list
    report: dict
    diagnostics: dict
    method: str
    proposal: dict | None
    max_passes: int
    effort: dict


def run(source, world, engine, brief, *, method='layout', reference=None, proposal=None, max_passes=3):
    """No publication, playback, network, UI or mutation of the open document."""
    import author_score
    import author_critic
    brief = validate(brief, [engine.width, engine.height])
    _require(method in METHODS and _number(max_passes, 0, 3, True), 'Choose a method and 0–3 repair passes')
    _require((method == 'reference') == (reference is not None), 'Only reference fitting takes a frames folder')
    _require((method == 'direct') == (proposal is not None), 'Only direct generation takes a proposal')
    start, cpu = perf_counter_ns(), process_time_ns()
    if method == 'direct':
        if not isinstance(proposal, dict):
            proposal = read_json(proposal, 2*1024*1024)
        source, world, info = _direct(source, engine, brief, proposal)
    elif method == 'current':
        info = {}
    else:
        source, world, info = author_score.propose(source, engine, brief, reference=reference)
    first = (source, world)
    scene = compile_scene(source, world, engine)
    revisions, report = author_critic.improve(source, world, scene, brief, max_passes=max_passes)
    final = revisions[-1][:2] if revisions else first
    effort = dict(cpu_ms=round((process_time_ns()-cpu)/1e6, 3),
                  wall_ms=round((perf_counter_ns()-start)/1e6, 3))
    return Result(brief, first, final, revisions, report, info, method, proposal, max_passes, effort)


def insert_tracks(source, world, result, engine):
    """Composite reviewed tracks beneath trailing snow, retaining the existing history.

    The technical verdict covers the inserted score in isolation. Interactions
    with existing foreground layers and environmental lighting need preview.
    """
    _require(result.report['passed'] and result.method != 'current' and not result.brief['cue'],
             'Only a passing, new motion score without linked lights can be inserted')
    _require(source['fps'] == 24 and source['frames'] % 96 == 0,
             'Insert tracks into a 24 fps scene with a whole number of four-second loops')
    incoming, _ = result.final
    layers = source['layers']
    used = {layer['id'] for layer in layers}
    _require(len(layers)+len(incoming['layers']) <= 32, 'The combined scene exceeds 32 layers')
    added = []
    for layer in incoming['layers']:
        _require(layer['id'] not in used, 'Rename the new track. This ID exists: ' + layer['id'])
        added.append(dict(layer, cycles=layer['cycles']*(source['frames']//96)))
    split = len(layers)
    while split and layers[split-1]['kind'] == 'snow':
        split -= 1
    merged = dict(source, layers=layers[:split]+added+layers[split:])
    compile_scene(merged, world, engine)
    return merged, world
