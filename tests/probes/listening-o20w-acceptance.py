"""O20W acceptance: weather in situ, measured on the real window's weather layer (docs/plans/listening-room-feedback-2026-12-06.md).

Real GTK on a private Xvfb and D-Bus (o6_env), the real session controller on its test double. The hour and season
are fixed by replacing ``room_hours.state`` in this probe's process, as the million probe does.

How a frame is read: the window's HoursLayer is drawn to a Gsk node at the Now area's size and rendered to a
texture (``layer.started`` is the weather clock, so any instant can be drawn), then composited over the room's own
painting fitted as the picture widget fits it (room_hours.cover_rect). The same frame with the weather off
(``layer.motion`` False) is the reference. The particle pixels, tracks, masks and statistics are the oracles of
tests/test_listening_o20w_oracles.py (the same functions that judge room_hours.compose), against reference
masks drawn by hand from the paintings, never the implementation's own.

Motion (O20W revisions, third entry): the window runs the weather only when ``next_model.motion_allowed`` says
so, and that is False under Moving picture off (``still``) on main and here. So each room is entered with Moving
picture on: W0 checks that the window itself turned the weather on, and the screenshot shows it. The oracles
then run with Moving picture off (``LayerRig`` draws the layer itself with ``layer.motion`` set, so the room's
video loop costs nothing while 240-frame series are read). W7d turns Moving picture on again and times the
frame clock the window started; nothing forces ``layer.motion`` behind the controller's back there. W7g checks
that Moving picture off still stills the weather.

    scripts/listening-dev.sh acceptance OUTDIR o20w
"""
import io
import json
import os
from pathlib import Path
import sys
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
import o6_env  # noqa: E402  (re-executes this file on Xvfb when there is no private display yet)

ENV = o6_env.Env(__doc__, default_output='/tmp/listening-o20w', extra_args={'--repo': {'default': None}})
RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append({'criterion': name, 'pass': bool(ok), 'detail': str(detail)[:900]})
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else ': ' + str(detail)[:900]), flush=True)


def fixed(phase, season, place='Helsinki'):
    return {'phase': phase, 'season': season, 'source': 'timezone', 'place': place, 'zone': 'Europe/' + place,
            'sun_elevation': {'night': -30.0, 'dawn': -3.0, 'dusk': -3.0, 'day': 30.0}.get(phase, 4.0),
            'sunrise': '09:01', 'sunset': '15:19'}


def run(env):
    import numpy as np
    from PIL import Image
    import room_hours
    import test_listening_o20w_oracles as oracles
    import o20w_contact_sheet
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Graphene', '1.0')
    from gi.repository import Graphene, Gtk

    real_state = room_hours.state
    hour = {'value': fixed('night', 'winter')}
    room_hours.state = lambda now=None, zone=None: dict(hour['value'])

    def settings(**values):
        env.service.execute('settings', {'values': values})
        env.settle(1.0)

    class LayerRig:
        """Frames of the real layer over the room's painting, shaped like oracles.PillowRig."""
        kind = 'layer'

        def __init__(self, room, window, layer):
            self.room, self.window, self.layer = room, window, layer
            self.width, self.height = layer.get_width(), layer.get_height()
            self.size = (self.width, self.height)
            paintable = layer.scene.picture.paintable
            ratio = paintable.get_intrinsic_aspect_ratio()
            painted = oracles.painting(room)
            barred = room == oracles.LONG_CHANT and ratio < 2.2     # the 16:9 still with its blurred bars
            shown = Image.open(oracles.CHANT_DIR / 'still.png').convert('RGB') if barred else painted
            ox, oy, dw, dh = room_hours.cover_rect(shown.width / shown.height if not ratio else ratio, 1,
                                                   self.width, self.height, layer.scene.picture.focal)
            self.cover = (int(round(ox)), int(round(oy)), int(round(dw)), int(round(dh)))
            self.plate = np.asarray(self.fit(shown))

            def mask(kind):
                full = oracles.reference_mask(room, kind, shown.width if not barred else painted.width,
                                              shown.height if not barred else painted.height)
                if barred:
                    sheet = np.zeros((shown.height, shown.width), bool)
                    sheet[96:96 + painted.height, :] = np.asarray(
                        Image.fromarray(full.astype(np.uint8) * 255).resize((shown.width, painted.height))) > 127
                    full = sheet
                return np.asarray(self.fit(Image.fromarray(full.astype(np.uint8) * 255).convert('RGB')))[..., 0] > 127
            self.air, self.sky = mask('air'), mask('sky')
            self.key = ('layer', room, self.size)
            self.current = None
            self.base = None

        def fit(self, image):
            x, y, w, h = self.cover
            return image.resize((w, h), Image.LANCZOS).crop((-x, -y, -x + self.width, -y + self.height))

        def grab(self, t):
            layer = self.layer
            layer.started = time.monotonic() - t
            snapshot = Gtk.Snapshot()
            layer.do_snapshot(snapshot)
            node = snapshot.to_node()
            clear = Image.new('RGBA', self.size, (0, 0, 0, 0))
            if node is None:
                return clear
            texture = layer.get_native().get_renderer().render_texture(
                node, Graphene.Rect().init(0, 0, self.width, self.height))
            return Image.open(io.BytesIO(texture.save_to_png_bytes().get_data())).convert('RGBA')

        def render(self, season, phase, t):
            if self.current != (season, phase):
                hour['value'] = fixed(phase, season)
                self.layer.refresh()
                self.current = (season, phase)
            base = Image.fromarray(self.plate).convert('RGBA')
            self.layer.motion = False
            off = Image.alpha_composite(base, self.grab(t))
            self.layer.motion = True
            on = Image.alpha_composite(base, self.grab(t))
            return np.asarray(on.convert('RGB')), np.asarray(off.convert('RGB'))

    def enter(room_id, with_view=True):
        settings(still=False)
        env.service.execute('enter', {'room_id': room_id, 'with_view': with_view})
        env.settle(1.5)
        window.show_now()
        env.pump(1.0)
        layer = window.hours
        hour['value'] = fixed('night', 'winter')
        layer.refresh()
        env.pump(.8)        # the controller refreshes the window here; whatever motion it allows is what stays
        return layer

    settings(still=False, reduced_motion=False, keep_controls=True)
    window = env.launch(page='rooms')
    judged = []

    rooms = (('room-after-hours', 'after-hours', 'W1a'), ('room-northern-quiet', 'northern-quiet', 'W1b'),
             (oracles.LONG_CHANT, 'long-chant', 'W1c'))
    rigs = {}
    for room, room_id, tag in rooms:
        layer = enter(room_id)
        status = layer.status()
        check('W0 %s: the window itself runs the weather (motion allowed, snow, frame clock on)' % room_id,
              bool(layer.motion and layer.clock and status.get('weather') == 'snow'), status)
        env.shot(window, '01-%s-winter-night' % room_id)
        settings(still=True)
        rig = LayerRig(room, window, layer)
        rigs[room] = rig
        for season, phase in (('winter', 'day'), ('autumn', 'day'), ('spring', 'day'), ('summer', 'night')):
            ok, detail = oracles.oracle_mask(rig, season, phase, oracles.sample_times(6))
            check('%s weather stays in %s\'s open air (%s, %s)' % (tag, room_id, season, phase), ok, detail)
        ok, detail = oracles.oracle_depth(rig, 'winter', 'day', seconds=12)
        check('W2 %s: distance layers scale size, speed, opacity and blur' % room_id, ok, detail)
        ok, detail = oracles.oracle_sway(rig, 'winter', 'day', seconds=12)
        check('W3a %s: shared slow wind and 0.3-1.5 Hz sway at random phase' % room_id, ok, detail)
        ok, detail = oracles.oracle_lattice(rig, 'winter', 'day')
        check('W3b %s: no rows, grid or repetition' % room_id, ok, detail)
        ok, detail = oracles.oracle_popin(rig, 'winter', 'day', seconds=12)
        check('W5a %s: nothing pops into view mid-air' % room_id, ok, detail)
        for phase in ('night', 'day'):
            ok, detail = oracles.oracle_presence(rig, 'winter', phase)
            check('W1p %s: snow is there to see across the open air (winter, %s)' % (room_id, phase), ok, detail)
        judged.append(room_id)

    chant = rigs[oracles.LONG_CHANT]
    ok, detail = oracles.oracle_tumble(chant, 'autumn', 'day', seconds=5)
    check('W3c leaves tumble', ok, detail)
    ok, detail = oracles.oracle_tumble(chant, 'spring', 'day', seconds=5)
    check('W3d petals tumble', ok, detail)
    ok, detail = oracles.oracle_grade(chant, 'winter')
    check('W4a particles take the hour grade', ok, detail)
    ok, detail = oracles.oracle_gusts(chant, 'winter', 'day', seconds=60)
    check('W5b density changes slowly, in gusts', ok, detail)
    ok, detail = oracles.oracle_density(chant, 'winter', 'day')
    check('W7a convincing density within the ceiling', ok, detail)
    most = max(len(oracles.detect(*chant.render('winter', 'day', t))['x']) for t in oracles.sample_times(6, 30.0))
    check('W7b flakes seen at once never exceed room_hours.MAX_PARTICLES',
          hasattr(room_hours, 'MAX_PARTICLES') and most <= room_hours.MAX_PARTICLES, (most, getattr(room_hours, 'MAX_PARTICLES', None)))

    # Light: over the plate itself, flake luminance tracks the plate's blurred luminance under it (reported, not the gate).
    lum, under = [], []
    blurred = oracles.ndimage.gaussian_filter(oracles.luminance(chant.plate), 0.03 * chant.width)
    for t in oracles.sample_times(8, 30.0):
        d = oracles.detect(*chant.render('winter', 'day', t))
        keep = d['peak'] > 40
        lum.extend(d['lum'][keep])
        under.extend(blurred[np.clip(d['y'][keep].astype(int), 0, chant.height - 1),
                             np.clip(d['x'][keep].astype(int), 0, chant.width - 1)])
    rho = oracles.spearmanr(lum, under).statistic if len(lum) > 5 else float('nan')
    check('W4b particle luminance rises with the plate\'s blurred luminance under it', rho >= 0.3,
          'rank correlation %.2f over %d flakes (needs 0.3 on the natural plate; the unit oracle forces a wide range)' % (
              rho, len(lum)))

    # Budget: one frame of weather at 3440x1440, and the window's own frame clock.
    layer = window.hours
    ceiling = getattr(room_hours, 'MAX_PARTICLES', 0)
    budget = getattr(room_hours, 'FRAME_BUDGET_MS', 0)
    hour['value'] = fixed('night', 'winter')
    layer.refresh()
    times = []
    for _ in range(80):
        snapshot = Gtk.Snapshot()
        began = time.perf_counter()
        layer._weather(snapshot, 3440, 1440)
        times.append((time.perf_counter() - began) * 1000)
    p95 = sorted(times)[int(.95 * len(times))]
    check('W7c one frame of weather at 3440x1440 builds within room_hours.FRAME_BUDGET_MS (p95)',
          0 < budget and p95 <= budget, 'p95 %.2f ms against a stated budget of %s ms; ceiling %s' % (p95, budget, ceiling))
    # The window's own clock: motion is whatever the controller allows (never forced here), and the controller
    # refreshes four times a second during the pump as it does in use.
    settings(still=False)
    env.pump(1.0)
    running = bool(layer.motion and layer.clock)
    before, began = layer.frames, time.monotonic()
    env.pump(3.0)
    rate = (layer.frames - before) / (time.monotonic() - began)
    check('W7d the frame clock keeps at least 17 frames a second with weather on', running and rate >= 17,
          '%.1f frames/s; the window had the weather running: %s; load average %s; %s' % (
              rate, running, ' '.join('%.1f' % v for v in os.getloadavg()), layer.status()))
    settings(still=True)
    env.pump(1.0)
    check('W7g Moving picture off stills the weather, as on main: no motion, no frame clock',
          not layer.motion and not layer.clock, layer.status())

    # Rain window: none. Reduced motion: the weather stills.
    layer = enter('midnight-library')
    settings(still=True)
    rain = LayerRig('room-midnight-library', window, layer)
    ok, detail = oracles.oracle_nothing(rain, 'winter', 'night')
    check('W7e a window that already shows rain gets no weather (Midnight library)', ok, detail)
    # O20W revision 2026-12-08: Night drive is open sky after rain, not a rain window; its snow is judged like the rest.
    layer = enter('night-drive')
    settings(still=True)
    drive = LayerRig('room-night-drive', window, layer)
    ok, detail = oracles.oracle_mask(drive, 'winter', 'day', oracles.sample_times(6))
    check('W1d weather stays in night-drive\'s open air (winter, day)', ok, detail)
    for phase in ('night', 'day'):
        ok, detail = oracles.oracle_presence(drive, 'winter', phase)
        check('W1p night-drive: snow is there to see across the open air (winter, %s)' % phase, ok, detail)
    layer = enter('after-hours')
    settings(reduced_motion=True, still=False)
    env.pump(1.0)
    check('W7f reduced motion stills the weather: no motion, no frame clock', not layer.motion and not layer.clock,
          layer.status())
    settings(reduced_motion=False, still=False)

    # Contact sheet for the operator's look (criterion 8).
    sheet_dir = Path(ENV.args.output) / 'contact-sheet'
    made = o20w_contact_sheet.make(sheet_dir, width=480)
    check('W8 the contact sheet of every room, season, day and night is written',
          len([p for p in made if p.name.startswith('o20w-sheet-')]) == 4 and all(p.exists() for p in made),
          [str(p) for p in made][:6])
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
        (out / 'acceptance-o20w.json').write_text(json.dumps({'results': RESULTS}, indent=2))
        failed = [r for r in RESULTS if not r['pass']]
        print(f'{len(RESULTS) - len(failed)} passed, {len(failed)} failed')
        os._exit(1 if failed else 0)


main()
