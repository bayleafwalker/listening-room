"""Contact sheet for the operator's look (O20W criterion 8): every room, in each season, by day and at night.

The weather is rendered by room_hours.compose, the Pillow rendition of what Now draws, on each room's own painting.
One PNG per season (rows are rooms, columns are day and night), plus a motion strip (five frames half a second
apart, winter night) per room that has weather. Nothing here judges; the realism look is the operator's.

    PYTHONPATH=src python3 tests/probes/o20w_contact_sheet.py OUTDIR [--width 560] [--t 14.5]
"""
import argparse
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve()
sys.path.insert(0, os.environ.get('LISTENING_O20W_SRC') or str(HERE.parents[2] / 'src'))
sys.path.insert(0, str(HERE.parents[1]))

from PIL import Image, ImageDraw  # noqa: E402

import room_hours  # noqa: E402
import test_listening_o20w_oracles as oracles  # noqa: E402

SEASONS = ('winter', 'spring', 'summer', 'autumn')
HOURS = (('day', 'day'), ('night', 'night'))


def rooms():
    import visual_scenes
    return [r for r in visual_scenes.SCENES if r.startswith('room-')] + [oracles.LONG_CHANT]


def label(image, text):
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, 7 * len(text) + 8, 14], fill=(0, 0, 0))
    draw.text((4, 1), text, fill=(255, 255, 255))
    return image


def cell(room, season, phase, width, t):
    plate = oracles.fit_width(oracles.painting(room), width)
    weather = room_hours.weather(season, phase)
    frame = room_hours.compose(plate, phase, season, room_id=room, t=t)
    # O20W revision 2026-12-08: the label said the season's weather even where the room drew none (Night drive read
    # "snow" over a frame without a flake). It now says what the frame holds.
    if weather and frame.tobytes() == room_hours.compose(plate, phase, None, room_id=room, t=t).tobytes():
        weather = 'none drawn in this room (the season has %s)' % weather
    return label(frame, '%s | %s %s | %s' % (room.removeprefix('room-').removeprefix('scene-'), season, phase,
                                            weather or 'no weather'))


def make(out, width=560, t=14.5, rooms=None):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    made = []
    chosen = rooms or globals()['rooms']()
    for season in SEASONS:
        cells = [[cell(room, season, phase, width, t) for _name, phase in HOURS] for room in chosen]
        gap = 4
        height = max(c.height for row in cells for c in row)
        sheet = Image.new('RGB', (len(HOURS) * (width + gap), len(chosen) * (height + gap)), (20, 20, 20))
        for r, row in enumerate(cells):
            for c, frame in enumerate(row):
                sheet.paste(frame, (c * (width + gap), r * (height + gap)))
        path = out / ('o20w-sheet-%s.png' % season)
        sheet.save(path)
        made.append(path)
    for room in chosen:
        frames = [cell(room, 'winter', 'night', width, t + k * 0.5) for k in range(5)]
        strip = Image.new('RGB', (len(frames) * (width + 4), frames[0].height), (20, 20, 20))
        for k, frame in enumerate(frames):
            strip.paste(frame, (k * (width + 4), 0))
        path = out / ('o20w-motion-%s.png' % room.removeprefix('room-').removeprefix('scene-'))
        strip.save(path)
        made.append(path)
    return made


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('output')
    parser.add_argument('--width', type=int, default=560)
    parser.add_argument('--t', type=float, default=14.5)
    args = parser.parse_args()
    for path in make(args.output, args.width, args.t):
        print(path)


if __name__ == '__main__':
    main()
