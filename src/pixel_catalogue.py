"""Read-only index of bundled paintings and personal copies from the editor.

Discovery is metadata only. The session, CLI and MCP imports stay free of GTK,
Pillow and NumPy. Only a known plate path can switch the window to a live renderer.
"""
from functools import lru_cache
import json
import logging
import os
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent / 'pixel_scenes'
SCHEMA = 'listening-room.pixel-scene/v1'
ID = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
CHANNELS = ('red', 'green', 'blue', 'red_minus_green', 'red_minus_blue')
REGION = {'area', 'exclude', 'select'}
FIELDS = {
    'cycle': {'path', 'colors', 'cycles'},
    'ripple': {'area', 'cycles', 'delta'},
    'light': {'area', 'signal', 'dim', 'strength'},
    'snow': {'color', 'count', 'cycles', 'fall', 'drift', 'size', 'opacity'},
}
EXTRAS = {'cycle': {'opacity'}, 'light': REGION, 'ripple': REGION | {'signal', 'dim'}, 'snow': REGION}


def _require(condition, what):
    if not condition:
        raise ValueError(what)


def _keys(data, required, where, optional=()):
    _require(isinstance(data, dict), where + ' must be an object')
    missing = required - data.keys()
    extra = data.keys() - required - set(optional)
    _require(not missing and not extra, f'{where} missing {sorted(missing)}, unknown {sorted(extra)}')


def _number(value, low, high, whole=False):
    return type(value) in ((int,) if whole else (int, float)) and low <= value <= high


def _pair(value):
    return isinstance(value, list) and len(value) == 2


def _rgb(value):
    return isinstance(value, list) and len(value) == 3 and all(_number(v, 0, 255, True) for v in value)


def _slug(value):
    return isinstance(value, str) and len(value) <= 64 and ID.fullmatch(value)


def _inside(p, size):
    return _pair(p) and all(_number(v, 0, limit - 1, True) for v, limit in zip(p, size))


def validate_region(layer, name, size):
    for key in ('area', 'exclude'):
        if key in layer:
            shapes = layer[key]
            _require(isinstance(shapes, list) and shapes and all(
                isinstance(p, list) and len(p) >= 3 and all(_inside(v, size) for v in p) for p in shapes),
                name + ' expected polygons inside the plate for ' + key)
    if 'select' in layer:
        _keys(layer['select'], set(), name + ' select', CHANNELS)
        for channel, limits in layer['select'].items():
            low = -255 if '_minus_' in channel else 0
            _require(_pair(limits) and all(_number(n, low, 255, True) for n in limits) and limits[0] <= limits[1],
                     name + ' invalid channel interval for ' + channel)


def _validate_layer(layer, spec):
    _require(isinstance(layer, dict) and _slug(layer.get('id')), 'expected a layer with an id')
    name, kind = layer['id'], layer.get('kind')
    _require(isinstance(kind, str) and kind in FIELDS, name + ' has unknown kind')
    _keys(layer, {'id', 'kind'} | FIELDS[kind], name, EXTRAS[kind])
    for key in ('color', 'delta', 'dim'):
        if key in layer:
            _require(_rgb(layer[key]), name + ' needs an RGB triple for ' + key)
    for key in ('opacity', 'strength'):
        if key in layer:
            _require(_number(layer[key], 0, 1), name + ' needs a fraction for ' + key)
    if 'cycles' in layer:
        _require(_number(layer['cycles'], 1, spec['frames'], True), name + ' invalid cycles')
    if 'signal' in layer or 'dim' in layer:
        _require(_slug(layer.get('signal')) and layer['signal'] in spec['signals'] and 'dim' in layer,
                 name + ' needs a declared signal and dim together')
    validate_region(layer, name, spec['size'])
    if kind == 'cycle':
        path, colors = layer['path'], layer['colors']
        _require(isinstance(path, list) and len(path) >= 2 and all(_inside(p, spec['size']) for p in path)
                 and len(set(map(tuple, path))) == len(path), name + ' needs distinct path pixels inside the plate')
        _require(isinstance(colors, list) and 2 <= len(colors) <= 256 and all(map(_rgb, colors)),
                 name + ' needs 2 to 256 cycle colors')
        _require(len(colors) * layer['cycles'] <= spec['frames'], name + ' skips cycle colors')
    if kind == 'snow':
        width, height = spec['size']
        for key, low, high in [('count', 1, 4096), ('fall', 1, 2 * height), ('drift', -width, width), ('size', 1, 4)]:
            _require(_number(layer[key], low, high, True), name + ' invalid ' + key)
        _require(8 * layer['cycles'] <= spec['frames'], name + ' needs at least eight frames per path')


def validate(spec, slug):
    _keys(spec, {'schema', 'id', 'revision', 'title', 'description', 'motion', 'accent', 'size', 'focal',
                 'fps', 'frames', 'seed', 'signals', 'layers'}, 'scene')
    _require(spec['schema'] == SCHEMA, 'unsupported pixel scene schema')
    _require(_slug(slug) and spec['id'] == slug, 'id must match the directory slug')
    for key in ('title', 'description', 'motion'):
        value = spec[key]
        _require(isinstance(value, str) and value.strip() and value.isprintable(), 'invalid ' + key)
    _require(isinstance(spec['accent'], str) and re.fullmatch('#[0-9a-fA-F]{6}', spec['accent']), 'invalid accent')
    for key, low, high in [('revision', 1, 2**31 - 1), ('fps', 1, 60), ('frames', 2, 14400), ('seed', 0, 2**32-1)]:
        _require(_number(spec[key], low, high, True), 'invalid ' + key)
    _require(_pair(spec['size']) and all(_number(v, 2, hi, True) for v, hi in zip(spec['size'], (4096, 2160))),
             'invalid plate size')
    _require(_pair(spec['focal']) and all(_number(v, 0, 1) for v in spec['focal']), 'invalid focal point')
    _require(isinstance(spec['signals'], dict), 'signals must be an object')
    for name, signal in spec['signals'].items():
        _require(_slug(name), 'invalid signal id')
        _keys(signal, {'cycles', 'keys'}, name)
        _require(_number(signal['cycles'], 1, spec['frames'] // 2, True), name + ' invalid cycles')
        keys = signal['keys']
        _require(isinstance(keys, list) and len(keys) >= 2 and all(_pair(k) and all(_number(v, 0, 1) for v in k)
                 for k in keys) and keys[0][0] == 0 and keys[-1][0] == 1 and keys[0][1] == keys[-1][1]
                 and all(a[0] < b[0] for a, b in zip(keys, keys[1:])), name + ' needs ordered, closed keys')
    _require(isinstance(spec['layers'], list) and 1 <= len(spec['layers']) <= 32, 'expected 1 to 32 layers')
    for layer in spec['layers']:
        _validate_layer(layer, spec)
    _require(len({item['id'] for item in spec['layers']}) == len(spec['layers']), 'duplicate layer id')


def _unique(items):
    result = dict(items)
    _require(len(result) == len(items), 'duplicate JSON key')
    return result


def read(directory):
    directory = Path(directory)
    manifest = directory / 'scene.json'
    _require(not directory.is_symlink() and manifest.is_file() and not manifest.is_symlink(),
             'expected a regular scene.json in a scene directory')
    plate = directory / 'plate.png'
    _require(not plate.is_symlink() and (not plate.exists() or plate.is_file()), 'expected a regular plate.png')
    with manifest.open(encoding='utf-8') as stream:
        spec = json.load(stream, object_pairs_hook=_unique)
    validate(spec, directory.name)
    return spec


def personal_root():
    home = Path(os.environ.get('XDG_DATA_HOME') or '')
    if not home.is_absolute():
        home = Path.home() / '.local' / 'share'
    return home / 'listening-hub' / 'pixel_scenes'


def _entry(directory):
    spec = read(directory)
    plate = directory / 'plate.png'
    _require(plate.is_file(), 'missing plate.png')
    path = str(plate)
    return ({'id': 'pixel-' + spec['id'], 'name': spec['title'], 'url': path, 'kind': 'local',
             'poster_path': path, 'still_url': path, 'description': spec['description'],
             'motion': spec['motion'], 'accent': spec['accent'], 'pixel_revision': spec['revision']},
            tuple(spec['focal']))


@lru_cache(maxsize=128)
def _copy_entry(directory, version):
    # A new save changes the parent directory. Do not retrace all the old
    # manifests every time another painting arrives.
    return _entry(directory)


def _index(root, personal=False):
    ids, plates = {}, {}
    for manifest in sorted(root.glob('*/scene.json')):
        directory = manifest.parent
        if personal and (not directory.name.startswith('my-') or 'pixel-' + directory.name in _catalogue()[0]):
            continue
        try:
            if personal:
                _require(not directory.is_symlink(), 'expected a regular folder')
                meta = manifest.lstat()
                plate = (directory / 'plate.png').lstat()
                entry, point = _copy_entry(directory, (meta.st_ino, meta.st_ctime_ns, plate.st_ino, plate.st_ctime_ns))
            else:
                entry, point = _entry(directory)
        except (OSError, ValueError, RecursionError) as error:
            logging.getLogger(__name__).warning('Skipping %s (%s)', manifest, error)
            continue
        ids[entry['id']] = entry
        plates[entry['url']] = point
    return ids, plates


@lru_cache(maxsize=1)
def _catalogue():
    return _index(ROOT)


@lru_cache(maxsize=1)
def _copies(root, version):
    return _index(root, personal=True)


def _personal():
    # Saves install an entire immutable directory by rename. Other processes
    # see that change on their next lookup, even with a warm catalogue.
    root = personal_root()
    try:
        version = root.lstat()
        if root.is_symlink():
            return {}, {}
        return _copies(root, (version.st_ino, version.st_mtime_ns, version.st_ctime_ns))
    except OSError:
        return {}, {}


def presets():
    bundled = _catalogue()[0]
    copies = _personal()[0]
    return [dict(entry) for group in (bundled, copies) for entry in group.values()]


def for_picture(picture):
    identity = picture.get('preset_id') if isinstance(picture, dict) else None
    if isinstance(identity, str) and identity.startswith('pixel-'):
        item = _catalogue()[0].get(identity)
        if item is None and identity.startswith('pixel-my-'):
            item = _personal()[0].get(identity)
        return dict(item) if item else None
    return None


def focal(path):
    """Only registered paths qualify. Never infer a manifest from an arbitrary image URL."""
    if not path:
        return None
    path = str(path)
    point = _catalogue()[1].get(path)
    if point is None and path.endswith('/plate.png') and '/my-' in path:
        point = _personal()[1].get(path)
    return point
