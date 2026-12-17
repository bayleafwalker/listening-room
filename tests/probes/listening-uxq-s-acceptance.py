"""UXQ-S acceptance in the real window: the room's state is told honestly (slow starts, timers, Mix, the mini player).

Written by the independent acceptance author from docs/plans/listening-room-uxq-s.md (criteria 1-17), before the
implementation. Source: the exploratory test of 2026-12-10 against main f57355c (release 2.14.0), findings UXQ-01,
UXQ-02, UXQ-03, UXQ-05, UXQ-06, UXQ-09 and LC-3. The fixture is the exploratory probes': tests/probes/o6_env.py with an
empty configuration (no Jellyfin, Music Assistant, Home Assistant or Twitch), a throwaway HOME, a private Xvfb and
D-Bus, the real session controller over the fake players. Nothing reaches the network, the desktop session or the
listener's configuration. Run by `scripts/listening-dev.sh acceptance OUT uxq-s`.

How the surface is read (by meaning; no page object, widget attribute or handler of the window is named here):
  * A control is a mapped button found by its label or, when it has none, its tooltip ("Pause the room", "Mix",
    "Back to rooms", "Try again", ...). A menu's entries are the buttons inside the popover of the menu button with
    that tooltip ("Timer").
  * A room's card is the nearest activatable ancestor (flow box child, list row or button) of the mapped label whose
    text is exactly the room's name and which is not the hero's; choosing a room is activating it. A card's words are
    the label texts inside it.
  * A message is a toast handed to any toast overlay of a VISIBLE window (recorded at the toolkit: Adw.ToastOverlay),
    with its text and time. A toast put on a hidden window does not count: nobody sees it.
  * Standing text is the text of every mapped label of every visible window that is not inside a toast.
  * A section of the Mix ("Ambience", "Presenter") is the largest ancestor of the mapped label with exactly that text
    that holds no other section's title; its words are its label texts and its controls are its buttons.
  * Shortcuts are the window's actions (Ctrl+3 is win.show-now, Ctrl+M win.mini-player, Rooms is win.show-rooms).
  * The session is asked with its own commands (inspect, wind_down, leave, station.save, station.start), the same
    service the window talks to. The 24-second wind-down is the command the window's "Wind down 30 min" sends, with
    another length.
  * The fixture's knobs are the fake players': how long a music start takes, the error it ends with, the error an
    ambience start ends with.
The mini-player part (LC-3) runs as a second process of this probe (--part mini): there the window talks to the real
session socket server (tests/probes/uxq_s_session_server.py, its own process, fake players), which the probe kills.
`systemctl` and `systemd-run` are shadowed by stubs that fail, so nothing can reach a real listening-session.service.

Author-set limits: SHOWN_S 2 (a state shows within 2 s of the step that causes it), FAILED_S 3 (a failed start is
reported within 3 s), OFFLINE_S 12 (a dead service is told within 12 s; the main window's banner takes about 3),
LATER_S 15 (and still told then), BACK_S 25 (the news clears within 25 s of the service's return), LEVEL 50 +/- 1.

NOT EXERCISED here: real key events (shortcuts go through the window's actions), a real listening-session.service, real
audio (so "the music never stops" is the fake player's state), Esc (Back to rooms is pressed; the finding reports the
same result for both).

Writes OUTPUT/uxq-s-acceptance.json (judged by acceptance_verdict.py against expected/uxq-s.checks). Ends with
"N passed, M failed".
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import traceback

os.environ.setdefault('LISTENING_PROBE_LAUNCHED', '1')     # not a first launch: no doorway
PART = sys.argv[sys.argv.index('--part') + 1] if '--part' in sys.argv else 'window'
HERE = Path(__file__).resolve().parent
if PART == 'mini':
    # Shadow the service manager before anything is imported: the window must not be able to start a real service.
    _guard = tempfile.mkdtemp(prefix='uxq-s-guard-')
    for _name in ('systemctl', 'systemd-run'):
        _stub = Path(_guard) / _name
        _stub.write_text('#!/bin/sh\nexit 1\n')
        _stub.chmod(0o755)
    os.environ['PATH'] = _guard + ':' + os.environ['PATH']

sys.path.insert(0, str(HERE))
import o6_env  # noqa: E402

ENV = o6_env.Env(__doc__, default_output='/tmp/listening-uxq-s-acceptance',
                 extra_args={'--repo': {'default': str(HERE.parents[1])}, '--part': {'default': 'window'}})

SHOWN_S, FAILED_S, OFFLINE_S, LATER_S, BACK_S = 2., 3., 12., 15., 25.
LEVEL, LEVEL_SLACK = 50., 1.
WIND_S = 24.                    # the probe's wind-down; "half-way" is 12 s in
SLOW_S = 10.                    # a slow music start
START_ERROR = 'HTTP error 503 Service Unavailable'
AMBIENCE_ERROR = 'Sound bed renderer failed: no such file'
ROOM, SLOW_ROOM, OTHER_ROOM, SECOND_ROOM = 'Midnight library', 'Night drive', 'Velvet circuit', 'Northern quiet'
SECTIONS = ('Music', 'Ambience', 'Scene', 'Presenter')
CONNECTING = re.compile(r'connecting|starting|still loading', re.I)
FAILED = re.compile(r'couldn.t|could not|can.t|cannot|failed|didn.t|did not|503|problem', re.I)
NOT_IN_A_ROOM = re.compile(r'not in a room', re.I)
REFUSED_STATION = re.compile(r'saved station|station first', re.I)
OFFLINE = re.compile(r'isn.t running|not running|not connected|not answering|unavailable|offline|can.t reach|cannot reach|'
                     r'lost|stopped answering|start again', re.I)

MINI_PART = Path(ENV.args.output) / 'uxq-s-part-mini.json'
if PART == 'window':
    # The mini-player part needs a window that talks to a real socket: a second process of this probe on the same
    # display. It runs first and to its end, because one bus holds one instance of the application.
    print('=== s_mini_dead_service (second process)', flush=True)
    MINI_PART.unlink(missing_ok=True)
    try:
        _done = subprocess.run([sys.executable, str(Path(__file__).resolve()), '--part', 'mini', '--output', ENV.args.output,
                                '--source', str(ENV.source)], stdin=subprocess.DEVNULL, timeout=300)
        print('mini part exit status', _done.returncode, flush=True)
    except subprocess.TimeoutExpired:
        print('mini part timed out', flush=True)

RESULTS = []
SAID = []           # (monotonic time, title, window visible) for every toast


def check(name, ok, detail=''):
    RESULTS.append({'criterion': name, 'pass': bool(ok), 'detail': str(detail)[:600]})
    print('%s %s%s' % ('PASS' if ok else 'FAIL', name, (' -- ' + str(detail)[:600]) if detail else ''), flush=True)


def scenario(name, names, body):
    """Run one scenario. A crash is a failed scenario, never a lost run: every check it had not reached fails."""
    try:
        body()
        crashed = ''
    except Exception:
        crashed = traceback.format_exc()
        print(crashed, flush=True)
    recorded = {r['criterion'] for r in RESULTS}
    for missing in names:
        if missing not in recorded:
            check(missing, False, 'not reached: ' + (crashed.strip().splitlines()[-1] if crashed else 'the scenario ended before it'))
    check('C %s ran its checks without crashing' % name, not crashed, crashed.strip().splitlines()[-1] if crashed else '')


def write_results(path):
    path.write_text(json.dumps(RESULTS, indent=1) + '\n')


with ENV as env:
    Gtk, Adw = env.Gtk, env.Adw
    if PART == 'window':
        # The empty configuration of the exploratory test: no library, no connected services.
        drop = {'config', 'browse_jellyfin', 'jellyfin_queue', 'prepare_playback', 'jellyfin_link'}
        for item in env.patches:
            if getattr(item, 'attribute', None) in drop:
                item.stop()
        env.patches = [p for p in env.patches if getattr(p, 'attribute', None) not in drop]

    _add_toast = Adw.ToastOverlay.add_toast

    def add_toast(overlay, toast):
        root = overlay.get_root()
        SAID.append((time.monotonic(), toast.get_title() or '', bool(root is not None and root.get_visible())))
        print('    TOAST %r %s' % (toast.get_title(), 'visible' if SAID[-1][2] else 'ON A HIDDEN WINDOW'), flush=True)
        return _add_toast(overlay, toast)

    Adw.ToastOverlay.add_toast = add_toast

    # ---------------------------------------------------------------------------------------------- reading

    def walk(root):
        yield root
        child = root.get_first_child()
        while child:
            yield from walk(child)
            child = child.get_next_sibling()

    def ancestors(widget):
        parent = widget.get_parent()
        while parent is not None:
            yield parent
            parent = parent.get_parent()

    def windows():
        return [w for w in Gtk.Window.list_toplevels() if w.get_visible() and w.get_mapped()]

    def in_toast(widget):
        return any(type(a).__name__ == 'AdwToastWidget' for a in ancestors(widget))

    def standing(roots=None):
        """Standing text: mapped labels of the visible windows, outside toasts."""
        found = []
        for root in (roots if roots is not None else windows()):
            found += [w.get_text() for w in walk(root)
                      if isinstance(w, Gtk.Label) and w.get_mapped() and w.get_text() and not in_toast(w)]
        return found

    def messages(since):
        return [title for at, title, visible in SAID if at >= since and visible]

    def told(pattern, since):
        """What a listener can read now or was told since: messages in visible windows and standing text."""
        return [text for text in messages(since) + standing() if pattern.search(text)]

    def name_of(button):
        value = button.get_label() if hasattr(button, 'get_label') else None
        if not value:
            value = ' '.join(w.get_text() for w in walk(button) if isinstance(w, Gtk.Label) and w.get_text())
        return value or button.get_tooltip_text() or ''

    def buttons(root, text=None):
        found = [w for w in walk(root) if isinstance(w, Gtk.Button) and w.get_mapped() and not in_toast(w)]
        return [w for w in found if text is None or name_of(w) == text or w.get_tooltip_text() == text]

    def control(text, root=None):
        for window in ([root] if root is not None else windows()):
            found = buttons(window, text)
            if found:
                return found[0]
        return None

    def press(text, root=None, wait=.4):
        button = control(text, root)
        assert button is not None, 'no control %r on the page' % text
        assert button.is_sensitive(), 'the control %r is disabled' % text
        button.emit('clicked')
        env.pump(wait)
        return button

    def menu(tooltip, entry, root=None):
        """Open the menu button with that tooltip and press an entry of its popover."""
        found = [w for window in ([root] if root is not None else windows()) for w in walk(window)
                 if isinstance(w, Gtk.MenuButton) and w.get_mapped() and (w.get_tooltip_text() or '').startswith(tooltip)]
        assert found, 'no menu %r' % tooltip
        found[0].popup()
        env.pump(.5)
        target = [b for b in buttons(found[0].get_popover()) if name_of(b).startswith(entry)]
        assert target, 'the %s menu has no %r' % (tooltip, entry)
        assert target[0].is_sensitive(), '%s > %s is disabled' % (tooltip, entry)
        target[0].emit('clicked')
        env.pump(.3)
        found[0].popdown()
        env.pump(.3)

    def card(room):
        """The room's card on Rooms (not the hero), or None when Rooms is not showing it."""
        for window in windows():
            for found in walk(window):
                if isinstance(found, Gtk.Label) and found.get_mapped() and found.get_text() == room:
                    for ancestor in ancestors(found):
                        if isinstance(ancestor, (Gtk.FlowBoxChild, Gtk.ListBoxRow)):
                            return ancestor
        return None

    def card_words(room):
        found = card(room)
        return [w.get_text() for w in walk(found) if isinstance(w, Gtk.Label) and w.get_text()] if found is not None else None

    def choose(room):
        found = card(room)
        assert found is not None, 'Rooms does not show a card for %s' % room
        found.activate()

    def on_rooms():
        return card(ROOM) is not None and card(OTHER_ROOM) is not None

    def section(title):
        """The Mix's section with that title: (words, buttons), or None when it is not showing."""
        for window in windows():
            heads = [w for w in walk(window) if isinstance(w, Gtk.Label) and w.get_mapped() and w.get_text() == title
                     and not any(isinstance(a, Gtk.Button) for a in ancestors(w))]
            for head in heads:
                box = None
                for ancestor in ancestors(head):
                    titles = {w.get_text() for w in walk(ancestor) if isinstance(w, Gtk.Label) and w.get_mapped()} & set(SECTIONS)
                    if titles != {title}:
                        break
                    box = ancestor
                if box is not None and len([w for w in walk(box) if isinstance(w, Gtk.Label)]) > 1:
                    words = [w.get_text() for w in walk(box) if isinstance(w, Gtk.Label) and w.get_mapped() and w.get_text()
                             and not any(isinstance(a, Gtk.Button) for a in ancestors(w))]
                    return words, [b for b in buttons(box)] + [w for w in walk(box) if isinstance(w, Gtk.Switch) and w.get_mapped()]
        return None

    def inspect():
        return env.service.execute('inspect', {})

    def music_status():
        return ((inspect().get('layers') or {}).get('music') or {}).get('status')

    def timers():
        return sorted((inspect().get('timers') or {}).keys())

    def wait_for(condition, limit, tick=.2):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if condition():
                return True
            env.pump(tick)
        return bool(condition())

    def open_mix():
        if control('Close Sound') is None:
            press('Sound', wait=1.)

    def close_mix():
        if control('Close Sound') is not None:
            press('Close Sound', wait=.6)

    def music_level():
        """The Mix's Music level slider and the session's own figure."""
        open_mix()
        scales = [w for window in windows() for w in walk(window)
                  if isinstance(w, Gtk.Scale) and w.get_mapped() and w.get_tooltip_text() == 'Music level']
        shown = scales[0].get_value() if scales else None
        close_mix()
        return shown, (inspect().get('levels') or {}).get('music')

    def level_is(pair, target=LEVEL):
        return all(isinstance(v, (int, float)) and abs(v - target) <= LEVEL_SLACK for v in pair)

    def wind_down_shown():
        """A running wind-down the listener can see: a mapped label or button outside menus and toasts that names it."""
        return [t for t in standing() if re.search(r'wind.?down', t, re.I)]

    def reset(window):
        """Between scenarios: nothing pending, no room, Rooms showing."""
        env.start_delay, env.start_error, env.atmosphere_error = 0., None, None
        close_mix()
        wait_for(lambda: not inspect().get('transition') and not inspect().get('entry'), 15)
        if inspect().get('active'):
            env.service.execute('leave', {'fade_seconds': 0})
        env.settle(1.5)
        for leftover in ('Back', 'Dismiss'):        # a start card left by a failed start
            button = control(leftover)
            if button is not None and button.is_sensitive() and leftover == 'Back':
                button.emit('clicked')
                env.pump(.4)
        window.activate_action('win.show-rooms')
        env.pump(1.)

    def enter(window, room=ROOM):
        window.activate_action('win.show-rooms')
        env.pump(.6)
        choose(room)
        env.settle(2.5)
        assert (inspect().get('active') or {}).get('name') == room, 'the fixture did not enter %s' % room

    # ============================================================================================ scenarios

    def s_slow_start_fails(window):
        """UXQ-01: a slow start, Back to Rooms, then the start fails (criteria 1-3, 5, 6)."""
        env.start_delay, env.start_error = SLOW_S, START_ERROR
        before = {(name_of(b), b.get_tooltip_text()) for w in windows() for b in buttons(w) if b.is_sensitive()}
        began = time.monotonic()
        choose(SLOW_ROOM)
        env.pump(2.)
        connecting = [t for t in standing() if CONNECTING.search(t)]
        check('P1 the fixture room connects slowly: the window says it is connecting to it and offers Back to rooms (probe premise)',
              any(SLOW_ROOM in t for t in connecting) and control('Back to rooms') is not None, connecting)
        press('Back to rooms', wait=1.2)
        check('P2 Back to rooms shows Rooms while the start is still pending (probe premise)',
              on_rooms() and not inspect().get('active'), 'on Rooms: %s; active: %s' % (on_rooms(), (inspect().get('active') or {}).get('name')))
        left = time.monotonic()
        shown = wait_for(lambda: any(CONNECTING.search(t) for t in standing()), SHOWN_S)
        check('01a Rooms shows the start in progress: standing text says a room is connecting',
              shown, [t for t in standing() if CONNECTING.search(t)] or 'Rooms says nothing about the pending start')

        # A way back to it or a way to cancel: a control Rooms did not have, or the same card, or Ctrl+3.
        new = sorted({(name_of(b), b.get_tooltip_text()) for w in windows() for b in buttons(w) if b.is_sensitive()} - before,
                     key=str)
        ways = ['a control on Rooms: %s' % (new,)] if new else []
        since = time.monotonic()
        choose(SLOW_ROOM)
        env.pump(1.)
        if not on_rooms() and any(CONNECTING.search(t) for t in standing()):
            ways.append('the same card shows the start again')
            press('Back to rooms', wait=1.)
        card_said = messages(since)
        since = time.monotonic()
        window.activate_action('win.show-now')
        env.pump(1.)
        back_on_start = not on_rooms() and any(CONNECTING.search(t) for t in standing())
        now_said = messages(since)
        if back_on_start:
            ways.append('Ctrl+3 shows the start again')
            press('Back to rooms', wait=1.)
        check('01b from Rooms the pending start can be reached or cancelled: a control for it, its card again, or Ctrl+3',
              bool(ways), ways or 'no new control; the same card did nothing (said %s); Ctrl+3 said %s' % (card_said, now_said))
        check('01c Ctrl+3 during a pending start shows it or says it is connecting, and never says the listener is not in a room',
              (back_on_start or any(CONNECTING.search(t) for t in now_said + standing()))
              and not any(NOT_IN_A_ROOM.search(t) for t in now_said), now_said or 'nothing was said')

        # Let the start fail while the listener is on Rooms.
        wait_for(lambda: bool((inspect().get('errors') or {}).get('music')) and not inspect().get('transition'),
                 SLOW_S + 6 - (time.monotonic() - began))
        failed_at = time.monotonic()
        errors = inspect().get('errors') or {}
        check('P3 the slow start ended in the fixture\'s failure and no music plays (probe premise)',
              START_ERROR in str(errors.get('music')) and music_status() != 'Playing', errors)
        wait_for(lambda: bool(told(FAILED, failed_at - .5)), FAILED_S)
        news = told(FAILED, failed_at - .5)
        check('01d a start that fails while the listener is elsewhere is reported where the listener is, within 3 s',
              bool(news), news or 'on Rooms: %s; messages since: %s; nothing says the start failed'
              % (on_rooms(), messages(left)))
        window.activate_action('win.show-rooms')
        env.pump(1.)
        words = card_words(SLOW_ROOM)
        check('09b Rooms does not badge a room "Playing" when its music failed to start',
              words is not None and 'Playing' not in words, words)

    def s_slow_start_other_room(window):
        """UXQ-01: choosing another room while one is still connecting (criterion 4)."""
        env.start_delay, env.start_error = 6., None
        choose(SLOW_ROOM)
        env.pump(1.5)
        press('Back to rooms', wait=1.2)
        check('P4 Rooms is showing while the first start is still pending (probe premise)',
              on_rooms() and not inspect().get('active'), '')
        since = time.monotonic()
        choose(OTHER_ROOM)
        env.pump(1.5)
        said = messages(since)
        back_named = [t for t in said if re.search(r'\bBack\b', t)]
        has_back = any(re.search(r'\bBack\b', name_of(b) + ' ' + (b.get_tooltip_text() or ''))
                       for w in windows() for b in buttons(w) if b.is_sensitive())
        took_effect = not on_rooms() or OTHER_ROOM in json.dumps(inspect().get('entry') or inspect().get('transition') or {})
        check('01e choosing another room meanwhile is answered truthfully: it takes effect, or the answer names only controls that are on the page',
              (bool(said) or took_effect) and (not back_named or has_back),
              'said %s; a Back control on the page: %s; took effect: %s' % (said, has_back, took_effect))
        wait_for(lambda: not inspect().get('transition') and not inspect().get('entry'), 12)

    def s_badge(window):
        """UXQ-09: the card's badge follows the room's state (criteria 15, 16)."""
        enter(window)
        window.activate_action('win.show-rooms')
        env.pump(1.)
        playing_words = card_words(ROOM)
        check('P5 a playing room\'s card says "Playing" (probe premise)', playing_words and 'Playing' in playing_words, playing_words)
        window.activate_action('win.show-now')
        env.pump(.8)
        press('Pause the room')
        env.settle(1.5)
        check('P6 the room is paused: the session says so and the window offers "Play the room" (probe premise)',
              music_status() != 'Playing' and control('Play the room') is not None, music_status())
        window.activate_action('win.show-rooms')
        env.pump(1.2)
        words = card_words(ROOM)
        check('09a a paused room\'s card does not say "Playing"', words is not None and 'Playing' not in words, words)
        check('09c a paused room\'s card is still marked as the room the listener is in',
              words is not None and len(words) > len(card_words(OTHER_ROOM) or []), words)
        window.activate_action('win.show-now')
        env.pump(.8)
        press('Play the room')
        env.settle(2.)
        window.activate_action('win.show-rooms')
        env.pump(1.2)
        words = card_words(ROOM)
        check('09d playing again, the card says "Playing" again', words is not None and 'Playing' in words, words)

    def half_way(window):
        """Enter the room at level 50 and be 12 s into a 24-second wind-down. Returns what was seen."""
        enter(window)
        window.activate_action('win.show-now')
        env.pump(.6)
        start = music_level()
        env.service.execute('wind_down', {'minutes': WIND_S / 60})
        env.pump(WIND_S / 2)
        middle = music_level()
        return start, middle, wind_down_shown()

    def judge_wind_down(tag, since, extra):
        """After the interruption: does the listener know where the timer stands, and is the level honest?"""
        env.pump(SHOWN_S)
        shown = wind_down_shown()
        continues = bool(shown) and 'wind_down' in timers()
        said = [t for t in messages(since) if re.search(r'wind|timer|fade|level', t, re.I)]
        if continues:
            stopped = wait_for(lambda: music_status() == 'Stopped', WIND_S + extra + 8)
            level = (None, None)
        else:
            env.pump(3.)
            stopped, level = False, music_level()
        return continues, shown, said, stopped, level

    def s_wind_down_pause(window):
        """UXQ-02: Pause then Play half-way through a wind-down (criteria 7, 8)."""
        start, middle, shown = half_way(window)
        check('P7 half-way through a wind-down from level 50 the timer is shown and the music level is between 15 and 35 (probe premise)',
              level_is(start) and bool(shown) and all(isinstance(v, (int, float)) and 15 <= v <= 35 for v in middle),
              'start %s, half-way %s, shown %s' % (start, middle, shown))
        since = time.monotonic()
        press('Pause the room')
        env.settle(1.5)
        press('Play the room')
        env.settle(2.)
        continues, shown, said, stopped, level = judge_wind_down('pause', since, 4)
        check('02a after Pause and Play half-way through a wind-down the listener knows where the timer stands: it is still shown running, or a message said it was cancelled',
              continues or bool(said), 'timer shown: %s; messages: %s; session timers: %s' % (shown, messages(since), timers()))
        check('02b after Pause and Play the level is honest: the wind-down goes on and stops the music, or the music level is back at 50',
              stopped if continues else level_is(level),
              'the wind-down went on and the music stopped: %s' % stopped if continues
              else 'the wind-down is gone; Music level slider %s, session level %s, music %s' % (level[0], level[1], music_status()))

    def s_wind_down_break(window):
        """UXQ-02: Break 10 min then Timer > Cancel half-way through a wind-down (criterion 9)."""
        start, middle, shown = half_way(window)
        since = time.monotonic()
        menu('Timer', 'Break')
        env.settle(1.5)
        menu('Timer', 'Cancel')
        env.settle(2.)
        continues, shown, said, stopped, level = judge_wind_down('break', since, 6)
        check('02c after Break then Cancel half-way through a wind-down the level is honest: the wind-down goes on and stops the music, or the music level is back at 50',
              stopped if continues else level_is(level),
              'the wind-down went on and the music stopped: %s' % stopped if continues
              else 'no wind-down runs; Music level slider %s, session level %s; messages: %s' % (level[0], level[1], messages(since)))

    def s_wind_down_cancel(window):
        """UXQ-02's control: Timer > Cancel on an undisturbed wind-down restores the level."""
        start, middle, shown = half_way(window)
        menu('Timer', 'Cancel')
        env.settle(2.)
        level = music_level()
        check('P8 Timer > Cancel half-way through an undisturbed wind-down puts the music level back at 50 (probe premise)',
              level_is(level) and not wind_down_shown(), 'slider %s, session %s' % level)

    def s_timer_order(window):
        """UXQ-05: which timers run does not depend on the order they were chosen in (criteria 10, 11)."""
        enter(window)
        window.activate_action('win.show-now')
        env.pump(.6)
        menu('Timer', 'Dim the scene')
        env.settle(1.2)
        check('P9 "Dim the scene 30 min" starts a timer the session lists (probe premise)', timers() == ['dim'], timers())
        since = time.monotonic()
        menu('Timer', 'Wind down')
        env.settle(1.5)
        dim_first, said_a = timers(), messages(since)
        menu('Timer', 'Cancel')
        env.settle(1.5)
        check('P10 Timer > Cancel ends every timer (probe premise)', timers() == [], timers())
        menu('Timer', 'Wind down')
        env.settle(1.2)
        menu('Timer', 'Dim the scene')
        env.settle(1.5)
        wind_first = timers()
        check('05a Dim then Wind down leaves the same timers running as Wind down then Dim',
              dim_first == wind_first and bool(dim_first), 'Dim then Wind down: %s; Wind down then Dim: %s' % (dim_first, wind_first))
        check('05b a timer that ends because another one starts is said to end: after Dim then Wind down the dim still runs, or a message says it stopped',
              'dim' in dim_first or any(re.search(r'dim|scene', t, re.I) and re.search(r'cancel|stop|end|replac|instead|no longer', t, re.I)
                                        for t in said_a), 'timers %s; messages %s' % (dim_first, said_a))
        running = timers()
        since = time.monotonic()
        menu('Timer', 'Break')
        env.settle(1.5)
        during, said_b = timers(), messages(since)
        dropped = [t for t in running if t not in during]
        check('05c Break does not end the other timers unannounced: they are still listed, or a message says they were cancelled',
              bool(running) and (not dropped or any(re.search(r'timer|wind|dim', t, re.I) and re.search(r'cancel|stop|end', t, re.I)
                                                    for t in said_b)),
              'running before Break %s; during %s; messages %s' % (running, during, said_b))
        menu('Timer', 'Cancel')
        env.settle(1.5)

    def ambience_words():
        found = section('Ambience')
        return found[0] if found else []

    def s_ambience_retry(window):
        """UXQ-03: a failed ambience is named, and Try again retries it (criteria 12, 13)."""
        enter(window)
        window.activate_action('win.show-now')
        env.pump(.6)
        open_mix()
        check('P11 the room has no ambience and the Sound sheet offers "Room score" (probe premise)',
              'No ambience' in ambience_words() and control('Room score') is not None, ambience_words())
        env.atmosphere_error = AMBIENCE_ERROR
        press('Room score')
        env.settle(2.)
        open_mix()
        words = ambience_words()
        check('P12 the Room score did not start: the session holds the fixture\'s error (probe premise)',
              AMBIENCE_ERROR in str((inspect().get('errors') or {}).get('atmosphere')), inspect().get('errors'))
        joined = ' | '.join(words)
        check('03a the Sound sheet names the ambience that failed: its row says the room score couldn\'t start, not "None"',
              bool(FAILED.search(joined)) and bool(re.search(r'score', joined, re.I)) and not re.search(r'\bNone\b', joined), words)
        env.atmosphere_error = None                 # the cause is gone: retrying the failed choice now works
        offered = control('Try again')
        check('P13 the failure offers "Try again" (probe premise)', offered is not None and offered.is_sensitive(), '')
        press('Try again')
        env.settle(2.5)
        open_mix()
        status = ((inspect().get('layers') or {}).get('atmosphere') or {}).get('status')
        words = ambience_words()
        check('03b with the cause gone, Try again starts the ambience that failed: the session plays it and the Sound sheet shows it',
              status == 'Playing' and 'No ambience' not in words and bool(re.search(r'score', ' '.join(words), re.I)),
              'session ambience: %s; Mix: %s' % (status, words))
        if status != 'Playing':                     # what 03b looks for exists: a Room score that starts reads so
            open_mix()
            press('Room score')
            env.settle(2.5)
            open_mix()
        words = ambience_words()
        check('P13b a Room score that does start is named in the Sound sheet\'s Ambience row as playing (probe premise)',
              bool(re.search(r'score', ' '.join(words), re.I)) and 'No ambience' not in words
              and ((inspect().get('layers') or {}).get('atmosphere') or {}).get('status') == 'Playing', words)
        close_mix()

    def s_ambience_retry_fails(window):
        """UXQ-03: Try again while the cause remains keeps the failure told (criterion 14)."""
        enter(window, SECOND_ROOM)
        window.activate_action('win.show-now')
        env.pump(.6)
        open_mix()
        env.atmosphere_error = AMBIENCE_ERROR
        press('Room score')
        env.settle(2.)
        open_mix()
        press('Try again')
        env.settle(2.5)
        open_mix()
        words = ambience_words()
        joined = ' | '.join(words)
        check('03c with the cause still there, Try again leaves the failure told: the Sound sheet does not fall back to "No ambience"',
              bool(FAILED.search(joined)) and 'No ambience' not in words, words)
        close_mix()

    # Revision 2026-12-15 (AMB, decision D4; listening-room-amb.md criterion 13): the Presenter row's "Mute" toggle is
    # one off/on switch. The three controls are that switch (the one Gtk.Switch of the section) and the two buttons.
    OFF_ON = 'off/on'
    PRESENTER_CONTROLS = (OFF_ON, 'Less talking', 'Music only')

    def presenter_control(box_controls, switches, name):
        if name == OFF_ON:
            return switches[0] if len(switches) == 1 else None
        return next((b for b in box_controls if name_of(b) == name), None)

    def presenter_probe(tag):
        """Press every enabled Presenter control; return (enabled, refusals, words)."""
        open_mix()
        found = section('Presenter')
        assert found is not None, 'the Mix has no Presenter section'
        words, controls = found
        hints = [b.get_tooltip_text() or '' for b in controls]
        enabled, refusals = [], []
        for name in PRESENTER_CONTROLS:
            found = section('Presenter')            # read again: a press redraws the row
            controls = found[1] if found else controls
            switches = [c for c in controls if isinstance(c, Gtk.Switch)]
            button = presenter_control([c for c in controls if isinstance(c, Gtk.Button)], switches, name)
            if button is None or not button.is_sensitive():
                continue
            enabled.append(name)
            since = time.monotonic()
            if isinstance(button, Gtk.Switch):
                button.activate()
            elif isinstance(button, Gtk.ToggleButton):
                button.set_active(not button.get_active())
            else:
                button.emit('clicked')
            env.settle(1.2)
            refusals += [(name, t) for t in messages(since) if REFUSED_STATION.search(t)]
            open_mix()
        return enabled, refusals, words, hints

    def s_presenter_room(window):
        """UXQ-06: Presenter controls in a built-in room (criterion 17)."""
        enter(window)
        window.activate_action('win.show-now')
        env.pump(.6)
        open_mix()
        found = section('Presenter')
        before = (found[0] if found else []) + [b.get_tooltip_text() or '' for b in (found[1] if found else [])]
        enabled, refusals, words, hints = presenter_probe('room')
        check('06a in a built-in room no enabled Presenter control answers "Choose a saved station first"',
              not refusals, 'enabled: %s; refused: %s' % (enabled, refusals))
        check('06b where the Presenter controls cannot work, the Sound sheet says before any press that the presenter needs a saved station',
              bool(enabled and not refusals) or any(re.search(r'station', t, re.I) for t in before), before)
        close_mix()

    def s_presenter_radio(window):
        """UXQ-06: the same on a radio tuned from Listen (criterion 17)."""
        window.activate_action('win.show-listen')
        env.pump(1.2)
        press('Tune in')
        env.settle(2.5)
        active = inspect().get('active') or {}
        check('P14 Tune in on Music\'s first radio row plays a radio that is not a saved station (probe premise)',
              bool(active) and not (active.get('music') or {}).get('station'), (active.get('music') or {}).get('name'))
        window.activate_action('win.show-now')
        env.pump(.8)
        enabled, refusals, words, hints = presenter_probe('radio')
        check('06c on a tuned radio no enabled Presenter control answers "Choose a saved station first"',
              not refusals, 'enabled: %s; refused: %s' % (enabled, refusals))
        close_mix()

    def s_presenter_station(window):
        """UXQ-06's control: on a saved station the Presenter controls work."""
        env.service.execute('station.save', {'station': o6_env.RADIO_STATION})
        station = next(s for s in env.service.execute('station.list', {})['stations'] if s['name'] == 'Morning lift')
        env.service.execute('station.start', {'id': station['id']})
        env.settle(1.5)
        window.activate_action('win.show-now')
        env.pump(.8)
        enabled, refusals, words, hints = presenter_probe('station')
        check('P15 on a saved station the three Presenter controls are enabled and none is refused (probe premise)',
              enabled == list(PRESENTER_CONTROLS) and not refusals, 'enabled: %s; refused: %s' % (enabled, refusals))
        close_mix()

    # ------------------------------------------------------------------------------------- the mini-player part

    def s_mini_dead_service():
        """LC-3: only the mini player is open and the room service dies (criteria 18-20)."""
        import session_client
        import types
        runtime = os.environ['XDG_RUNTIME_DIR']
        assert os.environ.get('LISTENING_PROBE_ISOLATED') == '1', 'the probe is not on its private display and runtime directory'
        sock = runtime + '/listening-hub/uxq-s-session.sock'
        os.environ['LISTENING_SESSION_SOCKET'] = sock
        state = env.folder + '/child-controller'
        for item in env.patches:                       # the window talks to the socket, not to the in-process double
            if getattr(item, 'attribute', None) == 'request':
                item.stop()
        env.patches = [p for p in env.patches if getattr(p, 'attribute', None) != 'request']
        # The client may not start a service of its own either.
        session_client.subprocess = types.SimpleNamespace(run=subprocess.run, Popen=lambda *a, **k: None, DEVNULL=subprocess.DEVNULL,
                                                          TimeoutExpired=subprocess.TimeoutExpired)

        def serve():
            child = subprocess.Popen([sys.executable, str(HERE / 'uxq_s_session_server.py'), sock, state],
                                     stdout=subprocess.PIPE, text=True)
            assert child.stdout.readline().strip() == 'READY', 'the session server did not start'
            return child

        def pump(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                while env.context.pending():
                    env.context.iteration(False)
                time.sleep(.01)

        def until(condition, limit):
            end = time.monotonic() + limit
            while time.monotonic() < end:
                if condition():
                    return True
                pump(.2)
            return bool(condition())

        def mini():
            return next((w for w in windows() if control('Open the full window', w) is not None), None)

        def offline_news(since):
            return [t for t in messages(since) + standing() if OFFLINE.search(t)]

        child = serve()
        try:
            window = env.next_window.NextWindow(env.app)
            window.set_default_size(1200, 800)
            window.present()
            pump(2.)
            window.activate_action('win.show-rooms')
            pump(1.)
            choose(ROOM)
            until(lambda: control('Pause the room') is not None and control('Pause the room').is_sensitive(), 8)
            pump(1.)
            window.activate_action('win.mini-player')
            pump(1.)
            window.close()                              # the listener keeps only the mini player
            pump(1.)
            small = mini()
            words = standing([small]) if small is not None else []
            play = control('Pause the room', small) if small is not None else None
            check('P16 only the mini player is open; it shows the room and an enabled "Pause the room" (probe premise)',
                  small is not None and not window.get_visible() and ROOM in words and play is not None and play.is_sensitive(),
                  'main visible: %s; mini says %s' % (window.get_visible(), words))
            check('P17 while the service answers, no visible window says it is not running (probe premise)',
                  not offline_news(time.monotonic()), offline_news(time.monotonic()))
            child.kill()
            child.wait()
            died = time.monotonic()
            seen = until(lambda: bool(offline_news(died)), OFFLINE_S)
            check('LC3a with only the mini player open, a dead room service is told in a visible window within 12 s',
                  seen, offline_news(died) or 'visible windows say %s; messages on visible windows: %s; toasts on hidden windows: %s'
                  % (standing(), messages(died), [t for at, t, v in SAID if at >= died and not v]))
            play = control('Pause the room', mini()) or control('Play the room', mini())
            since = time.monotonic()
            pressed = play is not None and play.is_sensitive()
            if pressed:
                play.emit('clicked')
                pump(7.)
            answered = messages(since) + [t for t in standing() if OFFLINE.search(t) or FAILED.search(t)]
            check('LC3b a mini-player control used while the service is dead is disabled, or its failure is told in a visible window',
                  not pressed or bool(answered), 'the control was enabled and pressed; visible answer: %s; toasts on hidden windows: %s'
                  % (answered, [t for at, t, v in SAID if at >= since and not v]))
            pump(max(0., LATER_S - (time.monotonic() - died)))
            small = mini()
            live = [name for name in ('Pause the room', 'Play the room')
                    if control(name, small) is not None and control(name, small).is_sensitive()] if small is not None else []
            check('LC3c 15 s later the mini player does not look live: it still says the service is not running, or its play control is disabled',
                  bool(offline_news(time.monotonic())) or (small is not None and not live),
                  'mini says %s; enabled: %s' % (standing([small]) if small is not None else None, live))
            child = serve()
            back = time.monotonic()
            cleared = until(lambda: not offline_news(time.monotonic()), BACK_S)
            check('LC3d once the service answers again the news clears within 25 s (judged only once LC3a has been seen)',
                  seen and cleared, 'never shown' if not seen else offline_news(time.monotonic()))
        finally:
            child.kill()
            child.wait()

    # ============================================================================================ run

    output = Path(ENV.args.output)
    if PART == 'mini':
        scenario('s_mini_dead_service', ['P16 only the mini player is open; it shows the room and an enabled "Pause the room" (probe premise)',
                                         'P17 while the service answers, no visible window says it is not running (probe premise)',
                                         'LC3a with only the mini player open, a dead room service is told in a visible window within 12 s',
                                         'LC3b a mini-player control used while the service is dead is disabled, or its failure is told in a visible window',
                                         'LC3c 15 s later the mini player does not look live: it still says the service is not running, or its play control is disabled',
                                         'LC3d once the service answers again the news clears within 25 s (judged only once LC3a has been seen)'],
                 s_mini_dead_service)
        write_results(output / 'uxq-s-part-mini.json')
    else:
        window = env.launch(page='rooms')
        env.pump(1.)
        PLAN = [
            ('s_slow_start_fails', s_slow_start_fails, [
                'P1 the fixture room connects slowly: the window says it is connecting to it and offers Back to rooms (probe premise)',
                'P2 Back to rooms shows Rooms while the start is still pending (probe premise)',
                '01a Rooms shows the start in progress: standing text says a room is connecting',
                '01b from Rooms the pending start can be reached or cancelled: a control for it, its card again, or Ctrl+3',
                '01c Ctrl+3 during a pending start shows it or says it is connecting, and never says the listener is not in a room',
                'P3 the slow start ended in the fixture\'s failure and no music plays (probe premise)',
                '01d a start that fails while the listener is elsewhere is reported where the listener is, within 3 s',
                '09b Rooms does not badge a room "Playing" when its music failed to start']),
            ('s_slow_start_other_room', s_slow_start_other_room, [
                'P4 Rooms is showing while the first start is still pending (probe premise)',
                '01e choosing another room meanwhile is answered truthfully: it takes effect, or the answer names only controls that are on the page']),
            ('s_badge', s_badge, [
                'P5 a playing room\'s card says "Playing" (probe premise)',
                'P6 the room is paused: the session says so and the window offers "Play the room" (probe premise)',
                '09a a paused room\'s card does not say "Playing"',
                '09c a paused room\'s card is still marked as the room the listener is in',
                '09d playing again, the card says "Playing" again']),
            ('s_wind_down_pause', s_wind_down_pause, [
                'P7 half-way through a wind-down from level 50 the timer is shown and the music level is between 15 and 35 (probe premise)',
                '02a after Pause and Play half-way through a wind-down the listener knows where the timer stands: it is still shown running, or a message said it was cancelled',
                '02b after Pause and Play the level is honest: the wind-down goes on and stops the music, or the music level is back at 50']),
            ('s_wind_down_break', s_wind_down_break, [
                '02c after Break then Cancel half-way through a wind-down the level is honest: the wind-down goes on and stops the music, or the music level is back at 50']),
            ('s_wind_down_cancel', s_wind_down_cancel, [
                'P8 Timer > Cancel half-way through an undisturbed wind-down puts the music level back at 50 (probe premise)']),
            ('s_timer_order', s_timer_order, [
                'P9 "Dim the scene 30 min" starts a timer the session lists (probe premise)',
                'P10 Timer > Cancel ends every timer (probe premise)',
                '05a Dim then Wind down leaves the same timers running as Wind down then Dim',
                '05b a timer that ends because another one starts is said to end: after Dim then Wind down the dim still runs, or a message says it stopped',
                '05c Break does not end the other timers unannounced: they are still listed, or a message says they were cancelled']),
            ('s_ambience_retry', s_ambience_retry, [
                'P11 the room has no ambience and the Sound sheet offers "Room score" (probe premise)',
                'P12 the Room score did not start: the session holds the fixture\'s error (probe premise)',
                '03a the Sound sheet names the ambience that failed: its row says the room score couldn\'t start, not "None"',
                'P13 the failure offers "Try again" (probe premise)',
                '03b with the cause gone, Try again starts the ambience that failed: the session plays it and the Sound sheet shows it',
                'P13b a Room score that does start is named in the Sound sheet\'s Ambience row as playing (probe premise)']),
            ('s_ambience_retry_fails', s_ambience_retry_fails, [
                '03c with the cause still there, Try again leaves the failure told: the Sound sheet does not fall back to "No ambience"']),
            ('s_presenter_room', s_presenter_room, [
                '06a in a built-in room no enabled Presenter control answers "Choose a saved station first"',
                '06b where the Presenter controls cannot work, the Sound sheet says before any press that the presenter needs a saved station']),
            ('s_presenter_radio', s_presenter_radio, [
                'P14 Tune in on Music\'s first radio row plays a radio that is not a saved station (probe premise)',
                '06c on a tuned radio no enabled Presenter control answers "Choose a saved station first"']),
            ('s_presenter_station', s_presenter_station, [
                'P15 on a saved station the three Presenter controls are enabled and none is refused (probe premise)']),
        ]
        for name, body, names in PLAN:
            print('=== ' + name, flush=True)
            scenario(name, names, lambda body=body: body(window))
            try:
                reset(window)
            except Exception:
                traceback.print_exc()
        # Last in the list, first to run: the mini-player part's results (see MINI_PART above).
        if MINI_PART.exists():
            RESULTS += json.loads(MINI_PART.read_text())
            MINI_PART.unlink()
        else:
            check('C s_mini_dead_service ran its checks without crashing', False, 'the mini part wrote no results')
        write_results(output / 'uxq-s-acceptance.json')
        failed = [r for r in RESULTS if not r['pass']]
        print('%d passed, %d failed' % (len(RESULTS) - len(failed), len(failed)))
