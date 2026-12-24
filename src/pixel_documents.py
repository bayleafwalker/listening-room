"""Editable pixel drawings and copy-on-save packs for the editor and CLI.

A drawing is either a normal v1 manifest or the same document with strokes in
place of individual paths. Only compiled v1 manifests enter the player.
"""
from copy import deepcopy
import errno
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import unicodedata

from PIL import Image

import pixel_catalogue
import pixel_scene
import pixel_world
import scene_artwork


def new(directory, plate, title, description):
    directory = Path(directory)
    if not Path(plate).is_file():
        raise ValueError('Choose an indexed PNG file')
    with Image.open(plate) as image:
        if image.format != 'PNG' or image.mode != 'P':
            raise ValueError('supply an indexed PNG exported from your paint editor')
        width, height = image.size
    spec = {
        'schema': pixel_catalogue.SCHEMA, 'id': directory.name, 'revision': 1,
        'title': title, 'description': description, 'motion': 'A few snowflakes drift past.',
        'accent': '#99bbdd', 'size': [width, height], 'focal': [.5, .5],
        'fps': 24, 'frames': 576, 'seed': 42, 'signals': {},
        'layers': [{'id': 'snow', 'kind': 'snow', 'color': [217, 227, 253],
                    'count': 80, 'cycles': 2, 'fall': min(height, 160), 'drift': min(width, 40),
                    'size': 1, 'opacity': .7}],
    }
    directory.mkdir()
    shutil.copyfile(plate, directory / 'plate.png')
    (directory / 'scene.json').write_text(json.dumps(spec, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    return spec, pixel_scene.load(directory)


def stroke_path(strokes, size, colors, name):
    """Rasterise vertical ribbons. The last stroke at an intersection sets the phase."""
    width, height = size
    phase = {}
    if not isinstance(strokes, list) or not strokes:
        raise ValueError(f'{name} needs at least one stroke')
    for points in strokes:
        if not isinstance(points, list) or len(points) < 2:
            raise ValueError(f'{name} needs at least two points per stroke')
        for point in points:
            if not (isinstance(point, list) and len(point) == 4 and all(type(v) is int for v in point)):
                raise ValueError(f'{name} needs integer [time, x, y, width] points')
            _, x, y, w = point
            if not (0 <= y < height and 1 <= w <= width and 0 <= x - (w-1)//2 <= width - w):
                raise ValueError(f'{name} has a stroke outside the plate')
        direction = 1 if points[-1][2] > points[0][2] else -1
        for (t0, x0, y0, w0), (t1, x1, y1, w1) in zip(points, points[1:]):
            if t1 <= t0 or (y1-y0)*direction <= 0:
                raise ValueError(f'{name} needs increasing time and strictly rising or falling y')
            for y in range(y0, y1 + direction, direction):
                u = (y-y0) / (y1-y0)
                w = math.floor(w0 + u*(w1-w0) + .5)
                left = math.floor(x0 + u*(x1-x0) - (w-1)/2 + .5)
                if left < 0 or left + w > width:
                    raise ValueError(f'{name} has a stroke outside the plate')
                step = (t0 + u*(t1-t0)) % colors
                for x in range(left, left+w):
                    phase[x, y] = step
    # A v1 cycle assigns palette entries by index modulo colour count. Rank
    # the phases into balanced groups, approximating unevenly populated steps.
    pixels = sorted(phase, key=lambda p: (phase[p], p[1], p[0]))
    slots = sorted(range(len(pixels)), key=lambda k: k % colors)
    path = [None] * len(pixels)
    for index, pixel in zip(slots, pixels):
        path[index] = list(pixel)
    return path


def manifest_text(spec):
    """Keep long lists of coordinates compact and group them by layer."""
    def compact(value):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))

    fields = [f'  "{key}": {compact(value)}' for key, value in spec.items() if key != 'layers']
    layers = ',\n'.join('    ' + compact(layer) for layer in spec['layers'])
    fields.append('  "layers": [\n' + layers + '\n  ]')
    return '{\n' + ',\n'.join(fields) + '\n}\n'


def compile_spec(source, previous_source=None, previous_spec=None):
    """Expand a read-only drawing without mutating it.

    A preview can pass the previous drawing and its successful compilation
    together. Only changed geometry needs tracing. Treat the result as an
    immutable snapshot as it shares unchanged data with those inputs.
    """
    if not isinstance(source, dict) or not isinstance(source.get('layers'), list):
        raise ValueError('expected a scene with layers')
    cached = {}
    if previous_source and previous_spec and previous_source['size'] == source.get('size'):
        cached = {old['id']: (old, compiled)
                  for old, compiled in zip(previous_source['layers'], previous_spec['layers'])
                  if 'strokes' in old}
    layers, pending = [], []
    for layer in source['layers']:
        if isinstance(layer, dict) and 'strokes' in layer:
            if layer.get('kind') != 'cycle' or 'path' in layer:
                raise ValueError('strokes replace path on cycle layers only')
            layer = dict(layer)
            pending.append((layer, layer.pop('strokes')))
            layer['path'] = [[0, 0], [1, 0]]  # validate dimensions and palettes before rasterising
        layers.append(layer)
    spec = dict(source, layers=layers)
    pixel_catalogue.validate(spec, source.get('id'))
    for layer, strokes in pending:
        name, count = layer['id'], len(layer['colors'])
        prior = cached.get(name)
        if prior and prior[0]['strokes'] == strokes and len(prior[0]['colors']) == count:
            layer['path'] = prior[1]['path']
        else:
            layer['path'] = stroke_path(strokes, spec['size'], count, name)
    # Each ribbon has at least two rows. stroke_path guarantees unique,
    # in-bounds pixels. The rest of the manifest has already been checked.
    return spec


def _drawing(directory):
    path = directory / 'strokes.json'
    if path.is_symlink() or not path.is_file():
        raise ValueError('expected a regular strokes.json')
    with path.open(encoding='utf-8') as stream:
        source = json.load(stream, object_pairs_hook=pixel_catalogue._unique)
    if not isinstance(source, dict) or source.get('id') != directory.name:
        raise ValueError('id must match the directory slug')
    return source


def trace(directory):
    """Compile the editable strokes.json to an ordinary v1 scene."""
    return compile_spec(_drawing(Path(directory)))


def open_scene(directory):
    """Open what the player sees, keeping the editable controls for every stroke."""
    directory = Path(directory)
    engine = pixel_scene.load(directory)
    if os.path.lexists(directory / 'strokes.json'):
        source = _drawing(directory)
        if compile_spec(source) != engine.spec:
            raise ValueError('scene.json differs from strokes.json, trace the scene again')
    else:
        source = deepcopy(engine.spec)
    return source, engine


def _copy_identity(parent, title):
    # Keep the display name intact even if it cannot be transliterated.
    ascii_title = unicodedata.normalize('NFKD', title).encode('ascii', 'ignore').decode()
    stem = re.sub('[^a-z0-9]+', '-', ascii_title.lower())[:48].strip('-') or 'scene'
    names = {item['name'].casefold() for item in pixel_catalogue.presets()}
    number = 1
    while True:
        slug = 'my-' + stem + (f'-{number}' if number > 1 else '')
        label = title + (f' ({number})' if number > 1 else '')
        if (label.casefold() not in names and not os.path.lexists(parent / slug)
                and not os.path.lexists(pixel_catalogue.ROOT / slug)):
            return slug, label
        number += 1


def export_copy(directory, source, title, parent, *, world=...):
    """Publish a complete new pack inside parent. Never edit an existing pack."""
    directory, parent = Path(directory), Path(parent)
    if not isinstance(title, str) or not title.strip() or not title.isprintable():
        raise ValueError('Give the copy a name on one line')
    if directory.is_symlink() or parent.is_symlink():
        raise ValueError('Choose a regular folder for the painting')
    parent = parent.absolute()
    destination = parent.resolve()
    if destination.is_relative_to(directory.resolve()) or destination.is_relative_to(pixel_catalogue.ROOT.resolve()):
        raise ValueError('Choose a folder outside the source painting and bundled scenes')
    plate, notes = directory / 'plate.png', directory / 'ARTWORK.md'
    if plate.is_symlink() or not plate.is_file():
        raise ValueError('Expected a regular plate.png')
    if notes.is_symlink() or (notes.exists() and not notes.is_file()):
        raise ValueError('Expected a regular ARTWORK.md')
    art = scene_artwork.source(directory)
    original = pixel_world.source(directory)
    if world is ...:
        world = original
    elif world is not None:
        raw = pixel_world.encode(world)
        if original is not None:
            opened = json.loads(original.decode('utf-8'), object_pairs_hook=pixel_catalogue._unique)
            if raw == pixel_world.encode(opened):
                raw = original
        world = raw
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # An unlisted temporary parent lets the normal loader check the real
    # directory slug and plate together before any reader can see this copy.
    with tempfile.TemporaryDirectory(dir=parent, prefix='.drawing-') as temp:
        while True:
            slug, label = _copy_identity(parent, title.strip())
            drawing = dict(source, id=slug, title=label, revision=1)
            spec = compile_spec(drawing)
            stage = Path(temp) / slug
            stage.mkdir(mode=0o700)
            shutil.copyfile(plate, stage / 'plate.png')
            if world is not None:
                (stage / 'world.json').write_bytes(world)
            if art is not None:
                (stage / scene_artwork.NAME).write_bytes(art)
            if notes.is_file():
                shutil.copyfile(notes, stage / 'ARTWORK.md')
            if any('strokes' in layer for layer in drawing['layers']):
                (stage / 'strokes.json').write_text(manifest_text(drawing), encoding='utf-8')
            (stage / 'scene.json').write_text(manifest_text(spec), encoding='utf-8')
            pixel_scene.load(stage)
            target = parent / slug
            try:
                if not os.path.lexists(target):
                    stage.rename(target)
                    return target
            except OSError as error:
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
            # A second editor saved the same title while we were compiling.
            shutil.rmtree(stage)


def save_copy(directory, source, title, *, world=...):
    """Save a new selectable painting in this listener's own catalogue."""
    return export_copy(directory, source, title, pixel_catalogue.personal_root(), world=world)
