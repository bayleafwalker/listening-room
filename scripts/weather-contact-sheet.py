#!/usr/bin/env python3
"""The weather contact sheet (O20W criterion 8): every room in each season, at night and by day.

Renders with room_hours.compose, the Pillow twin of what the window draws (the same particle
records, sprites and masks), at a fixed instant so the sheet is reproducible.

    nix develop -c python3 scripts/weather-contact-sheet.py docs/screenshots/o20w [--t 37] [--scene-maps DIR]

Writes contact-sheet.jpg (all rooms), one sheet per room (<view>.jpg), and full-resolution crops of the
open air (<view>-<season>-<hour>.jpg).
--scene-maps renders Long chant again with a WorldWindow scene directory's own maps
(maps/shared/{sky,envelope,depth}.png), as it will look once the release ships them.
"""
import argparse
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent.parent / 'src'
sys.path.insert(0, str(HERE))

from PIL import Image, ImageDraw  # noqa: E402

import room_catalogue  # noqa: E402
import room_hours  # noqa: E402
import room_weather  # noqa: E402

SEASONS = ('winter', 'spring', 'summer', 'autumn')
HOURS = (('night', 'night'), ('day', 'day'))


def views():
    found = []
    for recipe in room_catalogue.RECIPES:
        view = recipe['view_ids'][0]
        found.append((recipe['name'], view))
    return found


def painting(view):
    if view.startswith('scene-'):
        return Image.open(HERE / 'bundled_scenes' / view.removeprefix('scene-') / 'still.png').convert('RGB')
    import visual_scenes
    return Image.open(HERE / 'artwork' / visual_scenes.SCENES[view]['plate']).convert('RGB')


def why(view):
    import visual_scenes
    effects = visual_scenes.SCENES.get(view, {}).get('effects') or []
    return 'its windows show rain' if any(e.get('kind') == 'rain' for e in effects) else 'no open air'


def label(image, text):
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, 8 + 6 * len(text), 16], fill=(0, 0, 0))
    draw.text((4, 3), text, fill=(255, 255, 255))
    return image


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('output', type=Path)
    parser.add_argument('--t', type=float, default=37.0, help='the instant rendered, in seconds')
    parser.add_argument('--tile', type=int, default=480)
    parser.add_argument('--scene-maps', type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    rows = []
    entries = views()
    if args.scene_maps:
        entries.append(('Long chant (release maps)', 'scene-long-chant-ritual@release'))
    for name, view in entries:
        source = view.split('@')[0]
        image = painting(source)
        override = None
        if view.endswith('@release'):
            # The scene's light comes from the bundled still (the kernel's directory has none).
            override = room_weather.scene_maps(args.scene_maps, source)
            x, y, w, h = room_weather.painting_box(image.width, image.height, override.aspect)
            override.light = room_weather.light_from_image(image.crop((round(x), round(y), round(x + w), round(y + h))))
        tiles = []
        for season in SEASONS:
            for hour, phase in HOURS:
                kind = room_hours.weather(season, phase)
                if override is not None:
                    particles = room_weather.Weather(override, kind) if kind else None
                else:
                    particles = room_hours.weather_for(room_hours._view_id(source), kind) if kind else None
                frame = room_hours.compose(image, phase, None, source, t=args.t)
                if particles is not None:
                    frame = room_hours.compose(image, phase, particles=particles, t=args.t)
                state = kind if particles is not None else ('no weather' if not kind else kind + ': none here, ' + why(source))
                text = '%s · %s · %s · %s' % (name, season, hour, state)
                tiles.append(label(frame.resize((args.tile, round(args.tile * frame.height / frame.width)),
                                                Image.Resampling.LANCZOS), text))
                if particles is not None and hour == 'day' or (particles is not None and season == 'summer'):
                    # Full resolution where the weather is, for a close look.
                    region = particles.maps.regions()[0]
                    bx, by, bw, bh = room_weather.painting_box(frame.width, frame.height, particles.maps.aspect)
                    crop = frame.crop((int(bx + region[0] * bw), int(by + region[1] * bh),
                                       int(bx + region[2] * bw), int(by + region[3] * bh)))
                    crop.save(args.output / ('%s-%s-%s.jpg' % (view.replace('@', '-'), season, hour)), quality=92)
        width = args.tile * 4
        height = max(t.height for t in tiles)
        sheet = Image.new('RGB', (width, height * 2), (20, 20, 20))
        for index, tile in enumerate(tiles):
            season, hour = divmod(index, 2)
            sheet.paste(tile, (season * args.tile, hour * height))
        sheet.save(args.output / (view.replace('@', '-') + '.jpg'), quality=90)
        rows.append(sheet)
    full = Image.new('RGB', (rows[0].width, sum(r.height for r in rows)), (20, 20, 20))
    y = 0
    for row in rows:
        full.paste(row, (0, y))
        y += row.height
    full.save(args.output / 'contact-sheet.jpg', quality=88)
    print(args.output / 'contact-sheet.jpg')


if __name__ == '__main__':
    main()
