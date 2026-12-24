"""Six original indexed studies with common four-second native loops."""
import numpy as np
from PIL import Image

FAMILIES = ('greenhouse', 'quarry', 'observatory')
PLATES = [f'{family}-{version}' for family in FAMILIES for version in (1, 2)]


def painting(name):
    family, version = name.split('-')
    v = int(version)
    lamps = family == 'observatory'
    w, h = (712 if lamps else 320), 160
    y, x = np.indices((h, w))
    rng = np.random.default_rng(41372+PLATES.index(name))
    colors = ['10182e', '20334b', '314f67', '49777d', '77a58e', 'e59e71', 'ffda92', '47efff']
    field = (1+y//22).clip(max=5).astype(np.uint8)
    field[rng.random(field.shape) < .006] = 6
    field[(x-w*v//3)**2+(y-38)**2 < 16**2] = 6
    for level in range(3):
        ridge = np.interp(x, np.arange(0, w+32, 32), rng.integers(43, 95, len(range(0, w+32, 32))))
        field[y > ridge+level*21] = 2-level
    if lamps:
        field[y > 100] = 0
        field[(y == 111) | (y == 139)] = 2
        for i in range(19):
            dx = x-(32+36*i)
            dy = y-(124+v*(i%3-1))
            field[(abs(dx) <= 6) & (abs(dy) <= 5)] = 2
            field[(abs(dx) <= 3) & (abs(dy) <= 2)] = 7
        kind, box, color, count = 'chase-right', [8, 109, 703, 141], [105, 252, 255], 19
        intent = 'Move a clear cyan pulse right along the nineteen beacons. Keep the sky still.'
    elif family == 'greenhouse':
        field[(x % (41+v*5) < 3) | (y % 52 < 3)] = 0
        for i in range(21):
            dx = x-int(rng.integers(0, w))
            dy = y-int(rng.integers(114, 160))
            field[(dx+dy//2)**2*4+dy**2 < 350] = i%4
        kind, box, color, count = 'rain', [8, 6, 310, 100], [181, 222, 255], 28
        intent = 'Let rain fall lightly across the upper glass. Keep the plants still.'
    else:
        for i in range(5):
            field[(y > 69+i*15) & (abs(x-160) > 48+i*12)] = i%3
        field[(abs(x-160) < 32) & (y > 40)] = 2
        field[(y > 137) & (rng.random(field.shape) < .13)] = 4
        kind, box, color, count = 'flow', [131, 43, 189, 134], [180, 236, 255], 9
        intent = 'Send the water steadily down the central cut. Leave the ledges and pool still.'
    image = Image.fromarray(field)
    image.putpalette(b''.join(bytes.fromhex(c) for c in colors))
    track = dict(id='motion', kind=kind, box=box, cycles=4, color=color, count=count, opacity=.72)
    return image, dict(schema='listening-room.author/v1', intent=intent, size=[w, h],
                       tracks=[track], protect=[[0, 144, w-1, h-1]])
