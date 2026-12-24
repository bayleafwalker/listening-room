"""One reading of the three paintings, in coordinates of their original plates."""

from math import cos, pi, sin, tau

import numpy as np


def _stroke(rgb, name, path, ink, weights, opacity, phase=0):
    """The unlit part of a moving mark borrows its colour from its own track."""
    x, y = zip(*path)
    ground = np.median(rgb[list(y), list(x)], axis=0)
    colours = []
    for i in range(len(weights)):
        amount = weights[(i + phase) % len(weights)]
        colours.append([int(round(a + amount * (b - a))) for a, b in zip(ground, ink)])
    return dict(id=name, kind="cycle", path=path, colors=colours,
                cycles=96 // len(weights), opacity=opacity)


def _glint(period, crest, tail, nose):
    """A long fading wake with a short rounded leading edge."""
    def sample(i):
        d = (i - crest + period // 2) % period - period // 2
        width = tail if d < 0 else nose
        return (1 + cos(pi * d / width)) / 2 if abs(d) < width else 0.
    return [sample(i) for i in range(period)]


def _rain(rgb, ink):
    # Pick up the vertical grain already painted into the cloud banks.
    # Three near streaks break across the mist into the tree line.
    lanes = [
        # x, first y, last y, head, length of wake, density
        (74, 221, 370, 9, 8, .20), (133, 48, 158, 53, 12, .23),
        (164, 91, 254, 21, 17, .30), (200, 178, 352, 79, 10, .19),
        (216, 42, 137, 32, 7, .17), (241, 64, 199, 4, 10, .24),
        (286, 187, 380, 50, 15, .29), (308, 38, 148, 71, 9, .21),
        (343, 240, 407, 26, 13, .23), (357, 61, 226, 43, 9, .20),
        (408, 113, 366, 15, 17, .32), (443, 278, 411, 58, 8, .21),
        (469, 82, 200, 34, 12, .18), (500, 177, 311, 7, 10, .24),
        (534, 238, 398, 77, 14, .26), (568, 103, 226, 49, 8, .18),
        (586, 174, 399, 20, 16, .32), (630, 67, 186, 36, 12, .24),
        (651, 220, 389, 2, 8, .19), (695, 56, 288, 68, 13, .27),
        (728, 145, 245, 90, 8, .19), (759, 213, 411, 31, 16, .30),
        (791, 76, 222, 42, 8, .21), (824, 246, 363, 25, 10, .23),
        (858, 83, 310, 18, 12, .25), (892, 217, 408, 64, 9, .20),
    ]
    layers = []
    for x, top, bottom, head, wake, alpha in lanes:
        path = [[x, y] for y in range(top, bottom + 1)]
        ramp = _glint(96, head, wake, 3)
        if wake < 12:
            smaller = _glint(96, head + 37 + x % 19, wake - 2, 2)
            ramp = [max(a, .64 * b) for a, b in zip(ramp, smaller)]
        layers.append(_stroke(rgb, f"shower-{x}", path, ink, ramp, alpha))
        if x in (408, 586, 759):
            layers.append(_stroke(rgb, f"mist-{x}", [[x + 1, y] for _, y in path],
                                  ink, _glint(96, head - 1, 9, 3), .13))
    return layers


def _bubbles(rgb, ink):
    # Columns sample a small hollow sprite. The first row is the lower rim,
    # since every column runs upwards. The light is strongest on the upper left.
    pearl = [
        [0, 3, 5, 3, 0],
        [4, 1, 0, 1, 5],
        [6, 0, 0, 0, 4],
        [8, 3, 0, 1, 5],
        [3, 10, 9, 6, 1],
        [0, 3, 4, 1, 0],
    ]
    bead = [
        [0, 4, 3, 0],
        [5, 0, 0, 4],
        [8, 1, 0, 5],
        [3, 10, 7, 1],
    ]
    layers = []
    # Two fine paths bracket the chain of larger painted bubbles. Divide
    # each at changes of water tone, carrying the same phase across the join.
    for side, centre, edges, rows, delay, alpha in (
        ("left", 613, (469, 334, 192, 65), pearl, 17, .52),
        ("right", 654, (447, 309, 167, 47), bead, 64, .44),
    ):
        for col in range(len(rows[0])):
            weights = [0.] * 96
            for index, row in enumerate(rows):
                weights[index] = row[col] / 10
            if col in (1, 2):
                at = 27 if side == "left" else 53
                weights[at:at + 3] = [.18, .72 if col == 1 else .49, .24]
            for part, (lower, upper) in enumerate(zip(edges, edges[1:])):
                path = []
                for y in range(lower, upper, -1):
                    sway = 2.2 * sin(tau * (y + delay) / 115) + 1.6 * sin(y / 41)
                    path.append([centre + round(sway) + col - 2, y])
                layers.append(_stroke(rgb, f"air-{side}-{part}-{col}", path,
                                      ink, weights, alpha, delay + edges[0] - lower))
    return layers


def _beacons(rgb, ink):
    # Centre positions are slightly uneven in the painting. A sweep crosses
    # each upper bezel and hands off to the next one eight ticks later.
    centres = [41, 96, 149, 204, 256, 312, 365, 417, 484, 535,
               591, 644, 699, 755, 811, 862, 920, 974, 1028]
    layers = []
    for index, x in enumerate(centres):
        path = [[p, 507] for p in range(x - 11, x + 12)]
        layers.append(_stroke(rgb, f"guide-{index}", path, ink,
                              _glint(48, 11 - 8 * index, 13, 5), .55))
    # A softer glimmer follows on the narrow lower rail. In each bay it
    # takes the actual centre spacing modulo 48 ticks to reach the next lamp.
    for index in range(0, len(centres) - 1, 2):
        a, b = centres[index:index + 2]
        path = [[x, 520] for x in range(a - 8, b + 9)]
        layers.append(_stroke(rgb, f"rail-{index}", path, ink,
                              _glint(48, 8 - 8 * index - 3, 11, 5), .19))
    return layers


def _warm(box, vertices):
    # Vertices follow the glass, metal or water, expressed in thousandths
    # of the measured box. Retain the cool edges and dark framing.
    x0, y0, x1, y1 = box
    contour = [[x0 + round(x * (x1 - x0 - 1) / 1000),
                y0 + round(y * (y1 - y0 - 1) / 1000)] for x, y in vertices]
    return {"area": [contour], "select": {"red": [90, 255], "red_minus_blue": [35, 255]}}


def propose(rgb, brief):
    rgb = np.asarray(rgb)
    if brief["id"] == "sadevuoro":
        layers = _rain(rgb, brief["color"])
        lamp = [(85, 88), (693, 43), (970, 114), (946, 902),
                (700, 930), (95, 917)]
        bounce = [(0, 14), (1000, 0), (983, 185), (856, 268),
                  (961, 360), (792, 478), (955, 665), (827, 787),
                  (940, 970), (110, 1000), (260, 850), (46, 621),
                  (266, 524), (72, 299), (192, 244)]
    elif brief["id"] == "lasisyvyys":
        layers = _bubbles(rgb, brief["color"])
        lamp = [(54, 330), (105, 212), (263, 103), (483, 62),
                (692, 99), (851, 211), (908, 334), (904, 730),
                (773, 863), (596, 939), (369, 943), (170, 858), (61, 745)]
        bounce = [(23, 1000), (59, 706), (118, 423), (205, 194),
                  (310, 123), (1000, 123), (1000, 767), (298, 787),
                  (209, 835), (154, 1000)]
    elif brief["id"] == "varjokuu":
        layers = _beacons(rgb, brief["color"])
        lamp = [(44, 168), (101, 70), (929, 70), (983, 175),
                (983, 856), (927, 976), (95, 976), (44, 853)]
        bounce = [(26, 803), (219, 180), (955, 162),
                  (957, 245), (757, 910), (28, 910)]
    else:
        raise ValueError(brief["id"])
    delta = [int(c) for c in brief["delta"]]
    program = {
        "layers": layers,
        "regions": {"source": _warm(brief["source"], lamp),
                    "spill": _warm(brief["spill"], bounce)},
        "at_ms": 4000,
        "keys": {"source": [[0, 0], [1000, 1], [5000, 1], [7000, 0]],
                 "spill": [[0, 0], [500, 0], [1500, 1], [5500, 1], [7500, 0]]},
        "deltas": {"source": delta, "spill": [round(.6 * c) for c in delta]},
    }
    diagnostics = {"tracks": len(layers), "track_pixels": sum(len(l["path"]) for l in layers)}
    return program, diagnostics
