"""AMB acceptance in the real window: the room is the home, and the mechanics are demoted.

Written by the independent acceptance author from docs/plans/listening-room-amb.md, before the implementation.
Real GTK on a private Xvfb with its own D-Bus (o6_env re-executes this file there), the real session controller on
the session test double, and fixture providers. Nothing reaches the network, the desktop session, the real
configuration or real credentials.

Scenarios, in this order, in one window at 1200x800:
  cold     nothing is on and nothing ever played: where the launch lands, and what asking for Now does (criterion 2)
  first    a library track is played from Music with no room on: the room it joins, its name and scene, Now after
           the idle timeout, the mini player at 360 px, and "Keep it going" (criteria 3-5, 7-10)
  room     a built-in room is on: the switcher, Now as a destination, music that joins the room, Now after the idle
           timeout with a caption, the mini player at 360 px (criteria 1, 3, 4, 6, 10)
  sound    the Sound sheet of that room (criterion 13)
  music    the Music index: scopes, More sources, Played (criteria 11, 15)
  station  a saved station's page: Feel, Presenter, Fine-tune (criterion 12)
  prefs    Preferences: Advanced (criterion 14)
  launch   a new window while a room is on (criterion 1)
and at the end the words seen on every surface (criterion 16), the counts (criterion 17) and what browsing sent.

Reads by meaning where the plan leaves the surface open:
  * "Shown" is a widget that is mapped, child-visible and whose opacity, multiplied up its ancestors, is above 0.05.
    A widget hidden by CSS alone still counts as shown (see the plan, "What the oracles bind").
  * A control's name is its label (or the text of the labels inside it), else its tooltip. A toggle of an
    Adw.ToggleGroup is a control named by its label.
  * "Now shows X" is X as the whole text of a shown label of the window, with no dialog open.
  * "In words" is a text of at least three words that was not on screen before.
  * The switcher is the group of toggles that holds the one named "Rooms".
  * A row of the Sound sheet is the largest container around a layer's title that holds no other layer's title.
Seams bound (they exist on main and other probes bind them): window.show_rooms(), show_listen(), show_now(),
open_mix(), open_preferences(), current_page(), kick_idle(), get_visible_dialog(); window.listen.tune_library(item),
tune_radio(item), show_station(station), show_index(); next_window.IDLE_MS; next_model.scene_assets(active, presets);
the action win.show-now; the session's snapshot (active.name, active.picture, layers.music, layers.atmosphere).
Author-set limits: AMBIENT_S (the idle timeout + 1.5 s), BACK_S 1, KEEP_S 12, ART_R 0.30, DARK 0.75, GONE 0.25.

Writes OUTPUT/amb-acceptance.json (judged by acceptance_verdict.py against expected/amb.checks), amb-metrics.json
and screenshots.
    scripts/listening-dev.sh acceptance OUT amb
"""
import copy
import json
import os
from pathlib import Path
import re
import sys
import time
import traceback
import warnings

sys.path.insert(0, str(Path(__file__).resolve().parent))
import o6_env  # noqa: E402  (re-executes this file on Xvfb when there is no private display yet)

ENV = o6_env.Env(__doc__, default_output='/tmp/listening-amb', extra_args={'--repo': {'default': None}})
RESULTS = []
warnings.simplefilter('ignore', DeprecationWarning)      # Pillow's getdata, in the screenshot oracles
BACK_S, KEEP_S, ART_R, DARK, GONE = 1., 12., .30, .75, .25
TRACK = o6_env.TRACKS[0]
ROOM_ID = 'midnight-library'
RAIN = {'kind': 'local', 'source_id': 'rain-glass', 'volume': 20, 'muted': False, 'window_open': 35}
CAPTION = 'That was a nocturne for the late hours, and the rain keeps time with it.'
STATION = {'name': 'Late reading', 'sources': [{'source_id': 'library', 'reference': copy.deepcopy(TRACK)}],
           'fallbacks': [], 'preferences': {}, 'end_policy': 'stop', 'arc': 'none', 'generation': {'kind': 'audiomuse'}}
MOODS = ('Energy', 'Familiarity', 'Voices', 'Range', 'Over time', 'When it runs out')
LAYERS = ('Music', 'Ambience', 'Scene', 'Presenter')
STARTING = {'enter', 'music', 'online', 'link', 'station.start', 'station.replay', 'station.play_next', 'resume',
            'return', 'leave', 'stop', 'quiet', 'transport', 'layer', 'video', 'station.save', 'station.update',
            'station.delete', 'atmosphere', 'picture'}

# Every check this probe makes, in order. A check that a crash kept from running is recorded as failed, so the
# list judged by acceptance_verdict.py is the same on every build.
CHECKS = {
    'P0': 'P0 nothing is on at launch and the window opens on Rooms (probe premise; criterion 2)',
    'H1': 'H1 with no room on, asking for Now (the Ctrl+3 action) is answered on the page, in words, not by a toast alone',
    'H2': 'H2 with no room on, the switcher has no dead Now: it is absent or insensitive, or pressing it shows words on the page',
    'H3': 'H3 asking for Now with no room on starts nothing',
    'P1': 'P1 a library track played from Music with no room on plays (probe premise)',
    'R1': 'R1 music started with no room on is in a room with a name of its own: not the track, its artist or its album, and not a generic name',
    'R2': 'R2 Now shows that room name, and the music as a separate line',
    'R3': 'R3 that room has a scene of its own: the session\'s room has a scene, and its still exists',
    'R4': 'R4 Now shows that scene (screenshot: the still is recognisable and the window is not a dark panel)',
    'R5': 'R5 Now has no standing "Choose a scene"',
    'I1f': 'I1 (music-first room) after the idle timeout no control is shown on Now',
    'I2f': 'I2 (music-first room) after the idle timeout the only words shown are the room name',
    'I3f': 'I3 (music-first room) after the idle timeout the room name is still shown',
    'I4f': 'I4 (music-first room) screenshot: what drew the chip, the music line and the controls at rest is gone after the idle timeout',
    'I5f': 'I5 (music-first room) any input brings the controls back within 1 s',
    'N1f': 'N1 (music-first room) at 360 px the mini player shows the room\'s art (screenshot: its still is recognisable)',
    'N2f': 'N2 (music-first room) at 360 px the mini player is not a dark panel (screenshot, against G1)',
    'N3f': 'N3 (music-first room) at 360 px the mini player names the room',
    'K1': 'K1 while the last item of finite music plays, Now offers "Keep it going"',
    'K2': 'K2 after "Keep it going", the music goes on past the end of the track',
    'K3': 'K3 "Keep it going" saves no station',
    'K4': 'K4 finite music that ends unanswered is never silent and unexplained: it goes on, or Now says in words that it ended and keeps offering "Keep it going" past the idle timeout',
    'P2': 'P2 the built-in room is on under its own name (probe premise)',
    'S1': 'S1 on Rooms, with a room on, the switcher offers Rooms, Now and Music, in that order',
    'S2': 'S2 on Music, with a room on, the switcher offers Rooms, Now and Music, in that order',
    'S3': 'S3 pressing Now in the switcher shows the room',
    'J1': 'J1 music started while a room is on joins it: the room keeps its name',
    'J2': 'J2 ... and its scene',
    'J3': 'J3 ... and Now shows the new music as the music line, not as the room\'s name',
    'I1r': 'I1 (built-in room) after the idle timeout no control is shown on Now',
    'I2r': 'I2 (built-in room) after the idle timeout the only words shown are the room name',
    'I3r': 'I3 (built-in room) after the idle timeout the room name is still shown',
    'I4r': 'I4 (built-in room) screenshot: what drew the chip, the music line and the controls at rest is gone after the idle timeout',
    'I5r': 'I5 (built-in room) any input brings the controls back within 1 s',
    'I6': 'I6 with captions on, the caption is shown after the idle timeout, beside the room name and nothing else',
    'N1r': 'N1 (built-in room) at 360 px the mini player shows the room\'s art (screenshot: its still is recognisable)',
    'N2r': 'N2 (built-in room) at 360 px the mini player is not a dark panel (screenshot, against G1)',
    'N3r': 'N3 (built-in room) at 360 px the mini player names the room',
    'U1': 'U1 a control named Sound on Now opens the sheet, and the sheet is titled Sound',
    'U2': 'U2 the sheet has rows Music, Ambience and Scene',
    'U3': 'U3 no control in the sheet is named Stop, Mute or Unmute',
    'U4': 'U4 each row shows at most four controls at rest (off/on, a level, change, more; an outdoor ambience adds its Window), and Scene has no level',
    'U5': 'U5 the Music row has one off/on control: it silences the music alone, and brings it back',
    'U6': 'U6 the Ambience row has one off/on control: it silences the ambience alone, and brings it back',
    'U7': 'U7 no platform caveat or placement word (Hyprland, Workspace 9, On top) is shown in the sheet at rest',
    'M1': 'M1 the Music index has exactly four scopes: All, Stations, Library, Radio',
    'M2': 'M2 ... and beside them one control, "More sources", and nothing else',
    'M3': 'M3 More sources offers YouTube, Live channels and World radio',
    'M4': 'M4 Speakers is still offered, under More sources',
    'M5': 'M5 choosing YouTube under More sources shows the YouTube search, in words',
    'D1': 'D1 after something played, the Music index offers a control named Played',
    'D2': 'D2 nothing on the Music index is named History',
    'D3': 'D3 Played opens a page headed Played that lists what played',
    'D4': 'D4 the Played page holds the marks too (a section or control for what was marked or remembered)',
    'D5': 'D5 the Music index and the Played page speak to "you": no heading or sentence says "I"',
    'T1': 'T1 the station page shows Feel, with Calm, Steady and Lively',
    'T2': 'T2 the station page shows Presenter, with one off/on control',
    'T3': 'T3 at rest the station page shows no mood row (Energy, Familiarity, Voices, Range, Over time, When it runs out), no fallbacks and no "up next"',
    'T4': 'T4 "Fine-tune…" shows the six mood rows',
    'T5': 'T5 choosing a Feel changes the station and starts nothing',
    'F1': 'F1 Preferences has an Advanced page and no Recordings page',
    'F2': 'F2 AcoustID and bulk enrichment are on Advanced, and AcoustID is on no other page',
    'L1': 'L1 a window opened while a room is on opens on Now',
    'V1': 'V1 no surface shows "Your listening room" (words, tooltips, and the session\'s name of the room)',
    'V2': 'V2 no surface names a place "Listen": the place is Music',
    'V3': 'V3 no surface names the sheet "Mix": it is Sound',
    'V4': 'V4 the keyboard shortcuts are grouped under Music and Sound, not Listen and Mix',
    'X1': 'X1 the controls shown at rest on Now, Sound and the Music index were counted (review metric, criterion 17)',
    'G1': 'G1 browsing (the switcher, Now, Sound, More sources, Played, Fine-tune, Preferences) sent no command that starts or stops anything',
}
SWEEPS, BROWSED, METRICS = {}, [], {}


def check(key, ok, detail=''):
    name = CHECKS[key]
    RESULTS.append({'criterion': name, 'pass': bool(ok), 'detail': str(detail)[:900]})
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else ': ' + str(detail)[:900]), flush=True)


# ---------------------------------------------------------------------------------------------- reading the window

def roots(env):
    found = [w for w in env.app.get_windows() if w.get_visible()]
    for window in list(found):
        dialog = getattr(window, 'get_visible_dialog', lambda: None)()
        if dialog is not None:
            found.append(dialog)
    return found


def walk(env, root=None, into=lambda widget: True):
    """Every widget under the roots, once; ``into`` says whether to go inside one."""
    seen = set()

    def visit(widget):
        if hash(widget) in seen:
            return
        seen.add(hash(widget))
        yield widget
        if not into(widget):
            return
        child = widget.get_first_child()
        while child:
            yield from visit(child)
            child = child.get_next_sibling()
    for item in ([root] if root is not None else roots(env)):
        yield from visit(item)


def opacity(widget):
    value = widget.get_opacity()
    parent = widget.get_parent()
    while parent is not None:
        value *= parent.get_opacity()
        parent = parent.get_parent()
    return value


def shown(widget):
    return bool(widget.get_mapped() and widget.get_child_visible() and opacity(widget) > .05)


def kind_of(env, widget):
    """What a widget is to a listener: 'group', 'menu', 'button', 'switch', 'level', 'entry', 'row' or None."""
    Gtk, Adw = env.Gtk, env.Adw
    name = type(widget).__name__
    if isinstance(widget, getattr(Adw, 'ToggleGroup', ())):
        return 'group'
    if isinstance(widget, Gtk.MenuButton) or isinstance(widget, getattr(Adw, 'SplitButton', ())):
        return 'menu'
    if isinstance(widget, Gtk.Button) or name == 'ModelButton':
        return 'button'
    if isinstance(widget, (Gtk.Switch, Gtk.CheckButton)):
        return 'switch'
    if isinstance(widget, (Gtk.Scale, Gtk.SpinButton)):
        return 'level'
    if isinstance(widget, (Gtk.Entry, Gtk.SearchEntry, Gtk.DropDown, Gtk.Expander)):
        return 'entry'
    if isinstance(widget, Gtk.FlowBoxChild) or (isinstance(widget, Gtk.ListBoxRow) and widget.get_activatable()):
        return 'row'
    return None


def caption(env, widget):
    text = None
    for getter in ('get_label', 'get_title'):
        try:
            text = getattr(widget, getter, lambda: None)()
        except TypeError:
            text = None
        if isinstance(text, str) and text.strip():
            return text.strip()
    if type(widget).__name__ == 'ModelButton':
        try:
            return (widget.get_property('text') or '').strip()
        except TypeError:
            return ''
    texts = []
    for inner in walk(env, widget, lambda w: not isinstance(w, env.Gtk.Popover)):
        if isinstance(inner, env.Gtk.Label) and inner.get_text() and inner.get_text() not in texts:
            texts.append(inner.get_text())
    return ' '.join(texts).strip()


class Control:
    def __init__(self, env, widget, kind, name=None, index=None):
        self.env, self.widget, self.kind, self.index = env, widget, kind, index
        self.name = caption(env, widget) if name is None else name
        self.tip = (widget.get_tooltip_text() or '').strip() if index is None else ''

    def called(self, pattern):
        return any(re.fullmatch(pattern, text) for text in (self.name, self.tip) if text)

    def mentions(self, pattern):
        return any(re.search(pattern, text) for text in (self.name, self.tip) if text)

    def usable(self):
        return self.widget.get_sensitive()

    def box(self, window):
        ok, rect = self.widget.compute_bounds(window)
        if not ok:
            return None
        return (rect.get_x() + (self.index or 0) * .001, rect.get_y(), rect.get_width(), rect.get_height())

    def press(self):
        widget, env = self.widget, self.env
        if self.kind == 'toggle':
            widget.set_active(self.index)
        elif isinstance(widget, env.Gtk.MenuButton):
            widget.popup()
        elif isinstance(widget, env.Gtk.Switch):
            widget.activate()
        elif isinstance(widget, env.Gtk.CheckButton):
            widget.set_active(not widget.get_active())
        elif isinstance(widget, env.Gtk.Expander):
            widget.set_expanded(not widget.get_expanded())
        elif env.GObject.signal_lookup('clicked', type(widget)):
            widget.emit('clicked')
        else:
            widget.activate()
        env.pump(.6)

    def __repr__(self):
        return '%s:%s' % (self.kind, self.name or self.tip)


def controls(env, root=None, nested=True, only=None):
    """The shown controls. ``nested`` False stops at the outermost control (a count of what a listener sees);
    True also lists controls inside controls (so a button in a row is found). ``only`` keeps the given widgets."""
    found = []

    def into(widget):
        kind = kind_of(env, widget)
        return kind != 'group' and (nested or kind is None or widget is root)
    for widget in walk(env, root, into):
        if widget is root or not shown(widget) or (only is not None and hash(widget) not in only):
            continue
        kind = kind_of(env, widget)
        if kind == 'group':
            for index in range(widget.get_n_toggles()):
                found.append(Control(env, widget, 'toggle', widget.get_toggle(index).get_label() or '', index))
        elif kind:
            found.append(Control(env, widget, kind))
    return found


def labels(env, root=None, only=None):
    """(text, widget) of every shown label with words."""
    return [(w.get_text().strip(), w) for w in walk(env, root)
            if isinstance(w, env.Gtk.Label) and w.get_text().strip() and shown(w) and (only is None or hash(w) in only)]


def said(env):
    """What the window says of itself: the shown labels that are not the name of a control."""
    found = set()
    for text, widget in labels(env):
        parent = widget.get_parent()
        while parent is not None and kind_of(env, parent) not in ('button', 'menu'):
            parent = parent.get_parent()
        if parent is None:
            found.add(text)
    return found


def words_shown(env):
    return {text for text, _widget in labels(env)}


def every_text(env):
    """Labels, the names of controls and tooltips: everything a listener can read on what is shown."""
    found = set(words_shown(env))
    for widget in walk(env):
        if shown(widget):
            for getter in ('get_tooltip_text', 'get_title', 'get_subtitle', 'get_description', 'get_placeholder_text'):
                try:
                    value = getattr(widget, getter, lambda: None)()
                except TypeError:
                    continue
                if isinstance(value, str) and value.strip():
                    found.add(value.strip())
    for control in controls(env):
        found.update(text for text in (control.name, control.tip) if text)
    return found


def sweep(env, surface):
    SWEEPS.setdefault(surface, set()).update(every_text(env))


def shown_ids(env):
    return {hash(w) for w in walk(env) if shown(w)}


def sentences(texts):
    return [t for t in texts if len(re.findall(r'[A-Za-z]{2,}', t)) >= 3]


def in_toast(widget):
    while widget is not None:
        if 'Toast' in type(widget).__name__ and 'Overlay' not in type(widget).__name__:
            return True
        widget = widget.get_parent()
    return False


def wait(env, condition, limit, step=.15):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if condition():
            return True
        env.pump(step)
    return bool(condition())


def named(env, pattern, **kwargs):
    return [c for c in controls(env, **kwargs) if c.called(pattern)]


def switcher(env):
    """The names of the switcher's targets in order, and the targets: the toggles grouped with "Rooms"."""
    Gtk = env.Gtk
    found = controls(env)
    for control in found:
        if control.kind == 'toggle' and control.name == 'Rooms':
            group = [c for c in found if c.widget is control.widget]
            return [c.name for c in group], group
    rooms = [c for c in found if isinstance(c.widget, Gtk.ToggleButton) and c.name == 'Rooms']
    if not rooms:
        return [], []
    parent = rooms[0].widget.get_parent()
    while parent is not None:
        inside = {hash(w) for w in walk(env, parent)}
        group = [c for c in found if isinstance(c.widget, Gtk.ToggleButton) and c.name and hash(c.widget) in inside]
        if len(group) > 1:
            window = rooms[0].widget.get_root()
            group.sort(key=lambda c: (c.box(window) or (0,))[0])
            return [c.name for c in group], group
        parent = parent.get_parent()
    return ['Rooms'], rooms


def session(env):
    return env.controller.snapshot()


def active(env):
    return session(env).get('active') or {}


def layer(env, name):
    return (session(env).get('layers') or {}).get(name) or {}


def generic(name):
    return (name or '').strip().lower() in ('', 'your listening room', 'listening room', 'untitled', 'room', 'your room')


def still_of(env, window):
    """The still of the session's room scene, as a file, or None: the room has no scene, or no still."""
    room = active(env)
    picture = room.get('picture') or {}
    if not picture.get('enabled') or not picture.get('preset_id'):
        return None
    import next_model
    assets = next_model.scene_assets(room, getattr(window, 'presets', None) or [])
    path = assets.get('still') or assets.get('poster')
    if isinstance(path, str) and path.startswith('file://'):
        path = path[7:]
    return path if path and os.path.exists(path) else None


def quiet(env, action):
    """Run a piece of browsing and keep what it sent."""
    before = len(env.log)
    try:
        return action()
    finally:
        BROWSED.extend(entry for entry in env.commands(before) if entry[0] in STARTING)


def end_track(env):
    """The playing track reaches its end, as mpv reports it (end of file, paused at the end)."""
    env.backend.state['music']['status'] = 'Paused'
    env.backend.media = {'eof_reached': True, 'seekable': True, 'position': 100, 'duration': 100}
    env.controller.refresh()
    env.settle(2.)


def resize(env, window, width, height):
    window.set_default_size(width, height)
    env.pump(1.5)
    got = (window.get_width(), window.get_height())
    if got != (width, height):
        window.set_default_size(width + (width - got[0]), height + (height - got[1]))
        env.pump(1.)


def dismiss(env, window):
    dialog = window.get_visible_dialog()
    if dialog is not None:
        dialog.force_close()
    for widget in walk(env):
        if isinstance(widget, env.Gtk.Popover) and widget.get_mapped():
            widget.popdown()
    env.pump(.5)


# ---------------------------------------------------------------------------------------------- reading screenshots

def features(image, size):
    """Where the picture is lighter or darker than its surroundings, between the title and the controls: a coarse
    grid of signs, so that a scrim, dimming and the brightness of text do not decide the answer."""
    from PIL import Image, ImageFilter
    small = image.convert('L').resize(size, Image.BILINEAR)
    blur = small.filter(ImageFilter.BoxBlur(max(2, size[0] // 8)))
    data = [(1 if a - b > 1 else -1 if a - b < -1 else 0) for a, b in zip(small.getdata(), blur.getdata())]
    width, height = size
    return data[width * round(height * .15):width * round(height * .80)]


def pearson(a, b):
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    va, vb = sum((x - ma) ** 2 for x in a), sum((y - mb) ** 2 for y in b)
    if not va or not vb:
        return 0.
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (va * vb) ** .5


def likeness(shot, still):
    """How well the still is recognised in the screenshot: the best correlation of their features over the crops a
    cover fit could show (33 places along the cut axis, at three zooms). Measured on main 74ac876: the room's own
    still scores 0.68 on Now at 1200x800 and 0.33 in the mini player at 360 px; another room's still, or a black
    panel, scores at most 0.27."""
    from PIL import Image
    with Image.open(shot) as image, Image.open(still) as art:
        image, art = image.convert('RGB'), art.convert('RGB')
        want = image.width / image.height
        size = (36, max(8, round(36 / want))) if want < 1 else (48, max(8, round(48 / want)))
        target, best = features(image, size), -1.
        for zoom in (1., 1.1, 1.25):
            if art.width / art.height > want:
                high = art.height / zoom
                wide = high * want
            else:
                wide = art.width / zoom
                high = wide / want
            for across in range(33):
                for down in range(5 if zoom > 1 else 1):
                    left = (art.width - wide) * across / 32
                    top = (art.height - high) * (down / 4 if zoom > 1 else .5)
                    crop = art.crop((int(left), int(top), int(left + wide), int(top + high)))
                    best = max(best, pearson(target, features(crop, size)))
        return best


def dark_share(shot):
    """The share of the window that is nearly black (below 14 of 255). G1 (the black mini player): 0.90."""
    from PIL import Image
    with Image.open(shot) as image:
        data = list(image.convert('L').resize((90, 120)).getdata())
    return sum(1 for value in data if value < 14) / len(data)


def white_count(image, box):
    x, y, w, h = [int(round(v)) for v in box]
    region = image.crop((max(0, x), max(0, y), min(image.width, x + w), min(image.height, y + h)))
    return sum(1 for r, g, b in region.getdata() if r > 215 and g > 215 and b > 215)


# ---------------------------------------------------------------------------------------------- scenarios

def scenario_cold(env, window):
    snapshot = session(env)
    names, _targets = switcher(env)
    check('P0', not snapshot.get('active') and window.current_page() != 'now' and 'Rooms' in names,
          'active %r, page %r, switcher %r' % (bool(snapshot.get('active')), window.current_page(), names))
    sweep(env, 'Rooms, nothing on')
    env.shot(window, 'amb-01-rooms-nothing-on')
    before, sent = words_shown(env), len(env.log)
    window.activate_action('win.show-now')
    env.pump(1.)
    fresh = [(text, widget) for text, widget in labels(env) if text not in before]
    on_page = sentences(text for text, widget in fresh if not in_toast(widget))
    check('H1', bool(on_page), 'new on the page: %r; in a toast: %r'
          % ([t for t, w in fresh if not in_toast(w)][:5], [t for t, w in fresh if in_toast(w)][:3]))
    env.shot(window, 'amb-02-now-asked-nothing-on')
    window.show_rooms()
    env.pump(3.5)        # a toast of the old answer goes
    names, targets = switcher(env)
    target = next((c for c in targets if c.name == 'Now'), None)
    if target is None or not target.usable():
        check('H2', True)
    else:
        before = words_shown(env)
        target.press()
        fresh = [(text, widget) for text, widget in labels(env) if text not in before]
        check('H2', bool(sentences(text for text, widget in fresh if not in_toast(widget))), [t for t, _w in fresh][:6])
    started = [entry for entry in env.commands(sent) if entry[0] in STARTING]
    check('H3', not started and not session(env).get('active'), started)
    window.show_rooms()
    env.pump(.5)


def ambient(env, window, suffix, tag, caption_text=None):
    """Now at rest, then after the idle timeout. I1-I5 for one room (I6 with a caption)."""
    limit = env.next_window.IDLE_MS / 1000 + 1.5
    window.show_now()
    wait(env, lambda: not any(in_toast(widget) for _text, widget in labels(env)), 15)    # a toast holds the controls
    window.kick_idle()
    env.pump(1.)
    name = active(env).get('name') or ''
    rest_shot = env.shot(window, 'amb-%s-now-at-rest' % tag)
    rest_controls = controls(env, nested=False)
    chrome = [(repr(c), c.box(window)) for c in rest_controls]
    chrome += [(text, Control(env, widget, 'label', text).box(window)) for text, widget in labels(env) if text != name]
    if not caption_text:
        sweep(env, 'Now (%s)' % suffix)
    env.caption = caption_text
    env.pump(limit if not caption_text else 1.5)
    if caption_text:        # a new caption is a change worth seeing: the controls may come back, then go again
        env.pump(limit)
    idle_shot = env.shot(window, 'amb-%s-now-after-idle%s' % (tag, '-caption' if caption_text else ''))
    left = controls(env, nested=False)
    words = words_shown(env)
    if caption_text:
        check('I6', caption_text in words and not left and words <= {name, caption_text},
              'words %r; controls %r' % (sorted(words)[:8], left[:6]))
        env.caption = None
        window.kick_idle()
        env.pump(1.)
        return
    check('I1' + suffix[0], not left, 'still shown: %r' % left[:10])
    check('I2' + suffix[0], bool(name) and words <= {name}, 'room %r; shown %r' % (name, sorted(words)[:10]))
    check('I3' + suffix[0], bool(name) and name in words, 'room %r; shown %r' % (name, sorted(words)[:6]))
    from PIL import Image
    with Image.open(rest_shot) as before, Image.open(idle_shot) as after:
        before, after = before.convert('RGB'), after.convert('RGB')
        stays, measured = [], 0
        for what, box in chrome:
            if not box or box[2] < 4 or box[3] < 4:
                continue
            was = white_count(before, box)
            if was < 40:
                continue
            measured += 1
            now = white_count(after, box)
            if now > GONE * was:
                stays.append('%s %d of %d px' % (what, now, was))
    check('I4' + suffix[0], measured >= 3 and not stays, 'measured %d; still drawn: %r' % (measured, stays[:8]))
    window.kick_idle()
    back = wait(env, lambda: len(controls(env, nested=False)) >= max(3, len(rest_controls) - 2), BACK_S)
    check('I5' + suffix[0], back, 'shown %r; at rest %r' % (controls(env, nested=False)[:8], rest_controls[:8]))


def mini(env, window, suffix, tag):
    name = active(env).get('name') or ''
    still = still_of(env, window)
    resize(env, window, 360, 720)
    shot = env.shot(window, 'amb-%s-mini-360' % tag)
    sweep(env, 'mini player at 360 px (%s)' % suffix)
    words = words_shown(env)
    alike = likeness(shot, still) if still else None
    check('N1' + suffix[0], alike is not None and alike >= ART_R,
          'the room has no scene with a still' if still is None else 'likeness %.2f, need %.2f' % (alike, ART_R))
    share = dark_share(shot)
    check('N2' + suffix[0], share < DARK, '%.0f%% of the window is darker than 14 of 255' % (share * 100))
    check('N3' + suffix[0], bool(name) and not generic(name) and name in words, 'room %r; shown %r' % (name, sorted(words)[:8]))
    resize(env, window, 1200, 800)
    window.show_now()
    env.pump(1.)


def keep_going(env):
    return [c for c in controls(env) if c.mentions(r'(?i)\bkeep (it )?going\b') and c.usable()]


def scenario_first(env, window):
    window.show_listen()
    env.pump(.6)
    window.listen.tune_library(copy.deepcopy(TRACK))
    env.settle(2.5)
    window.show_now()
    env.pump(1.)
    music = layer(env, 'music')
    check('P1', music.get('status') == 'Playing' and bool(active(env)), music)
    room = active(env)
    name = room.get('name') or ''
    taken = {TRACK['name'], TRACK['artist'], TRACK['album']}
    check('R1', bool(name) and not generic(name) and name not in taken, 'the session calls the room %r' % name)
    words = words_shown(env)
    line = [text for text in words if TRACK['name'] in text and text != name]
    check('R2', bool(name) and not generic(name) and name in words and bool(line),
          'room %r; shown %r' % (name, sorted(words)[:10]))
    still = still_of(env, window)
    check('R3', still is not None, 'the room\'s picture is %r' % (room.get('picture'),))
    shot = env.shot(window, 'amb-first-now')
    alike, share = (likeness(shot, still) if still else None), dark_share(shot)
    check('R4', alike is not None and alike >= ART_R and share < DARK,
          ('the room has no scene with a still' if still is None else 'likeness %.2f, need %.2f' % (alike, ART_R))
          + '; %.0f%% dark' % (share * 100))
    pills = [c for c in controls(env) if c.mentions(r'(?i)choose a scene')]
    check('R5', not pills, pills)
    ambient(env, window, 'first', 'first')
    mini(env, window, 'first', 'first')
    # Keep it going: the track is the whole of what was started, so it is the last item while it plays.
    window.kick_idle()
    env.pump(.6)
    offer = keep_going(env)
    env.shot(window, 'amb-first-keep-it-going')
    check('K1', bool(offer), 'controls on Now: %r' % controls(env)[:14])
    stations = [s['id'] for s in env.controller.stations()]
    if offer:
        offer[0].press()
        env.settle(1.)
        end_track(env)
        on = wait(env, lambda: layer(env, 'music').get('status') == 'Playing', KEEP_S)
        check('K2', on, layer(env, 'music'))
        check('K3', [s['id'] for s in env.controller.stations()] == stations, env.controller.stations())
    else:
        check('K2', False, 'there is no "Keep it going" to press')
        check('K3', False, 'there is no "Keep it going" to press')
    # Unanswered: the same track again, and nobody presses anything.
    window.listen.tune_library(copy.deepcopy(TRACK))
    env.settle(2.5)
    window.show_now()
    env.pump(1.)
    before = words_shown(env)
    end_track(env)

    def answered():
        if layer(env, 'music').get('status') == 'Playing':
            return 'plays'
        told = [t for t in sentences(words_shown(env) - before) if re.search(r'(?i)ended|finished|came to an end|is over', t)]
        return 'told' if told and keep_going(env) else None
    first = wait(env, answered, KEEP_S) and answered()
    env.pump(env.next_window.IDLE_MS / 1000 + 1.5)
    later = answered()
    env.shot(window, 'amb-first-ended-unanswered')
    check('K4', bool(first) and bool(later), 'after the end: %r; past the idle timeout: %r; music %r; new words %r'
          % (first, later, layer(env, 'music').get('status'), sorted(words_shown(env) - before)[:5]))
    window.kick_idle()
    env.service.execute('leave', {'fade_seconds': 0})
    env.settle(1.5)
    window.show_rooms()
    env.pump(1.)
    sweep(env, 'Rooms, after the music-first room')
    env.shot(window, 'amb-first-rooms-after')


def scenario_room(env, window):
    env.service.execute('enter', {'room_id': ROOM_ID, 'with_view': True, 'atmosphere': dict(RAIN)})
    env.settle(2.5)
    room = active(env)
    name, scene = room.get('name') or '', (room.get('picture') or {}).get('preset_id')
    check('P2', room.get('room_id') == ROOM_ID and bool(name) and not generic(name), room)
    quiet(env, lambda: (window.show_rooms(), env.pump(1.)))
    sweep(env, 'Rooms, a room on')
    names, _targets = switcher(env)
    check('S1', names == ['Rooms', 'Now', 'Music'], names)
    env.shot(window, 'amb-room-rooms')
    quiet(env, lambda: (window.show_listen(), env.pump(1.)))
    names, targets = switcher(env)
    check('S2', names == ['Rooms', 'Now', 'Music'], names)
    target = next((c for c in targets if c.name == 'Now'), None)
    if target is not None:
        quiet(env, target.press)
    check('S3', target is not None and window.current_page() == 'now' and name in words_shown(env),
          'target %r; page %r; shown %r' % (target, window.current_page(), sorted(words_shown(env))[:6]))
    # Music joins the room.
    radio = next((i for i in getattr(window, 'radio', []) or [] if isinstance(i, dict) and i.get('kind') == 'radio'),
                 None) or copy.deepcopy(o6_env.WORLD[0])
    window.show_listen()
    env.pump(.5)
    window.listen.tune_radio(copy.deepcopy(radio))
    env.settle(2.5)
    window.show_now()
    env.pump(1.)
    room, words = active(env), words_shown(env)
    check('J1', room.get('name') == name and name in words, 'the session calls it %r; Now shows %r' % (room.get('name'), sorted(words)[:8]))
    check('J2', (room.get('picture') or {}).get('preset_id') == scene and (room.get('picture') or {}).get('enabled'),
          room.get('picture'))
    line = [text for text in words if radio['name'] in text and text != name]
    check('J3', bool(line) and layer(env, 'music').get('status') == 'Playing' and room.get('name') != radio['name'],
          'radio %r; shown %r' % (radio['name'], sorted(words)[:8]))
    METRICS['Now at rest'] = [repr(c) for c in controls(env, nested=False)]
    ambient(env, window, 'room', 'room')
    ambient(env, window, 'room', 'room', caption_text=CAPTION)
    mini(env, window, 'room', 'room')


def row_of(env, title, titles, only):
    """The largest container around the layer title that holds no other layer title."""
    found = [widget for text, widget in labels(env, only=only) if text == title]
    if not found:
        return None
    others = [widget for text, widget in labels(env, only=only) if text in titles and text != title]
    row, parent = found[0], found[0].get_parent()
    while parent is not None:
        inside = {hash(w) for w in walk(env, parent)}
        if any(hash(other) in inside for other in others):
            break
        row, parent = parent, parent.get_parent()
    return row


def off_on(env, row):
    """The row's off/on controls: a switch, or a button that says off, on, pause, play or resume."""
    return [c for c in controls(env, row) if c.kind == 'switch'
            or (c.kind == 'button' and c.mentions(r'(?i)\b(off|on|pause|play|resume)\b') and not c.mentions(r'(?i)next|skip|score'))]


def scenario_sound(env, window):
    window.show_now()
    window.kick_idle()
    env.pump(1.)
    before = shown_ids(env)
    opener = named(env, r'Sound')
    if opener:
        quiet(env, opener[0].press)
    else:
        quiet(env, lambda: (window.open_mix(), env.pump(.8)))
    env.pump(.6)
    sheet = shown_ids(env) - before
    sweep(env, 'Sound sheet')
    env.shot(window, 'amb-sound-sheet')
    titles = [text for text, _w in labels(env, only=sheet)]
    check('U1', bool(opener) and 'Sound' in titles, 'a control named Sound: %r; headings %r' % (opener, titles[:8]))
    check('U2', all(title in titles for title in ('Music', 'Ambience', 'Scene')), titles[:20])
    inside = controls(env, only=sheet)
    bad = [repr(c) for c in inside if c.mentions(r'(?i)\b(stop|mute|unmute)\b')]
    for control in inside:      # and what a row's menu holds while it is closed
        if isinstance(control.widget, env.Gtk.MenuButton) and control.widget.get_popover() is not None:
            bad += ['in the menu %r: %s' % (control, text) for text in dict.fromkeys(env.texts(control.widget.get_popover()))
                    if re.search(r'(?i)\b(stop|mute|unmute)\b', text)]
    check('U3', bool(inside) and not bad, bad)
    METRICS['Sound sheet'] = [repr(c) for c in controls(env, nested=False, only=sheet)]
    over, rows = [], {}
    for title in LAYERS:
        row = row_of(env, title, LAYERS, sheet)
        if row is None:
            continue
        rows[title] = row
        held = controls(env, row, nested=False)
        levels = [c for c in held if c.kind == 'level']
        allowed = 4 + (1 if any(c.mentions(r'(?i)window') for c in levels) else 0)
        if len(held) > allowed or (title == 'Scene' and levels):
            over.append('%s: %d %r' % (title, len(held), held))
    check('U4', len(rows) >= 3 and not over, over or 'rows found: %r' % list(rows))
    for key, title, name, other in (('U5', 'Music', 'music', 'atmosphere'), ('U6', 'Ambience', 'atmosphere', 'music')):
        row = rows.get(title)
        found = off_on(env, row) if row is not None else []
        if len(found) != 1 or layer(env, name).get('status') != 'Playing':
            check(key, False, 'off/on controls %r; %s is %r' % (found, name, layer(env, name).get('status')))
            continue
        kept = layer(env, other).get('status')
        found[0].press()
        env.settle(1.)
        off = layer(env, name).get('status') != 'Playing' and layer(env, other).get('status') == kept
        again = off_on(env, rows[title])
        if again:
            again[0].press()
            env.settle(1.5)
        check(key, off and layer(env, name).get('status') == 'Playing' and layer(env, other).get('status') == kept,
              'after off: silenced alone %r; after on: %s %r, %s %r'
              % (off, name, layer(env, name).get('status'), other, layer(env, other).get('status')))
    caveats = [text for text in every_text(env) if re.search(r'Hyprland|Workspace 9|\bOn top\b', text)]
    check('U7', bool(inside) and not caveats, caveats)
    sheet_widget = getattr(window, 'sheet', None)
    if sheet_widget is not None and hasattr(sheet_widget, 'set_open'):
        sheet_widget.set_open(False)
    dismiss(env, window)


def scope_row(env, window):
    """The names of the controls on the line of the scope "All", left to right."""
    found = [c for c in controls(env) if c.kind in ('toggle', 'button', 'menu') and c.name]
    anchor = next((c for c in found if c.name == 'All' and c.box(window)), None)
    if anchor is None:
        return []
    _x, top, _w, height = anchor.box(window)
    line = [c for c in found if c.box(window) and c.box(window)[1] < top + height and c.box(window)[1] + c.box(window)[3] > top]
    line.sort(key=lambda c: c.box(window)[0])
    return line


def scenario_music(env, window):
    quiet(env, lambda: (window.show_listen(), window.listen.show_index(), env.pump(1.2)))
    sweep(env, 'Music index')
    env.shot(window, 'amb-music-index')
    METRICS['Music index'] = [repr(c) for c in controls(env, nested=False)]
    line = scope_row(env, window)
    scopes = [c.name for c in line if c.kind == 'toggle']
    check('M1', scopes == ['All', 'Stations', 'Library', 'Radio'], scopes)
    rest = [c for c in line if c.kind != 'toggle']
    more = [c for c in rest if c.called(r'More sources…?')]
    check('M2', len(more) == 1 and len(rest) == 1 and scopes[:1] == ['All'], [repr(c) for c in line])
    before, names_before = shown_ids(env), {c.name for c in controls(env)} | words_shown(env)
    if more:
        quiet(env, more[0].press)
    offered = {c.name for c in controls(env)} | words_shown(env)
    fresh = offered - names_before if more else set()
    env.shot(window, 'amb-music-more-sources')
    sweep(env, 'More sources')
    check('M3', {'YouTube', 'Live channels', 'World radio'} <= fresh, sorted(fresh)[:12])
    check('M4', any(re.fullmatch(r'Speakers…?', text) for text in fresh), sorted(fresh)[:12])
    choice = [c for c in controls(env) if c.name == 'YouTube' and hash(c.widget) not in before] or \
             [c for c in controls(env) if c.name == 'YouTube']
    words = words_shown(env)
    if more and choice:
        quiet(env, choice[0].press)
        env.pump(.8)
    told = [t for t in sentences(words_shown(env) - words) if 'YouTube' in t]
    check('M5', bool(more) and bool(choice) and bool(told), sorted(words_shown(env) - words)[:6])
    dismiss(env, window)
    quiet(env, lambda: (window.listen.show_index(), env.pump(1.)))
    for control in controls(env):
        if control.kind == 'toggle' and control.name == 'All':
            quiet(env, control.press)
    env.pump(.8)
    index_words, index_said = every_text(env), said(env)
    played = [c for c in controls(env) if c.called(r'Played( ›|…)?')]
    check('D1', bool(played), sorted(c.name for c in controls(env) if c.name and len(c.name) < 24)[:40])
    history = sorted(text for text in index_words if re.search(r'\bHistory\b', text))
    check('D2', not history, history)
    before = words_shown(env)
    if played:
        quiet(env, played[0].press)
        env.pump(1.)
    else:
        quiet(env, lambda: (getattr(window.listen, 'show_history', lambda: None)(), env.pump(1.)))
    page = words_shown(env)
    sweep(env, 'Played page')
    env.shot(window, 'amb-played')
    check('D3', bool(played) and 'Played' in page and any(TRACK['name'] in text for text in page), sorted(page - before)[:12])
    marks = [text for text in every_text(env) if re.search(r'(?i)\b(marked|marks|remembered|remember playing|bookmarks?)\b', text)]
    check('D4', bool(played) and 'Played' in page and bool(marks), marks[:5])
    first_person = sorted(text for text in index_said | said(env) if re.search(r'\bI\b', text))
    check('D5', bool(played) and not first_person, first_person[:6])
    quiet(env, lambda: (window.listen.show_index(), env.pump(.8)))


def scenario_station(env, window):
    if not any(s['name'] == STATION['name'] for s in env.controller.stations()):
        env.service.execute('station.save', {'station': copy.deepcopy(STATION)})
    env.settle(.8)
    station = next(s for s in env.controller.stations() if s['name'] == STATION['name'])
    quiet(env, lambda: (window.show_listen(), env.pump(.5), window.listen.show_station(station), env.pump(1.2)))
    sweep(env, 'Station page')
    env.shot(window, 'amb-station-page')
    words, found = words_shown(env), controls(env)
    feel = [c for c in found if c.name in ('Calm', 'Steady', 'Lively')]
    check('T1', 'Feel' in words and {c.name for c in feel} == {'Calm', 'Steady', 'Lively'} and len(feel) == 3,
          'Feel shown: %r; choices %r' % ('Feel' in words, feel))
    presenter = [c for c in found if c.kind == 'switch' and c.mentions(r'Presenter')]
    if not presenter and 'Presenter' in words:
        row = row_of(env, 'Presenter', ('Feel', 'Presenter') + MOODS, None)
        presenter = [c for c in controls(env, row) if c.kind == 'switch'] if row is not None else []
    check('T2', 'Presenter' in every_text(env) and len(presenter) == 1, presenter)
    resting = sorted(text for text in every_text(env) if text in MOODS or re.search(r'(?i)up next|fallback', text))
    check('T3', bool(feel) and not resting, resting)
    tune = [c for c in found if c.called(r'Fine-tune…?')]
    before = words_shown(env)
    if tune:
        quiet(env, tune[0].press)
        env.pump(.8)
    after = words_shown(env) | {c.tip for c in controls(env)}
    env.shot(window, 'amb-station-fine-tune')
    sweep(env, 'Fine-tune')
    check('T4', bool(tune) and all(mood in after for mood in MOODS) and not all(mood in before for mood in MOODS),
          'Fine-tune: %r; moods shown %r' % (tune, [mood for mood in MOODS if mood in after]))
    dismiss(env, window)
    stored = copy.deepcopy(next(s for s in env.controller.stations() if s['id'] == station['id']))
    sent = len(env.log)
    choice = next((c for c in controls(env) if c.name == 'Lively'), None) if feel else None
    if choice is not None:
        choice.press()
        env.settle(1.)
    now = next((s for s in env.controller.stations() if s['id'] == station['id']), None)
    started = [entry for entry in env.commands(sent) if entry[0] in STARTING - {'station.update', 'station.save'}]
    check('T5', choice is not None and now is not None and now.get('preferences') != stored.get('preferences') and not started,
          'choice %r; preferences %r -> %r; sent %r' % (choice, stored.get('preferences'), (now or {}).get('preferences'), started))
    quiet(env, lambda: (window.listen.show_index(), env.pump(.6)))


def scenario_prefs(env, window):
    quiet(env, lambda: (window.open_preferences(), env.pump(1.2)))
    dialog = window.get_visible_dialog()
    pages = [w for w in walk(env, dialog) if isinstance(w, env.Adw.PreferencesPage) and w.get_title()] if dialog else []
    titles = [page.get_title() for page in pages]
    check('F1', 'Advanced' in titles and 'Recordings' not in titles, titles)
    texts = {}
    for page in pages:
        try:
            dialog.set_visible_page(page)
            env.pump(.6)
        except Exception:      # noqa: BLE001  (a page inside a subpage is read as it is)
            pass
        if page.get_mapped():
            sweep(env, 'Preferences, ' + page.get_title())
        texts[page.get_title()] = ' \n '.join(env.texts(page))
    advanced = texts.get('Advanced', '')
    elsewhere = sorted(title for title, text in texts.items() if title != 'Advanced' and 'AcoustID' in text)
    check('F2', 'AcoustID' in advanced and re.search(r'(?i)enrich', advanced) is not None and not elsewhere,
          'on Advanced: AcoustID %r, enrich %r; AcoustID also on %r'
          % ('AcoustID' in advanced, bool(re.search(r'(?i)enrich', advanced)), elsewhere))
    if pages:
        env.shot(window, 'amb-preferences')
    dismiss(env, window)


def scenario_launch(env, window):
    """A new window while the room is on (the first one is closed first, as quitting and starting again)."""
    name = active(env).get('name')
    fresh = env.next_window.NextWindow(env.app)
    fresh.set_default_size(1200, 800)
    fresh.present()
    env.pump(2.5)
    check('L1', bool(name) and fresh.current_page() == 'now',
          'room %r; the new window is on %r' % (name, fresh.current_page()))
    fresh.close()
    env.pump(.5)


def listen_as_place(text):
    for match in re.finditer(r'(?<![A-Za-z])Listen(?![A-Za-z])', text):
        verb = re.match(r'\s+to\s', text[match.end():]) and (match.start() == 0 or re.search(r'[.!?:]\s*$', text[:match.start()]))
        if not verb:
            return True
    return False


def mix_as_sheet(text):
    return bool(re.fullmatch(r'Mix( ·.*)?', text) or re.search(r'(?i)\b(the|to|in|from|close|open)\s+mix\b', text))


def vocabulary(env):
    def where(test):
        return {surface: sorted(t for t in texts if test(t))[:4] for surface, texts in SWEEPS.items() if any(test(t) for t in texts)}
    found = where(lambda text: 'your listening room' in text.lower())
    check('V1', bool(SWEEPS) and not found, found)
    found = where(listen_as_place)
    names = SWEEPS.get('Rooms, a room on', set())
    check('V2', 'Music' in names and not found, found or 'no "Music" on Rooms')
    found = where(mix_as_sheet)
    check('V3', 'Sound sheet' in SWEEPS and not found, found)
    pages = [title for title, _rows in getattr(env.next_window, 'SHORTCUT_PAGES', ())]
    check('V4', 'Music' in pages and 'Sound' in pages and 'Listen' not in pages and 'Mix' not in pages, pages)


def run(env):
    from unittest.mock import patch
    online_services = env.online_services
    from gi.repository import GObject
    env.GObject = GObject
    env.caption = None
    execute = env.service.execute

    def with_caption(action, arguments=None, *rest, **more):
        result = execute(action, arguments, *rest, **more)
        if env.caption and action == 'inspect' and isinstance(result, dict) and result.get('active'):
            access = dict(result.get('accessibility') or {})
            access['captions'] = {'enabled': True, 'text': env.caption}
            result = dict(result, accessibility=access)
        return result
    env.service.execute = with_caption
    # A track's own queue is the track (as Jellyfin's): played alone it is finite music. Related music exists.
    patches = [patch.object(online_services, 'jellyfin_queue',
                            side_effect=lambda item, cancel_event=None: [copy.deepcopy(item)] if item.get('type') == 'Audio'
                            else copy.deepcopy(o6_env.TRACKS)),
               patch.object(online_services, 'audiomuse_similar',
                            side_effect=lambda item, cancel_event=None: [copy.deepcopy(o6_env.TRACKS[1])])]
    if hasattr(online_services, 'jellyfin_instant_mix'):
        patches.append(patch.object(online_services, 'jellyfin_instant_mix',
                                    side_effect=lambda item, limit=None, cancel_event=None: copy.deepcopy(o6_env.TRACKS)))
    for item in patches:
        item.start()
    window = env.launch(page=None)
    env.pump(1.)
    for scenario in (scenario_cold, scenario_first, scenario_room, scenario_sound, scenario_music, scenario_station,
                     scenario_prefs, scenario_launch):
        try:
            scenario(env, window)
        except Exception:
            traceback.print_exc()
            print('CRASH %s: %s' % (scenario.__name__, traceback.format_exc()[-900:]), flush=True)
        try:
            dismiss(env, window)
            if window.get_width() < 1000:
                resize(env, window, 1200, 800)
        except Exception:      # noqa: BLE001
            traceback.print_exc()
    vocabulary(env)
    check('X1', all(METRICS.get(key) for key in ('Now at rest', 'Sound sheet', 'Music index')),
          {key: len(value) for key, value in METRICS.items()})
    check('G1', not BROWSED, BROWSED[:6])
    for item in patches:
        item.stop()


def main():
    crash = ''
    try:
        with ENV as env:
            run(env)
    except Exception:
        traceback.print_exc()
        crash = traceback.format_exc()[-700:]
    finally:
        done = {result['criterion'] for result in RESULTS}
        for key, name in CHECKS.items():
            if name not in done:
                check(key, False, 'not reached: its scenario stopped before it. ' + crash)
        order = list(CHECKS.values())
        RESULTS.sort(key=lambda result: order.index(result['criterion']))
        out = Path(ENV.args.output)
        out.mkdir(parents=True, exist_ok=True)
        (out / 'amb-acceptance.json').write_text(json.dumps({'results': RESULTS}, indent=2))
        (out / 'amb-metrics.json').write_text(json.dumps(
            {'counts': {key: len(value) for key, value in METRICS.items()}, 'controls': METRICS,
             'surfaces': {surface: sorted(texts) for surface, texts in SWEEPS.items()}}, indent=1))
        failed = [r for r in RESULTS if not r['pass']]
        print(f'{len(RESULTS) - len(failed)} passed, {len(failed)} failed')
        os._exit(1 if failed else 0)


main()
