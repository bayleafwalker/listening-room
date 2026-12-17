"""STS acceptance in the real window: New station opens on shelves (browse-first), and stations can be managed.

Written by the independent acceptance author from docs/plans/listening-room-station-starts.md, before the
implementation. Every product check states what the listener must see or hear; on main (2.14.0 + fixes, 1f3d026) the
New station dialog opens on "Stream link" with no shelves, and deleting or renaming a station hides behind a row's
"More actions" menu, so those checks fail there for that reason.

Harness: tests/probes/o6_env.py (real GTK on a private Xvfb and D-Bus, the real `room_session.Controller` over the
session suite's fake players, a throwaway HOME). Unlike the other o6 probes, the library is the REAL
`online_services` talking to tests/test_listening_sts_oracles.py's FakeJellyfin and FakeAudioMuse on 127.0.0.1 (only
playback preparation and "open in Jellyfin" stay fixtures). Nothing reaches the network or the desktop session. Each
scenario runs in a process of its own; a scenario that dies fails its "C ..." check and no other.

How the dialog is read (by meaning; no widget, page or function of the app is named):
  * Shelf headings: the first visible label of at most 8 words, in reading order, that matches the shelf:
      playlists  /\\bplaylists?\\b/ (and not "AudioMuse")   audiomuse  /AudioMuse/
      history    /playing|played|history|recent|listened/   genre /\\bgenres?\\b/   artist /\\bartists?\\b/
    (one heading may name both genre and artist). A heading inside a button (an expander or a collapsed shelf) is
    pressed once to reveal its shelf.
  * A shelf's content: the largest container around its heading that holds no other shelf's heading; when that is the
    heading alone (a flat layout), the widgets after the heading in reading order up to the next shelf heading.
  * An item on a shelf: a visible label in the shelf whose text is the item's name (else contains it). Choosing it:
    the button, list row or flow-box child the label is in, else the one start button in its row.
  * Words: a note "says why" when it has at least three words and the listed key words. Wording is never matched
    whole.
  * After choosing: "Create station" if it is shown (the dialog's button today). The new station is found through the
    session (`station.list`) and started with `station.start`; what plays is read from `inspect` (current, upcoming,
    recent tracks). What the app said is every label that became visible after a step.
  * Stations management: Listen > "Your stations" (the chip today). A control is findable when it is a visible button
    on that list whose label or tooltip says so, or appears after pressing one visible control on the list that names
    the station or says Manage/Edit/Open/Details. "More actions" menus are never opened.

Author-set limits: SHELF_S 3 s for the shelves to show items or say why (5 s for the huge library); START_S 6 s for a
station to play; SAID_S 3 s for a message; STALL_S 1 s for the longest stall of the window while shelves load;
QUIET_S: no request to Jellyfin from 0.6 s after the dialog was closed.

Writes OUTPUT/sts-acceptance.json (judged by acceptance_verdict.py against expected/sts.checks). Ends with
"N passed, M failed".
"""
import functools
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if '--repo' in sys.argv:
    at = sys.argv.index('--repo')
    sys.argv[at:at + 2] = ['--source', str(Path(sys.argv[at + 1]) / 'src')]

SHELF_S, HUGE_S, START_S, SAID_S, STALL_S, QUIET_S = 3., 5., 6., 3., 1., .6
SHELF_PATTERNS = {
    'playlists': r'(?i)\bplaylists?\b',
    'audiomuse': r'(?i)audiomuse',
    'history': r'(?i)\bplaying\b|\bplayed\b|history|\brecent|listened',
    'genre': r'(?i)\bgenres?\b',
    'artist': r'(?i)\bartists?\b',
}
SHELF_WORDS = {'playlists': 'Your playlists', 'audiomuse': 'AudioMuse mixes', 'history': "From what you've been playing",
               'genre': 'A genre', 'artist': 'An artist'}
OBJECT = {'playlists': r'(?i)playlist', 'audiomuse': r'(?i)audiomuse|\bmix', 'history': r'(?i)play|listen|history',
          'genre': r'(?i)genre', 'artist': r'(?i)artist'}
EMPTY = r'(?i)\bno\b|\bnone\b|nothing|empty|\byet\b|\bzero\b|any\b'
FAILURE = r'(?i)could not|couldn.t|can.t|cannot|failed|\berror|unreach|not (be )?reach|try again|did not answer|not answer|unavailable|went wrong|problem'
CHROME = r'^(Nothing chosen yet\.|Starts from:.*|Mood|Start from|Name it,.*)$'
SCENARIOS = ('shelves', 'library_start', 'start_playlist', 'start_mix', 'start_genre', 'start_artist', 'start_history', 'start_legacy', 'start_liked', 'nothing_playable',
             'empty_genre', 'no_jellyfin', 'empty_library', 'audiomuse_off', 'audiomuse_down', 'jellyfin_fails',
             'jellyfin_down', 'cancel_loading', 'huge', 'manage')
HISTORY_TITLES = ('Harbour lights', 'Low tide', 'Night ferry')
RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append({'criterion': name, 'pass': bool(ok), 'detail': str(detail)[:600]})
    print(('PASS  ' if ok else 'FAIL  ') + name + ((' :: ' + str(detail)[:600]) if detail else ''), flush=True)


def part_file(output, scenario):
    return Path(output) / ('sts-part-%s.json' % scenario)


def either(*patterns):
    """One case-insensitive pattern for any of `patterns` (Python 3.11+ refuses a global (?i) that does not lead)."""
    return '(?i)' + '|'.join('(?:%s)' % p.removeprefix('(?i)') for p in patterns)


def sentence(text, *patterns):
    return (isinstance(text, str) and len(re.findall(r'[A-Za-z]{3,}', text)) >= 3
            and all(re.search(pattern, text) for pattern in patterns))


# ------------------------------------------------------------------------------------------------ the parent

def parent(args):
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    only = os.environ.get('STS_ONLY', '').split()      # development aid: run these scenarios only
    for scenario in [name for name in SCENARIOS if not only or name in only]:
        part = part_file(output, scenario)
        part.unlink(missing_ok=True)
        environment = dict(os.environ, LISTENING_PROBE_LAUNCHED='1')
        command = [sys.executable, __file__, '--source', args.source, '--output', str(output), '--scenario', scenario]
        try:
            done = subprocess.run(command, env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, timeout=300)
            text, ended = done.stdout, 'exit %s' % done.returncode
        except subprocess.TimeoutExpired as error:
            text = error.stdout.decode(errors='replace') if isinstance(error.stdout, bytes) else (error.stdout or '')
            ended = 'timeout'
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
    shares = o6_env.kdeconnect_asked(output, share_only=True)
    RESULTS.append({'criterion': 'KDE1 nothing in this run was shared to a phone: the refusing kdeconnect-cli was asked for no share '
                                 '(harness guard)', 'pass': not shares, 'detail': repr(shares[:3])})
    (output / 'sts-acceptance.json').write_text(json.dumps(RESULTS, indent=1))
    passed = sum(1 for r in RESULTS if r['pass'])
    print('%d passed, %d failed' % (passed, len(RESULTS) - passed))


# ------------------------------------------------------------------------------------------------ one scenario

class Missing(Exception):
    """A step could not be driven: the surface lacks what it needs. The checks it guards fail with this reason."""


class Surface:
    """The window as the listener meets it, and the fixture servers behind it."""

    def __init__(self, env, fixture):
        self.env, self.Gtk = env, env.Gtk
        self.app = env.app
        self.fx = fixture
        self.known = set()

    # ---- reading

    def roots(self):
        found = []
        for top in self.Gtk.Window.list_toplevels():
            if not top.get_visible():
                continue
            found.append(top)
            dialog = getattr(top, 'get_visible_dialog', lambda: None)()
            if dialog is not None and dialog.get_root() != top:
                found.append(dialog)
        return found

    def walk(self, root=None):
        for top in ([root] if root is not None else self.roots()):
            yield from self.env.widgets(top)

    def mapped(self, root=None):
        return [w for w in self.walk(root) if w.get_mapped()]

    def texts(self, root=None):
        return {w.get_text() for w in self.walk(root) if isinstance(w, self.Gtk.Label) and w.get_mapped() and w.get_text()}

    def caption(self, button):
        value = button.get_label() if hasattr(button, 'get_label') else None
        if not value:
            value = ' '.join(w.get_text() for w in self.env.widgets(button) if isinstance(w, self.Gtk.Label) and w.get_text())
        return value or ''

    def buttons(self, text, root=None):
        pool = [w for w in self.walk(root) if isinstance(w, self.Gtk.Button) and w.get_mapped()]
        named = [w for w in pool if self.caption(w) == text]
        return named or [w for w in pool if not self.caption(w) and w.get_tooltip_text() == text]

    def offered(self, root=None):
        return sorted({self.caption(w) or (w.get_tooltip_text() or '') for w in self.walk(root)
                       if isinstance(w, self.Gtk.Button) and w.get_mapped()} - {''})

    # ---- acting

    def pump(self, seconds):
        self.env.pump(seconds)

    def watch(self, seconds, root=None):
        seen, end = set(self.texts(root)), time.monotonic() + seconds
        while time.monotonic() < end:
            self.env.pump(.1)
            seen |= self.texts(root)
        return seen

    def said(self, action, seconds=SAID_S):
        before = self.texts() | self.known
        action()
        return sorted(self.watch(seconds) - before)

    def until(self, condition, limit, tick=.1):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if condition():
                return True
            self.env.pump(tick)
        return bool(condition())

    def click(self, widget):
        if isinstance(widget, self.Gtk.ToggleButton):
            if not widget.get_active():
                widget.set_active(True)
        elif isinstance(widget, self.Gtk.Button):
            widget.emit('clicked')
        else:
            widget.activate()
        self.env.pump(.3)

    def press(self, text, root=None):
        found = self.buttons(text, root)
        if not found:
            raise Missing('no visible control %r; visible controls: %r' % (text, self.offered(root)[:60]))
        self.click(found[0])
        return found[0]

    def window_action(self, name):
        self.app.window.activate_action(name, None)
        self.env.pump(.8)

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

    # ---- the session

    def inspect(self):
        return self.env.service.execute('inspect', {})

    def stations(self):
        return self.env.controller.stations()

    def errors(self):
        found = self.inspect().get('errors') or {}
        return [str(v) for v in found.values() if v] if isinstance(found, dict) else []

    def station_state(self):
        return self.inspect().get('station') or {}

    def played(self):
        state = self.station_state()
        rows = [state.get('current')] + list(state.get('upcoming') or []) + list(state.get('recent') or [])
        return [row.get('id') for row in rows if isinstance(row, dict) and row.get('id')]


# ---- the shelves

class Shelves:
    """The New station dialog's shelves, read by meaning (the module docstring says how)."""

    def __init__(self, s, dialog):
        self.s, self.dialog, self.Gtk = s, dialog, s.Gtk

    def nodes(self):
        return [w for w in self.s.env.widgets(self.dialog) if w.get_mapped()]

    def headings(self, nodes=None):
        nodes = nodes if nodes is not None else self.nodes()
        found = {}
        for index, widget in enumerate(nodes):
            if not isinstance(widget, self.Gtk.Label):
                continue
            text = widget.get_text() or ''
            if not text or len(text.split()) > 8 or re.match(CHROME, text):
                continue
            for shelf, pattern in SHELF_PATTERNS.items():
                if shelf in found or not re.search(pattern, text):
                    continue
                if shelf == 'playlists' and re.search(SHELF_PATTERNS['audiomuse'], text):
                    continue
                found[shelf] = (index, widget)
        return found

    def inside_button(self, widget):
        parent = widget.get_parent()
        while parent is not None and parent is not self.dialog:
            if isinstance(parent, self.Gtk.Button) and not isinstance(parent, self.Gtk.MenuButton):
                return parent
            parent = parent.get_parent()
        return None

    def reveal(self, shelf):
        """Press a heading that is a control (an expander, a collapsed shelf) once."""
        found = self.headings().get(shelf)
        if found:
            button = self.inside_button(found[1])
            if button is not None and not getattr(self, 'revealed_' + shelf, False):
                setattr(self, 'revealed_' + shelf, True)
                self.s.click(button)
                self.s.pump(.4)

    def region(self, shelf):
        """The widgets of one shelf, or None when it has no heading."""
        self.reveal(shelf)
        nodes = self.nodes()
        heads = self.headings(nodes)
        if shelf not in heads:
            return None
        index, heading = heads[shelf]
        others = {id(w) for key, (_i, w) in heads.items() if w is not heading}
        node = heading
        while True:
            parent = node.get_parent()
            if parent is None or parent is self.dialog:
                break
            if any(id(w) in others for w in self.s.env.widgets(parent)):
                break
            node = parent
        if node is not heading and node is not self.inside_button(heading):
            return [w for w in self.s.env.widgets(node) if w.get_mapped()]
        after = sorted(i for i, _w in heads.values() if i > index)
        end = after[0] if after else len(nodes)
        if not after:   # the last shelf of a flat layout ends with the container that holds the headings
            container = heading.get_parent()
            members = {id(w) for w in self.s.env.widgets(container)} if container is not None else set()
            end = next((i for i in range(index + 1, len(nodes)) if id(nodes[i]) not in members), len(nodes))
        return nodes[index:end]

    def texts(self, shelf):
        region = self.region(shelf)
        if region is None:
            return None
        return [w.get_text() for w in region if isinstance(w, self.Gtk.Label) and w.get_text()
                and not re.match(CHROME, w.get_text())]

    def has(self, shelf, name):
        texts = self.texts(shelf) or []
        return any(text == name for text in texts) or any(name in text for text in texts)

    def heading_text(self, shelf):
        found = self.headings().get(shelf)
        return found[1].get_text() if found else None

    def wait_ready(self, shelves, limit, ready):
        """Wait until every shelf in `shelves` satisfies ready(shelf, texts)."""
        return self.s.until(lambda: all((t := self.texts(x)) is not None and ready(x, t) for x in shelves), limit)

    def choose(self, shelf, name):
        """Choose the item called `name` on `shelf`."""
        region = self.region(shelf)
        if region is None:
            raise Missing('the dialog has no shelf %r; it shows %r' % (SHELF_WORDS[shelf], sorted(self.s.texts(self.dialog))[:40]))
        labels = [w for w in region if isinstance(w, self.Gtk.Label) and w.get_text() == name]
        labels = labels or [w for w in region if isinstance(w, self.Gtk.Label) and name in (w.get_text() or '')
                            and not re.search(SHELF_PATTERNS.get(shelf, '$^'), w.get_text())]
        if not labels:
            raise Missing('shelf %r does not show %r; it shows %r' % (SHELF_WORDS[shelf], name, self.texts(shelf)[:30]))
        label = labels[0]
        members = {id(w) for w in region}
        node = label
        for _level in range(6):
            if isinstance(node, self.Gtk.Button) and not isinstance(node, self.Gtk.MenuButton):
                self.s.click(node)
                return
            if isinstance(node, (self.Gtk.ListBoxRow, self.Gtk.FlowBoxChild)) and (
                    not isinstance(node, self.Gtk.ListBoxRow) or node.get_activatable()):
                node.activate()
                self.s.pump(.3)
                return
            parent = node.get_parent()
            if parent is None or id(parent) not in members:
                break
            starts = [w for w in self.s.env.widgets(parent) if isinstance(w, self.Gtk.Button) and w.get_mapped()
                      and not isinstance(w, self.Gtk.MenuButton) and label not in list(self.s.env.widgets(w))]
            if len(starts) == 1:
                self.s.click(starts[0])
                return
            if len(starts) > 1:
                named = [w for w in starts if name in (w.get_tooltip_text() or '') or re.search(
                    r'(?i)start|choose|use|pick|select', self.s.caption(w) or w.get_tooltip_text() or '')]
                if named:
                    self.s.click(named[0])
                    return
                break
            node = parent
        raise Missing('nothing to press for %r on shelf %r' % (name, SHELF_WORDS[shelf]))


# ---- the fixture

class Fixture:
    """The fake servers and what the scenario connected."""

    def __init__(self, env, jellyfin='normal', audiomuse='ok', history=True):
        """`history`: True (three library plays and a radio play through the session), 'legacy' (plays in the 2.14.0
        format: no Jellyfin id), 'liked' (only a radio play, and an artist given "More like this"), or False."""
        import test_listening_sts_oracles as sts
        self.sts, self.env = sts, env
        online = env.online_services
        self.library = sts.Library('normal' if jellyfin in ('normal', 'fails', 'slow') else
                                   jellyfin if jellyfin in ('empty', 'huge') else 'normal')
        self.jellyfin = self.audiomuse = None
        if jellyfin in ('normal', 'empty', 'huge', 'fails', 'slow'):
            self.jellyfin = sts.FakeJellyfin(self.library)
            sts.connect(online, self.jellyfin)
        elif jellyfin == 'down':
            sts.connect(online, sts.closed_port(), user_id=sts.gid('user', 'listener'))
        if audiomuse == 'ok':
            self.audiomuse = sts.FakeAudioMuse(self.library)
            sts.connect(online, audiomuse=self.audiomuse)
        elif audiomuse == 'down':
            sts.connect(online, audiomuse=sts.closed_port())
        self.history, self.liked = [], []
        if history is True and self.jellyfin is not None:
            self.seed_history()
        elif history == 'legacy':
            self.seed_legacy()
        elif history == 'liked':
            self.seed_liked()
        if self.jellyfin is not None:
            if jellyfin == 'fails':
                self.jellyfin.fault = (500, b'"Error processing request."')
            if jellyfin == 'slow':
                self.jellyfin.delay = 3.

    def seed_history(self):
        """Play three library tracks and a radio station through the session, as the listener would."""
        env = self.env
        for title in HISTORY_TITLES:
            track = self.library.track(title)
            reference = self.library.reference(track)
            env.service.execute('music', {'item': {'reference': reference, 'name': reference['name']}})
            env.settle(.8)
            self.history.append(track)
        env.start_station_room()      # a radio play in the history too
        env.service.execute('leave', {'fade_seconds': 0})
        env.settle(.5)

    def seed_legacy(self):
        """Decision 2: plays recorded by 2.14.0 (name, artist, hash of the id). One matches a library track; the other
        names a track that exists under the same name and artist but with another id (re-added), so its hash does not
        match and it must not be used."""
        controller, lib, sts = self.env.controller, self.library, self.sts
        harbour, ghost = lib.track('Harbour lights'), lib.track('Lost track')
        with controller.lock:
            now = controller.clock()
            controller.history.record(sts.legacy_play(harbour), 'chosen', now - 600)
            controller.history.record(sts.legacy_play(ghost, identity=sts.gid('track', 'deleted original')), 'chosen', now - 300)
            controller.history.save()
        self.history = [harbour]

    def seed_liked(self):
        """Decision 1: no library play, only a radio play and an artist the listener gave "More like this"."""
        env = self.env
        env.start_station_room()
        env.service.execute('leave', {'fade_seconds': 0})
        env.settle(.5)
        station = next(s for s in env.controller.stations() if s['name'] == 'Morning lift')
        with env.controller.lock:
            env.controller.station_memory[station['id']] = {'liked_artists': ['bay choir'], 'disliked': [], 'reset_at': -1}
            env.controller._persist()
        self.liked = [self.library.named('MusicArtist', 'Bay Choir')]

    def related(self):
        """Every track a station seeded from the history may play: the plays, their artists' tracks, their Instant
        Mix, and what AudioMuse calls similar to them."""
        lib = self.library
        ids = {t['Id'] for t in self.history}
        artists = {t['ArtistId'] for t in self.history} | {a['Id'] for a in self.liked}
        for artist in self.liked:
            ids |= lib.mix_ids(artist)
            if self.audiomuse is not None:
                ids |= self.audiomuse.similar_ids([t for t in lib.tracks() if t['ArtistId'] == artist['Id']])
        ids |= {t['Id'] for t in lib.tracks() if t['ArtistId'] in artists}
        for track in self.history:
            ids |= lib.mix_ids(track)
            ids |= lib.mix_ids(lib.items[track['ArtistId']])
        if self.audiomuse is not None:
            ids |= self.audiomuse.similar_ids(self.history)
        return ids

    def stop(self):
        for fake in (self.jellyfin, self.audiomuse):
            if fake is not None:
                fake.stop()


def history_count(s):
    return len(s.env.service.execute('history.list', {}).get('plays') or [])


def back_to_listen(s):
    """Listen's index: Listen, then Back while a page inside it (a station's page) is shown."""
    s.close_dialog()
    s.window_action('win.show-listen')
    for _attempt in range(3):
        if s.buttons('New station'):
            return
        back = [w for w in s.mapped() if isinstance(w, s.Gtk.Button) and re.match(r'^(‹|Back\b)', s.caption(w) or w.get_tooltip_text() or '')]
        if not back:
            return
        s.click(back[0])
        s.pump(.6)


def open_new_station(s):
    back_to_listen(s)
    s.press('New station')
    s.pump(.2)
    dialog = s.dialog()
    if dialog is None:
        raise Missing('New station opened no dialog')
    return dialog, Shelves(s, dialog)


def start(s):
    """The app as `listening-room` launches it (the window on Rooms), then Listen."""
    if s.app.window is None or not s.app.window.get_visible():
        class CommandLine:
            def get_arguments(self):
                return ['listening-room']

            def printerr(self, text):
                print('APP: ' + text)
        s.env.next_window.NextApp.do_command_line(s.app, CommandLine())
        s.pump(2.5)
    s.window_action('win.show-listen')
    s.known |= s.watch(.6)
    return s.app.window


class Steps:
    """Checks guarded by steps: when a step cannot be driven, every check not yet made fails with the reason."""

    def __init__(self, *names):
        self.names, self.done = list(names), set()

    def check(self, name, ok, detail=''):
        self.done.add(name)
        check(name, ok, detail)

    def __enter__(self):
        return self

    def __exit__(self, kind, error, _tb):
        if kind is None or not issubclass(kind, Missing):
            for name in self.names:
                if name not in self.done:
                    check(name, False, 'the scenario did not reach this check')
            return False
        for name in self.names:
            if name not in self.done:
                check(name, False, 'not reached: %s' % error)
        return True


def create_and_start(s, dialog, mood=None):
    """Create the chosen station (with a mood) and start it. (new station, seconds to play or None, said texts)."""
    before = {x['id'] for x in s.stations()}
    if mood:
        s.press(mood, dialog)
    create = [b for b in s.buttons('Create station', dialog) if b.get_sensitive()]
    if create:
        s.click(create[0])
    elif s.buttons('Create station', dialog):
        raise Missing('"Create station" stays unavailable after choosing; the dialog says %r' % sorted(s.texts(dialog))[:30])
    s.env.settle(.5)
    if not s.until(lambda: {x['id'] for x in s.stations()} - before, SAID_S):
        raise Missing('no station was saved after choosing and Create station')
    new = [x for x in s.stations() if x['id'] not in before][0]
    seen_before = s.texts() | s.known
    began = time.monotonic()
    mine = lambda: ((s.station_state().get('definition') or {}).get('id') == new['id']
                    and s.station_state().get('current'))
    s.until(lambda: mine() or s.errors(), START_S)
    s.started_by_create = bool(mine())
    if not mine() and not s.errors():     # Create did not start it (criterion 16): start it, to judge what it plays
        try:
            s.env.service.execute('station.start', {'id': new['id']})
        except Exception as error:         # noqa: BLE001  a refusal is something the session said
            return new, None, [str(error)]
        s.until(lambda: mine() or s.errors(), START_S)
    seconds = time.monotonic() - began if mine() else None
    s.first_heard = (s.station_state().get('current') or {}).get('id') if mine() else None
    said = sorted(s.watch(1.) - seen_before) + s.errors()
    return new, seconds, said


# ------------------------------------------------------------------------------------------------ scenarios

def read_shelves(s, limit=SHELF_S):
    dialog, shelves = open_new_station(s)
    shelves.wait_ready(('playlists', 'audiomuse', 'history', 'genre', 'artist'), limit,
                       lambda shelf, texts: len(texts) > 1)
    return dialog, shelves


def s_shelves(s):
    """Criteria 1-5, 13: the shelves and what is on them, with everything connected."""
    start(s)
    check('P1 the fixture: Jellyfin and AudioMuse are connected and the history has the three library plays (probe premise)',
          s.fx.jellyfin and s.fx.audiomuse and history_count(s) >= 3, 'plays %d' % history_count(s))
    began = time.monotonic()
    dialog, shelves = read_shelves(s)
    took = time.monotonic() - began
    for shelf in ('playlists', 'audiomuse', 'history', 'genre', 'artist'):
        check('B1 New station opens on shelves: "%s" is shown without typing or pressing anything' % SHELF_WORDS[shelf],
              shelves.texts(shelf) is not None and len(shelves.texts(shelf)) > 1,
              'heading %r; dialog shows %r' % (shelves.heading_text(shelf), sorted(s.texts(dialog))[:30]))
    check('B2 the shelves show within %g s of opening' % SHELF_S, took <= SHELF_S + .5, 'took %.1f s' % took)
    searches = [w for w in s.mapped(dialog) if isinstance(w, s.Gtk.SearchEntry)]
    focus = dialog.get_focus() if hasattr(dialog, 'get_focus') else None
    links = [w for w in s.mapped(dialog) if isinstance(w, s.Gtk.Entry) and (w.get_placeholder_text() or '').startswith('http')]
    check('B7 New station does not open on "Stream link": no link field is shown on opening', not links, len(links))
    check('B3 search is not the first thing shown: no search field is shown or focused on opening',
          not searches and not isinstance(focus, s.Gtk.SearchEntry), 'shown search fields %d' % len(searches))
    lib = s.fx.library
    own = [lib.items[i]['Name'] for i in lib.playlists if not s.fx.sts.audiomuse_mix(lib.items[i]['Name'])]
    mixes = [s.fx.sts.audiomuse_mix(lib.items[i]['Name']) for i in lib.playlists if s.fx.sts.audiomuse_mix(lib.items[i]['Name'])]
    shown1 = shown(shelves, 'playlists', own + mixes)
    check('S1a "Your playlists" offers the listener\'s own Jellyfin playlists', bool(set(shown1) & set(own)), shelves.texts('playlists'))
    check('S1b no AudioMuse mix is on "Your playlists"', shelves.texts('playlists') is not None
          and not any(m in t for t in shelves.texts('playlists') for m in ('Chill Evening', 'Late Night Drive')), shelves.texts('playlists'))
    shown2 = shown(shelves, 'audiomuse', mixes + own)
    check('S2a the AudioMuse shelf offers AudioMuse\'s mixes', bool(set(shown2) & set(mixes)), shelves.texts('audiomuse'))
    check('S2b the AudioMuse shelf holds none of the listener\'s own playlists (not even "automatic for the people", '
          '"Road trip instant" or "My_automatic_backup")', shelves.texts('audiomuse') is not None
          and not any(o in t for t in shelves.texts('audiomuse') for o in own), shelves.texts('audiomuse'))
    check('S2c the AudioMuse shelf is labelled as AudioMuse\'s', bool(re.search('(?i)audiomuse', shelves.heading_text('audiomuse') or '')),
          shelves.heading_text('audiomuse'))
    # An ending that is part of the listener's own playlist name ("My_automatic_backup") is that name, not AudioMuse's.
    endings = [t for t in s.texts(dialog) if re.search(r'_automatic|_instant', functools.reduce(lambda t, o: t.replace(o, ''), own, t))]
    check('S2d no AudioMuse mix is shown with its technical name ending (_automatic, _instant)',
          shelves.texts('audiomuse') is not None and not endings, endings)
    check('S2e the listener\'s playlist "My_automatic_backup" is on "Your playlists" as written (criteria 3, 12)',
          'My_automatic_backup' in own and shelves.has('playlists', 'My_automatic_backup'), shelves.texts('playlists'))
    check('S3a "From what you\'ve been playing" offers a start', choices(s, shelves, 'history') > 0, shelves.texts('history'))
    genres = [g['Name'] for g in lib.of('MusicGenre')]
    artists = [a['Name'] for a in lib.of('MusicArtist')]
    check('S4a the genre shelf offers genres of the library', bool(shown(shelves, 'genre', genres)), shelves.texts('genre'))
    check('S4b the artist shelf offers artists of the library', bool(shown(shelves, 'artist', artists)), shelves.texts('artist'))
    for shelf in ('playlists', 'audiomuse', 'history', 'genre', 'artist'):
        count = choices(s, shelves, shelf)
        check('B5 "%s" offers a few choices at a time (1 to %d), not a listing' % (SHELF_WORDS[shelf], FEW), 0 < count <= FEW,
              '%d choices' % count)
        check('R1 the choices on "%s" are shown with artwork' % SHELF_WORDS[shelf], art(s, shelves.region(shelf) or []),
              [type(w).__name__ for w in (shelves.region(shelf) or [])][:20])
    check('B6 the moods are offered beside the shelves, in the same dialog', bool(s.buttons('Calm', dialog)) and bool(s.buttons('Lively', dialog)),
          s.offered(dialog)[:40])
    s.env.shot(s.app.window, 'sts-shelves')
    every = s.texts(dialog)
    markup = [n for n in (s.fx.sts.MARKUP_NAME, s.fx.sts.MARKUP_ARTIST) if any(n in t for t in every)]
    garbled = [t for t in every if re.search(r'Bold.*loud|Sigur R', t) and not any(n in t for n in markup)]
    check('M1 names with markup characters, where shown, are shown as written (never parsed or blanked)', not garbled, garbled)
    content = dialog.get_child() if hasattr(dialog, 'get_child') and dialog.get_child() is not None else dialog
    width, window = content.get_width(), s.app.window.get_width()
    check('M3 a playlist name of 350 characters does not widen the dialog past the window',
          shelves.texts('playlists') is not None and 0 < width <= window, 'dialog %d px, window %d px' % (width, window))
    s.close_dialog()
    with Steps('A1 a station from one song keeps going by default: no continuation option is left off for the listener to find',
               'B4 search is still there as a fallback: Library search finds a track and a station made from it plays') as st:
        dialog, _shelves = open_new_station(s)
        s.press('Search', dialog)
        if s.buttons('Library', dialog):
            s.press('Library', dialog)
        fields = [w for w in s.mapped(dialog) if isinstance(w, (s.Gtk.SearchEntry, s.Gtk.Entry))
                  and w.get_tooltip_text() != 'Station name' and w.get_placeholder_text() != 'Station name']
        if not fields:
            raise Missing('pressing Search shows no search field')
        fields[0].set_text('Harbour')
        fields[0].emit('activate')
        s.until(lambda: s.buttons('Start from Harbour lights', dialog) or [b for b in s.mapped(dialog) if isinstance(b, s.Gtk.Button)
                and 'Harbour lights' in (b.get_tooltip_text() or '')], SHELF_S)
        found = [b for b in s.mapped(dialog) if isinstance(b, s.Gtk.Button) and 'Harbour lights' in (b.get_tooltip_text() or '')]
        if not found:
            raise Missing('Library search for "Harbour" shows no "Harbour lights" to start from; says %r' % sorted(s.texts(dialog))[:30])
        s.click(found[0])
        s.pump(.4)
        optin = [w for w in s.mapped(dialog) if isinstance(w, s.Gtk.CheckButton) and not w.get_active()
                 and re.search(r'(?i)similar|keep|continu|going', w.get_label() or '')]
        st.check('A1 a station from one song keeps going by default: no continuation option is left off for the listener to find',
              not optin, [w.get_label() for w in optin])
        new, seconds, said = create_and_start(s, dialog)
        st.check('B4 search is still there as a fallback: Library search finds a track and a station made from it plays',
                 seconds is not None, 'said %r' % said)
    wire(s)


FEW = 12      # author-set: "a few choices" per shelf at a time


def shown(shelves, shelf, names):
    """Which of `names` the shelf shows (a label that is the name, or holds it)."""
    texts = shelves.texts(shelf) or []
    return [n for n in names if any(t == n or n in t for t in texts)]


def choices(s, shelves, shelf):
    """How many things the shelf offers to press (buttons, rows), not counting its heading or a "more" control."""
    region = shelves.region(shelf) or []
    found = shelves.headings().get(shelf)
    heading = shelves.inside_button(found[1]) if found else None
    count = 0
    for w in region:
        if w is heading or isinstance(w, s.Gtk.MenuButton) or (shelves.inside_button(w) is not None and not isinstance(w, s.Gtk.Button)):
            continue
        if isinstance(w, s.Gtk.Button):
            if shelves.inside_button(w) is not None or re.search(r'(?i)more|all|show|see|search', s.caption(w) or ''):
                continue
            count += 1
        elif isinstance(w, s.Gtk.FlowBoxChild) or isinstance(w, s.Gtk.ListBoxRow) and w.get_activatable():
            if not any(isinstance(x, s.Gtk.Button) for x in s.env.widgets(w)):
                count += 1
    return count


def art(s, region):
    """Whether a shelf shows artwork: a picture, an image drawn from a picture (not a symbolic icon), a drawing area,
    or a tile the app styles as art (a CSS class naming art, cover or tile)."""
    for w in region:
        if isinstance(w, (s.Gtk.Picture, s.Gtk.DrawingArea)):
            return True
        if isinstance(w, s.Gtk.Image) and w.get_storage_type() in (s.Gtk.ImageType.PAINTABLE, s.Gtk.ImageType.GICON) \
                and not (w.get_icon_name() or '').endswith('-symbolic'):
            return True
        if any(re.search(r'art|cover|tile', c) for c in w.get_css_classes()):
            return True
    return False


def continuation(s, item):
    """Criterion 15: after its own tracks a station may go on with the item's Instant Mix or AudioMuse's similar tracks."""
    lib = s.fx.library
    own = [lib.items[i] for i in (lib.entries.get(item['Id']) or item.get('Tracks') or [item['Id']])
           if lib.items[i]['Type'] == 'Audio']
    found = lib.mix_ids(item) | {i for t in own for i in lib.mix_ids(t)}
    if s.fx.audiomuse is not None:
        found |= s.fx.audiomuse.similar_ids(own)
    return found


def save_as_offered(s, station):
    """Where "Save as station" is offered for a saved, playing station: Now, Listen, and the menus naming it."""
    found = []
    for page in ('win.show-now', 'win.show-listen'):
        s.window_action(page)
        found += ['%s: button' % page for w in s.mapped() if isinstance(w, s.Gtk.Button)
                  and re.search(r'(?i)save as (a )?station', s.caption(w) or w.get_tooltip_text() or '')]
        for menu in [w for w in s.mapped() if isinstance(w, s.Gtk.MenuButton) and station and station in (w.get_tooltip_text() or '')]:
            popover = menu.get_popover()
            items = [s.caption(w) for w in (s.env.widgets(popover) if popover else []) if isinstance(w, s.Gtk.Button)]
            found += ['%s: menu %r' % (page, i) for i in items if re.search(r'(?i)save as (a )?station', i)]
    return found


def wire(s):
    sts = s.fx.sts
    if s.fx.jellyfin is not None:
        check('W1 every Jellyfin request carried the MediaBrowser Authorization header and no token in the URL',
              not sts.wire_faults(s.fx.jellyfin.log), sts.wire_faults(s.fx.jellyfin.log)[:5])
    if s.fx.audiomuse is not None:
        writes = [e['path'] for e in s.fx.audiomuse.log if e['path'].startswith(sts.AUDIOMUSE_WRITES)]
        check('W2 AudioMuse was never sent the Jellyfin token, asked only routes 0.8.8 has, and asked to change nothing',
              not sts.wire_faults(s.fx.audiomuse.log, 'audiomuse') and not s.fx.audiomuse.unknown and not writes,
              (sts.wire_faults(s.fx.audiomuse.log, 'audiomuse')[:3], s.fx.audiomuse.unknown[:5], writes[:5]))


def start_from(s, shelf, name, label, expect, mix=False):
    """Choose NAME on SHELF (else the shelf's first choice), set a mood, create the station, start it, and judge what
    plays against `expect(item)`, the tracks the chosen library item may play (the item is the saved station's seed)."""
    names = ['%s-a a station is made from "%s", with the mood chosen in the dialog' % (label, SHELF_WORDS[shelf]),
             '%s-b it plays within %g s' % (label, START_S),
             '%s-c it plays only from what was chosen' % label,
             '%s-d it is a running station: more than one track to play' % label,
             '%s-e the station is named as the listener saw the choice (no ids, no technical endings)' % label,
             '%s-f Now shows the station by that name' % label,
             '%s-h Create station also starts it' % label]
    if mix:
        names.append('%s-g Jellyfin was asked for an Instant Mix' % label)
    with Steps(*names) as st:
        start(s)
        dialog, shelves = read_shelves(s)
        mixes_before = len(s.fx.jellyfin.mixes()) if s.fx.jellyfin else 0
        if shelves.has(shelf, name):
            shelves.choose(shelf, name)
        else:
            choose_first(s, shelves, shelf)
        new, seconds, said = create_and_start(s, dialog, 'Calm')
        reference = ((new.get('sources') or [{}])[0].get('reference') or {})
        item = s.fx.library.items.get(s.fx.sts.guid_key(reference.get('id', ''))) if reference.get('id') else None
        st.check(names[0], (new.get('preferences') or {}).get('energy') == 'Low', new.get('preferences'))
        st.check(names[1], seconds is not None, 'errors %r; said %r' % (s.errors(), said[:8]))
        played = s.played()
        first, allowed = expect(item) if item else (set(), set())
        allowed = allowed | continuation(s, item) if item else allowed
        st.check(names[2], played and s.first_heard in first and set(played) <= allowed, 'seed %r; first %r; played %r' % (
            item and item['Name'], s.fx.library.items.get(s.first_heard or '', {}).get('Name'),
            [s.fx.library.items.get(i, {}).get('Name', i) for i in played]))
        st.check(names[6], s.started_by_create, 'Create station saved it but nothing started')
        st.check(names[3], len(set(played)) >= 2, 'tracks %d' % len(set(played)))
        shown_name = s.fx.sts.audiomuse_mix(item['Name']) or item['Name'] if item else None
        st.check(names[4], bool(shown_name) and new.get('name', '').startswith(shown_name[:40])
                 and not re.search(r'_automatic|_instant|[0-9a-f]{32}', new.get('name', '')), (new.get('name'), shown_name))
        s.window_action('win.show-now')
        s.pump(1.)
        s.env.shot(s.app.window, 'sts-now-' + label)
        st.check(names[5], any(new.get('name', '\0')[:30] in t for t in s.texts()), sorted(s.texts())[:30])
        if mix:
            st.check(names[7], len(s.fx.jellyfin.mixes()) > mixes_before, s.fx.jellyfin.paths()[-8:])
        if label == 'F1':
            offers = save_as_offered(s, new.get('name', ''))
            check('V1 a saved station never offers "Save as station" (Now, Listen, its card\'s menu)', not offers, offers)
    wire(s)


def s_start_playlist(s):
    """Criterion 6 for shelf 1."""
    lib = s.fx.library
    start_from(s, 'playlists', 'Evening wind-down', 'F1', lambda item: (set(lib.entries.get(item['Id'], [])),) * 2)


def s_start_mix(s):
    """Criterion 6 for shelf 2."""
    lib = s.fx.library
    start_from(s, 'audiomuse', 'Late Night Drive', 'F2', lambda item: (set(lib.entries.get(item['Id'], [])),) * 2)


def s_start_genre(s):
    """Criterion 6 for shelf 4, a genre."""
    lib = s.fx.library
    start_from(s, 'genre', 'Choral', 'F3', lambda item: (lib.mix_ids(item),) * 2, mix=True)


def s_start_artist(s):
    """Criterion 6 for shelf 4, an artist."""
    lib = s.fx.library
    start_from(s, 'artist', 'Metal Unit', 'F4', lambda item: (lib.mix_ids(item),) * 2, mix=True)


def s_start_history(s):
    """Criterion 6 for shelf 3: a station from what was played (Ambient plays; Metal and Post-rock are unrelated)."""
    start(s)
    check('P2 the history holds the three library plays and a radio play (probe premise)', history_count(s) >= 4,
          'plays %d' % history_count(s))
    expected = s.fx.related()
    names = ['F5-a a station is made from what was played, with the mood chosen in the dialog',
             'F5-b it plays within %g s' % START_S,
             'F5-c it plays only what was played, its artists, its Instant Mix or AudioMuse\'s similar tracks',
             'F5-d it is a running station: more than one track to play']
    with Steps(*names) as st:
        dialog, shelves = read_shelves(s)
        choose_first(s, shelves, 'history')
        new, seconds, said = create_and_start(s, dialog, 'Calm')
        st.check(names[0], (new.get('preferences') or {}).get('energy') == 'Low', new.get('preferences'))
        st.check(names[1], seconds is not None, 'errors %r; said %r' % (s.errors(), said[:8]))
        played = s.played()
        st.check(names[2], played and set(played) <= expected,
                 'played %r' % [s.fx.library.items.get(i, {}).get('Name', i) for i in played])
        st.check(names[3], len(set(played)) >= 2, 'tracks %d' % len(set(played)))
    wire(s)


def history_flow(s, label, names):
    """Choose the history shelf's first start, create, and judge what plays against the fixture's related set."""
    expected = s.fx.related()
    if label == 'Y1':
        check('P4 the history holds two plays in the 2.14.0 format and nothing else (probe premise)', history_count(s) == 2,
              'plays %d' % history_count(s))
    else:
        memory = s.inspect().get('station_learned') or {}
        check('P5 the history holds only a radio play, and one station has learned an artist (probe premise)',
              history_count(s) == 1 and any(memory.values()), 'plays %d; learned %r' % (history_count(s), memory))
    with Steps(*names) as st:
        start(s)
        dialog, shelves = read_shelves(s)
        choose_first(s, shelves, 'history')
        st.check(names[0], True)
        new, seconds, said = create_and_start(s, dialog)
        st.check(names[1], seconds is not None, 'errors %r; said %r' % (s.errors(), said[:8]))
        played = s.played()
        st.check(names[2], played and set(played) <= expected,
                 'played %r' % [s.fx.library.items.get(i, {}).get('Name', i) for i in played])


def s_start_legacy(s):
    """Decision 2: plays recorded by 2.14.0 are matched by name and artist and confirmed against the stored hash."""
    history_flow(s, 'Y1', ['Y1-a plays recorded by 2.14.0 (no Jellyfin id) are matched: "From what you\'ve been playing" offers a start',
                           'Y1-b its station plays within %g s' % START_S,
                           'Y1-c it plays only from the matched play, never a same-named track whose id does not match the stored hash'])


def s_start_liked(s):
    """Decision 1: an artist given "More like this" seeds the history shelf, with no library play at all."""
    history_flow(s, 'Y2', ['Y2-a with no library play but an artist given "More like this", "From what you\'ve been playing" offers a start',
                           'Y2-b its station plays within %g s' % START_S,
                           'Y2-c it plays only that artist, its Instant Mix or AudioMuse\'s similar tracks'])


def choose_first(s, shelves, shelf):
    """Choose the first thing the shelf offers (a shelf whose items the probe cannot name in advance)."""
    region = shelves.region(shelf)
    if region is None:
        raise Missing('the dialog has no shelf %r; it shows %r' % (SHELF_WORDS[shelf], sorted(s.texts(shelves.dialog))[:40]))
    for widget in region:
        if isinstance(widget, s.Gtk.Button) and not isinstance(widget, s.Gtk.MenuButton) and widget.get_sensitive() \
                and not shelves.inside_button(widget) and widget is not shelves.inside_button(shelves.headings()[shelf][1]):
            s.click(widget)
            return
        if isinstance(widget, (s.Gtk.ListBoxRow, s.Gtk.FlowBoxChild)) and (
                not isinstance(widget, s.Gtk.ListBoxRow) or widget.get_activatable()):
            widget.activate()
            s.pump(.3)
            return
    raise Missing('shelf %r offers nothing to press; it shows %r' % (SHELF_WORDS[shelf], shelves.texts(shelf)))


def refused_in_words(s, shelf, name, label, what):
    """An item that cannot play: either not offered, or told in words when chosen or started."""
    name_check = '%s %s is not offered, or the listener is told in words that it cannot play, and nothing plays' % (label, what)
    start(s)
    dialog, shelves = read_shelves(s)
    if shelves.texts(shelf) is None:
        check(name_check, False, 'the dialog has no shelf %r' % SHELF_WORDS[shelf])
        return
    if not shelves.has(shelf, name):
        check(name_check, True, 'not offered')
        return
    before = s.texts() | s.known
    try:
        shelves.choose(shelf, name)
        said_now = sorted(s.watch(1.) - before)
        if any(sentence(t, either(FAILURE, EMPTY)) for t in said_now) and not s.buttons('Create station', dialog) or \
                [b for b in s.buttons('Create station', dialog) if not b.get_sensitive()] and any(sentence(t, either(FAILURE, EMPTY)) for t in said_now):
            check(name_check, True, 'said on choosing: %r' % said_now)
            return
        new, seconds, said = create_and_start(s, dialog)
    except Missing as error:
        check(name_check, False, str(error))
        return
    told = [t for t in said if sentence(t, either(FAILURE, r'no playable|nothing to play|no (music|tracks|songs)'))]
    check(name_check, seconds is None and told and not s.station_state().get('current'), 'said %r' % said[:8])


def s_library_start(s):
    """Criterion 17 (UX review O-SS A2, A5): Listen > Library offers "Start a station" on its pages; playing saves nothing."""
    names = ['L1 Listen > Library shows "Start a station" for an album without opening a menu',
             'L2 it starts a station from that album within %g s' % START_S,
             'L3 it is an unsaved run: it is not in Your stations while it plays, on Now and on Listen',
             'L4 changing a setting of the run saves nothing, or says it saved it and offers Undo, which removes it again',
             'L5 the listener can save the run (Save as station), and only then is it in Your stations, once']
    with Steps(*names) as st:
        start(s)
        back_to_listen(s)
        chips = [w for w in s.mapped() if isinstance(w, s.Gtk.Button) and (s.caption(w) or '') == 'Library']
        if not chips:
            raise Missing('Listen shows no Library control; controls %r' % s.offered()[:40])
        s.click(chips[0])
        s.until(lambda: any('Vespers' in x for x in s.texts()), SHELF_S)
        album = s.fx.library.named('MusicAlbum', 'Vespers')
        control = None
        for label in [w for w in s.mapped() if isinstance(w, s.Gtk.Label) and w.get_text() == 'Vespers']:
            row = label
            for _level in range(5):
                row = row.get_parent()
                if row is None:
                    break
                found = [w for w in s.env.widgets(row) if isinstance(w, s.Gtk.Button) and w.get_mapped()
                         and not isinstance(w, s.Gtk.MenuButton)
                         and re.search(r'(?i)start (a )?station|station from', (s.caption(w) or '') + ' ' + (w.get_tooltip_text() or ''))]
                if found:
                    control = found[0]
                    break
            if control:
                break
        st.check(names[0], control is not None, 'controls %r' % s.offered()[:40])
        if control is None:
            raise Missing('no "Start a station" beside the album Vespers')
        s.click(control)
        dialog = s.dialog()
        if dialog is not None:     # a design may confirm or ask for a mood first
            create = [b for b in s.mapped(dialog) if isinstance(b, s.Gtk.Button) and b.get_sensitive()
                      and re.search(r'(?i)^(start|create)', s.caption(b))]
            if create:
                s.click(create[-1])
        before = [x['id'] for x in s.stations()]
        ok = s.until(lambda: (s.station_state().get('current') or {}).get('id') in set(album['Tracks']), START_S)
        st.check(names[1], ok, 'current %r; errors %r' % ((s.station_state().get('current') or {}).get('name'), s.errors()))
        for page in ('win.show-now', 'win.show-listen'):
            s.window_action(page)
            s.pump(.8)
        added = [x['name'] for x in s.stations() if x['id'] not in before]
        st.check(names[2], ok and not added, 'saved without asking: %r' % added)
        if not ok:
            raise Missing('the run did not start')
        # A setting of the run: a mood choice shown on Listen (the run's page) or Now.
        said, changed = [], False
        for page in ('win.show-listen', 'win.show-now'):
            s.window_action(page)
            calm = [b for b in s.buttons('Lively') + s.buttons('Calm') if b.get_sensitive()]
            if calm:
                said = s.said(lambda: s.click(calm[0]), SAID_S)
                changed = True
                break
        added = [x for x in s.stations() if x['id'] not in before]
        undo = [w for w in s.mapped() if isinstance(w, s.Gtk.Button) and s.caption(w) == 'Undo']
        if not changed or not added:
            st.check(names[3], True, 'nothing saved' + ('' if changed else ' (no setting of the run is shown)'))
        else:
            told = any(re.search(r'(?i)saved', t) for t in said)
            if undo:
                s.click(undo[0])
                s.env.settle(.8)
            removed = not [x for x in s.stations() if x['id'] not in before]
            st.check(names[3], told and undo and removed, 'said %r; undo %d; removed %s' % (said, len(undo), removed))
        before = [x['id'] for x in s.stations()]
        offered = None
        for page in ('win.show-now', 'win.show-listen'):
            s.window_action(page)
            offered = next((w for w in s.mapped() if isinstance(w, s.Gtk.Button)
                            and re.search(r'(?i)^save( as)?( a)? station$', s.caption(w) or w.get_tooltip_text() or '')), None)
            if offered is None:
                for menu in [w for w in s.mapped() if isinstance(w, s.Gtk.MenuButton) and 'Vespers' in (w.get_tooltip_text() or '')]:
                    popover = menu.get_popover()
                    offered = next((w for w in (s.env.widgets(popover) if popover else []) if isinstance(w, s.Gtk.Button)
                                    and re.search(r'(?i)save as station', s.caption(w))), None)
                    if offered is not None:
                        break
            if offered is not None:
                break
        if offered is None:
            raise Missing('no "Save as station" for the run on Now or Listen')
        offered.emit('clicked')
        s.env.settle(.8)
        added = [x for x in s.stations() if x['id'] not in before]
        st.check(names[4], len(added) == 1, [x['name'] for x in added])


def s_nothing_playable(s):
    """Adversarial: a playlist that holds only a music video."""
    refused_in_words(s, 'playlists', 'Nothing playable', 'Z1', 'a playlist with no playable track')


def s_empty_genre(s):
    """Adversarial: a genre Jellyfin lists but no track has."""
    refused_in_words(s, 'genre', 'Spoken Silence', 'Z2', 'a genre with no tracks')


def s_no_jellyfin(s):
    """Criterion 7 (not connected) and 12 (the other seed kinds) with nothing connected."""
    start(s)
    dialog, shelves = open_new_station(s)
    shelves.wait_ready(('playlists', 'genre'), SHELF_S, lambda shelf, texts: len(texts) > 1)
    for shelf in ('playlists', 'audiomuse', 'genre', 'artist', 'history'):
        texts = shelves.texts(shelf)
        where = r'(?i)jellyfin' if shelf != 'audiomuse' else r'(?i)jellyfin|audiomuse'
        check('N1 without Jellyfin, "%s" says where to connect it (Jellyfin, Preferences)' % SHELF_WORDS[shelf],
              texts is not None and any(sentence(t, where, r'(?i)preferences|connections') for t in texts), texts)
    with Steps('G1 a pasted stream link still makes a station', 'G2 built-in radio still makes a station',
               'G3 a radio search still makes a station') as st:
        for label, step in (('G1 a pasted stream link still makes a station', 'link'),
                            ('G2 built-in radio still makes a station', 'builtin'),
                            ('G3 a radio search still makes a station', 'radio')):
            s.close_dialog()
            dialog, _shelves = open_new_station(s)
            before = {x['id'] for x in s.stations()}
            try:
                if step == 'link':
                    press_matching(s, dialog, r'(?i)link')
                    fields = [w for w in s.mapped(dialog) if isinstance(w, s.Gtk.Entry) and not isinstance(w, s.Gtk.SearchEntry)
                              and (w.get_placeholder_text() or '').startswith('http')]
                    if not fields:
                        raise Missing('no link field')
                    fields[0].set_text('https://radio.example.org/live.mp3')
                    fields[0].emit('activate')
                    s.pump(.6)
                elif step == 'builtin':
                    press_matching(s, dialog, r'(?i)built-in')
                    s.pump(.4)
                else:
                    s.press('Search', dialog)
                    if s.buttons('Radio', dialog):
                        s.press('Radio', dialog)
                    fields = [w for w in s.mapped(dialog) if isinstance(w, s.Gtk.SearchEntry)]
                    if not fields:
                        raise Missing('no search field')
                    fields[0].set_text('ambient')
                    fields[0].emit('activate')
                    s.until(lambda: [b for b in s.mapped(dialog) if isinstance(b, s.Gtk.Button) and 'Ambient Drift' in (b.get_tooltip_text() or '')], SHELF_S)
                    found = [b for b in s.mapped(dialog) if isinstance(b, s.Gtk.Button) and 'Ambient Drift' in (b.get_tooltip_text() or '')]
                    if not found:
                        raise Missing('radio search shows no Ambient Drift')
                    s.click(found[0])
                create = [b for b in s.buttons('Create station', dialog) if b.get_sensitive()]
                if not create:
                    raise Missing('Create station is not available')
                s.click(create[0])
                s.env.settle(.5)
                st.check(label, s.until(lambda: {x['id'] for x in s.stations()} - before, SAID_S), [x['name'] for x in s.stations()])
            except Missing as error:
                st.check(label, False, str(error))


def press_matching(s, root, pattern):
    found = [w for w in s.mapped(root) if isinstance(w, s.Gtk.Button) and not isinstance(w, s.Gtk.MenuButton)
             and re.search(pattern, s.caption(w) or w.get_tooltip_text() or '')]
    if not found:
        raise Missing('no visible control matching %s; controls %r' % (pattern, s.offered(root)[:40]))
    s.click(found[0])


def s_empty_library(s):
    """Criterion 8: Jellyfin connected, an empty library, no history."""
    start(s)
    dialog, shelves = open_new_station(s)
    shelves.wait_ready(('playlists', 'genre', 'history'), SHELF_S,
                       lambda shelf, texts: any(sentence(t, EMPTY) for t in texts))
    for shelf in ('playlists', 'audiomuse', 'genre', 'artist', 'history'):
        texts = shelves.texts(shelf)
        check('E1 an empty "%s" says why: it says what is missing, and does not call it a failure' % SHELF_WORDS[shelf],
              texts is not None and any(sentence(t, EMPTY, OBJECT[shelf]) for t in texts)
              and not any(re.search(FAILURE, t) for t in texts), texts)


def s_audiomuse_off(s):
    """Criterion 7 for AudioMuse: not connected. Its mixes are still Jellyfin playlists."""
    start(s)
    dialog, shelves = read_shelves(s)
    texts = shelves.texts('audiomuse')
    lists = texts is not None and any('Chill Evening' in t or 'Late Night Drive' in t for t in texts)
    check('A1 without AudioMuse connected, its shelf still offers the AudioMuse mixes found in Jellyfin (decision 3)', lists, texts)
    check('A2 without AudioMuse connected, its mixes are still not on "Your playlists"', shelves.texts('playlists') is not None
          and not any(m in t for t in shelves.texts('playlists') for m in ('Chill Evening', 'Late Night Drive')), shelves.texts('playlists'))
    s.close_dialog()
    expected = s.fx.related()
    with Steps('A3 without AudioMuse, a station from what was played still plays from the history') as st:
        dialog, shelves = read_shelves(s)
        choose_first(s, shelves, 'history')
        new, seconds, said = create_and_start(s, dialog)
        st.check('A3 without AudioMuse, a station from what was played still plays from the history',
                 seconds is not None and set(s.played()) <= expected, 'played %r; said %r' % (s.played(), said[:6]))


def s_audiomuse_down(s):
    """AudioMuse configured but unreachable."""
    start(s)
    began = time.monotonic()
    dialog, shelves = read_shelves(s)
    check('D1 with AudioMuse unreachable the shelves still show within %g s' % SHELF_S,
          time.monotonic() - began <= SHELF_S + .5 and shelves.texts('playlists') is not None and shelves.has('playlists', 'Evening wind-down'),
          shelves.texts('playlists'))
    texts = shelves.texts('audiomuse')
    lists = texts is not None and all(any(m in t for t in texts) for m in ('Chill Evening', 'Late Night Drive'))
    told = texts is not None and any(sentence(t, r'(?i)audiomuse', FAILURE) for t in texts)
    check('D2 with AudioMuse unreachable its shelf lists the mixes found in Jellyfin or says in words that AudioMuse could not be reached',
          lists or told, texts)
    s.close_dialog()
    expected = s.fx.related()
    with Steps('D3 with AudioMuse unreachable, a station from what was played still plays from the history') as st:
        dialog, shelves = read_shelves(s)
        choose_first(s, shelves, 'history')
        new, seconds, said = create_and_start(s, dialog)
        st.check('D3 with AudioMuse unreachable, a station from what was played still plays from the history',
                 seconds is not None and set(s.played()) <= expected, 'played %r; said %r' % (s.played(), said[:6]))


def failing(s, label, why):
    start(s)
    dialog, shelves = open_new_station(s)
    shelves.wait_ready(('playlists', 'genre'), SHELF_S, lambda shelf, texts: any(re.search(FAILURE, t) for t in texts))
    for shelf in ('playlists', 'audiomuse', 'genre', 'artist'):
        texts = shelves.texts(shelf)
        check('%s when Jellyfin %s, "%s" says so in words and does not call the library empty' % (label, why, SHELF_WORDS[shelf]),
              texts is not None and any(sentence(t, FAILURE) for t in texts)
              and not any(re.search(r'(?i)\bno (playlists|mixes|genres|artists)\b|empty', t) for t in texts), texts)


def s_jellyfin_fails(s):
    failing(s, 'J1', 'answers HTTP 500')


def s_jellyfin_down(s):
    failing(s, 'J2', 'cannot be reached')


def s_cancel_loading(s):
    """Criterion 9: closing the dialog while the shelves load."""
    start(s)
    dialog, shelves = open_new_station(s)
    s.pump(.5)
    loading = [w for w in s.mapped(dialog) if type(w).__name__ in ('Spinner',)] + \
        [t for t in s.texts(dialog) if re.search(r'(?i)loading|fetching|getting|asking|waiting|…', t)]
    check('X1 while the shelves load, the dialog shows that they are loading', bool(loading), sorted(s.texts(dialog))[:20])
    stations_before = len(s.stations())
    s.press('Cancel', dialog)
    closed_at = time.monotonic()
    s.pump(.2)
    check('X2 Cancel closes the dialog while the shelves load', s.dialog() is None)
    seen = s.watch(4.)
    late = [e for e in s.fx.jellyfin.log if e['at'] > closed_at + QUIET_S]
    check('X3 after closing, no new request goes to Jellyfin (from %g s on)' % QUIET_S, not late, [e['path'] for e in late][:6])
    check('X4 after closing, nothing from the shelves appears anywhere and no error is shown',
          not any('Evening wind-down' in t or re.search(FAILURE, t) for t in seen - s.known), sorted(seen - s.known)[:12])
    check('X5 closing created no station', len(s.stations()) == stations_before)
    s.fx.jellyfin.delay = 0.
    dialog, shelves = read_shelves(s)
    check('X6 opening New station again shows the shelves', shelves.has('playlists', 'Evening wind-down'), shelves.texts('playlists'))


def s_huge(s):
    """Criterion 10: 1551 playlists, 815 artists, 306 genres, a 5000-track playlist."""
    start(s)
    worst, began = 0., time.monotonic()
    dialog, shelves = open_new_station(s)
    context = s.env.context
    ready = lambda: shelves.texts('playlists') is not None and shelves.has('playlists', 'Evening wind-down') or \
        (shelves.texts('playlists') or []) and len(shelves.texts('playlists')) > 3
    shown_at = None
    while time.monotonic() - began < HUGE_S + 3:
        tick = time.monotonic()
        while context.pending() and time.monotonic() - tick < 5:
            context.iteration(False)
        worst = max(worst, time.monotonic() - tick)
        if shown_at is None and ready():
            shown_at = time.monotonic() - began
        time.sleep(.02)
    check('H1 with a huge library the playlists shelf shows within %g s' % HUGE_S, shown_at is not None and shown_at <= HUGE_S,
          'shown after %s s' % shown_at)
    check('H2 the window never stalls for more than %g s while the shelves load' % STALL_S, worst <= STALL_S, 'worst %.2f s' % worst)
    for shelf in ('playlists', 'audiomuse', 'genre', 'artist'):
        count = choices(s, shelves, shelf)
        check('H3 with a huge library "%s" still offers a few choices (1 to %d), not a listing' % (SHELF_WORDS[shelf], FEW),
              0 < count <= FEW, '%d choices; %r' % (count, (shelves.texts(shelf) or [])[:6]))


def s_manage(s):
    """Criterion 14: stations can be deleted and renamed from where they are listed, without the "More actions" menu."""
    env = s.env
    for name in ('Morning lift', 'Delete me', 'Rename me'):
        station = dict(env.o6.RADIO_STATION if hasattr(env, 'o6') else __import__('o6_env').RADIO_STATION, name=name)
        env.service.execute('station.save', {'station': station})
    start(s)
    check('P3 three saved stations: Morning lift, Delete me, Rename me (probe premise)',
          {'Morning lift', 'Delete me', 'Rename me'} <= {x['name'] for x in s.stations()}, [x['name'] for x in s.stations()])
    names = ['K1 Delete is findable on the stations list without the "More actions" menu',
             'K2 Delete asks first: nothing is deleted until the listener confirms',
             'K3 after confirming, the station is gone and the listener is told (Undo, or a message saying it was deleted)',
             'K4 Undo, when offered, puts the station back as it was',
             'K5 Rename is findable on the stations list without the "More actions" menu',
             'K6 Rename takes a new name and the station is saved under it']
    with Steps(*names[:4]) as st:
        stations_list(s)
        control = findable(s, 'Delete me', r'(?i)delete|remove')
        st.check(names[0], control is not None, 'offered %r' % s.offered()[:50])
        if control is None:
            raise Missing('no Delete control for "Delete me" without the "More actions" menu')
        before_station = [x for x in s.stations() if x['name'] == 'Delete me'][0]
        seen = s.said(lambda: s.click(control), 1.5)
        confirm = [w for w in s.mapped() if isinstance(w, s.Gtk.Button) and w is not control
                   and re.search(r'(?i)^(delete|remove)', s.caption(w))]
        st.check(names[1], 'Delete me' in {x['name'] for x in s.stations()} and bool(confirm), 'said %r; confirm %r' % (seen, len(confirm)))
        if not confirm:
            raise Missing('no confirmation offered')
        said = s.said(lambda: s.click(confirm[-1]), SAID_S)
        gone = 'Delete me' not in {x['name'] for x in s.stations()}
        undo = [w for w in s.mapped() if isinstance(w, s.Gtk.Button) and s.caption(w) == 'Undo']
        told = any(re.search(r'(?i)delet|remov', t) and 'Delete me' in t for t in said)
        st.check(names[2], gone and (undo or told), 'gone %s; said %r' % (gone, said))
        if undo:
            s.click(undo[0])
            env.settle(.8)
            back = [x for x in s.stations() if x['name'] == 'Delete me']
            st.check(names[3], back and back[0]['sources'] == before_station['sources'], [x['name'] for x in s.stations()])
        else:
            st.check(names[3], True, 'no Undo offered; the message says the consequence')
    stations_list(s)
    for station in ('Morning lift', 'Rename me'):
        menus = [w for w in s.mapped() if isinstance(w, s.Gtk.MenuButton) and station in (w.get_tooltip_text() or '')]
        items = [s.caption(w) for m in menus[:1] for w in (s.env.widgets(m.get_popover()) if m.get_popover() else [])
                 if isinstance(w, s.Gtk.Button)]
        check('K7 the card of "%s" has a menu with Delete and Rename' % station,
              any(re.search(r'(?i)delete|remove', i) for i in items) and any(re.search(r'(?i)rename', i) for i in items), items)
    with Steps(*names[4:]) as st:
        stations_list(s)
        control = findable(s, 'Rename me', r'(?i)rename|edit name|change name')
        st.check(names[4], control is not None, 'offered %r' % s.offered()[:50])
        if control is None:
            raise Missing('no Rename control for "Rename me" without the "More actions" menu')
        s.click(control)
        s.pump(.5)
        fields = [w for w in s.mapped() if isinstance(w, s.Gtk.Entry) and (w.get_text() or '') == 'Rename me']
        if not fields:
            raise Missing('Rename shows no field holding the name')
        fields[0].set_text('Renamed nicely')
        done = [w for w in s.mapped() if isinstance(w, s.Gtk.Button) and re.search(r'(?i)^(rename|save|done|apply|ok)$', s.caption(w))]
        if done:
            s.click(done[-1])
        else:
            fields[0].emit('activate')
        env.settle(.8)
        st.check(names[5], s.until(lambda: 'Renamed nicely' in {x['name'] for x in s.stations()}, SAID_S),
                 [x['name'] for x in s.stations()])


def stations_list(s):
    back_to_listen(s)
    chips = [w for w in s.mapped() if isinstance(w, s.Gtk.Button) and re.search(r'(?i)^(your )?stations$', s.caption(w))]
    if not chips:
        raise Missing('Listen shows no stations list control; controls %r' % s.offered()[:40])
    s.click(chips[0])
    s.pump(1.)


def findable(s, station, pattern):
    """A control for `station` matching `pattern` on the stations list, directly or after one revealing press."""
    def direct():
        for w in s.mapped():
            if not isinstance(w, s.Gtk.Button) or isinstance(w, s.Gtk.MenuButton):
                continue
            words = (s.caption(w) or '') + ' ' + (w.get_tooltip_text() or '')
            if not re.search(pattern, words):
                continue
            if station in words:
                return w
            row = w.get_parent()
            for _level in range(4):
                if row is None:
                    break
                if any(isinstance(x, s.Gtk.Label) and x.get_text() == station and x.get_mapped() for x in s.env.widgets(row)) and \
                        sum(1 for x in s.env.widgets(row) if isinstance(x, s.Gtk.Label) and x.get_text() in ('Morning lift', 'Delete me', 'Rename me', 'Renamed nicely')) == 1:
                    return w
                row = row.get_parent()
        return None
    found = direct()
    if found is not None:
        return found
    candidates = [w for w in s.mapped() if isinstance(w, s.Gtk.Button) and not isinstance(w, s.Gtk.MenuButton)
                  and not re.search(r'(?i)tune in|more actions', (s.caption(w) or '') + (w.get_tooltip_text() or ''))
                  and (re.search(r'(?i)^(manage|edit|open|details)', s.caption(w) or w.get_tooltip_text() or '')
                       or station == s.caption(w) or station in (w.get_tooltip_text() or ''))]
    for candidate in candidates[:3]:
        s.click(candidate)
        s.pump(.6)
        found = direct() or next((w for w in s.mapped() if isinstance(w, s.Gtk.Button) and not isinstance(w, s.Gtk.MenuButton)
                                  and re.search(pattern, (s.caption(w) or '') + ' ' + (w.get_tooltip_text() or ''))
                                  and any(station in t for t in s.texts())), None)
        if found is not None:
            return found
        stations_list(s)
    return None


# ------------------------------------------------------------------------------------------------ the child

FIXTURES = {   # scenario -> (jellyfin, audiomuse, history)
    'no_jellyfin': (None, None, False), 'empty_library': ('empty', 'ok', False), 'audiomuse_off': ('normal', None, True),
    'audiomuse_down': ('normal', 'down', True), 'jellyfin_fails': ('fails', 'ok', False),
    'jellyfin_down': ('down', 'ok', False), 'cancel_loading': ('slow', 'ok', False), 'huge': ('huge', 'ok', False),
    'manage': (None, None, False), 'start_legacy': ('normal', 'ok', 'legacy'), 'start_liked': ('normal', 'ok', 'liked'),
}


def child(env_object, name):
    from unittest.mock import patch
    finished = False
    with env_object as env:
        drop = {'config', 'browse_jellyfin', 'jellyfin_queue'}      # the real library calls, against the fakes
        for item in env.patches:
            if getattr(item, 'attribute', None) in drop:
                item.stop()
        env.patches = [p for p in env.patches if getattr(p, 'attribute', None) not in drop]
        from gi.repository import Gio
        elsewhere = patch.object(Gio.AppInfo, 'launch_default_for_uri', side_effect=lambda *a: print('OPEN ELSEWHERE', a[0]))
        elsewhere.start()
        fixture = None
        try:
            jellyfin, audiomuse, history = FIXTURES.get(name, ('normal', 'ok', True))
            fixture = Fixture(env, jellyfin, audiomuse, history)
            globals()['s_' + name](Surface(env, fixture))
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
            if fixture is not None:
                fixture.stop()
            part_file(env.output, name).write_text(json.dumps({'results': RESULTS, 'finished': finished}))
    sys.stdout.flush()


if __name__ == '__main__':
    import o6_env
    ENV = o6_env.Env(__doc__, default_output='/tmp/listening-sts', extra_args={'--scenario': {'default': None}})
    if ENV.args.scenario:
        child(ENV, ENV.args.scenario)
    else:
        parent(ENV.args)
