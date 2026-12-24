"""Listening Room scene workshop. Run with --help for the offline workflow."""
import argparse
import json
from pathlib import Path
import sys

from PIL import Image

import authoring
import author_projects as projects
from pixel_catalogue import _require


def _result(data):
    report = data['report']
    return dict(name=data['name'], method=data['method'], pack=data['pack'],
                first=report['first']['passed'], passed=report['passed'],
                failures=list(dict.fromkeys(report['final']['failures']+report['audit']['failures'])),
                provider=data.get('provider'), kept=sum(a['kept'] for a in report['attempts']), **data['effort'])


def _batch(args):
    """Retry a batch without replacing a successful run or silently accepting drift."""
    result = []
    for root in args.projects:
        try:
            path = projects._slug_path(root / 'runs', args.name)
            if args.resume and path.exists():
                data, _, _ = projects.verify(root, args.name)
                _require(data['method'] == args.method and data['max_passes'] == args.passes,
                         'Saved run used different settings')
                if args.model or args.port:
                    _require((data.get('provider') or {}).get('model') == args.model,
                             'Saved run used a different provider')
                state = 'verified existing'
            else:
                proposal = root / 'response.json' if args.method == 'direct' and not args.model else None
                frames = root / 'frames' if args.method == 'reference' else None
                data = projects.build(root, args.name, method=args.method, max_passes=args.passes,
                                      proposal=proposal, reference=frames, model=args.model, port=args.port)
                state = 'created'
            result.append(dict(project=str(root), state=state, **_result(data)))
        except (ValueError, OSError, KeyError) as exc:
            result.append(dict(project=str(root), state='error', error=str(exc), passed=False))
    return dict(passed=all(r['passed'] for r in result), results=result)


def _report(folders):
    results, methods, seen = [], {}, set()
    for root in folders:
        for path in sorted(projects._dir(root / 'runs').iterdir()):
            if path.name.startswith('.stage-'):
                continue
            data, _, decision = projects.verify(root, path.name)
            if data['sha256'] in seen:
                continue
            seen.add(data['sha256'])
            outcome = decision['outcome'] if decision else 'pending'
            row = dict(project=str(root), **_result(data), decision=outcome,
                       human_ms=decision['human_ms'] if decision else None)
            results.append(row)
            totals = methods.setdefault(data['method'], dict(runs=0, accepted=0, rejected=0, pending=0,
                                        technical_passes=0, cpu_ms=0., cost_eur_micros=0, timed=0, human_ms=0))
            totals['runs'] += 1
            totals[outcome] += 1
            totals['technical_passes'] += int(row['passed'])
            totals['cpu_ms'] = round(totals['cpu_ms']+row['cpu_ms'], 3)
            if row['human_ms'] is not None:
                totals['timed'] += 1
                totals['human_ms'] += row['human_ms']
            if row['cost_eur_micros'] is None:
                totals['cost_eur_micros'] = None
            elif totals['cost_eur_micros'] is not None:
                totals['cost_eur_micros'] += row['cost_eur_micros']
    for group in methods.values():
        for key in ('cpu_ms', 'human_ms', 'cost_eur_micros'):
            if key == 'human_ms' and group['timed'] != group['runs']:
                group[key] = None
            group[key+'_per_accept'] = (round(group[key]/group['accepted'], 3) if group['accepted']
                                        and not group['pending'] and group[key] is not None else None)
    return dict(methods=methods, runs=results)


def execute(args):
    cmd = args.command
    if cmd == 'init':
        return projects.create(args.root, args.image, args.brief, title=args.title, credit=args.credit)
    if cmd == 'batch':
        return _batch(args)
    if cmd == 'report':
        return _report(args.projects)
    root, name = args.root, args.name
    if cmd == 'run':
        return _result(projects.build(root, name, method=args.method, max_passes=args.passes,
                                     proposal=args.proposal, reference=args.reference,
                                     drawing=args.drawing, cost_micros=args.cost_micros,
                                     model=args.model, port=args.port))
    if cmd == 'verify':
        data, _, decision = projects.verify(root, name)
        return dict(**_result(data), decision=decision['outcome'] if decision else 'pending')
    if cmd == 'decide':
        return projects.decide(root, name, args.outcome, note=args.note, review=args.review)
    if cmd == 'publish':
        return dict(pack=str(projects.publish(root, name, args.destination, args.title)))
    if cmd == 'proof':
        import author_proof
        return dict(proof=str(author_proof.export(root, name, args.output)))
    if cmd == 'frames':
        _, snapshot, _ = projects.verify(root, name)
        _, _, _, scene = projects._open(root)
        scene = authoring.compile_scene(**snapshot, engine=scene)
        _require((scene.frames, scene.fps) == (96, 24), 'Expected 96 frames at 24 fps')
        with projects._create(args.output) as stage:
            for i in range(96):
                frame = Image.frombytes('RGBA', (scene.width, scene.height), scene.rgba(i))
                frame.convert('RGB').save(stage / f'{i:03d}.png', compress_level=1)
        return dict(frames=str(args.output), fps=24, count=96)


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest='command', required=True)

    def command(name, help_text, *, named=True):
        p = sub.add_parser(name, help=help_text, description=help_text)
        p.add_argument('root', type=Path, help='Project folder')
        if named:
            p.add_argument('name', help='Run name')
        return p

    p = command('init', 'Register a painting and brief in a fresh project', named=False)
    p.add_argument('image', type=Path, help='Opaque still PNG, JPEG or editable scene folder')
    p.add_argument('brief', type=Path)
    p.add_argument('--title')
    p.add_argument('--credit', default='', help='One line of artwork provenance and permitted uses')
    p = command('run', 'Build and audit a fresh run without publishing')
    p.add_argument('--proposal', type=Path, help='Direct JSON response to request.json')
    p.add_argument('--reference', type=Path, help='Folder of 96 registered PNG frames at 24 fps')
    p.add_argument('--drawing', type=Path, help='Current edited pack on this plate')
    p.add_argument('--cost-micros', type=int, help='Known provider cost for this attempt in micro-euros')
    batch = sub.add_parser('batch', help='Build the same named run in several projects, isolating failures')
    batch.add_argument('name')
    batch.add_argument('projects', type=Path, nargs='+')
    batch.add_argument('--resume', action='store_true', help='Verify and reuse existing runs without reading new proposals')
    for candidate in (p, batch):
        candidate.add_argument('--model', help='Send the plate and brief to this local vision model')
        candidate.add_argument('--port', type=int, help='Explicit chat completion port on 127.0.0.1')
        candidate.add_argument('--passes', type=int, choices=range(4), default=3)
        candidate.add_argument('--method', choices=authoring.METHODS, default='layout')
    command('verify', 'Reopen, replay proofs and audit this run again')
    for cmd, help_text in [('proof', 'Write an interactive offline HTML proof'),
                           ('frames', 'Render a local 96-frame reference PNG sequence')]:
        command(cmd, help_text).add_argument('output', type=Path)
    p = command('decide', 'Record an explicit, immutable decision')
    p.add_argument('outcome', choices=('accepted', 'rejected'))
    p.add_argument('--review', type=Path, help='Native review started on the final pack')
    p.add_argument('--note', default='')
    p = command('publish', 'Recheck the accepted drawing and export a new copy')
    p.add_argument('destination', type=Path, help='Parent folder for a new personal pack')
    p.add_argument('--title', required=True)
    p = sub.add_parser('report', help='Verify and aggregate timing, outcomes and known charges')
    p.add_argument('projects', type=Path, nargs='+')
    return cli


def main():
    args = parser().parse_args()
    try:
        result = execute(args)
        print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False))
        return 0 if result.get('passed', True) else 2
    except (ValueError, OSError, KeyError) as exc:
        print(f'Authoring failed: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
