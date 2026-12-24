#!/usr/bin/env python3
"""Author and review a pixel scene offline. See docs/runbooks/pixel-scenes.md."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from PIL import Image

if Path(__file__).resolve().parent.name == 'scripts':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import pixel_catalogue  # noqa: E402
import pixel_scene  # noqa: E402
from pixel_documents import manifest_text, new, trace  # noqa: E402
from pixel_timeline import AXES  # noqa: E402


def world_info(world):
    return {'duration_ms': world.duration_ms, 'branches': dict(world.branches),
            'default_branch': world.default_branch, 'axes': dict(world.axes), 'markers': dict(world.markers)}


def check(scene, point):
    """Report the artist's actual palette entry and eligible layers at a chosen pixel."""
    masks = scene.masks()
    report = {'id': scene.spec['id'], 'revision': scene.spec['revision'],
              'size': [scene.width, scene.height], 'fps': scene.fps, 'frames': scene.frames,
              'pixels': {name: int(mask.sum()) for name, mask in masks.items()}}
    if scene.world is not None:
        report['world'] = world_info(scene.world)
    if point is not None:
        x, y = point
        if not (0 <= x < scene.width and 0 <= y < scene.height):
            raise ValueError('choose a pixel inside the plate')
        index = int(scene.indices[y, x])
        report['sample'] = {'xy': point, 'index': index, 'rgb': scene.palette[index].tolist(),
                            'layers': [name for name, mask in masks.items() if mask[y, x]]}
    print(json.dumps(report, indent=2, ensure_ascii=False))


def world_options(scene, args):
    """Make opting into the longer history explicit. A frame index always means the v1 loop."""
    overrides = {name: getattr(args, name) for name in ('branch', *AXES)
                 if getattr(args, name) is not None}
    duration = getattr(args, 'duration_ms', None)
    if args.time_ms is None:
        if overrides or duration is not None:
            raise ValueError('supply --time-ms to render a world history')
        return None
    if scene.world is None:
        raise ValueError('this scene has no world history')
    if args.time_ms < 0:
        raise ValueError('--time-ms must be nonnegative')
    if args.command == 'export':
        if duration is None or not 1 <= duration <= scene.world.duration_ms:
            raise ValueError(f'world export needs --duration-ms from 1 to {scene.world.duration_ms}')
        # Validate the chosen branch and axis ranges before opening an encoder.
        scene.world.at(args.time_ms, **overrides)
    return overrides


def samples(scene, args, overrides):
    """Yield frames on demand. A partial final frame covers the end of the requested interval."""
    if overrides is None:
        for frame in range(scene.frames):
            yield scene.rgba(frame, snow=not args.no_snow)
        return
    fps = scene.fps
    first = args.time_ms * fps // 1000
    for frame in range((args.duration_ms * fps + 999) // 1000):
        # Stay within 1 ms of the requested start phase. Round up only when
        # truncation would sample the previous tick (e.g. 41 ms at 24 fps).
        tick_start = ((first + frame) * 1000 + fps - 1) // fps
        elapsed = max(args.time_ms + frame * 1000 // fps, tick_start)
        yield scene.rgba_at(elapsed, snow=not args.no_snow, **overrides)


def export(scene, path, scale, frames):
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
        for pixels in frames:
            encoder.stdin.write(pixels)
    if encoder.returncode:
        raise ValueError('ffmpeg could not finish the silent export')


def corrections(args):
    import pixel_corrections
    if args.command == 'capture-correction':
        path = pixel_corrections.compare(args.directory, args.reviewed, args.parent, method=args.method,
                                         brief=args.brief, outcome=args.outcome, note=args.note)
        print(path)
    elif args.command == 'replay-correction':
        path = pixel_corrections.replay(args.directory, args.record, args.parent, step=args.step, title=args.title)
        print(path)
    elif args.command == 'verify-correction':
        record = pixel_corrections.verify(args.record, pixel_scene.load(args.directory))
        report = {key: record[key] for key in ('sha256', 'origin', 'method', 'outcome', 'elapsed_ms', 'proofs')}
        print(json.dumps(dict(report, edits=len(record['edits'])), indent=2, ensure_ascii=False))
    else:
        print(json.dumps(pixel_corrections.summary(args.records), indent=2, ensure_ascii=False))


def artwork_commands(commands):
    group = commands.add_parser('artwork', help='build or switch registered painting variants')
    actions = group.add_subparsers(dest='action', required=True)
    build = actions.add_parser('build', help='create an editable variant at a fresh destination')
    build.add_argument('source', type=Path)
    build.add_argument('destination', type=Path)
    install = actions.add_parser('install', help='validate and select a complete pack')
    install.add_argument('pack', type=Path)
    current = actions.add_parser('current', help='find the active pack')
    rollback = actions.add_parser('rollback', help='restore the previous complete pack')
    for action in (install, current, rollback):
        action.add_argument('store', type=Path)


def artwork(args):
    import scene_artwork
    if args.action == 'build':
        pack = scene_artwork.build(args.source, args.destination)
    elif args.action == 'install':
        pack = scene_artwork.install(args.pack, args.store)
    elif args.action == 'current':
        pack = scene_artwork.current(args.store)
    else:
        pack = scene_artwork.rollback(args.store)
    print(pack)


def main():
    if sys.argv[1:2] == ['room']:
        import scene_room_cli
        return scene_room_cli.main(sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)

    def command(name, help_text):
        child = commands.add_parser(name, help=help_text)
        child.add_argument('directory', type=Path, help='scene directory named after its id')
        return child

    artwork_commands(commands)
    commands.add_parser('room', help='manage a shared scene clock, grants and offline snapshots')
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
    capture = command('capture-correction', 'record two editable packs sharing one plate as an untimed review')
    capture.add_argument('reviewed', type=Path)
    capture.add_argument('parent', type=Path, help='folder to receive a fresh correction JSON')
    capture.add_argument('--method', default='manual')
    capture.add_argument('--brief', default='')
    capture.add_argument('--outcome', choices=('accepted', 'rejected'), default='accepted')
    capture.add_argument('--note', default='')
    verify = command('verify-correction', 'check the edit sequence, plate and every rendered sample')
    verify.add_argument('record', type=Path)
    replay = command('replay-correction', 'verify a correction and publish a new editable scene copy')
    replay.add_argument('record', type=Path)
    replay.add_argument('parent', type=Path, help='folder to receive the new pack')
    replay.add_argument('--step', type=int, help='0 is the first proposal, default is the final revision')
    replay.add_argument('--title')
    corpus = commands.add_parser('correction-corpus', help='verify and split a private corpus by plate and outcome')
    corpus.add_argument('output', type=Path)
    corpus.add_argument('--pair', nargs=2, action='append', required=True, metavar=('PACK', 'RECORD'), type=Path)
    corpus.add_argument('--holdout', nargs='+', action='extend', default=[], metavar='PACK', type=Path)
    summary = commands.add_parser('correction-summary', help='aggregate distinct reviews without loading a plate')
    summary.add_argument('records', nargs='+', type=Path)
    explain = command('explain', 'trace one pixel through the selected history')
    explain.add_argument('x', type=int)
    explain.add_argument('y', type=int)
    explain.add_argument('--no-snow', action='store_true')
    state = command('state', 'inspect the world at a reproducible instant as JSON')
    preview = command('preview', 'render one loop frame or world instant into a PNG')
    clock = preview.add_mutually_exclusive_group()
    clock.add_argument('--frame', type=int, default=0, help='zero-based loop frame (default 0)')
    movie = command('export', 'encode one silent loop or a bounded world interval with ffmpeg')
    movie.add_argument('--duration-ms', type=int, help='required with --time-ms, at most one world duration')
    movie.add_argument('--scale', type=int, choices=(1, 2), default=1)
    for child in (state, explain, preview, movie):
        (clock if child is preview else child).add_argument(
            '--time-ms', type=int, default=0 if child in (state, explain) else None,
            help='elapsed milliseconds on the world clock (default 0)' if child in (state, explain) else
                 'elapsed milliseconds on the world clock instead of the loop')
        child.add_argument('--branch', help='history ID from check (defaults to the authored branch)')
        for axis in AXES:
            child.add_argument('--' + axis, type=float, metavar='VALUE',
                               help=f'override the authored {axis} at --time-ms, from 0 to 1')
    for child in (preview, movie):
        child.add_argument('output', type=Path)
        child.add_argument('--no-snow', action='store_true')
    args = parser.parse_args()
    try:
        if args.command == 'artwork':
            return artwork(args)
        if args.command == 'correction-corpus':
            import pixel_corpus
            manifest = pixel_corpus.export(args.output, args.pair, args.holdout)
            print(json.dumps(dict(records=len(manifest['records']), samples=manifest['samples'])))
            return
        if args.command in ('capture-correction', 'verify-correction', 'replay-correction', 'correction-summary'):
            return corrections(args)
        if args.command == 'trace':
            spec = trace(args.directory)
            if args.check:
                if spec != pixel_catalogue.read(args.directory):
                    raise ValueError('scene.json differs from strokes.json, trace the scene again')
                return
        elif args.command != 'new':
            scene = pixel_scene.load(args.directory)
            if args.command == 'explain':
                import pixel_trace
                if args.time_ms < 0:
                    raise ValueError('--time-ms must be nonnegative')
                report = pixel_trace.explain(scene, args.x, args.y, args.time_ms, branch=args.branch,
                                             snow=not args.no_snow, **{k: getattr(args, k) for k in AXES})
                print(json.dumps(report, indent=2, ensure_ascii=False))
                return
            if args.command == 'check':
                return check(scene, args.at)
            if args.command in ('state', 'preview', 'export'):
                options = world_options(scene, args)
                if args.command == 'state':
                    snapshot = scene.world.at(args.time_ms, **options)
                    report = {'id': scene.spec['id'], **world_info(scene.world), 'state': snapshot.as_dict()}
                    print(json.dumps(report, indent=2, ensure_ascii=False))
                    return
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
                pixels = (scene.rgba(args.frame, snow=not args.no_snow) if options is None else
                          scene.rgba_at(args.time_ms, snow=not args.no_snow, **options))
                Image.frombytes('RGBA', (scene.width, scene.height), pixels).save(path)
            else:
                if path.suffix.lower() != '.mp4':
                    raise ValueError('choose a .mp4 output')
                export(scene, path, args.scale, samples(scene, args, options))
            if path.is_file():
                # Refuse a destination created by another writer during a long export.
                out.hardlink_to(path)
            else:
                path.rename(out)
    except (OSError, ValueError, OverflowError) as error:
        parser.error(str(error))


if __name__ == '__main__':
    raise SystemExit(main())
