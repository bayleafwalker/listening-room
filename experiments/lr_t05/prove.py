"""Reproduce the two native LR-T05 pack proofs in a disposable store."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile

import numpy as np
from PIL import Image

SRC = Path(__file__).resolve().parents[2] / 'src'
sys.path.insert(0, str(SRC))
import pixel_scene
import scene_artwork as art


def proof(root, name, elapsed, options, previews):
    original = SRC / 'pixel_scenes' / name
    candidate = art.build(original, root / ('my-'+name))
    store = root / ('store-'+name)
    initial = art.install(original, store)
    art.install(candidate, store)
    old = pixel_scene.load(initial)
    scene = pixel_scene.load(art.current(store))
    before = old.rgba_at(elapsed, snow=False, **options)
    after = scene.rgba_at(elapsed, snow=False, **options)
    if previews:
        Image.frombytes('RGBA', (scene.width, scene.height), after).save(previews / (name+'.png'))
    words = np.frombuffer(after, '<u4')
    changed = np.flatnonzero(words != np.frombuffer(before, '<u4'))
    if (not len(changed) or not np.isin(changed, scene.artwork.at).all()
            or not np.array_equal(words[scene.artwork.at], scene.artwork.ink)):
        raise ValueError('Occlusion failed')
    restored = pixel_scene.load(art.rollback(store))
    replay = restored.rgba_at(elapsed, snow=False, **options)
    if before != replay or old.rgba(53) != scene.rgba(53):
        raise ValueError('Rollback or v1 parity failed')
    return dict(elapsed_ms=elapsed, options=dict(options, snow=False), coverage=len(scene.artwork.at),
                changed=len(changed), plate=sha256((original/'plate.png').read_bytes()).hexdigest(),
                artwork=scene.artwork.identity.hex(), previous=sha256(before).hexdigest(),
                active=sha256(after).hexdigest(), rollback=sha256(replay).hexdigest())


if __name__ == '__main__':
    previews = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        print(json.dumps({name: proof(root, name, t, options, previews) for name, t, options in [
            ('kipinakoski', 810000, dict(branch='unattended')),
            ('talvisatama', 138000, dict(season=.1))]}, indent=2))
