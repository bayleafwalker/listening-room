"""Emit a contact sheet of native first ticks to stdout."""
import sys

from PIL import Image

from evaluate import FAMILIES, H, W, authoring, cycle, layout, plate


def sheet():
    result = Image.new('RGBA', ((W+4)*3-4, 2*H+4), '#10121c')
    for index, name in enumerate(FAMILIES):
        for version in range(2):
            blank, track = plate(name, version)
            plan = layout('curve', 711001 + 8*index + 4*version)
            layer = cycle(blank, track, plan, 'rotate')
            scene = authoring.compile_scene(dict(blank.spec, layers=[layer]), None, blank)
            frame = Image.frombytes('RGBA', (W, H), scene.rgba(0))
            result.paste(frame, (index*(W+4), version*(H+4)))
    return result


if __name__ == '__main__':
    sheet().save(sys.stdout.buffer, 'PNG')
