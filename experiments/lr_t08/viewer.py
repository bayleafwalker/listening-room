"""Export an offline, method-blind inspection of selected LR-T08 disagreements."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src'))

import author_proof
import authoring
import pixel_corrections
import pixel_documents


def _case(root, row):
    """Keep only public labels and the native proof codec, with one shared plate."""
    data = {k: row[k] for k in ('id', 'case', 'title', 'intent', 'track', 'box', 'picks', 'truth')}
    folder = root / data['id']
    if folder.resolve().parent != root.resolve() or folder.name != data['id']:
        raise ValueError('Expected a scene ID in the demonstration folder')
    options = ('A', 'B', 'C', 'D', 'pass')
    picks = data['picks']
    if (set(picks) != {'Rules', 'Jev-style', 'Vision', 'Graph'} or data['truth'] not in options
            or any(v not in options for v in picks.values())):
        raise ValueError('Expected four method decisions and an injected answer')
    versions = {}
    for label in 'ABCD':
        _, scene = pixel_documents.open_scene(folder / label / 'painting')
        if (scene.frames, scene.fps) != (96, 24) or any(
                layer['kind'] != 'cycle' for layer in scene.spec['layers']):
            raise ValueError('Expected 96-tick palette cycles at 24 fps')
        if scene.world:
            tl = scene.world.spec['timeline']
            if (set(scene.world.branches) != {'active', 'quiet'} or len(tl['events']) != 1
                    or any(v['op'] != 'curve' for v in tl['signals'].values())
                    or any(e['op'] != 'add' for e in scene.world.spec['effects'])):
                raise ValueError('Expected a single additive light cue')
        duration = scene.world.duration_ms if scene.world else 4000
        plate = pixel_corrections._plate(scene)
        if label == 'A':
            x, y, r, b = data['box']
            if not (0 <= x <= r < scene.width and 0 <= y <= b < scene.height):
                raise ValueError('Focus outside the painting')
            data.update(width=scene.width, height=scene.height, duration=duration,
                        plate_sha256=plate, plate=author_proof._data(scene.indices),
                        palette=scene.palette.tolist())
        elif (data['plate_sha256'], data['duration']) != (plate, duration):
            raise ValueError('The four versions must share a plate and clock')
        versions[label] = author_proof._version(scene, author_proof._motion(scene), duration)
    data['versions'] = versions
    return data


def export(root, output):
    """Create a new self-contained HTML file. Never write into a painting."""
    root, output = Path(root), Path(output)
    if output.suffix.lower() != '.html' or any(
            output.resolve().is_relative_to(p.resolve()) for p in root.glob('*/*/painting')):
        raise ValueError('Choose an HTML file outside the paintings')
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    rows = authoring.read_json(root / 'demo.json')
    if not rows or len({(row['id'], row['case']) for row in rows}) != len(rows):
        raise ValueError('Expected distinct examples')
    template = Path(__file__).with_suffix('.html').read_text(encoding='utf-8')
    payload = json.dumps([_case(root, row) for row in rows],
                         separators=(',', ':'), allow_nan=False).replace('<', r'\u003c')
    html = template.replace('/*DIGEST*/', sha256(payload.encode()).hexdigest()).replace('/*DATA*/null', payload)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / 'viewer'
        stage.write_text(html, encoding='utf-8')
        stage.chmod(0o600)
        output.hardlink_to(stage)
    return output
