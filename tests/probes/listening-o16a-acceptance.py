"""O16A acceptance in the real window: scene descriptions for a screen reader, presenter captions, contrast.

Written by the independent acceptance author from docs/plans/listening-room-accessibility.md, not from the
implementation. It reuses the fake-controller harness of the O5 probe (everything above its "S1 startup" marker is
executed here: the session test double, the widget oracles, the contrast grab), so the controller, the fake backend and
the contrast measurement are the O5 S7 ones. Run under private Xvfb and D-Bus by `scripts/listening-dev.sh acceptance OUT o16a`
(or the command in the O5 probe's docstring with this file). Nothing reaches the network or the desktop session; the
system's "screen reader" switch is a private GSettings keyfile (GSETTINGS_BACKEND=keyfile, set before GTK loads).

Reads by meaning where the plan leaves the surface open:
  * The scene is the largest mapped next_widgets.Scene on Now; its description is the accessible LABEL or DESCRIPTION of
    that widget, one of its ancestors below the window, or one of its descendants (the plan: "of the scene"). Accessible
    properties are captured at the GTK boundary (Gtk.Accessible.update_property), as the O1 probes capture names.
  * inspect is the session test double's `inspect` document (what `listening-roomctl inspect` prints); the expected text
    is `accessibility.scene.description`.
  * The caption is a mapped Gtk.Label on Now whose text is exactly the segment's spoken text and whose effective
    opacity (its own times its ancestors') is above .05. Presenter text is seeded the way the session tests do: a prepared
    segment on `controller.presenter_slot`, played by `controller._presenter_then_next` through the test double's
    `start_presenter` (no network, no audio).
  * Preferences: Ctrl+, opens the dialog (`win.preferences`); the page titled "Scene and motion" holds an Adw.SwitchRow titled
    "Captions".
  * Contrast: O5 S7's `contrast_of` (glyphs hidden, the backdrop's 90th-percentile luminance), after `wake`.
Limits are author-set: 3 s for the screen reader to be noticed, 1 s for a caption to appear or go, 5.5 s idle wait (the controls
fade after 4 s).

NOT EXERCISED here: criterion 12 (the integration owner's full run) and the AT-SPI wire itself (GTK_A11Y=none in the O1
harness: the properties GTK is given are what is checked, not what Orca receives). Imported rooms' descriptions are in
tests/test_listening_o16a_oracles.py (they need a real import).

Writes OUTPUT/o16a-acceptance.json (judged by acceptance_verdict.py against expected/o16a.checks). Ends with "N passed, M failed".
"""
import os
from pathlib import Path
import threading
from unittest import mock

os.environ['GSETTINGS_BACKEND'] = 'keyfile'      # before GTK/Gio load: the system's switch is a private file

_O5 = Path(__file__).with_name('listening-o5-acceptance.py')
_TEXT = _O5.read_text()
exec(compile(_TEXT[:_TEXT.index('# ====================================================================== S1 startup')], str(_O5), 'exec'), globals())

import next_widgets  # noqa: E402
from gi.repository import Gio  # noqa: E402

SCHEMA, KEY = 'org.gnome.desktop.a11y.applications', 'screen-reader-enabled'
SPOKEN = 'That was Example Quartet. Next, a quiet piece to read by.'
TYPICAL = ('Before the next piece, a word about the lamp-lit room you are sitting in: the rain at the window, the slow '
           'piano, and the quiet between two tracks. ' * 3)[:300]
LONG = ('A long, careful introduction that keeps going well past what any one listener needs. ' * 30)[:1600]

_previous_update = Gtk.Accessible.update_property


def _record_description(self, properties, values):
    for prop, value in zip(properties, values):
        if prop == Gtk.AccessibleProperty.DESCRIPTION:
            self._o16a_description = value
    return _previous_update(self, properties, values)


Gtk.Accessible.update_property = _record_description


# ------------------------------------------------------------------------------------------------ helpers

def screen_reader(value):
    settings = Gio.Settings.new(SCHEMA)
    settings.set_boolean(KEY, value)
    Gio.Settings.sync()


def effective_opacity(widget):
    value = 1.
    node = widget
    while node is not None:
        value *= node.get_opacity()
        node = node.get_parent()
    return value


def accessibility():
    return snapshot().get('accessibility') or {}


def wait_for(condition, limit, tick=.1):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if condition():
            return True
        pump(tick)
    return bool(condition())


def scene_widget(window):
    scenes = [w for w in walk(window) if isinstance(w, next_widgets.Scene) and w.get_mapped()]
    return max(scenes, key=lambda w: w.get_width() * w.get_height(), default=None)


def accessible_texts(widget):
    """{label and description strings} the widget was given."""
    return {t for t in (getattr(widget, '_acceptance_label', None), getattr(widget, '_o16a_description', None)) if t}


def scene_carriers(window, scene):
    """The scene, its ancestors below the window and its descendants: the widgets that may carry its description."""
    below = [w for w in ancestors(scene) if w is not window and not isinstance(w, Gtk.Window)]
    return [scene] + below + [w for w in walk(scene) if w is not scene]


def everywhere(window, text):
    return [w for w in walk(window) if text in accessible_texts(w)]


def caption_labels(window, text):
    return [w for w in walk(window) if isinstance(w, Gtk.Label) and w.get_text() == text and w.get_mapped()
            and effective_opacity(w) > .05]


def within(label, window):
    ok, rect = label.compute_bounds(window)
    return bool(ok) and rect.get_x() >= -1 and rect.get_y() >= -1 and \
        rect.get_x() + rect.get_width() <= window.get_width() + 1 and rect.get_y() + rect.get_height() <= window.get_height() + 1


def overlaps_controls(label, window):
    ok, mine = label.compute_bounds(window)
    hits = []
    for control in controls(window):
        good, other = control.compute_bounds(window)
        if not (ok and good):
            continue
        width = min(mine.get_x() + mine.get_width(), other.get_x() + other.get_width()) - max(mine.get_x(), other.get_x())
        height = min(mine.get_y() + mine.get_height(), other.get_y() + other.get_height()) - max(mine.get_y(), other.get_y())
        if width > 2 and height > 2:
            hits.append(acc_name(control) or type(control).__name__)
    return hits


def speak(text, seconds, wait_unit=True):
    """A prepared presenter segment played at the end of a track, through the test double (as the session tests do)."""
    station = {'id': 'o16a-spoken', 'presenter': {'enabled': True, 'budget': {'every_tracks': 4, 'max_seconds': max(5, int(seconds) + 1)}}}
    controller.active.setdefault('music', {})['station'] = station
    controller.program = mock.Mock(station=station, override=None, queue=[], recent=[], hold=False, can_next=lambda: False)
    controller.presenter_ends = 0
    controller.presenter_slot = {'state': 'ready', 'segment': {
        'text': text, 'sources': [], 'outcome': 'played', 'duration': float(seconds), '_max_seconds': max(5, int(seconds) + 1),
        '_audio_path': '', '_station_id': 'o16a-spoken'}}
    controller.queue_step = mock.Mock()
    controller._presenter_then_next(controller.generation)
    if wait_unit:
        with controller.presenter_pause:
            controller.presenter_pause.wait_for(lambda: controller.presenter_unit is not None, timeout=3)


def quiet():
    controller.program = None
    controller.presenter_slot = None
    controller.__dict__.pop('queue_step', None)


def set_room_settings(**values):
    request('settings', {'values': values})
    pump(.4)


def preferences_row(window):
    window.activate_action('win.preferences', None)
    pump(1.2)
    dialog = getattr(window, 'preferences', None) or next((w for w in walk(window) if isinstance(w, Adw.PreferencesDialog)), None)
    if dialog is None:
        return None, None
    page = next((w for w in walk(dialog) if isinstance(w, Adw.PreferencesPage) and w.get_title() == 'Scene and motion'), None)
    row = next((w for w in walk(page) if isinstance(w, Adw.SwitchRow) and w.get_title() == 'Captions'), None) if page else None
    return dialog, row


def close_dialog(dialog):
    if dialog is not None:
        Adw.Dialog.close(dialog)
    pump(.8)


def now_window(room, width=1200, height=800):
    leave_all()
    enter_room(room)
    window = launch(width, height)
    goto(window, 'now')
    pump(1.5)
    wake(window)
    return window


# ------------------------------------------------------------------------------------------------ scenarios

def s_descriptions():
    schema = Gio.SettingsSchemaSource.get_default().lookup(SCHEMA, True)
    check('P0 the system screen-reader key is writable through a private GSettings keyfile (probe premise)',
          bool(schema and schema.has_key(KEY)), 'schema %s' % (bool(schema),))
    window = now_window('midnight-library')
    check('P1 Midnight library is on Now at 1200x800 (probe premise)', on_now(window) and scene_widget(window) is not None,
          'scene widget %r' % (scene_widget(window),))
    exposed, wrong_role, mismatch = {}, [], []
    previous = None
    carried_over = []
    for room in ROOMS:
        enter_room(room)
        pump(1.8)
        wake(window)
        scene = accessibility().get('scene') or {}
        text = scene.get('description')
        widget = scene_widget(window)
        carriers = scene_carriers(window, widget) if widget else []
        have = [w for w in carriers if text and text in accessible_texts(w)]
        exposed[room] = bool(have)
        if not have:
            mismatch.append((room, text and text[:40], [sorted(accessible_texts(w)) for w in carriers][:3]))
        elif all(w.get_accessible_role() == Gtk.AccessibleRole.PRESENTATION for w in have):
            wrong_role.append(room)
        if previous and text != previous and everywhere(window, previous):
            carried_over.append((room, previous[:40]))
        previous = text
    check('D1 Now: the scene exposes the room\'s inspect description as its accessible label or description (all nine rooms)',
          all(exposed.values()) and len(exposed) == len(ROOMS), repr(mismatch[:3]))
    check('D2 the widget carrying the description has a role other than presentation (all nine rooms)',
          not wrong_role and any(exposed.values()), repr(wrong_role))
    check('D3 entering another room replaces the description at once: the previous room\'s text is nowhere on Now',
          not carried_over and len(ROOMS) > 1 and any(exposed.values()), repr(carried_over[:3]))
    texts_before = [(accessibility().get('scene') or {}).get('description')]
    controller.leave(0)
    settle(1.0)
    wake(window)
    everyone = {s.get('description') for s in (accessibility().get('scenes') or [])} - {None}
    stale = [d[:40] for d in everyone if everywhere(window, d)]
    check('D4 with no room on Now no scene description is exposed (accessibility.scene is null, no widget carries one)',
          'scene' in accessibility() and accessibility().get('scene') is None and bool(everyone) and not stale,
          repr({'scene': accessibility().get('scene'), 'stale': stale[:2], 'rooms_described': len(everyone)}))
    leave_all()


def s_captions():
    screen_reader(False)
    window = now_window('midnight-library')
    dialog, row = preferences_row(window)
    check('K0 Preferences, Scene and motion, has a switch named Captions', row is not None, 'dialog %r' % (dialog,))
    initial = row.get_active() if row is not None else None
    close_dialog(dialog)
    speak(SPOKEN, 80)
    pump(1.5)
    check('K1 with the system screen reader off and no choice made, the switch is off and Now shows no caption while the presenter speaks',
          initial is False and not caption_labels(window, SPOKEN),
          repr({'switch': initial, 'captions': accessibility().get('captions')}))
    screen_reader(True)
    follows = wait_for(lambda: bool(caption_labels(window, SPOKEN)), 3.0)
    dialog, row = preferences_row(window)
    row_on = row.get_active() if row is not None else None
    close_dialog(dialog)
    check('K2 the screen reader starting while the window is open turns captions on within 3 s (the words show, the switch follows)',
          follows and row_on is True, repr({'shown': follows, 'switch': row_on, 'captions': accessibility().get('captions')}))
    check('K3a the caption is a label showing exactly the spoken text, with a role other than presentation, inside the window',
          any(l.get_accessible_role() != Gtk.AccessibleRole.PRESENTATION and within(l, window) for l in caption_labels(window, SPOKEN)),
          repr([(l.get_accessible_role(), within(l, window)) for l in caption_labels(window, SPOKEN)]))
    dialog, row = preferences_row(window)
    if row is not None:
        row.set_active(False)
    gone = wait_for(lambda: not caption_labels(window, SPOKEN), 1.0)
    row_off = row is not None and not row.get_active()
    row.set_active(True) if row is not None else None
    back = wait_for(lambda: bool(caption_labels(window, SPOKEN)), 1.0)
    close_dialog(dialog)
    check('K3b flipping the Captions switch off hides the caption at once, and on shows the words still being spoken',
          row_off and gone and back, repr({'off_hides': gone, 'on_shows': back}))
    set_room_settings(captions=False)
    held = wait_for(lambda: not caption_labels(window, SPOKEN), 2.0)
    dialog, row = preferences_row(window)
    shows_off = row is not None and row.get_active() is False
    close_dialog(dialog)
    check('K4 the listener\'s own choice (off) holds against the screen reader, and the switch shows it when Preferences is reopened',
          held and shows_off and accessibility().get('captions', {}).get('choice') == 'off',
          repr({'hidden': held, 'switch_off': shows_off, 'captions': accessibility().get('captions')}))
    set_room_settings(captions=True)
    wait_for(lambda: bool(caption_labels(window, SPOKEN)), 1.5)
    wake(window)
    pump(.2)
    pump(5.5)       # no input: the controls and the header fade out after 4 s
    faded = window.controls.get_opacity() <= .05 and window.header.get_opacity() <= .05
    still = bool(caption_labels(window, SPOKEN))
    check('P2 the controls and header faded out when idle (probe premise for K5)', faded,
          repr((window.controls.get_opacity(), window.header.get_opacity())))
    check('K5 the caption stays on screen while the controls and header fade out when idle', faded and still,
          repr({'faded': faded, 'caption_shown': still}))
    leave_all()
    quiet()
    set_room_settings(captions=True)


def s_timing_and_motion():
    window = now_window('midnight-library')
    set_room_settings(captions=True)
    speak(SPOKEN, 3.5)
    appeared = wait_for(lambda: bool(caption_labels(window, SPOKEN)), 1.0)
    pump(3.4)
    gone = wait_for(lambda: not caption_labels(window, SPOKEN), 1.6)
    check('K6 the caption appears with the speech and is gone within 1 s of the end of the segment', appeared and gone,
          repr({'appeared': appeared, 'gone': gone, 'captions': accessibility().get('captions')}))
    quiet()
    set_room_settings(reduced_motion=True)
    window = now_window('midnight-library')
    speak(SPOKEN, 20)
    shown_now = wait_for(lambda: bool(caption_labels(window, SPOKEN)), 1.5)
    check('K7 reduced motion does not hide the caption', shown_now, repr(accessibility().get('captions')))
    quiet()
    set_room_settings(reduced_motion=False)
    leave_all()


def s_room_change():
    window = now_window('midnight-library')
    set_room_settings(captions=True)
    speak(SPOKEN, 30)
    before = wait_for(lambda: bool(caption_labels(window, SPOKEN)), 1.5)
    enter_room('night-drive')
    pump(.7)
    check('K8a entering another room removes the previous room\'s caption at once',
          before and not caption_labels(window, SPOKEN), repr({'before': before, 'after': bool(caption_labels(window, SPOKEN))}))
    late = 'This arrives long after you left the library.'
    gate = threading.Event()
    original = backend.start_presenter
    backend.start_presenter = lambda *a, **k: (gate.wait(10), original(*a, **k))[1]
    try:
        speak(late, 4, wait_unit=False)
        pump(.3)
        enter_room('northern-quiet')
        pump(.5)
        gate.set()
        seen = []
        for _ in range(12):
            pump(.25)
            seen.append(bool(caption_labels(window, late)))
    finally:
        backend.start_presenter = original
        gate.set()
    check('K8b presenter text that starts after the room changed (a late arrival) is never shown', before and not any(seen), repr({'captions_worked_before': before, 'seen': seen}))
    quiet()
    fresh = 'Welcome to the northern quiet.'
    speak(fresh, 20)
    shown_new = wait_for(lambda: bool(caption_labels(window, fresh)), 1.5)
    check('K8c a segment spoken in the new room shows its own words', shown_new, repr(accessibility().get('captions')))
    quiet()
    leave_all()


def s_fit():
    results = {}
    for (width, height), text, name in (((1200, 800), TYPICAL, 'typical 1200'), ((800, 600), TYPICAL, 'typical 800'),
                                        ((1200, 800), LONG, 'long 1200')):
        leave_all()
        set_room_settings(captions=True)
        enter_room('midnight-library')
        speak(text, 60)
        window = launch(width, height)
        goto(window, 'now')
        pump(1.5)
        wake(window)
        pump(.3)
        labels = caption_labels(window, text)
        label = labels[0] if labels else None
        info = {'shown': bool(label)}
        if label is not None:
            info['inside'] = within(label, window)
            info['ellipsized'] = bool(label.get_layout().is_ellipsized()) if hasattr(label, 'get_layout') else None
            info['covers'] = overlaps_controls(label, window)
            carried = text in {t for w in walk(window) for t in accessible_texts(w)} or bool(labels)
            info['full_text_available'] = carried
        results[name] = info
        quiet()
    typical = lambda r: r.get('shown') and r.get('inside') and not r.get('ellipsized') and not r.get('covers')
    check('K9a a 300-character caption is fully visible on Now at 1200x800: inside the window, not truncated, off the controls',
          typical(results['typical 1200']), repr(results['typical 1200']))
    check('K9b a 300-character caption is fully visible on Now at 800x600: inside the window, not truncated, off the controls',
          typical(results['typical 800']), repr(results['typical 800']))
    r = results['long 1200']
    check('K9c a 1600-character caption stays inside the window and off the controls, and its full text stays available to a screen reader',
          r.get('shown') and r.get('inside') and not r.get('covers') and r.get('full_text_available'), repr(r))
    leave_all()


def contrast_rooms(label_text, reduced):
    set_room_settings(captions=True, reduced_motion=reduced)
    worst, failed, others = {}, [], {}
    for room in ROOMS:
        window = now_window(room)
        speak(SPOKEN, 30)
        wait_for(lambda: bool(caption_labels(window, SPOKEN)), 1.5)
        wake(window)
        body = [w for w in text_labels(window) if not in_mix(w) and not any(isinstance(p, Adw.HeaderBar) for p in ancestors(w))]
        found = contrast_of(window, body)
        caption = [c for t, c in found if t == SPOKEN]
        rest = [c for t, c in found if t != SPOKEN]
        worst[room] = (caption[0] if caption else None)
        others[room] = min(rest) if rest else None
        if not caption or caption[0] < 4.5:
            failed.append((room, caption))
        quiet()
    return worst, failed, others


def s_contrast():
    worst, failed, others = contrast_rooms(SPOKEN, reduced=False)
    check('C1 the caption text measures 4.5:1 or more against the scene behind it in each of the nine rooms (1200x800)',
          not failed and len(worst) == len(ROOMS), repr(failed or worst))
    low = {room: v for room, v in others.items() if v is not None and v < 4.5}
    check('C2 the other text on Now keeps 4.5:1 with a caption showing (nine rooms)', not low, repr(low or others))
    worst, failed, _ = contrast_rooms(SPOKEN, reduced=True)
    check('C3 the caption text measures 4.5:1 or more in each of the nine rooms with reduced motion on (the still picture)',
          not failed and len(worst) == len(ROOMS), repr(failed or worst))
    set_room_settings(reduced_motion=False)
    leave_all()


def main():
    build_app()
    selected = [x for x in args.only.split(',') if x]
    for fn in [f for f in (s_descriptions, s_captions, s_timing_and_motion, s_room_change, s_fit, s_contrast)
               if not selected or f.__name__ in selected]:
        print('==', fn.__name__, flush=True)
        scenario(fn)
    close_windows()


try:
    main()
except Exception:
    traceback.print_exc()
    check('acceptance run completed', False, traceback.format_exc()[-600:])
finally:
    (output / 'o16a-acceptance.json').write_text(json.dumps(RESULTS, indent=2))
    failed = [r for r in RESULTS if not r['pass']]
    print(f'{len(RESULTS) - len(failed)} passed, {len(failed)} failed')
    os._exit(1 if failed else 0)
