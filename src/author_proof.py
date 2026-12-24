"""Private, network-free HTML proof. Only native pixels and light controls leave the project."""
import base64
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import zlib

import numpy as np

import author_projects
import authoring
import pixel_corrections
import pixel_documents


def _data(array):
    return base64.b64encode(zlib.compress(array.tobytes(), level=5)).decode('ascii')


def _motion(scene):
    """Deduplicate equal *rendered* 96-tick colour sequences, including overlaps.

    A running fingerprint avoids holding 96 entire frames. It only proposes
    a partition. Independently re-render and compare every class member on
    every frame, so neither a collision nor an omitted address can pass.
    """
    changing = np.zeros_like(scene.indices, dtype=bool)
    for layer in scene.spec['layers']:
        changing |= scene.mask(layer)
    at = np.flatnonzero(changing).astype('<u4')
    keys = np.zeros(len(at), dtype=np.uint64)
    for tick in range(scene.frames):
        keys ^= np.frombuffer(scene.rgba(tick), '<u4')[at]
        keys *= np.uint64(1099511628211)
    _, reps, ids = np.unique(keys, return_index=True, return_inverse=True)
    ids = ids.ravel().astype('<u4')
    # Bound memory before allocating, sorting and compressing a bank.
    if len(reps) > 400000:
        raise ValueError('Too many distinct colour sequences for a browser proof. Use native preview')
    bank = np.empty((scene.frames, len(reps)), dtype='<u4')
    check = scene.base.copy()
    for tick, row in enumerate(bank):
        raw = scene.rgba(tick)
        row[:] = np.frombuffer(raw, '<u4')[at[reps]]
        check[at] = row[ids]
        if check.tobytes() != raw:
            raise ValueError('Could not reconstruct native frame ' + str(tick))
    # Store similar colour sequences together, in channel order. Alpha
    # is always opaque. Consecutive pixel addresses are cheap as deltas.
    rgb = bank.view(np.uint8).reshape(scene.frames, len(reps), 4)[:, :, :3]
    order = np.lexsort(rgb.mean(axis=0).round().T)
    inverse = np.empty_like(order, dtype='<u4')
    inverse[order] = np.arange(len(order))
    channels = rgb[:, order].transpose(2, 1, 0)
    return dict(address=_data(np.diff(at, prepend=np.uint32(0))), ids=_data(inverse[ids]),
                bank=_data(channels), count=len(reps))


def _version(scene, motion, duration):
    effects = []
    branches = ('active', 'quiet') if scene.world else (None,)
    if scene.world:
        tl = scene.world.spec['timeline']
        event, = tl['events']
        for effect in scene.world.spec['effects']:
            name = effect['signal']
            if name in tl['signals']:
                node = tl['signals'][name]
                curve = dict(start=event['at_ms'], branches=event.get('branches', list(branches)),
                             idle=node['idle'], keys=node['keys'])
            else:
                curve = dict(idle=tl['axes'][name], branches=[], start=0, keys=[])
            at = scene.world._masks[effect['region']].astype('<u4')
            effects.append(dict(address=_data(np.diff(at, prepend=np.uint32(0))),
                                delta=effect['delta'], neutral=effect['neutral'], **curve))
    pins = sorted({0, duration-1, duration//2, *(scene.world.markers if scene.world else [])})
    checks = [dict(ms=ms, branch=branch, hash=sha256(scene.rgba_at(ms, branch=branch)).hexdigest())
              for ms in pins for branch in branches]
    return dict(motion=motion, effects=effects, checks=checks)


def _build(root, name):
    data, snapshot, decision = author_projects.verify(root, name)
    folder = root / 'runs' / name
    _, plate = pixel_documents.open_scene(root / 'painting')
    brief = authoring.read_brief(root / 'brief.json', [plate.width, plate.height])
    record = pixel_corrections.read(folder / 'machine.json')
    if record['sha256'] != data['machine_sha256'] or pixel_corrections._plate(plate) != record['plate_sha256']:
        raise ValueError('Run changed while exporting')
    versions = {'first': record['proposal'], 'final': record['final']}
    if decision and decision['review_sha256']:
        versions['editor'] = snapshot
    duration = brief['cue']['duration_ms'] if brief['cue'] else 4000
    motions, drawings, choices = [], [], {}
    for key, drawing in versions.items():
        scene = authoring.compile_scene(**drawing, engine=plate)
        if ((scene.frames, scene.fps) != (96, 24) or any(
                layer['kind'] not in ('cycle', 'ripple') for layer in scene.spec['layers'])):
            raise ValueError('Browser proofs need 96 frames at 24 fps with cycle or ripple layers')
        if scene.world:
            tl = scene.world.spec['timeline']
            if (set(scene.world.branches) != {'active', 'quiet'} or len(tl['events']) != 1
                    or any(v['op'] != 'curve' for v in tl['signals'].values())
                    or any(e['op'] != 'add' for e in scene.world.spec['effects'])):
                raise ValueError('Browser proofs require a single cue with additive light curves')
        if (scene.world.duration_ms if scene.world else None) != (duration if brief['cue'] else None):
            raise ValueError('The light cue duration must match the brief')
        if scene.spec not in drawings:
            drawings.append(scene.spec)
            motions.append(_motion(scene))
        choices[key] = _version(scene, drawings.index(scene.spec), duration)
    views = [[t['id'], t['box']] for t in brief['tracks']]
    markers = [[0, 'Start']]
    if brief['cue']:
        cue = brief['cue']
        views.extend([[name, cue[name]] for name in ('source', 'spill')])
        start, echo = cue['at_ms'], cue['at_ms'] + cue['lag_ms']
        markers.extend([[start, 'Cue'], [echo, 'Reflection'], [echo+cue['rise_ms'], 'Peak'],
                        [echo+cue['rise_ms']+cue['hold_ms']+cue['fade_ms'], 'Rest']])
    return dict(width=plate.width, height=plate.height, title=snapshot['source']['title'],
                duration=duration, views=views, markers=markers, plate=_data(plate.indices),
                palette=plate.palette.tolist(), motions=motions, choices=choices)


def export(root, name, output):
    """Verify a run, then atomically create an offline proof outside its project."""
    root, output = Path(root), Path(output)
    if output.suffix.lower() != '.html' or output.resolve().is_relative_to(root.resolve()):
        raise ValueError('Choose an HTML file outside the project')
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    template = Path(__file__).with_suffix('.html').read_text(encoding='utf-8')
    data = json.dumps(_build(root, name), separators=(',', ':'), allow_nan=False).replace('<', r'\u003c')
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / 'proof'
        stage.write_text(template.replace('/*DATA*/null', data), encoding='utf-8')
        stage.chmod(0o600)
        output.hardlink_to(stage)
    return output
