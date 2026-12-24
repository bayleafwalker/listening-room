"""Original 224 x 112 indexed studies. No catalogue assets or training seeds."""
import numpy as np

FAMILIES = {
    'viaduct': ('flow', [186, 248, 255], '14213a 263952 456580 7196aa d79076 fbc992 fff1c0'),
    'pines': ('rain', [175, 215, 255], '0a1e2b 12364a 215764 418474 80bd94 b0dcb0 fbf4d1'),
    'lanterns': ('embers', [255, 164, 64], '21142e 432046 763653 ab4148 dc633a ffad49 ffe0a1'),
}
W, H = 224, 112


def paint(name, version):
    palette = np.zeros((256, 3), dtype=np.int16)
    palette[:7] = [list(bytes.fromhex(c)) for c in FAMILIES[name][2].split()]
    y, x = np.indices((H, W))
    rng = np.random.default_rng([90421, list(FAMILIES).index(name), version])
    field = (1 + y//18).clip(max=5).astype(np.uint8)
    field[rng.random(field.shape) < .004] = 6
    centre = 52 if version else 171
    field[(x-centre)**2 + (y-27)**2 < (12+3*version)**2] = 6
    for level in range(3):
        ridge = np.interp(x, np.arange(0, 241, 16), rng.integers(30, 66, 16))
        field[y > ridge+14*level] = 2-level
    if name == 'viaduct':
        arch = (x+version*17) % 46 - 23
        field[(y >= 49) & ((arch**2+(y-78)**2 > 19**2) | (y < 59)) & (y < 79)] = 1
        field[(y >= 78) & (abs(arch) >= 19)] = 1
        field[(y == 48) | ((y == 52) & (x % 5 < 3))] = 5
        field[(y > 91) & (rng.random(field.shape) < .12)] = 3
    elif name == 'pines':
        for i in range(22):
            top = int(rng.integers(20, 72))
            dx = abs(x-int(rng.integers(0, W)))
            for j in range(3):
                dy = y-top-j*11
                field[(dy >= dx*2) & (dy < 19+j*5)] = 0
            field[(dx <= 1) & (y >= top+24)] = 0
        field[y > 99 + np.rint(3*np.sin(x/17))] = 3
    else:
        for i in range(7):
            dx = x-(16+32*i)
            dy = y-(26+int(rng.integers(0, 32)))
            field[(dx == 0) & (dy < 18)] = 0
            field[(abs(dx) < 6) & (abs(dy) < 12)] = 1
            field[dx**2*2+dy**2 < 98] = 4
            field[dx**2*3+dy**2 < 52] = 6
            field[(abs(dy) % 4 == 2) & (dx**2*2+dy**2 < 98)] = 5
        field[(y == 81) | ((x % 16 < 2) & (y >= 81))] = 1
    return field, palette
