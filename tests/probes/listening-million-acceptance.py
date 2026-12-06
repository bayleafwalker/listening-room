"""Million acceptance: rooms keep the hour, and every room has its own score (docs/plans/listening-room-million.md).

Real GTK on a private Xvfb and D-Bus (o6_env), the real session controller on its test double. The hour is fixed
by replacing ``room_hours.state`` in this probe's process, so the oracles never depend on when the probe runs.
Screenshots of every hour and season are written to OUTDIR as evidence.

Readings:
* Pixel oracles read the scene area of a screenshot (the top half of Now, above the text and controls).
* Weather is checked in After hours (a cloud sky); Midnight library's windows show rain, so it has none.
* H4c's oracle: two screenshots 1.5 s apart, a pixel "changes" when its summed RGB difference exceeds 24; only
  the top 50 % of the window is judged (the text and controls below may change on their own); the painting's
  regions are mapped with cover_rect at scale 1 (the probe's Xvfb has no HiDPI scaling) plus the window frame's
  offset (get_surface_transform), with a 1-2 px antialiasing margin.
* The weather confinement check uses the still painting (Moving picture off) so that the scene loop's own motion
  cannot be mistaken for weather; the layer is told motion is allowed directly, as Now does when the loop plays.

    scripts/listening-dev.sh acceptance OUTDIR million
"""
import json
import os
from pathlib import Path
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
import o6_env  # noqa: E402  (re-executes this file on Xvfb when there is no private display yet)

ENV = o6_env.Env(__doc__, default_output='/tmp/listening-million', extra_args={'--repo': {'default': None}})
RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append({'criterion': name, 'pass': bool(ok), 'detail': str(detail)[:600]})
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else ': ' + str(detail)[:600]), flush=True)


def fixed(phase, season, place='Helsinki'):
    return {'phase': phase, 'season': season, 'source': 'timezone', 'place': place, 'zone': 'Europe/' + place,
            'sun_elevation': {'night': -30.0, 'dawn': -3.0, 'dusk': -3.0, 'day': 30.0}.get(phase, 4.0),
            'sunrise': '09:01', 'sunset': '15:19'}


def run(env):
    import numpy as np
    from PIL import Image
    import room_hours
    real_state = room_hours.state
    hour = {'value': fixed('night', 'winter')}
    room_hours.state = lambda now=None, zone=None: dict(hour['value'])

    def scene_pixels(path, window):
        image = Image.open(path).convert('RGB')
        w, h = image.size
        return np.asarray(image.crop((0, int(h * .12), w, int(h * .5))), dtype=float)

    def lum(pixels):
        return float((pixels / 255 @ [0.2126, 0.7152, 0.0722]).mean())

    def settings(**values):
        env.service.execute('settings', {'values': values})
        env.settle(1.0)

    settings(still=True)        # the painting holds still unless a check asks for motion
    window = env.launch(page='rooms')
    words = [t for t in env.texts(window) if ' in Helsinki · ' in t]
    check('H7 Rooms names the hour ("Night in Helsinki · sunrise/sunset · winter" form)',
          bool(words) and words[0].endswith('· winter'), words)
    env.shot(window, '01-rooms-hour-line')

    env.service.execute('enter', {'room_id': 'midnight-library', 'with_view': True})
    env.settle(1.5)
    window.show_now()
    env.pump(1.5)
    layer = window.hours
    overlay = window.now_overlay
    children = []
    child = overlay.get_first_child()
    while child:
        children.append(child)
        child = child.get_next_sibling()
    check('H3a the hour layer sits over the scene and under the text and controls',
          window.scene in children and layer in children and children.index(layer) < children.index(window.now_column),
          [type(c).__name__ for c in children])
    check('H3b the hour layer never takes input', not layer.get_can_target() and not layer.get_focusable())

    shots = {}
    for phase in ('day', 'golden-morning', 'golden-evening', 'dusk', 'dawn', 'night'):
        hour['value'] = fixed(phase, 'summer')
        layer.refresh()
        env.pump(.6)
        shots[phase] = env.shot(window, '02-hour-%s' % phase)
    settings(follow_hours=False)
    shots['off'] = env.shot(window, '02-hour-off')
    check('H6a with the switch off the layer draws nothing', layer.enabled is False and not layer.clock, layer.status())
    base = lum(scene_pixels(shots['off'], window))
    night = lum(scene_pixels(shots['night'], window))
    day = lum(scene_pixels(shots['day'], window))
    check('H3c night lowers the scene\'s mean luminance by 10-35 %', .10 <= (base - night) / base <= .35,
          (base, night))
    check('H3d day changes it by under 3 %', abs(day - base) / base < .03, (base, day))
    warm = scene_pixels(shots['golden-evening'], window)
    plain = scene_pixels(shots['off'], window)
    check('H3e golden hour warms the scene (red rises against blue)',
          (warm[..., 0].mean() - warm[..., 2].mean()) > (plain[..., 0].mean() - plain[..., 2].mean()) + 4)
    settings(follow_hours=True)
    check('H6b turning it back on restores the layer at once', layer.enabled is True, layer.status())

    # Weather: confined to the painting's own windows, bounded, and only with motion.
    hour['value'] = fixed('night', 'winter')
    layer.refresh()
    env.pump(.5)
    check('H5a with the still painting (no motion) no frame clock runs', not layer.clock, layer.status())
    # O20W: re-expressed in the mask API (no Weather, no open-air regions); the intent and name are unchanged.
    check('H4e no snow in windows that already show rain (Midnight library)', not layer.weather and not layer.regions,
          layer.status())
    settings(keep_controls=True)        # the header controls must not fade between the two weather shots
    env.service.execute('enter', {'room_id': 'after-hours', 'with_view': True})
    env.settle(1.5)
    window.show_now()
    env.pump(1.0)
    original = layer.update
    layer.update = lambda view, enabled, motion, now=None: original(view, enabled, True, now)
    layer.update(layer.view_id, True, True)
    env.pump(.8)
    frames = layer.frames
    a = env.shot(window, '03-winter-snow-a')
    env.pump(1.5)
    b = env.shot(window, '03-winter-snow-b')
    check('H4a winter brings snow while motion is allowed: the frame clock runs and frames are drawn',
          layer.clock and layer.frames > frames and layer.status()['weather'] == 'snow', layer.status())
    # O20W: the bound is room_hours.MAX_PARTICLES (set by the frame budget); counted as particles drawn per frame.
    check('H4b at most 60 particles', 0 < layer.drawn <= room_hours.MAX_PARTICLES, layer.status())
    first = np.asarray(Image.open(a).convert('RGB'), dtype=int)
    second = np.asarray(Image.open(b).convert('RGB'), dtype=int)
    changed = np.abs(first - second).sum(axis=2) > 24
    height, width = changed.shape
    allowed = np.zeros_like(changed)
    ratio = layer.scene.picture.paintable.get_intrinsic_aspect_ratio()
    bounds = layer.compute_bounds(window)[1]
    ox, oy, dw, dh = room_hours.cover_rect(ratio, 1, bounds.get_width(), bounds.get_height(), layer.scene.picture.focal)
    # The screenshot starts at the window's surface; widgets start after its frame (get_surface_transform).
    sx, sy = window.get_surface_transform()
    ox, oy = ox + bounds.get_x() + sx, oy + bounds.get_y() + sy
    # O20W revision of H4c: the allowed area is the hand-drawn reference open-air mask of the painting
    # (tests/test_listening_o20w_oracles.py REFERENCE), not the layer's own rectangles; the margin is the oracle's
    # antialiasing plus drawing tolerance. Before O20W: the layer's rectangles with a 1-2 px margin.
    import test_listening_o20w_oracles as o20w
    left, top_edge, draw_w, draw_h = int(round(ox)), int(round(oy)), int(round(dw)), int(round(dh))
    air = o20w.dilate(o20w.reference_mask('room-after-hours', 'air', draw_w, draw_h), o20w.tolerance_px(draw_w))
    x0, y0 = max(0, left), max(0, top_edge)
    x1, y1 = min(width, left + draw_w), min(height, top_edge + draw_h)
    allowed[y0:y1, x0:x1] = air[y0 - top_edge:y1 - top_edge, x0 - left:x1 - left]
    # Controls fade and the spinner/time labels may change; judge only the scene above the text column.
    top = int(height * .5)
    stray = changed[:top] & ~allowed[:top]
    ys, xs = stray.nonzero()
    check('H4c snow changes pixels only inside the painting\'s sky', changed[:top].any() and not stray.any(),
          (int(changed[:top].sum()), int(stray.sum()), list(zip(xs[:8].tolist(), ys[:8].tolist())),
           (ox, oy, dw, dh)))
    for season, phase in (('autumn', 'day'), ('spring', 'golden-morning'), ('summer', 'night')):
        hour['value'] = fixed(phase, season)
        layer.refresh()
        env.pump(1.2)
        env.shot(window, '04-%s-%s' % (season, layer.status()['weather']))
    check('H4d autumn, spring and summer nights bring leaves, petals and fireflies',
          [room_hours.weather(s, p) for s, p in (('autumn', 'day'), ('spring', 'golden-morning'), ('summer', 'night'))]
          == ['leaves', 'petals', 'fireflies'])

    window.show_rooms()
    env.pump(.8)
    check('H5b leaving Now stops the frame clock', not layer.clock, layer.status())
    window.show_now()
    env.pump(.8)
    check('H5c returning to Now starts it again', bool(layer.clock), layer.status())
    layer.update = original
    settings(reduced_motion=True, still=False)
    env.pump(1.0)
    check('H5d reduced motion: grade kept, no weather and no frame clock',
          layer.enabled and not layer.motion and not layer.clock, layer.status())
    env.shot(window, '05-reduced-motion-night')
    settings(reduced_motion=False, still=True)
    layer.update = original

    # Score: the Mix offers the room's own score when no ambience plays.
    window.open_mix()
    env.pump(1.0)
    found = env.buttons(window.mix, 'Room score')
    check('S12a the Mix\'s Ambience row offers "Room score" when no ambience plays', bool(found))
    env.shot(window, '06-mix-room-score')
    mark = len(env.log)
    if found:
        found[0].emit('clicked')
        env.settle(1.0)
    sent = [args for action, args in env.commands(mark) if action == 'layer']
    check('S12b ... and it selects score-after-hours as a local ambience through the existing layer command',
          any(a.get('source_id') == 'score-after-hours' and a.get('kind') == 'local' and a.get('action') == 'select'
              for a in sent), sent)
    window.sheet.set_open(False)
    env.pump(.5)

    # Listen's offline sounds list the room scores.
    window.choose_other('atmosphere')
    env.pump(1.5)
    listen = window.listen
    if hasattr(listen, 'scope'):
        listen.scope = 'sounds'
        listen.refresh()
        env.pump(1.0)
    seen = [t for t in env.texts(window) if t.startswith('Room score · ')]
    check('S12c Listen\'s offline sounds list the room scores', len(set(seen)) >= 9, sorted(set(seen)))
    env.shot(window, '07-listen-room-scores')

    # Offline or a station down: the failure card offers the room's score.
    env.start_error = 'The station did not answer'
    window.show_rooms()
    env.pump(.5)
    window.start('enter', {'room_id': 'northern-quiet', 'with_view': True}, 'Northern quiet')
    env.pump(3.0)
    offer = env.buttons(window, "Play the room's score")
    check('S12d a failed room entry offers "Play the room\'s score"', bool(offer), sorted(set(env.texts(window)))[:40])
    env.shot(window, '08-failure-offers-score')
    env.start_error = None
    mark = len(env.log)
    if offer:
        offer[0].emit('clicked')
        env.settle(2.0)
    entered = [args for action, args in env.commands(mark) if action == 'enter']
    check('S12e ... which enters the same room with its score as the music',
          any(a.get('room_id') == 'northern-quiet' and (a.get('music') or {}).get('source_id') == 'score-northern-quiet'
              for a in entered), entered)
    active = env.controller.snapshot().get('active') or {}
    check('S12f the room is then on, playing its score', active.get('room_id') == 'northern-quiet'
          and (active.get('music') or {}).get('source_id') == 'score-northern-quiet', active.get('music'))
    room_hours.state = real_state


def main():
    try:
        with ENV as env:
            run(env)
    except Exception:
        traceback.print_exc()
        check('acceptance run completed', False, traceback.format_exc()[-600:])
    finally:
        out = Path(ENV.args.output)
        out.mkdir(parents=True, exist_ok=True)
        (out / 'acceptance-million.json').write_text(json.dumps({'results': RESULTS}, indent=2))
        failed = [r for r in RESULTS if not r['pass']]
        print(f'{len(RESULTS) - len(failed)} passed, {len(failed)} failed')
        os._exit(1 if failed else 0)


main()
