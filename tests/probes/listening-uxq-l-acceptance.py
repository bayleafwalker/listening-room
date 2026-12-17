"""UXQ-L acceptance in the real window: launch links (LC-1, LC-2, LC-4, LC-5) and the Listen page (L1-L9).

Written by the independent acceptance author from docs/plans/listening-room-uxq-l.md, before the fixes. The
criteria come from the exploratory test of 2026-12-10 (main f57355c, release 2.14.0); every product check here
states what the listener must see, and fails on that build with the defect the finding describes.

Harness: tests/probes/o6_env.py (real GTK on a private Xvfb and D-Bus, the real `room_session.Controller` over the
session suite's fake players, a throwaway HOME) with the EMPTY configuration of the exploratory test: no Jellyfin,
Music Assistant, Home Assistant, Twitch or ListenBrainz. Nothing reaches the network or the desktop session; the
only servers are this probe's own on 127.0.0.1 (a stream for L3, the Listening Room service for LC-1). "Open
elsewhere" (the desktop's URI handler) is patched out. Each scenario runs in a process of its own, so none inherits
another's stations, history, room or dialogs; a scenario that dies fails its "C ..." check and no other.

How the surface is read (by meaning; no page or widget of the app is named):
  * "Visible" is mapped inside a visible top-level window (or the dialog a window presents). A sheet on a hidden
    window is not visible.
  * "Said": the label texts that became visible after a step, sampled every 0.1 s for SAID_S (toasts, banners,
    dialogs, notes; whatever the app uses).
  * A control is a visible button found by its label, else by its tooltip; a chip or mode is a visible toggle with
    that label; a row's menu is the menu button whose tooltip is "More actions for NAME", and its items are the
    buttons of its popover.
  * A launch is `NextApp.do_command_line` with the arguments (what a second `listening-room ARGS` delivers to the
    running app, and what the first one runs); pages are reached by the window actions behind Ctrl+1/2/3, Ctrl+M,
    Ctrl+, and Ctrl+?, and dialogs without a key by their item in the main menu ("Add a link…", "Other players…").
  * A page's own texts (Rooms and Listen, read once at the start) are not something the app "said".
  * The session is asked through its commands (`inspect`, `station.update`, `station.delete`, `station.start`,
    `leave`, `history.list`) for premises and for what plays.
  * Fixture knobs are o6_env's: a music start that fails, a slow YouTube search, a missing yt-dlp, a radio
    directory that cannot be reached.
Wording is never matched whole. Where a criterion needs "says X", the check looks for the words listed beside it.

Author-set limits: SAID_S 3 s for the app to say something (5 s after a Play here launch); SHEET_S 6 s for a link's sheet (it may ask the server
what the link is); START_S 6 s for a start; TOAST_S 6.5 s for a toast to be gone.

Check names: "P.." premises (the fixture is in the state the checks assume) and "G.." guards (behaviour that is
right on 2.14.0 and must stay) pass on any build; "C NAME ..." says the scenario ran to its end. Everything else is
a product check.

Writes OUTPUT/uxq-l-acceptance.json (judged by acceptance_verdict.py against expected/uxq-l.checks). Ends with
"N passed, M failed".
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
if '--repo' in sys.argv:                      # `listening-dev.sh acceptance` names the checkout; o6_env takes its src
    at = sys.argv.index('--repo')
    sys.argv[at:at + 2] = ['--source', str(Path(sys.argv[at + 1]) / 'src')]

SAID_S, SHEET_S, START_S, TOAST_S = 3., 6., 6., 6.5
RADIO_LINK = 'https://somafm.com/groovesalad.pls'
RADIO_URI = 'listening-room://open?url=https%3A%2F%2Fsomafm.com%2Fgroovesalad.pls'
YOUTUBE_LINK = 'https://www.youtube.com/watch?v=aaaaaaaaaaa'
OWN_NETWORK = 'own network'
CANNOT = r'\blink\b|could not|cannot|can\'t|couldn\'t|not (a|an|something)\b|open'     # words of a message about a launch argument
SCENARIOS = ('play_here', 'play_here_unresolved', 'link_while_dialog', 'link_first_run', 'mini_link', 'bad_arguments',
             'same_name', 'save_again', 'ambience_row', 'ambience_sheet', 'scene_sheet', 'extensionless', 'library',
             'failed_tune_in', 'stopped_search', 'history_chip', 'new_station_search', 'deleted_station')
RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append({'criterion': name, 'pass': bool(ok), 'detail': str(detail)[:600]})
    print(('PASS  ' if ok else 'FAIL  ') + name + ((' :: ' + str(detail)[:600]) if detail else ''), flush=True)


def part_file(output, scenario):
    return Path(output) / ('uxq-l-part-%s.json' % scenario)


# ------------------------------------------------------------------------------------------------ the parent

def parent(args):
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    only = os.environ.get('UXQ_L_ONLY', '').split()      # development aid: run these scenarios only
    for scenario in [name for name in SCENARIOS if not only or name in only]:
        part = part_file(output, scenario)
        part.unlink(missing_ok=True)
        environment = dict(os.environ, LISTENING_PROBE_LAUNCHED='0' if scenario == 'link_first_run' else '1')
        command = [sys.executable, __file__, '--source', args.source, '--output', str(output), '--scenario', scenario]
        try:
            done = subprocess.run(command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, timeout=240)
            text, ended = done.stdout, 'exit %s' % done.returncode
        except subprocess.TimeoutExpired as error:
            text, ended = (error.stdout or b'').decode(errors='replace') if isinstance(error.stdout, bytes) else (error.stdout or ''), 'timeout'
        print('==== %s (%s)' % (scenario, ended))
        print(text, flush=True)
        finished = False
        if part.exists():
            data = json.loads(part.read_text())
            RESULTS.extend(data['results'])
            finished = data['finished']
            part.unlink()
        tail = '' if finished else ' | '.join(text.strip().splitlines()[-4:])
        RESULTS.append({'criterion': 'C %s ran its checks without crashing' % scenario, 'pass': finished, 'detail': tail[:600]})
    (output / 'uxq-l-acceptance.json').write_text(json.dumps(RESULTS, indent=1))
    passed = sum(1 for r in RESULTS if r['pass'])
    print('%d passed, %d failed' % (passed, len(RESULTS) - passed))


# ------------------------------------------------------------------------------------------------ one scenario

class Surface:
    """The window as the listener meets it. Built inside the o6 environment."""

    def __init__(self, env):
        self.env, self.Gtk, self.Adw = env, env.Gtk, env.Adw
        self.app = env.app
        self.known = set()       # the texts of the pages themselves, which are not something the app "said"

    # ---- reading

    def roots(self):
        found = []
        for top in self.Gtk.Window.list_toplevels():
            if not top.get_visible():
                continue
            found.append(top)
            dialog = getattr(top, 'get_visible_dialog', lambda: None)()
            if dialog is not None and dialog.get_root() != top:     # a dialog shown as a window of its own
                found.append(dialog)
        return found

    def walk(self, root=None):
        for top in ([root] if root is not None else self.roots()):
            yield from self.env.widgets(top)

    def texts(self):
        return {w.get_text() for w in self.walk() if isinstance(w, self.Gtk.Label) and w.get_mapped() and w.get_text()}

    def caption(self, button):
        value = button.get_label() if hasattr(button, 'get_label') else None
        if not value:
            value = ' '.join(w.get_text() for w in self.env.widgets(button) if isinstance(w, self.Gtk.Label) and w.get_text())
        return value or ''

    def buttons(self, text, root=None, mapped=True):
        """Buttons with this label; with none, buttons without a label whose tooltip is this."""
        pool = [w for w in self.walk(root) if isinstance(w, self.Gtk.Button) and (w.get_mapped() or not mapped)]
        named = [w for w in pool if self.caption(w) == text]
        return named or [w for w in pool if not self.caption(w) and w.get_tooltip_text() == text]

    def offered(self):
        return sorted({self.caption(w) or (w.get_tooltip_text() or '') for w in self.walk()
                       if isinstance(w, self.Gtk.Button) and w.get_mapped()} - {''})

    def has(self, word):
        return [t for t in self.texts() if word.casefold() in t.casefold()]

    # ---- acting

    def pump(self, seconds):
        self.env.pump(seconds)

    def watch(self, seconds):
        """Every label text visible at some moment of the next `seconds`."""
        seen, end = set(self.texts()), time.monotonic() + seconds
        while time.monotonic() < end:
            self.env.pump(.1)
            seen |= self.texts()
        return seen

    def said(self, action, seconds=SAID_S):
        """The texts that became visible after `action`."""
        before = self.texts() | self.known
        action()
        return sorted(self.watch(seconds) - before)

    def learn(self):
        """Visit Rooms and Listen and remember their texts, so that a page turning is not taken for a message."""
        for page in ('win.show-listen', 'win.show-rooms'):
            self.window_action(page)
            self.known |= self.watch(.6)

    def main_menu(self, item):
        """Choose an item of the main menu (its buttons are found by label, whether or not the menu is open)."""
        found = [w for w in self.buttons(item, self.app.window, mapped=False)]
        if not found:
            raise Missing('the main menu has no %r' % item)
        found[0].emit('clicked')
        self.env.pump(.8)

    def until(self, condition, limit, tick=.1):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if condition():
                return True
            self.env.pump(tick)
        return bool(condition())

    def press(self, text, root=None):
        found = self.buttons(text, root)
        if not found:
            raise Missing('no visible control %r; visible controls: %r' % (text, self.offered()[:70]))
        self.click(found[0])
        return found[0]

    def click(self, button):
        if isinstance(button, self.Gtk.ToggleButton):
            if not button.get_active():
                button.set_active(True)
        else:
            button.emit('clicked')
        self.env.pump(.3)

    def menu(self, row, item):
        """Choose `item` in the menu "More actions for ROW"."""
        menus = [w for w in self.walk() if isinstance(w, self.Gtk.MenuButton) and w.get_mapped()
                 and w.get_tooltip_text() == 'More actions for ' + row]
        if not menus:
            raise Missing('no visible menu "More actions for %s"' % row)
        items = [w for w in self.env.widgets(menus[0].get_popover()) if isinstance(w, self.Gtk.Button) and self.caption(w) == item]
        if not items:
            raise Missing('the menu of %s has no %r' % (row, item))
        items[0].emit('clicked')
        self.env.pump(.3)

    def window_action(self, name):
        self.app.window.activate_action(name, None)
        self.env.pump(.8)

    def type_into(self, text, root=None, kind=None):
        """Type into the (first) visible text field of `root`."""
        kinds = (kind,) if kind else (self.Gtk.SearchEntry, self.Gtk.Entry)
        fields = [w for w in self.walk(root) if isinstance(w, kinds) and w.get_mapped()]
        if not fields:
            raise Missing('no visible text field')
        fields[0].set_text(text)
        self.env.pump(.2)
        return fields[0]

    def dialog(self):
        for top in self.Gtk.Window.list_toplevels():
            dialog = getattr(top, 'get_visible_dialog', lambda: None)() if top.get_visible() else None
            if dialog is not None:
                return dialog
        return None

    def close_dialog(self):
        dialog = self.dialog()
        if dialog is not None:
            dialog.force_close()
            self.env.pump(.6)

    def launch(self, *arguments, wait=0.):
        """`listening-room ARGUMENTS`, as the application receives it. Returns (exit status, stderr text)."""
        class CommandLine:
            def __init__(self):
                self.errors = []

            def get_arguments(self):
                return ['listening-room'] + list(arguments)

            def printerr(self, text):
                self.errors.append(text)
        line = CommandLine()
        status = self.env.next_window.NextApp.do_command_line(self.app, line)
        if wait:
            self.env.pump(wait)
        return status, ''.join(line.errors)

    # ---- the session

    def inspect(self):
        return self.env.service.execute('inspect', {})

    def layer(self, name):
        return ((self.inspect().get('layers') or {}).get(name) or {}).get('status')

    def in_room(self):
        return bool(self.inspect().get('active'))

    def stations(self):
        return self.env.controller.stations()


class Missing(Exception):
    """The surface lacks a control the scenario's steps need (reported in the scenario's C check)."""


def words(texts, pattern):
    return [t for t in texts if re.search(pattern, t, re.I)]


def link_shown(texts):
    return [t for t in texts if 'somafm.com' in t or 'groovesalad' in t]


def serve(routes):
    """A loopback HTTP server: {path: (status, content type, body)}. Returns (port, close)."""
    import http.server

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.0'

        def answer(self, body=True):
            status, kind, data = routes.get(self.path.split('?')[0], (404, 'text/plain', b'not here'))
            if callable(data):
                data = data(self)
            self.send_response(status)
            self.send_header('Content-Type', kind)
            if not kind.startswith('audio/'):
                self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            if body:
                try:
                    self.wfile.write(data)
                except OSError:
                    pass

        def do_GET(self):
            self.answer()

        def do_HEAD(self):
            self.answer(False)

        def log_message(self, *_):
            pass
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server.server_address[1], server.shutdown


def start(s):
    """The first launch of the app: the main window on Rooms."""
    s.launch(wait=2.5)
    s.learn()
    return s.app.window


# ---- launch links

def s_play_here(s):
    """LC-1: a Play here link the service resolves."""
    import room_catalogue
    room = room_catalogue.RECIPES[0]
    token = 'probe-desktop-token'
    asked = []

    def body(handler):
        asked.append(handler.headers.get('Authorization'))
        return json.dumps({'room': {'id': 'svc-room-1', 'name': 'Probe evening', 'room_id': room['id']}}).encode()
    port, _close = serve({'/desktop/play': (200, 'application/json', body)})
    folder = Path(os.environ['XDG_CONFIG_HOME']) / 'listening-room'
    folder.mkdir(parents=True, exist_ok=True)
    token_file = folder / 'probe-token'
    token_file.write_text(token + '\n')
    token_file.chmod(0o600)
    (folder / 'desktop-link.json').write_text(json.dumps({'service': 'http://127.0.0.1:%d' % port, 'token_file': str(token_file)}))
    start(s)
    new = s.said(lambda: s.launch('listening-room://play?room=svc-room-1'), SAID_S + 2)
    check('P-LC1 whenever the fixture service was asked, it was with the desktop token (probe premise)',
          all(a == 'Bearer ' + token for a in asked), 'asked %d time(s)' % len(asked))
    check('LC-1a a Play here link the service resolves asks "Play NAME?" and names what it would play',
          words(new, r'Probe evening') and s.buttons('Play'), 'said %r; service asked %d time(s)' % (new, len(asked)))
    check('LC-1b nothing plays before the listener answers', not s.in_room(), 'in a room: %s' % s.in_room())
    if s.buttons('Play'):
        s.press('Play')
    entered = s.until(s.in_room, START_S)
    check('LC-1c choosing Play enters what the link named', entered,
          'in a room after %.0f s: %s; visible controls %r' % (START_S, entered, s.offered()[:20]))


def s_play_here_unresolved(s):
    """LC-1: a Play here link with no service to resolve it (nothing configured)."""
    start(s)
    for uri in ('listening-room://play?station=abc', 'listening-room://play?room=midnight-library', 'listening-room://play'):
        new = s.said(lambda: s.launch(uri), SAID_S + 2)
        check('LC-1d %s with no service to resolve it says the link could not be opened' % uri,
              words(new, CANNOT) and not s.in_room(), 'said %r' % new)
        s.close_dialog()
        s.pump(TOAST_S - SAID_S)


def s_link_while_dialog(s):
    """LC-2a: a link launched while a dialog is open."""
    start(s)
    openers = (('Preferences', lambda: s.window_action('win.preferences')),
               ('Keyboard shortcuts', lambda: s.window_action('win.shortcuts')),
               ('Add a link', lambda: s.main_menu('Add a link…')),
               ('Other players', lambda: s.main_menu('Other players…')))
    for name, opener in openers:
        opener()
        s.pump(.8)
        opened = s.dialog() is not None
        check('P-LC2 %s is open when the link arrives (probe premise)' % name, opened)
        seen = s.said(lambda: s.launch(RADIO_URI))
        s.close_dialog()                                    # the listener closes the dialog that was open
        seen = sorted(set(seen) | set(s.said(lambda: None)))
        check('LC-2a a link launched while %s is open is shown then or once it closes, or the listener is told' % name,
              opened and (link_shown(seen) or words(seen, r'\blink\b')), 'said %r' % seen)
        s.close_dialog()
        s.close_dialog()
        s.pump(TOAST_S - SAID_S)


def s_link_first_run(s):
    """LC-2b: the very first launch is a link."""
    first = s.said(lambda: s.launch(RADIO_URI), 4.)
    check('P-LC2b the first launch shows its doorway or the link (probe premise)',
          s.dialog() is not None or link_shown(first), 'dialog %s' % type(s.dialog()).__name__)
    later = set()
    if not link_shown(first):
        before = s.texts()
        if s.buttons('Skip'):
            s.press('Skip')
        else:
            s.close_dialog()
        later = s.watch(4.) - before
    s.close_dialog()
    s.close_dialog()
    s.pump(TOAST_S)
    s.learn()
    later = sorted(later - s.known)
    check('LC-2b a link that started the first launch is shown at once or after the doorway is skipped, or the listener is told',
          link_shown(first) or link_shown(later) or words(later, r'\blink\b'), 'after the doorway the app said %r' % later)


def s_mini_link(s):
    """LC-4: --mini with a link while only the mini player is open."""
    window = start(s)
    s.window_action('win.mini-player')
    window.close()
    s.pump(1.)
    tops = [(type(t).__name__, t.get_visible()) for t in s.Gtk.Window.list_toplevels()]
    check('P-LC4 only the mini player is open (probe premise)',
          not window.get_visible() and any(visible for _name, visible in tops), tops)
    seen = s.said(lambda: s.launch('--mini', RADIO_URI))
    check('LC-4a `--mini LINK` shows the link in a window the listener can see, or tells them there',
          link_shown(seen) or words(seen, r'\blink\b'), 'said %r; windows %r' % (
              seen, [(type(t).__name__, t.get_visible()) for t in s.Gtk.Window.list_toplevels()]))
    s.close_dialog()
    if s.app.window.get_visible():
        s.app.window.close()
        s.pump(1.)
    seen = s.said(lambda: s.launch('--mini', 'not a link at all'))
    check('LC-4b `--mini` with an argument that is no link says so in a window the listener can see',
          words(seen, CANNOT), 'said %r' % seen)


def s_bad_arguments(s):
    """LC-5: malformed and empty launch arguments."""
    start(s)
    for argument in ('not a link at all', 'listening-room://bogus', 'file:///etc/passwd',
                     'listening-room://open?url=file%3A%2F%2F%2Fetc%2Fpasswd', 'listening-room://open?url=%ZZ%%%'):
        seen = s.said(lambda: s.launch(argument))
        check('LC-5a `%s` is answered with a message that it is not a link the app can open, not the own-network one' % argument,
              words(seen, CANNOT) and not words(seen, OWN_NETWORK), 'said %r' % seen)
        s.close_dialog()
        s.pump(TOAST_S - SAID_S)
    for argument in ('listening-room://open', 'listening-room://open?url='):
        seen = s.said(lambda: s.launch(argument))
        check('LC-5b `%s` (no link in it) says that it carried no link' % argument, words(seen, r'\blink\b'), 'said %r' % seen)
        s.close_dialog()
        s.pump(TOAST_S - SAID_S)
    seen = s.said(lambda: s.launch('listening-room://open?url=http%3A%2F%2F192.168.1.5%3A8096%2Fx'))
    check('G-LC5 a link to a device on the own network, launched from outside, is still refused with the own-network message',
          words(seen, OWN_NETWORK) and not s.buttons('Play'), 'said %r' % seen)


# ---- Listen

MORE_SOURCES = ('YouTube', 'Live channels', 'World radio')


def listen(s, chip=None):
    start(s)
    s.window_action('win.show-listen')
    if chip:
        if chip in MORE_SOURCES:        # AMB (2026-12-15): these three are under "More sources", beside the four scopes
            s.press('More sources')
            s.pump(.6)
        s.press(chip)
        s.pump(1.2)


def new_station(s, name, radio, mood=None):
    """Listen > New station > Built-in radio RADIO, named NAME; returns what the app said after Create station."""
    s.press('New station')
    s.pump(.8)
    dialog = s.dialog()
    s.press('Built-in radio', dialog)
    drop = [w for w in s.walk(dialog) if isinstance(w, s.Gtk.DropDown) and w.get_mapped()]
    if not drop:
        raise Missing('New station has no built-in radio list')
    model = drop[0].get_model()
    names = [getattr(model.get_item(i), 'get_string', lambda: '')() for i in range(model.get_n_items())]
    names = [n.split(' — ')[0] for n in names]
    if radio not in names:
        raise Missing('built-in radio %r is not in %r' % (radio, names[:12]))
    drop[0].set_selected(names.index(radio))
    s.pump(.3)
    if mood:
        s.press(mood, dialog)
    field = [w for w in s.walk(dialog) if isinstance(w, s.Gtk.Entry) and w.get_mapped() and w.get_tooltip_text() == 'Station name']
    (field[0] if field else s.type_into('', dialog)).set_text(name)
    s.pump(.3)
    new = s.said(lambda: s.press('Create station', dialog), SAID_S)
    s.env.settle(.5)
    return new


def brief(stations):
    return [(x['name'], (x.get('sources') or [{}])[0].get('name'), x.get('preferences')) for x in stations]


TAKEN = r'already|exist|replace|another name|same name|in use|taken|keep both'


def s_same_name(s):
    """L1 (a): a second station under an existing name."""
    listen(s)
    new_station(s, 'Evening', 'TruckersFM', mood='Calm')
    first = [x for x in s.stations() if x['name'] == 'Evening']
    ok = len(first) == 1 and first[0]['sources'][0]['name'] == 'TruckersFM' and bool(first[0].get('preferences'))
    check('P-L1a a station "Evening" exists, from TruckersFM with a mood (probe premise)', ok, brief(s.stations()))
    kept = first[0].get('preferences') if first else None
    s.window_action('win.show-listen')
    if not s.buttons('New station'):
        back = [w for w in s.walk() if isinstance(w, s.Gtk.Button) and w.get_mapped() and (s.caption(w) or w.get_tooltip_text() or '').endswith('Music') and not isinstance(w, s.Gtk.ToggleButton)]
        if back:
            s.click(back[0])
            s.pump(.6)
    new = new_station(s, 'Evening', 'SomaFM Groove Salad')
    now = s.stations()
    survives = [x for x in now if x['sources'][0]['name'] == 'TruckersFM' and x.get('preferences') == kept]
    check('L1a creating a second station named "Evening" leaves the first as it was (its source and its mood)',
          ok and survives, 'stations now %r' % brief(now))
    both = survives and any(x['sources'][0]['name'] == 'SomaFM Groove Salad' for x in now)
    check('L1b the listener ends with both stations, or was asked or told that the name is taken',
          ok and survives and (both or words(new, TAKEN)), 'stations %r; said %r' % (brief(now), new))


def s_save_again(s):
    """L1 (b): Save as station on a row that is already a station, then Undo."""
    listen(s, 'Radio')
    s.menu('TruckersFM', 'Save as station')
    s.env.settle(1.)
    s.pump(TOAST_S)
    saved = [x for x in s.stations() if x['name'] == 'TruckersFM']
    if saved:
        s.env.service.execute('station.update', {'id': saved[0]['id'], 'preferences': {'energy': 'Low'}})
        s.env.settle(.8)
    before = [x for x in s.stations() if x['name'] == 'TruckersFM' and x.get('preferences')]
    check('P-L1c the listener has a station "TruckersFM" with a mood of their own (probe premise)', len(before) == 1, brief(s.stations()))
    kept = before[0]['preferences'] if before else None
    new = s.said(lambda: s.menu('TruckersFM', 'Save as station'), 1.5)
    s.env.settle(.3)
    now = [x for x in s.stations() if x['name'] == 'TruckersFM']
    check('L1c Save as station on a row that is already a station keeps that station\'s mood (or asks first)',
          before and now and now[0].get('preferences') == kept, 'stations %r; said %r' % (brief(s.stations()), new))
    undo = s.buttons('Undo')
    if undo:
        s.click(undo[0])
        s.env.settle(1.2)
    now = [x for x in s.stations() if x['name'] == 'TruckersFM']
    check('L1d Undo after that save never deletes the station that existed before, and its mood is back',
          before and now and now[0].get('preferences') == kept,
          'Undo %s; stations %r' % ('pressed' if undo else 'not offered', brief(s.stations())))


STOPS = r'^(stop|leave|pause|turn off|end|remove|clear)\b'


def orphan(s, tag, layer, start_it, evidence):
    """L2: with no room, a layer is started from Listen. `start_it` presses the control; `evidence` is the pattern
    of words that would show the layer in the window afterwards."""
    s.window_action('win.show-rooms')
    rooms_before = s.texts()
    s.window_action('win.show-listen')
    began = time.monotonic()
    new = s.said(start_it, SAID_S)
    s.env.settle(.2)
    check('L2-%s-a choosing it with no room says something: the refusal, or what started' % tag, bool(new), 'said %r' % new)
    s.pump(max(0., TOAST_S - (time.monotonic() - began)))
    playing = s.layer(layer) == 'Playing'
    s.window_action('win.show-rooms')
    shown = words(s.texts() - rooms_before, evidence)
    refused = not playing and words(new, r'\broom\b')
    check('L2-%s-b it is refused with a message that names a room, or the window still shows it once the toast is gone' % tag,
          refused or (playing and shown),
          'the %s layer is %s with no room; said %r; new on Rooms after %.1f s: %r' % (layer, s.layer(layer), new, TOAST_S, shown))
    stopped, tried = not playing, []
    if playing:
        for _round in range(6):
            candidates = [w for w in s.walk() if isinstance(w, s.Gtk.Button) and w.get_mapped() and w.is_sensitive()
                          and re.search(STOPS, s.caption(w) or w.get_tooltip_text() or '', re.I)
                          and (s.caption(w) or w.get_tooltip_text()) not in tried]
            if not candidates:
                break
            tried.append(s.caption(candidates[0]) or candidates[0].get_tooltip_text())
            s.click(candidates[0])
            if s.until(lambda: s.layer(layer) != 'Playing', 2.):
                stopped = True
                break
    check('L2-%s-c nothing is left playing that the window cannot stop' % tag, stopped,
          'the %s layer is %s; stop-like controls tried: %r' % (layer, s.layer(layer), tried))


def sheet_for(s, link):
    """Listen > Add a link > LINK > Preview link; returns the labels of what the sheet offers (after SHEET_S at most)."""
    s.main_menu('Add a link…')
    dialog = s.dialog()
    if dialog is None:
        raise Missing('Add a link… opened no dialog')
    s.type_into(link, dialog, s.Gtk.Entry)
    s.press('Preview link', dialog)
    s.until(lambda: s.buttons('Play') or s.buttons('Open elsewhere') or s.buttons('Show as scene'), SHEET_S)
    s.pump(.4)
    return s.offered()


def s_ambience_row(s):
    listen(s, 'Radio')
    check('P-L2 no room is entered (probe premise)', not s.in_room())
    orphan(s, 'row', 'atmosphere', lambda: s.menu('TruckersFM', 'Play as ambience'), r'TruckersFM|ambience')


def s_ambience_sheet(s):
    listen(s)
    offered = sheet_for(s, 'https://example.com/stream.mp3')
    check('P-L2s the sheet of a stream link offers Play as ambience (probe premise)', 'Play as ambience' in offered, offered)
    orphan(s, 'sheet', 'atmosphere', lambda: s.press('Play as ambience'), r'stream\.mp3|example\.com|ambience')


def s_scene_sheet(s):
    listen(s)
    offered = sheet_for(s, YOUTUBE_LINK)
    check('P-L2v the sheet of a YouTube link offers Show as scene (probe premise)', 'Show as scene' in offered, offered)
    orphan(s, 'scene', 'picture', lambda: s.press('Show as scene'), r'youtube|video|\bscene\b')


def s_extensionless(s):
    """L3: a stream link without a file extension."""
    stream = b'\xff\xfb\x90\x00' * 4096
    port, _close = serve({'/groovesalad-128-mp3': (200, 'audio/mpeg', stream), '/live.mp3': (200, 'audio/mpeg', stream),
                          '/about-us': (200, 'text/html', b'<html><title>About</title></html>')})
    base = 'http://127.0.0.1:%d' % port
    listen(s)
    offered = sheet_for(s, base + '/live.mp3')
    check('P-L3 a pasted link to this machine that ends in .mp3 is offered Play (probe premise)', 'Play' in offered, offered)
    s.close_dialog()
    offered = sheet_for(s, base + '/groovesalad-128-mp3')
    check('L3a a link without an extension whose server answers audio/mpeg is offered Play and Play as ambience',
          'Play' in offered and 'Play as ambience' in offered, 'offered %r; says %r' % (offered, sorted(s.texts())[-8:]))
    if 'Play' in offered:
        s.press('Play')
    entered = s.until(s.in_room, START_S)
    music = ((s.inspect().get('active') or {}).get('music') or {})
    check('L3b choosing Play plays that link', entered and (music.get('url') or '').endswith('/groovesalad-128-mp3'),
          'in a room: %s; music %r' % (entered, {k: music.get(k) for k in ('name', 'url', 'kind')}))
    if entered:
        s.env.service.execute('leave', {})
        s.env.settle(1.)
    s.close_dialog()
    s.window_action('win.show-listen')
    for tag, link, what in (('c', base + '/about-us', 'whose server answers text/html'),
                            ('d', 'http://127.0.0.1:9/stream-128', 'whose server does not answer')):
        s.close_dialog()
        before = s.texts()
        offered = sheet_for(s, link)
        said = [t for t in (s.watch(1.) - before) if link not in t]
        why = words(said, r"can(no|')t|could not|couldn't|not (a|an) |isn't|is not|no audio|unreachable|did not answer|not audio|not playable")
        check('L3%s a link without an extension %s is not offered Play, and the sheet says why it cannot play' % (tag, what),
              'Play' not in offered and why, 'offered %r; said %r' % (offered, sorted(said)))


def s_library(s):
    """L4: the Library scope with no Jellyfin."""
    listen(s, 'Library')
    texts = s.texts()
    check('L4a Library with no Jellyfin connected says to connect Jellyfin in Preferences, and not "not available yet"',
          words(texts, 'Jellyfin') and words(texts, 'Preferences') and not words(texts, 'not available yet'),
          'says %r' % sorted(t for t in texts if 'ibrary' in t or 'Jellyfin' in t))
    s.type_into('ambient', kind=s.Gtk.SearchEntry)
    s.pump(2.)
    texts = s.texts()
    check('L4b with a search typed it still says to connect Jellyfin, and not "Nothing matched"',
          words(texts, 'Jellyfin') and not words(texts, 'Nothing matched') and not words(texts, 'not available yet'),
          'says %r' % sorted(t for t in texts if 'ibrary' in t or 'Jellyfin' in t or 'matched' in t))


def on_listen(s):
    return bool([w for w in s.walk() if isinstance(w, s.Gtk.ToggleButton) and w.get_mapped() and s.caption(w) == 'Stations'])


def s_failed_tune_in(s):
    """L5: a failed Tune in, with and without Try again, then Back."""
    listen(s, 'Radio')
    s.env.start_error = 'HTTP Error 404: Not Found'
    for retry in (False, True):
        s.press('Tune in')
        s.until(lambda: s.buttons('Try again'), START_S)
        s.pump(.5)
        failed = bool(s.buttons('Try again') and s.buttons('Back'))
        if not retry:
            check('P-L5 a Tune in that fails shows a card with Try again and Back (probe premise)', failed, s.offered()[:30])
            stale = words(s.texts(), r'^Connecting')
            check('L5b while the card says the start failed, nothing in the window still reads "Connecting…"',
                  failed and not stale, 'reads %r' % stale)
        else:
            s.press('Try again')
            s.env.settle(2.)
            s.until(lambda: s.buttons('Back'), START_S)
        s.press('Back')
        s.env.settle(1.)
        if not retry:
            check('P-L5b Back on the failed card returns to Music (probe premise)', on_listen(s), s.offered()[:20])
            if not on_listen(s):
                s.window_action('win.show-listen')
        else:
            check('L5a after Try again fails too, Back still returns to Music, where the Tune in was pressed', on_listen(s),
                  'visible controls %r' % s.offered()[:20])


def s_stopped_search(s):
    """L6: a stopped YouTube search, and a search without yt-dlp."""
    listen(s, 'YouTube')
    s.env.yt_delay = 8.
    s.type_into('rain two', kind=s.Gtk.SearchEntry)
    searching = s.until(lambda: s.buttons('Stop'), 4.)
    check('P-L6 a slow YouTube search shows Stop (probe premise)', searching, s.offered()[:30])
    if searching:
        s.press('Stop')
    seen = s.watch(1.5)
    check('L6a stopping a YouTube search does not say "Nothing matched"', searching and not words(seen, 'Nothing matched'),
          'says %r' % sorted(words(seen, 'matched|stopp|cancel|search')))
    s.env.yt_delay = 0.
    s.env.yt_available = False
    s.type_into('', kind=s.Gtk.SearchEntry)
    s.pump(.6)
    s.type_into('fireplace', kind=s.Gtk.SearchEntry)
    seen = s.watch(2.5)
    check('P-L6b without yt-dlp the YouTube scope says to install it (probe premise)', words(s.texts(), 'yt-dlp'), sorted(words(s.texts(), 'yt-dlp')))
    check('L6b a search that cannot run for want of yt-dlp does not say "Nothing matched"',
          words(s.texts(), 'yt-dlp') and not words(s.texts(), 'Nothing matched'), 'says %r' % sorted(words(s.texts(), 'matched|yt-dlp')))


def plays_shown(s, name):
    texts = s.texts()
    return name in texts and bool(words(texts, r'You chose'))


def s_history_chip(s):
    """L7: everything called History shows what played."""
    listen(s, 'Radio')
    s.press('Tune in')
    s.until(s.in_room, START_S)
    played = ((s.inspect().get('active') or {}).get('music') or {}).get('name')
    s.env.service.execute('leave', {})
    s.env.settle(1.5)
    plays = (s.env.service.execute('history.list', {}) or {}).get('plays') or []
    check('P-L7 the session lists the radio station that was tuned in as a play (probe premise)',
          bool(played) and any(p.get('name') == played for p in plays), 'played %r; history %r' % (played, [p.get('name') for p in plays]))
    s.window_action('win.show-listen')
    s.press('All')
    s.pump(1.2)
    count = len(s.buttons('Played'))
    check('P-L7b Music offers a control called Played after something played (probe premise)', count >= 1, s.offered()[:40])
    results = []
    for index in range(count):
        s.window_action('win.show-listen')
        if not on_listen(s):
            back = [w for w in s.walk() if isinstance(w, s.Gtk.Button) and w.get_mapped() and (s.caption(w) or '').endswith('Music') and not isinstance(w, s.Gtk.ToggleButton)]
            if back:
                s.click(back[0])
        s.press('All')
        s.pump(1.)
        found = s.buttons('Played')
        if index >= len(found):
            break
        kind = 'chip' if isinstance(found[index], s.Gtk.ToggleButton) else 'link'
        s.click(found[index])
        shown = s.until(lambda: plays_shown(s, played), 2.5)
        results.append((kind, shown))
    check('L7 every control called Played on Music shows the plays (the station that played, marked "You chose")',
          count >= 1 and results and all(shown for _kind, shown in results), 'Played controls: %r' % results)


def s_new_station_search(s):
    """L8: New station > Search with nothing connected, and offline."""
    listen(s)
    s.press('New station')
    s.pump(.8)
    dialog = s.dialog()
    s.press('Search', dialog)
    s.pump(.4)

    def search(scope, query):
        s.press(scope, dialog)
        s.pump(.3)
        fields = [w for w in s.walk(dialog) if isinstance(w, (s.Gtk.SearchEntry, s.Gtk.Entry)) and w.get_mapped()
                  and w.get_tooltip_text() != 'Station name']
        if not fields:
            raise Missing('New station > Search has no search field')
        fields[0].set_text(query)
        fields[0].emit('activate')
        s.pump(2.5)
        return {w.get_text() for w in s.walk(dialog) if isinstance(w, s.Gtk.Label) and w.get_mapped() and w.get_text()}
    texts = search('Radio', 'soma')
    check('P-L8 New station > Search > Radio lists the built-in SomaFM stations for "soma" (probe premise)', words(texts, 'SomaFM'), sorted(words(texts, 'Soma|found|search')))
    texts = search('Library', 'ambient')
    check('L8a searching Library with no Jellyfin says to connect Jellyfin, not "Nothing found."',
          words(texts, 'Jellyfin') and not words(texts, r'Nothing found'), 'says %r' % sorted(words(texts, 'Jellyfin|found|connect')))
    texts = search('Live channels', 'ambient')
    check('L8b searching Live channels with no Twitch says to connect Twitch, not "Nothing found."',
          words(texts, 'Twitch') and not words(texts, r'Nothing found'), 'says %r' % sorted(words(texts, 'Twitch|found|connect')))

    def unreachable(*_a, **_k):
        raise OSError('Network is unreachable')
    s.env.hub.search_radio.side_effect = unreachable
    texts = search('Radio', 'soma')
    check('L8c with the radio directory unreachable, Radio still lists the built-in stations that match "soma"',
          words(texts, 'SomaFM'), 'says %r' % sorted(words(texts, 'Soma|found|search|finish')))


GONE = r'delet|remov|no longer|\bgone\b|forgot'


def s_deleted_station(s):
    """L9: a history run of a station that was deleted since."""
    listen(s, 'Radio')
    s.menu('SomaFM Groove Salad', 'Save as station')
    s.env.settle(1.)
    station = next((x for x in s.stations() if 'Groove Salad' in x['name']), None)
    if station:
        s.env.service.execute('station.start', {'id': station['id']})
        s.until(s.in_room, START_S)
        s.env.settle(1.5)
        s.env.service.execute('leave', {})
        s.env.settle(1.5)
        s.env.service.execute('station.delete', {'id': station['id']})
        s.env.settle(1.)
    plays = (s.env.service.execute('history.list', {}) or {}).get('plays') or []
    check('P-L9 the station played, then was deleted; its play is in the history (probe premise)',
          station is not None and not s.stations() and bool(plays), 'stations %r; plays %r' % (brief(s.stations()), [p.get('name') for p in plays]))
    s.window_action('win.show-listen')
    s.press('All')
    s.pump(1.2)
    links = [w for w in s.buttons('Played') if not isinstance(w, s.Gtk.ToggleButton)] or s.buttons('Played')
    if not links:
        raise Missing('Music offers no Played after a play')
    s.click(links[-1])
    s.pump(1.5)
    check('P-L9b Played shows the station\'s run (probe premise)', words(s.texts(), 'Groove Salad'), sorted(words(s.texts(), 'Groove|Station')))
    offered = s.buttons('Tune in')
    if not offered:
        check('L9 a run of a deleted station offers no Tune in, or its failure says the station was deleted', True, 'no Tune in offered')
        return
    new = s.said(lambda: s.click(offered[0]), SAID_S + 1)
    s.env.settle(.5)
    new = sorted(set(new) | (s.texts()))
    check('L9 a run of a deleted station offers no Tune in, or its failure says the station was deleted',
          s.in_room() or words(new, GONE), 'Tune in was offered; then said %r' % sorted(words(new, r"start|found|station|delet|again")))


def child(env_object, name):
    from unittest.mock import patch
    finished = False
    with env_object as env:
        drop = {'config', 'browse_jellyfin', 'jellyfin_queue', 'prepare_playback', 'jellyfin_link'}   # the empty configuration
        for item in env.patches:
            if getattr(item, 'attribute', None) in drop:
                item.stop()
        env.patches = [p for p in env.patches if getattr(p, 'attribute', None) not in drop]
        from gi.repository import Gio
        elsewhere = patch.object(Gio.AppInfo, 'launch_default_for_uri', side_effect=lambda *a: print('OPEN ELSEWHERE', a[0]))
        elsewhere.start()
        try:
            globals()['s_' + name](Surface(env))
            finished = True
        except Missing as error:
            print('MISSING %s' % error, flush=True)
            RESULTS.append({'criterion': 'X %s could not be driven: a control its steps need is missing' % name, 'pass': False,
                            'detail': str(error)[:600]})
            finished = True
        except Exception:
            traceback.print_exc(file=sys.stdout)
        finally:
            elsewhere.stop()
            part_file(env.output, name).write_text(json.dumps({'results': RESULTS, 'finished': finished}))
    sys.stdout.flush()
    os._exit(0)


if __name__ == '__main__':
    import o6_env
    ENV = o6_env.Env(__doc__, default_output='/tmp/listening-uxq-l', extra_args={'--scenario': {'default': None}})
    if ENV.args.scenario:
        child(ENV, ENV.args.scenario)
    else:
        parent(ENV.args)
