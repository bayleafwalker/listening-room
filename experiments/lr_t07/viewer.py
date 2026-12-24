"""Pack a self-contained, network-free comparison of the experiment's cycle and add programs."""
import argparse
import base64
import json
from pathlib import Path
import zlib

import trial
import pixel_scene


def compressed(data):
    return base64.b64encode(zlib.compress(data, level=8)).decode('ascii')


def inspect(folder):
    scene = pixel_scene.load(folder)
    if (scene.width, scene.height, scene.frames, scene.fps, scene.world.duration_ms) != (1720, 720, 96, 24, 16000):
        raise ValueError('incompatible viewer clock or size')
    if any(layer['kind'] != 'cycle' for layer in scene.spec['layers']):
        raise ValueError('this viewer supports the trial cycle layers only')
    event, = scene.world.spec['timeline']['events']
    if event['branches'] != ['active']:
        raise ValueError('unsupported event membership')
    effects = []
    for effect in scene.world.spec['effects']:
        if effect['op'] != 'add' or effect['neutral'] != 0:
            raise ValueError('this viewer requires additive illumination')
        at = scene.world._masks[effect['region']]
        # Use the actual compiled timeline to sample every level, including
        # any fitted fractional key. The browser only applies the transfers.
        levels = [scene.world.at((i*1000+23)//24, 'active').values[effect['signal']] for i in range(384)]
        effects.append(dict(at=at.tolist(), delta=effect['delta'], levels=levels))
    data = dict(layers=scene.spec['layers'], effects=effects)
    return compressed(json.dumps(data, separators=(',', ':')).encode()), scene


def build(root, lamps=None):
    rows = []
    for slug, order in trial.read(trial.HERE / 'blind.json').items():
        brief = trial.registration(slug)
        item = dict(slug=slug, title=brief['title'], brief=brief['brief'], choices=[])
        for method in order:
            key = slug+'-'+method
            folder = root / key
            meta = trial.read(folder / 'result.json')
            final, scene = inspect(folder / 'final' / key)
            if 'plate' not in item:
                item['plate'] = compressed(scene.indices.tobytes())
                item['palette'] = scene.palette.tolist()
            elif item['plate'] != compressed(scene.indices.tobytes()) or item['palette'] != scene.palette.tolist():
                raise ValueError('comparison requires identical indexed plates')
            first = inspect(folder / 'first' / key)[0] if meta['attempts'] else None
            extra = None
            if lamps and slug == 'varjokuu':
                extra = inspect(lamps / key)[0]
            item['choices'].append(dict(method=method, first=first, final=final, extra=extra,
                                        actions=[s['action'] for s in meta['steps'][1:] if s['kept']],
                                        outcome=meta['outcome'], pixels=meta['audit']['motion']['pixels']))
        rows.append(item)
    template = (trial.HERE / 'viewer.html').read_text(encoding='utf-8')
    return template.replace('/*RENDER_DATA*/[]', json.dumps(rows, ensure_ascii=False).replace('<', r'\u003c'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--lamps', type=Path)
    args = parser.parse_args()
    html = build(args.run, args.lamps)
    with args.output.open('x', encoding='utf-8') as stream:
        stream.write(html)
