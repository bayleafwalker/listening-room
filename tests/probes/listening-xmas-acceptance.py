"""XMAS acceptance in the real window: the Christmas rooms in season, out of season, at midnight, by the week.

Written by the independent acceptance author from docs/plans/listening-room-christmas-rooms.md, not from an
implementation. Real GTK on a private Xvfb with its own D-Bus (o6_env: each part re-executes itself there), the real
session controller on the session test double, fixture providers; nothing reaches the network, the desktop session or
a real configuration. The clock is LISTENING_HOURS_AT, set per part (the product's own knob); the midnight part
changes it inside the running process, as a real clock would move.

Parts (each a process of its own, so a crash is a result and a part's clock is its own):
  inseason   2026-12-20 18:00 Helsinki: Rooms offers each Christmas room once (1); card, preview, Now and mini player
             at 1440x1000 (19); snow running with motion on (15); the arrival chime
             (24); Blue hour's weather frame at 3440x1440 (40). Moving picture is off except where motion is judged.
  reduced    the same hour, a fresh profile with reduced motion on before the window opens (16).
  narrow     the same hour, a fresh profile at 360 px: cards whole across, the narrow playing layout (19).
  streamdown the same hour, a fresh profile: the first room's music fails to start with a 404 (25).
  june       2026-06-21 13:00 Helsinki: none of them offered; the nine year-round rooms in order (1).
  midnight   2027-01-06 23:59:30 -> 2027-01-07 00:00:30 while the window and the mini player are open, the listener
             inside Advent window with a room saved from it (6, 8).
  candles-*  Advent window on Now with reduced motion on, 18:00 on 3, 7, 14, 21, 25 December and 6 January (33).
  featured-* 24 and 27 December (36).
  hours-*    Now at midday, dusk and night on 20 December, reduced motion on (18; screenshots for review).

Reads by meaning where the plan leaves the surface open:
  * A room on Rooms is a mapped card of `window.rooms.card_for` (card -> entry) whose entry is not a saved room; its
    name is the entry's `name`; "whole across" and "not ellipsized" are O11S's B2/B3 measurements.
  * The scene is the largest mapped next_widgets.Scene (as O10P/O14L find it), captured from the X display.
  * The weather is `window.hours` (O20W): `status()['weather']`, `motion`, `clock`, and `_weather(snapshot, w, h)`.
  * "The first room named on Rooms" is the hero's title when it names a room, else the top-left room card.
  * The candles are found without knowing where they are painted: against the four-candle picture (21 December),
    week k differs in exactly 4-k separate small regions that are darker in week k (plan, author-set numbers).
  * The session's `inspect` is what `listening-roomctl inspect` prints (the controller in this process).

Author-set limits: 1.5 s after a room is entered, 1.5 s for card art, 65 s for midnight (the plan's 60 s and the
pump), 1/255 mean for "identical", 12/255 for a candle region. NOT EXERCISED: real audio, real streams, Home
Assistant, Wayland; the dissolve and crossfade (O14L measures them for every room).

Writes OUTPUT/xmas-acceptance.json (judged by acceptance_verdict.py against expected/xmas.checks). Ends with
"N passed, M failed".   scripts/listening-dev.sh acceptance OUT xmas
"""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import traceback

HERE = Path(__file__).resolve().parent
ROOMS = (('advent-window', 'Advent window', 'AW'), ('jouluaatto', 'Jouluaatto', 'JA'), ('blue-hour-snow', 'Blue hour', 'BH'))
if os.environ.get('XMAS_PROBE_CALIBRATE'):
    # The author's harness calibration only (never in the manifest run): the same window checks on year-round rooms
    # that exist on main, e.g. XMAS_PROBE_CALIBRATE='northern-quiet:Northern quiet:NQ,atomic-lounge:Atomic lounge:AL'.
    ROOMS = tuple(tuple(item.split(':')) for item in os.environ['XMAS_PROBE_CALIBRATE'].split(','))
CHRISTMAS = tuple(r[0] for r in ROOMS)
NAMES = {r[0]: r[1] for r in ROOMS}
YEAR_ROUND = ('Midnight library', 'Night drive', 'Northern quiet', 'Velvet circuit', 'After hours', 'Atomic lounge',
              'Finnish discoveries', 'Wizarding Valley', 'Long chant')
HEL = ' Europe/Helsinki'
IN_SEASON = '2026-12-20T18:00:00+02:00' + HEL
JUNE = '2026-06-21T13:00:00+03:00' + HEL
WEEKS = (('w1', '2026-12-03', 1), ('w2', '2026-12-07', 2), ('w3', '2026-12-14', 3), ('w4', '2026-12-21', 4),
         ('dec25', '2026-12-25', 4), ('jan06', '2027-01-06', 4))
PARTS = [('inseason', IN_SEASON), ('narrow', IN_SEASON), ('reduced', IN_SEASON), ('streamdown', IN_SEASON), ('june', JUNE), ('midnight', '2027-01-06T23:59:30+02:00' + HEL)]
PARTS += [('candles-' + label, day + 'T18:00:00+02:00' + HEL) for label, day, _ in WEEKS]
PARTS += [('featured-dec24', '2026-12-24T17:00:00+02:00' + HEL), ('featured-dec27', '2026-12-27T19:00:00+02:00' + HEL)]
PARTS += [('hours-midday', '2026-12-20T12:00:00+02:00' + HEL), ('hours-dusk', '2026-12-20T15:30:00+02:00' + HEL),
          ('hours-night', IN_SEASON)]
AFTER_MIDNIGHT = '2027-01-07T00:00:30+02:00' + HEL
IDENTICAL = 1.          # mean absolute difference (0-255) for two captures to be the same picture
CANDLE_STEP = 12        # a candle region: luminance 12/255 darker than in the four-candle picture
MIDNIGHT_S = 65.
FAILURE_WORDS = r'(?i)could not|couldn.t|cannot|can.t|unavailable|not available|failed|is down|not reach|no answer'
ERROR_WORDS = r'(?i)\berror\b|not found|failed|could not|went wrong'

parser = argparse.ArgumentParser(add_help=False)
parser.add_argument('--part')
parser.add_argument('--output', default='/tmp/listening-xmas')
parser.add_argument('--repo')
KNOWN, _ = parser.parse_known_args()
RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append({'criterion': name, 'pass': bool(ok), 'detail': str(detail)[:900]})
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else ': ' + str(detail)[:900]), flush=True)


# ============================================================================================ the parent

def parent():
    out = Path(KNOWN.output)
    out.mkdir(parents=True, exist_ok=True)
    for name, when in PARTS:
        target = out / ('xmas-part-%s.json' % name)
        target.unlink(missing_ok=True)
        env = dict(os.environ, LISTENING_HOURS_AT=when)
        env.pop('LISTENING_PROBE_ISOLATED', None)
        print('=== part %s (%s)' % (name, when), flush=True)
        try:
            done = subprocess.run([sys.executable, str(Path(__file__).resolve()), '--part', name, '--output', str(out)],
                                  env=env, timeout=600)
            code = done.returncode
        except subprocess.TimeoutExpired:
            code = 'timeout'
        part = json.loads(target.read_text()) if target.is_file() else []
        RESULTS.extend(part)
        check('C %s ran its checks without crashing' % name,
              target.is_file() and not any(r['criterion'].startswith('crash') for r in part), 'exit %s' % code)
    candles(out)
    hours(out)


def load(path):
    from PIL import Image
    import numpy as np
    with Image.open(path) as image:
        return np.asarray(image.convert('L'), float)


def candles(out):
    """Criterion 33 from the six captures the candle parts wrote."""
    import numpy as np
    from scipy import ndimage
    paths = {label: out / ('xmas-candles-%s.png' % label) for label, _, _ in WEEKS}
    four = paths['w4']
    for label, day, lit in WEEKS:
        name = {1: 'AW-33a', 2: 'AW-33b', 3: 'AW-33c'}.get(lit, 'AW-33d' if label == 'dec25' else 'AW-33e')
        words = ('%s (%s) shows %d lit Advent candle%s: %s' % (
            {'w1': 'the first week', 'w2': 'the second week', 'w3': 'the third week', 'dec25': 'Christmas Day',
             'jan06': 'Epiphany'}.get(label, label), day, lit,
            '' if lit == 1 else 's', 'it differs from 21 December in exactly %d darker small regions' % (4 - lit)
            if lit < 4 else 'it is the four-candle picture of 21 December'))
        if label == 'w4':
            check('AW-33f the fourth week (2026-12-21) shows the scene (capture for the others to compare with)',
                  four.is_file(), 'no capture: the room could not be shown on Now')
            continue
        if not (paths[label].is_file() and four.is_file()):
            check(name + ' ' + words, False, 'no capture (%s, %s)' % (paths[label].is_file(), four.is_file()))
            continue
        a, b = load(paths[label]), load(four)
        if a.shape != b.shape:
            check(name + ' ' + words, False, 'captures differ in size %r %r' % (a.shape, b.shape))
            continue
        diff = b - a                       # positive where week k is darker than the four-candle picture
        if lit == 4:
            mean = float(np.abs(diff).mean())
            check(name + ' ' + words, mean <= IDENTICAL, 'mean difference %.2f/255 (needs %.1f)' % (mean, IDENTICAL))
            continue
        darker = ndimage.binary_dilation(diff > CANDLE_STEP, iterations=2)
        labels, count = ndimage.label(darker)
        sizes = ndimage.sum(darker, labels, range(1, count + 1)) if count else []
        regions = [s for s in sizes if s >= 6]
        brighter = float((diff < -CANDLE_STEP).mean())
        share = float(darker.mean())
        ok = len(regions) == 4 - lit and share < .01 and brighter < .001
        check(name + ' ' + words, ok, '%d darker regions (sizes %s), %.3f %% of the scene changed, %.3f %% brighter'
              % (len(regions), [int(s) for s in regions][:8], 100 * share, 100 * brighter))


def hours(out):
    """Criterion 18 in the window: the grade differs between midday, dusk and night (reduced motion, same room)."""
    import numpy as np
    for room, name, tag in ROOMS:
        shots = {p: out / ('xmas-hours-%s-%s.png' % (p, room)) for p in ('midday', 'dusk', 'night')}
        if not all(s.is_file() for s in shots.values()):
            check('%s-18 Now at midday, dusk and night shows %s graded by the hour' % (tag, name), False,
                  'missing captures: %s' % [p for p, s in shots.items() if not s.is_file()])
            continue
        lum = {p: float(load(s).mean()) for p, s in shots.items()}
        ok = lum['night'] <= .92 * lum['midday'] and abs(lum['dusk'] - lum['midday']) + abs(lum['dusk'] - lum['night']) > 1
        check('%s-18 Now at midday, dusk and night shows %s graded by the hour' % (tag, name), ok,
              'mean luminance %r' % {k: round(v, 1) for k, v in lum.items()})


# ============================================================================================ a part

def run_part(name):
    import o6_env
    # Re-executes this part on a private Xvfb and D-Bus; the outer process exits inside the constructor.
    env = o6_env.Env(__doc__, default_output='/tmp/listening-xmas', extra_args={'--part': {}, '--repo': {'default': None}})
    try:
        with env:
            Part(env).run(name)
    except Exception:
        traceback.print_exc()
        check('crash in part %s' % name, False, traceback.format_exc()[-600:])
    finally:
        out = Path(env.args.output)
        out.mkdir(parents=True, exist_ok=True)
        (out / ('xmas-part-%s.json' % name)).write_text(json.dumps(RESULTS, indent=2))
        os._exit(0)


class Part:
    def __init__(self, env):
        self.env = env
        self.Gtk = env.Gtk
        self.window = None

    # -- helpers ---------------------------------------------------------------------------------------------
    def settings(self, **values):
        self.env.service.execute('settings', {'values': values})
        self.deliver()

    def deliver(self, seconds=1.0):
        """Let the window read the controller now. Under Xvfb's software renderer the snow's frame clock can keep
        the main loop busy past the window's 0.9 s poll (the 4dbd57f effect); asking the window to poll is what its
        own timer does, earlier."""
        self.env.settle(.3)
        if self.window is not None:
            self.window.poll()
        self.env.pump(seconds)

    def inspect(self):
        return self.env.service.execute('inspect', {})

    def enter(self, room_id):
        """(error text or '', entered?)."""
        try:
            self.env.service.execute('enter', {'room_id': room_id, 'with_view': True})
        except Exception as error:      # noqa: BLE001 - a refusal is a result
            return str(error), False
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.env.pump(.2)
            active = self.inspect().get('active') or {}
            if active.get('room_id') == room_id and not self.env.controller.transition:
                break
        self.deliver(1.5)
        active = self.inspect().get('active') or {}
        errors = ' '.join(str(v) for v in (self.env.controller.errors or {}).values() if v)
        return errors, active.get('room_id') == room_id

    def bounds(self, widget, window=None):
        if widget is None or not widget.get_mapped():
            return None
        ok, rect = widget.compute_bounds(window or self.window)
        return (rect.get_x(), rect.get_y(), rect.get_width(), rect.get_height()) if ok else None

    def widgets(self, root):
        return list(self.env.widgets(root))

    def ellipsized(self, label):
        layout = label.get_layout()
        return bool(label.get_mapped() and label.get_ellipsize() != 0 and layout is not None and layout.is_ellipsized())

    def visible_texts(self, root):
        texts = []
        for widget in self.widgets(root):
            if isinstance(widget, self.Gtk.Label) and widget.get_mapped() and widget.get_text():
                texts.append(widget.get_text())
        return texts

    def cards(self):
        """[(name, entry, card, bounds)] of the mapped room cards, top-left first."""
        found = []
        for card, entry in list(getattr(self.window.rooms, 'card_for', {}).items()):
            box = self.bounds(card)
            if box and entry.get('kind') != 'saved' and not entry.get('yours'):
                found.append((entry.get('name'), entry, card, box))
        return sorted(found, key=lambda item: (round(item[3][1]), item[3][0]))

    def saved_cards(self):
        return [(card, entry) for card, entry in getattr(self.window.rooms, 'card_for', {}).items()
                if entry.get('kind') == 'saved' or entry.get('yours')]

    def card_problems(self, card, name):
        box = self.bounds(card)
        width = self.window.get_width()
        problems = []
        if not box:
            return ['not mapped']
        if box[0] < -.5 or box[0] + box[2] > width + .5:
            problems.append('cut off at the side %r of %d' % (box, width))
        names = [w for w in self.widgets(card) if isinstance(w, self.Gtk.Label) and w.get_text() == name]
        if not names:
            problems.append('its name is not a label on the card')
        if any(self.ellipsized(w) for w in names):
            problems.append('its name is ellipsized')
        pictures = [w for w in self.widgets(card) if getattr(w, 'paintable', None) is not None
                    or (hasattr(w, 'get_paintable') and w.get_paintable() is not None)]
        if not pictures:
            problems.append('no poster is drawn')
        return problems

    def scene_widget(self, root=None):
        import next_widgets
        best, todo = (None, 0), [root or self.window]
        while todo:
            widget = todo.pop()
            if isinstance(widget, next_widgets.Scene) and widget.get_mapped():
                area = widget.get_width() * widget.get_height()
                if area > best[1]:
                    best = (widget, area)
            child = widget.get_first_child()
            while child:
                todo.append(child)
                child = child.get_next_sibling()
        return best[0]

    def capture_scene(self):
        from PIL import ImageGrab
        scene = self.scene_widget()
        box = self.bounds(scene)
        if not box:
            return None
        x, y, w, h = (int(round(v)) for v in box)
        return ImageGrab.grab(bbox=(x, y, x + w, y + h), xdisplay=os.environ['DISPLAY']).convert('RGB')

    def launch(self, width=1440, height=1000, page='rooms'):
        if self.window is not None:
            self.window.destroy()
            self.env.pump(.5)
        self.window = self.env.launch(width, height, page=page)
        self.env.pump(1.5)
        return self.window

    def show_rooms(self, narrow=False):
        if narrow:
            self.window.browse_rooms()
        else:
            self.window.show_rooms()
        self.env.pump(1.5)

    def open_mini(self):
        self.window.activate_action('win.mini-player', None)
        self.env.pump(1.5)
        return self.window.mini_window

    def close_mini(self):
        if self.window.mini_window is not None:
            self.window.mini_window.close()
            self.env.pump(.5)

    # -- parts -----------------------------------------------------------------------------------------------
    def run(self, name):
        getattr(self, 'part_' + name.split('-')[0])(name)

    def part_inseason(self, name):
        env = self.env
        # Moving picture off except where motion is judged: the layout checks do not wait on a busy frame clock.
        self.settings(still=True, reduced_motion=False, keep_controls=True)
        self.launch(1440, 1000)
        names = [n for n, _, _, _ in self.cards()]
        env.shot(self.window, 'xmas-rooms-1440-in-season')
        check('S1 premise: the nine year-round rooms are on Rooms in season, in their order',
              [n for n in names if n in YEAR_ROUND] == list(YEAR_ROUND), names)
        for room, label, tag in ROOMS:
            self.window.show_rooms()
            env.pump(1.5)
            check('%s-1 Rooms offers %s exactly once in season' % (tag, label), names.count(label) == 1, names)
            card = next((c for n, _, c, _ in self.cards() if n == label), None)
            problems = self.card_problems(card, label) if card else ['no card']
            check('%s-19a at 1440x1000 the card is whole, its name not ellipsized, its poster drawn' % tag,
                  not problems, problems)
            entry = next((e for n, e, _, _ in self.cards() if n == label), None)
            if entry:
                self.window.rooms.open_preview(entry)
                env.pump(1.5)
                env.shot(self.window, 'xmas-%s-preview-1440' % room)
                check('%s-19b the preview opens with the room\'s name' % tag, label in self.visible_texts(self.window),
                      self.visible_texts(self.window)[:12])
                self.window.rooms.close_preview(animate=False)
                env.pump(.5)
            else:
                check('%s-19b the preview opens with the room\'s name' % tag, False, 'no card to preview')
            other = 'midnight-library' if room != 'midnight-library' else 'night-drive'
            self.env.service.execute('enter', {'room_id': other, 'with_view': True})
            env.settle(1.5)
            mark = len((self.inspect().get('arrival') or {}).get('chimes', {}).get('log') or [])
            error, entered = self.enter(room)
            self.window.show_now()
            env.pump(1.5)
            env.shot(self.window, 'xmas-%s-now-1440' % room)
            check('%s-19c entered in season, Now shows the scene and the room\'s name' % tag,
                  entered and self.scene_widget() is not None and label in ' '.join(self.visible_texts(self.window)),
                  error or self.visible_texts(self.window)[:10])
            log = ((self.inspect().get('arrival') or {}).get('chimes') or {}).get('log') or []
            rung = [e for e in log[mark:] if e.get('kind') == 'arrival' and e.get('room') == room]
            check('%s-24 entering from another room rings its arrival chime once' % tag, entered and len(rung) == 1,
                  log[mark:])
            layer = getattr(self.window, 'hours', None)
            self.settings(still=False)                 # Moving picture on, then the room again (as O20W enters)
            self.env.service.execute('enter', {'room_id': other, 'with_view': True})
            self.deliver(1.0)
            self.enter(room)
            self.window.show_now()
            self.deliver(1.0)
            status = layer.status() if layer is not None else {}
            check('%s-15 in season with motion on the window runs snow over the room' % tag,
                  entered and bool(layer is not None and layer.motion and layer.clock and status.get('weather') == 'snow'),
                  status)
            env.shot(self.window, 'xmas-%s-now-snow' % room)
            self.settings(still=True)
            mini = self.open_mini()
            mini_texts = ' '.join(self.visible_texts(mini)) if mini is not None else ''
            if mini is not None:
                env.shot(mini, 'xmas-%s-mini' % room)
            check('%s-19d the mini player shows the room\'s name' % tag, entered and label in mini_texts, mini_texts[:300])
            self.close_mini()
            if room == 'blue-hour-snow':
                self.settings(still=False)
                self.frame_budget(entered, layer)
                self.settings(still=True)
    def frame_budget(self, entered, layer):
        import room_hours
        budget = getattr(room_hours, 'FRAME_BUDGET_MS', 0)
        times = []
        if entered and layer is not None:
            for _ in range(60):
                snapshot = self.Gtk.Snapshot()
                began = time.perf_counter()
                layer._weather(snapshot, 3440, 1440)
                times.append((time.perf_counter() - began) * 1000)
        p95 = sorted(times)[int(.95 * len(times))] if times else None
        check('BH-40 one frame of Blue hour\'s weather at 3440x1440 builds within room_hours.FRAME_BUDGET_MS (p95)',
              p95 is not None and 0 < budget and p95 <= budget, 'p95 %s ms, budget %s ms' % (p95, budget))

    def part_reduced(self, name):
        """Criterion 16 on a fresh profile whose reduced-motion setting is on before the window opens."""
        env = self.env
        self.settings(still=False, reduced_motion=True, keep_controls=True)
        self.launch(1440, 1000)
        layer = getattr(self.window, 'hours', None)
        for room, label, tag in ROOMS:
            error, entered = self.enter(room)
            self.window.show_now()
            self.deliver(1.5)
            first = self.capture_scene()
            env.pump(3.0)
            second = self.capture_scene()
            still = layer is not None and not layer.motion and not layer.clock
            same = None
            if first is not None and second is not None and first.size == second.size:
                import numpy as np
                same = float(np.abs(np.asarray(first, float) - np.asarray(second, float)).mean())
            check('%s-16 reduced motion: no weather running and two captures 3 s apart are the same picture' % tag,
                  entered and still and same is not None and same <= IDENTICAL,
                  'entered %s (%s); weather %r; difference %s' % (entered, error, layer.status() if layer else None, same))
            env.shot(self.window, 'xmas-%s-now-reduced-motion' % room)

    def part_narrow(self, name):
        """Criterion 19 at 360 px, on a fresh profile with no room playing (as O11S B3 measures it)."""
        env = self.env
        self.settings(still=True, reduced_motion=False, keep_controls=True)
        self.launch(360, 800, page=None)
        self.show_rooms(narrow=True)
        env.pump(2.0)
        env.shot(self.window, 'xmas-rooms-360')
        year = [(n, c) for n, _, c, _ in self.cards() if n in YEAR_ROUND]
        bad = {n: self.card_problems(c, n) for n, c in year if self.card_problems(c, n)}
        check('S19 at 360 px on a fresh profile the year-round cards are whole across (as O11S B3)', year and not bad, bad)
        for room, label, tag in ROOMS:
            card = next((c for n, _, c, _ in self.cards() if n == label), None)
            problems = self.card_problems(card, label) if card else ['no card']
            check('%s-19e at 360 px the card is whole across, its name not ellipsized, its poster drawn' % tag,
                  not problems, problems)
        for room, label, tag in ROOMS:
            error, entered = self.enter(room)
            self.window.show_now()
            env.pump(2.0)
            env.shot(self.window, 'xmas-%s-now-360' % room)
            texts = self.visible_texts(self.window)
            check('%s-19f at 360 px the playing room (the narrow layout) shows the room\'s name' % tag,
                  entered and label in texts, error or texts[:10])

    def part_streamdown(self, name):
        """Criterion 25 on a fresh profile: the room's music fails to start (the fixture says 404)."""
        env = self.env
        room, label, tag = ROOMS[0]
        self.settings(still=True, reduced_motion=False, keep_controls=True)
        self.launch(1440, 1000)
        check('P25 premise: no room is playing before the stream-down entry', not self.inspect().get('active'),
              self.inspect().get('active'))
        env.start_error = 'HTTP Error 404: Not Found'
        error, entered = self.enter(room)
        self.window.show_now()
        self.deliver(2.0)
        env.shot(self.window, 'xmas-%s-stream-down' % room)
        active = self.inspect().get('active') or {}
        texts = ' '.join(self.visible_texts(self.window))
        check(tag + '-25 a stream that is down: the room is still entered with its scene on',
              entered and bool((active.get('picture') or {}).get('enabled')) and self.scene_widget() is not None,
              {'error': error, 'active': active.get('room_id'), 'picture': active.get('picture')})
        check(tag + '-25 a stream that is down: Now says in words that the music could not start',
              entered and re.search(FAILURE_WORDS, texts) is not None, texts[:400])
        env.start_error = None

    def part_june(self, name):
        self.launch(1440, 1000)
        names = [n for n, _, _, _ in self.cards()]
        self.env.shot(self.window, 'xmas-rooms-1440-june')
        check('S2 in June Rooms offers none of the Christmas rooms', not any(n in names for n in NAMES.values()), names)
        check('S2 in June Rooms offers the nine year-round rooms in their order',
              [n for n in names if n in YEAR_ROUND] == list(YEAR_ROUND), names)

    def part_midnight(self, name):
        env = self.env
        self.settings(still=True, reduced_motion=False, keep_controls=True)   # the window's own refresh is judged
        self.launch(1440, 1000)
        names = [n for n, _, _, _ in self.cards()]
        check('S6a at 23:59:30 on 6 January Rooms offers Advent window and Jouluaatto',
              'Advent window' in names and 'Jouluaatto' in names, names)
        error, entered = self.enter('advent-window')
        check('S6a the listener is in Advent window before midnight', entered, error)
        saved_id = None
        if entered:
            env.service.execute('save', {'name': 'Advent evening'})
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and saved_id is None:
                env.pump(.3)
                saved_id = next((v['id'] for v in env.controller.variants() if v.get('room_id') == 'advent-window'), None)
            env.service.execute('enter', {'room_id': 'advent-window', 'with_view': True})
            env.settle(1.5)
        self.window.show_rooms()
        env.pump(1.0)
        mini = self.open_mini()
        os.environ['LISTENING_HOURS_AT'] = AFTER_MIDNIGHT
        started, gone = time.monotonic(), None
        while time.monotonic() - started < MIDNIGHT_S:
            env.pump(1.0)
            now_names = [n for n, _, _, _ in self.cards()]
            if 'Advent window' not in now_names and 'Jouluaatto' not in now_names:
                gone = time.monotonic() - started
                break
        env.shot(self.window, 'xmas-midnight-rooms-after')
        check('S6b within 60 s of midnight, without a restart, Rooms no longer offers Advent window and Jouluaatto',
              entered and gone is not None and gone <= 60.5,
              'gone after %s s; offered now: %s' % (None if gone is None else round(gone, 1), [n for n, _, _, _ in self.cards()]))
        active = self.inspect().get('active') or {}
        music = (env.backend.state.get('music') or {}).get('status')
        check('S6c after midnight the listener is still in Advent window, its music playing',
              active.get('room_id') == 'advent-window' and music == 'Playing', {'room': active.get('room_id'), 'music': music})
        self.window.show_now()
        env.pump(1.0)
        env.shot(self.window, 'xmas-midnight-now-after')
        now_texts = ' '.join(self.visible_texts(self.window))
        mini_texts = ' '.join(self.visible_texts(mini)) if mini is not None else ''
        if mini is not None:
            env.shot(mini, 'xmas-midnight-mini-after')
        check('S6d after midnight Now and the mini player still show "Advent window" and Now its scene',
              entered and 'Advent window' in now_texts and 'Advent window' in mini_texts and self.scene_widget() is not None,
              {'now': now_texts[:200], 'mini': mini_texts[:200]})
        check('S6e after midnight no error is shown in the window or the mini player',
              entered and not re.search(ERROR_WORDS, now_texts + ' ' + mini_texts), (now_texts + ' | ' + mini_texts)[:400])
        self.close_mini()
        self.window.show_rooms()
        env.pump(1.5)
        saved = [e for _, e in self.saved_cards() if e.get('id') == saved_id]
        line = ' '.join(str(e.get('description', '')) + ' ' + str(e.get('sub', '')) for e in saved)
        env.shot(self.window, 'xmas-midnight-yours')
        check('S8 out of season the room saved from Advent window is under Yours, "saved from Advent window", with a poster',
              bool(saved) and 'saved from Advent window' in line and bool(saved[0].get('poster')),
              {'saved': saved_id, 'line': line[:200], 'poster': saved[0].get('poster') if saved else None})

    def part_candles(self, name):
        env = self.env
        label = name.split('-', 1)[1]
        self.settings(still=False, reduced_motion=True, keep_controls=False)
        self.launch(1440, 1000)
        error, entered = self.enter('advent-window')
        self.window.show_now()
        env.pump(6.0)          # the controls fade; the picture is all that is left
        if entered:
            image = self.capture_scene()
            if image is not None:
                image.save(Path(env.args.output) / ('xmas-candles-%s.png' % label))
        env.shot(self.window, 'xmas-candles-%s-window' % label)
        if label == 'w4':
            self.settings(reduced_motion=False)
            env.pump(2.0)
            env.shot(self.window, 'xmas-candles-w4-motion')

    def part_featured(self, name):
        self.launch(1440, 1000)
        cards = self.cards()
        hero = getattr(self.window.rooms, 'hero', None)
        hero_title = getattr(self.window.rooms, 'hero_title', None)
        hero_room = None
        if hero is not None and hero.get_mapped() and hero_title is not None:
            hero_room = next((n for n in NAMES.values() if n in hero_title.get_text()), None) or \
                next((n for n in YEAR_ROUND if n in hero_title.get_text()), None)
        first = hero_room or (cards[0][0] if cards else None)
        self.env.shot(self.window, 'xmas-%s' % name)
        offered = [n for n, _, _, _ in cards]
        if name == 'featured-dec24':
            check('JA-36a on 24 December Jouluaatto is the first room named on Rooms', first == 'Jouluaatto',
                  {'first': first, 'hero': hero_room, 'cards': offered[:5]})
        else:
            check('JA-36b on 27 December Jouluaatto is offered but no longer the first room named on Rooms',
                  'Jouluaatto' in offered and first != 'Jouluaatto', {'first': first, 'cards': offered[:5]})

    def part_hours(self, name):
        env = self.env
        phase = name.split('-', 1)[1]
        self.settings(still=False, reduced_motion=True, keep_controls=False)
        self.launch(1440, 1000)
        for room, label, tag in ROOMS:
            error, entered = self.enter(room)
            if not entered:
                continue
            self.window.show_now()
            env.pump(6.0)
            image = self.capture_scene()
            if image is not None:
                image.save(Path(env.args.output) / ('xmas-hours-%s-%s.png' % (phase, room)))
            env.shot(self.window, 'xmas-hours-%s-%s-window' % (phase, room))


def main():
    if KNOWN.part:
        sys.path.insert(0, str(HERE))
        run_part(KNOWN.part)
        return
    sys.path.insert(0, str(HERE.parents[1] / 'src'))
    try:
        parent()
    except Exception:
        traceback.print_exc()
        check('acceptance run completed', False, traceback.format_exc()[-600:])
    out = Path(KNOWN.output)
    out.mkdir(parents=True, exist_ok=True)
    (out / 'xmas-acceptance.json').write_text(json.dumps({'results': RESULTS}, indent=2))
    failed = [r for r in RESULTS if not r['pass']]
    print('%d passed, %d failed' % (len(RESULTS) - len(failed), len(failed)))
    sys.exit(1 if failed else 0)


main()
