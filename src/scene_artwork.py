"""Registered LR-T05 pixel art, painted after world effects and below foreground snow.

The two original indexed drawings are defined on fixed source grids. A pack
carries the exact indices and palette, including holes (ink zero). Registration
is checked against the approved drawings, never against a hash supplied by
the candidate itself.
"""
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import tempfile
from uuid import uuid4

import numpy as np

from pixel_catalogue import _require, _slug, _unique

NAME = 'artwork.json'
FILES = ('plate.png', 'scene.json', 'strokes.json', 'world.json', 'ARTWORK.md', NAME)
GRIDS = {
    '4992a488fe5ee0b3cefb60ebd41a7a0029d6f4f2cfaaed4d33c8b351f98508ee': 'cold-hearth',
    'bd2172cf13791c889e9d98c3264d9204dd15db0c10c95960760bef2d502f0051': 'shore-ice',
}


def _hearth():
    """Distant trees and rippled water, then bank, ashes, crossed logs and rim."""
    y, x = np.mgrid[252:600, 1172:1375]
    palette = ('000000 040e18 091b27 0c2938 103446 15445a 213951 315573 '
               '13141b 28222a 36313b 51454a 696069 917f74 293846 455668')
    rng = np.random.default_rng(591)
    grain = rng.integers(0, 100, x.shape)
    # Backing covers every illuminated stroke. Parts of it are only
    # exposed through the original warm silhouette (see Artwork).
    visible = ((x >= 1198) & (x <= 1360) & (y <= 540))
    visible |= (x-1276)**2*30**2 + (y-561)**2*99**2 <= (99*30)**2
    visible |= (y >= 520) & (y <= 586)
    ink = np.where(grain < 60, 2, 3)
    for trunk, top in [(1220, 330), (1257, 296), (1301, 268), (1330, 312), (1355, 245)]:
        age = y-top
        distance = abs(x-trunk)
        branch = (age % 13 + age//14)*2
        needles = (age > 0) & (distance < branch + grain % 6)
        ink[needles] = np.where(grain[needles] < 16, 3, 1)
        ink[(age > 0) & (distance < 2)] = 1
    water = y >= 421
    streak = rng.integers(0, 40, (y.shape[0]//2, 36))[(y-252)//2, (x-1172)//6]
    ink[water] = np.select([streak < 1, streak < 3, streak < 21], [7, 5, 3], 2)[water]
    bank = y > 529 - (x-1200)//7 + streak//7
    ink[bank] = np.where(grain[bank] < 32, 10, 8)
    # Broken ash facets and charred bark follow the old fire-ring perspective.
    ash = (x-1278)**2 + (y-562)**2*12 < 84**2
    ink[ash] = (9 + ((x[ash]//4+y[ash]//3*11) % 4) + (grain[ash] < 12))
    for a, b, slope, start in [(1211, 1342, 2, 550), (1205, 1316, -3, 579), (1258, 1358, 3, 539)]:
        depth = y-start-(x-a)*slope//10
        wood = (x >= a) & (x <= b) & (abs(depth) <= 6)
        shade = np.select([depth < -4, depth > 3, (depth+x//17) % 5 == 0], [12, 8, 11], 9)
        ink[wood] = shade[wood]
        ink[wood & ((x-a) % 21 <= 1)] = 8
    for cx, cy, radius in [(1199, 565, 17), (1215, 578, 16), (1247, 586, 19),
                           (1282, 589, 18), (1316, 587, 17), (1347, 580, 16), (1363, 565, 13)]:
        stone = (x-cx)**2 + 2*(y-cy)**2 < radius**2
        ink[stone] = np.select([y < cy-7+grain % 6, grain < 24, y > cy+1],
                               [15, 10, 8], 14)[stone]
    return (1172, 252), palette, np.where(visible, ink, 0).astype(np.uint8)


def _ice():
    """Two stepped shelves and detached floes, leaving an open lead for the wake."""
    y, x = np.mgrid[502:709, 225:1101]
    palette = '000000 202858 354278 46578e 6174ab 8191c4 a6b2dc d1d0e7'
    ink = np.zeros_like(y, dtype=np.uint8)
    grain = (x*193+y*97+x*y*5) % 101
    for cx, cy, rx, ry in [(464, 560, 263, 23), (678, 674, 293, 24),
                           (804, 584, 48, 9), (1025, 643, 62, 12), (743, 612, 29, 6)]:
        dx = abs(x-cx)
        dy = y-cy
        step = ((x//19)*31) % 7 - 3
        edge = ry - dx*dx*ry//(rx*rx)
        edge += (x//43*29) % 9 - 4
        depth = edge - abs(dy-step)
        shelf = (dx < rx) & (depth >= 0)
        if cy == 560:
            shelf &= (x > 279 + abs(y-552)*4) & (y < 557 + (x-333)//9)
        elif cy == 674:
            shelf &= x > 452 + 4*(y-650)
        striation = (x//13+11*y) % 13
        shade = np.select([depth < 3, depth < 5, striation < 2, grain < 13],
                          [np.where(dy > 0, 1, 6), 7, 5, 3], 4)
        ink[shelf] = shade[shelf]
        crack = abs(dy + (x-cx)//7 - (x//23 % 4)*2) <= 1
        ink[shelf & crack & (depth > 4)] = 2
    # Keep the reeds, foreground rocks and the north edge of the snowbank.
    ink[((x < 390) & (y >= 557)) | ((x <= 505) & (y >= 624)) |
        ((x < 590) & (y > 664))] = 0
    return (225, 502), palette, ink


@lru_cache(maxsize=2)
def _approved(digest):
    _require(digest in GRIDS, 'Unregistered or shifted plate')
    name = GRIDS[digest]
    origin, palette, indices = _hearth() if name == 'cold-hearth' else _ice()
    descriptor = dict(schema='listening-room.artwork/v1', plate_sha256=digest, name=name,
                      origin=list(origin), size=list(indices.shape[::-1]), palette=palette.split(),
                      rows=[row.tobytes().hex() for row in indices])
    return json.dumps(descriptor, separators=(',', ':')).encode() + b'\n'


def source(directory):
    path = directory / NAME
    _require(not path.is_symlink(), 'Linked artwork')
    if not path.exists():
        return None
    _require(path.is_file() and path.stat().st_size <= 512*1024, 'Expected bounded artwork')
    with path.open('rb') as f:
        return f.read(512*1024+1)


def _registration(directory):
    return _approved(sha256((directory / 'plate.png').read_bytes()).hexdigest())


class Artwork:
    def __init__(self, raw, scene, *, check_world=True):
        self.raw = raw
        self.identity = sha256(raw).digest()
        data = json.loads(raw)
        self.name = data['name']
        self.signal = 'cold' if self.name == 'cold-hearth' else 'season'
        if check_world:
            self.validate(scene.world)
        x, y = data['origin']
        pixels = np.array([list(bytes.fromhex(row)) for row in data['rows']])
        if self.name == 'cold-hearth':
            # Expose new water and forest only where the fire was drawn.
            # The physical stone ring in front holds out the original bank.
            h, w = pixels.shape
            sy, sx = np.mgrid[y:y+h, x:x+w]
            rgb = scene.palette[scene.indices[y:y+h, x:x+w]]
            reveal = ((rgb[:, :, 0]-rgb[:, :, 2] > 18) & ((sx < 1351) | (sy < 425))
                      & ((sx > 1198) | (sy < 520)))
            # Irregular shoreline and tapered treetops break the old silhouette
            # even where a dark flame fold had no warm pixels on the plate.
            edge = (sy//3*11 + sy*17) % 13
            reveal |= ((sy > 326) & (sy < 426) & (abs(sx-1297) < (sy-315)//2+edge))
            reveal |= ((sy >= 418) & (sy <= 534) & (sx > 1210 + (527-sy)//4-edge)
                       & (sx < 1346-edge//2))
            reveal |= ((sx-1276)**2*29**2 + (sy-561)**2*96**2 <= (96*29)**2)
            for layer in scene.spec['layers']:
                if layer['id'] in {'coals', 'flame-bed', 'hot-core', 'flame-folds', 'tongues',
                                   'spent-embers', 'cinders', 'rising-embers', 'stray-sparks'}:
                    mask = scene.mask(layer)
                    cut = mask[y:y+h, x:x+w]
                    _require(mask.sum() == cut.sum() and pixels[cut].all(),
                             'Registered backing does not cover every fire stroke')
                    reveal |= cut
            pixels[~reveal] = 0
        yy, xx = np.nonzero(pixels)
        self.at = (yy+y)*scene.width + xx+x
        rgba = b''.join(bytes.fromhex(c+'ff') for c in data['palette'])
        self.ink = np.frombuffer(rgba, '<u4')[pixels[yy, xx]]

    def rebind(self, scene):
        # A moved fire stroke needs a fresh coverage check before preview.
        if self.name == 'cold-hearth':
            return Artwork(self.raw, scene, check_world=False)
        return self

    def validate(self, world):
        _require(world is not None and self.signal in world.at(0).values,
                 'Registered artwork needs its world control')

    def paint(self, out, state, trace):
        active = state.values['cold'] >= .88 if self.signal == 'cold' else state.values['season'] <= .2
        if active:
            out[self.at] = self.ink
        if trace is not None and trace.address in self.at:
            trace.signal(self.signal)
            word = int(out[trace.address])
            trace.record([word & 255, word >> 8 & 255, word >> 16 & 255], kind='artwork',
                         key=self.name, op='occlude', signal=self.signal,
                         status='active' if active else 'inactive')


def read(directory, scene):
    raw = source(directory)
    if raw is not None:
        _require(raw == _registration(directory), 'Artwork registration or coverage mismatch')
        return Artwork(raw, scene)


def _copy(pack, stage):
    for name in FILES:
        item = pack / name
        _require(not item.is_symlink(), 'Linked pack file')
        if item.exists():
            _require(item.is_file(), 'Expected regular pack files')
            shutil.copyfile(item, stage / name)


def build(source, destination):
    """Write a new opt-in copy, keeping the old artwork and editable score intact."""
    import pixel_documents
    source, destination = Path(source), Path(destination)
    _require(_slug(destination.name) and not os.path.lexists(destination)
             and not destination.resolve().is_relative_to(source.resolve()), 'Choose a new sibling slug')
    pixel_documents.open_scene(source)
    raw = _registration(source)
    destination.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        stage = Path(temp) / destination.name
        stage.mkdir()
        _copy(source, stage)
        for name in ('scene.json', 'strokes.json'):
            path = stage / name
            if path.exists():
                spec = json.loads(path.read_bytes(), object_pairs_hook=_unique)
                spec.update(id=destination.name, title=spec['title']+' · '+json.loads(raw)['name'])
                path.write_text(pixel_documents.manifest_text(spec), encoding='utf-8')
        (stage / NAME).write_bytes(raw)
        with (stage / 'ARTWORK.md').open('a', encoding='utf-8') as notes:
            notes.write('\nLR-T05 · Original registered indexed artwork v1, CC0-1.0. '
                        'Generated by scene_artwork.py on the original plate grid.\n')
        pixel_documents.open_scene(stage)
        stage.rename(destination)
    return destination


def _resolve(store, entry):
    import pixel_documents
    version, slug, hashes = entry
    _require(_slug(version) and _slug(slug) and not (store/version).is_symlink(), 'Invalid pack reference')
    pack = store / version / slug
    _require(not pack.is_symlink() and pack.is_dir(), 'Invalid stored pack directory')
    pixel_documents.open_scene(pack)
    _require(_hashes(pack) == hashes, 'Changed stored pack')
    return pack


def _hashes(pack):
    result = {}
    for name in FILES:
        path = pack / name
        _require(not path.is_symlink(), 'Linked pack file')
        if path.exists():
            result[name] = sha256(path.read_bytes()).hexdigest()
    return result


def _selection(store):
    _require(not store.is_symlink(), 'Linked pack store')
    path = store / 'selection.json'
    _require(not path.is_symlink() and path.is_file() and path.stat().st_size <= 4096,
             'Expected pack selection')
    data = json.loads(path.read_bytes(), object_pairs_hook=_unique)
    _require(isinstance(data, dict) and set(data) == {'active', 'previous'}
             and data['active'] is not None, 'Invalid pack selection')
    for item in data.values():
        if item is not None:
            _require(isinstance(item, list) and len(item) == 3 and _slug(item[0])
                     and _slug(item[1]) and isinstance(item[2], dict), 'Invalid pack entry')
    return data


def current(store):
    store = Path(store)
    return _resolve(store, _selection(store)['active'])


def _switch(store, candidate):
    """Readers see either complete selection. Never remove an in-use version."""
    import fcntl
    store = Path(store)
    _require(not store.is_symlink(), 'Linked pack store')
    store.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(store / '.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), 'wb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        old = _selection(store) if os.path.lexists(store/'selection.json') else {}
        prior = old.get('active')
        if candidate is None:
            entry = old.get('previous')
            _require(entry, 'No previous pack')
        else:
            candidate = Path(candidate)
            _require(not candidate.is_symlink() and _slug(candidate.name), 'Invalid pack directory')
            if prior is not None:
                _resolve(store, prior)
            version = 'v-'+uuid4().hex
            entry = [version, candidate.name, _hashes(candidate)]
            with tempfile.TemporaryDirectory(dir=store) as tmp:
                pack = Path(tmp) / version / candidate.name
                pack.mkdir(parents=True)
                _copy(candidate, pack)
                _resolve(Path(tmp), entry)
                pack.parent.rename(store / version)
        selected = _resolve(store, entry)
        with tempfile.TemporaryDirectory(dir=store) as temp:
            path = Path(temp) / 'selection.json'
            path.write_text(json.dumps(dict(active=entry, previous=prior)), encoding='utf-8')
            os.replace(path, store/'selection.json')
        return selected


def install(source, store):
    return _switch(store, source)


def rollback(store):
    return _switch(store, None)
