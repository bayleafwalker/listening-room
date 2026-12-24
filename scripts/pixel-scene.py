#!/usr/bin/env python3
"""Author and review a pixel scene offline. See docs/runbooks/pixel-scenes.md."""
import argparse
import json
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
        if args.command != 'new':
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
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    main()
