#!/usr/bin/env python3
"""Author and review a pixel scene offline. See docs/runbooks/pixel-scenes.md."""
import argparse
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import pixel_catalogue  # noqa: E402
import pixel_scene  # noqa: E402


def new(directory, plate, title, description):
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
    pixel_scene.load(directory)


def check(scene, point):
    """Report the artist's actual palette entry and eligible layers at a chosen pixel."""
    masks = scene.masks()
    report = {'id': scene.spec['id'], 'revision': scene.spec['revision'],
              'size': [scene.width, scene.height], 'fps': scene.fps, 'frames': scene.frames,
              'pixels': {name: int(mask.sum()) for name, mask in masks.items()}}
    if point is not None:
        x, y = point
        if not (0 <= x < scene.width and 0 <= y < scene.height):
            raise ValueError('choose a pixel inside the plate')
        index = int(scene.indices[y, x])
        report['sample'] = {'xy': point, 'index': index, 'rgb': scene.palette[index].tolist(),
                            'layers': [name for name, mask in masks.items() if mask[y, x]]}
    print(json.dumps(report, indent=2))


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


def trace(directory):
    """Compile the editable strokes.json to an ordinary v1 scene."""
    with (directory / 'strokes.json').open(encoding='utf-8') as stream:
        spec = json.load(stream, object_pairs_hook=pixel_catalogue._unique)
    pending = []
    if isinstance(spec, dict) and isinstance(spec.get('layers'), list):
        for layer in spec['layers']:
            if isinstance(layer, dict) and 'strokes' in layer:
                if layer.get('kind') != 'cycle' or 'path' in layer:
                    raise ValueError('strokes replace path on cycle layers only')
                pending.append((layer, layer.pop('strokes')))
                layer['path'] = [[0, 0], [1, 0]]  # validate dimensions and palettes before rasterising
    pixel_catalogue.validate(spec, directory.name)
    for layer, strokes in pending:
        layer['path'] = stroke_path(strokes, spec['size'], len(layer['colors']), layer['id'])
    pixel_catalogue.validate(spec, directory.name)
    return spec


def manifest_text(spec):
    """Keep long lists of coordinates compact and group them by layer."""
    def compact(value):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'))

    fields = [f'  "{key}": {compact(value)}' for key, value in spec.items() if key != 'layers']
    layers = ',\n'.join('    ' + compact(layer) for layer in spec['layers'])
    fields.append('  "layers": [\n' + layers + '\n  ]')
    return '{\n' + ',\n'.join(fields) + '\n}\n'


def export(scene, path, scale, snow):
    width, height = scene.width * scale, scene.height * scale
    if width % 2 or height % 2:
        raise ValueError('the H.264 export needs even dimensions, use --scale 2')
    command = [
        'ffmpeg', '-v', 'error', '-nostdin', '-n', '-f', 'rawvideo', '-pix_fmt', 'rgba',
        '-s', f'{scene.width}x{scene.height}', '-framerate', str(scene.fps), '-i', '-',
        '-an', '-vf', f'scale={width}:{height}:flags=neighbor:out_color_matrix=bt709',
        '-pix_fmt', 'yuv420p', '-colorspace', 'bt709', '-color_primaries', 'bt709', '-color_trc', 'bt709',
        '-c:v', 'libx264', '-crf', '15', '-preset', 'veryfast', '-tune', 'animation',
        '-movflags', '+faststart', str(path.resolve()),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
        for frame in range(scene.frames):
            encoder.stdin.write(scene.rgba(frame, snow=snow))
    if encoder.returncode:
        raise ValueError('ffmpeg could not finish the silent loop')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)

    def command(name, help_text):
        child = commands.add_parser(name, help=help_text)
        child.add_argument('directory', type=Path, help='scene directory named after its id')
        return child

    starter = command('new', 'copy an indexed PNG into a new scene with an editable snow layer')
    starter.add_argument('plate', type=Path)
    starter.add_argument('--title', required=True)
    starter.add_argument('--description', required=True)
    tracer = command('trace', 'compile strokes.json to a new v1 scene manifest')
    target = tracer.add_mutually_exclusive_group(required=True)
    target.add_argument('output', type=Path, nargs='?', help='new .json file')
    target.add_argument('--check', action='store_true', help='check scene.json against strokes.json')
    inspect = command('check', 'validate the scene and count mask pixels')
    inspect.add_argument('--at', type=int, nargs=2, metavar=('X', 'Y'))
    command('masks', 'write one binary PNG per mask').add_argument('output', type=Path)
    preview = command('preview', 'render one frame into a PNG')
    preview.add_argument('--frame', type=int, default=0)
    movie = command('export', 'encode one silent loop with ffmpeg')
    movie.add_argument('--scale', type=int, choices=(1, 2), default=1)
    for child in (preview, movie):
        child.add_argument('output', type=Path)
        child.add_argument('--no-snow', action='store_true')
    args = parser.parse_args()
    try:
        if args.command == 'trace':
            spec = trace(args.directory)
            if args.check:
                if spec != pixel_catalogue.read(args.directory):
                    raise ValueError('scene.json differs from strokes.json, trace the scene again')
                return
        elif args.command != 'new':
            scene = pixel_scene.load(args.directory)
            if args.command == 'check':
                return check(scene, args.at)
        out = args.directory if args.command == 'new' else args.output
        if out.exists() or out.is_symlink():
            raise ValueError(f'output exists, choose another path: {out}')
        # Stage the entire scene or proof beside its destination. Keep the slug for validation.
        with tempfile.TemporaryDirectory(dir=out.parent) as temp:
            path = Path(temp) / out.name
            if args.command == 'new':
                new(path, args.plate, args.title, args.description)
            elif args.command == 'trace':
                if path.suffix.lower() != '.json':
                    raise ValueError('choose a .json output')
                path.write_text(manifest_text(spec), encoding='utf-8')
            elif args.command == 'masks':
                path.mkdir()
                for n, (name, mask) in enumerate(scene.masks().items(), 1):
                    target = path / f'{n:02d}-{name}.png'
                    Image.fromarray(mask).save(target)
                    print(target.name)
            elif args.command == 'preview':
                if path.suffix.lower() != '.png' or not 0 <= args.frame < scene.frames:
                    raise ValueError(f'choose a .png output and a frame from 0 to {scene.frames - 1}')
                pixels = scene.rgba(args.frame, snow=not args.no_snow)
                Image.frombytes('RGBA', (scene.width, scene.height), pixels).save(path)
            else:
                if path.suffix.lower() != '.mp4':
                    raise ValueError('choose a .mp4 output')
                export(scene, path, args.scale, not args.no_snow)
            path.rename(out)
    except (OSError, ValueError, OverflowError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
