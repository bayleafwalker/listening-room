"""O16R acceptance, criteria 1-8, 11, 12 and 15 in the real window: the doorway and the chimes.

Written by the independent acceptance author from docs/plans/listening-room-arrival.md, not from the implementation.
Real GTK on a private Xvfb with its own D-Bus (this file re-executes itself there once), the o6_env fixtures, and, for the
chime scenarios, the same real music path as the O14L probe (a fake `systemd-run` runs the product's real mpv behind a
logging proxy with `--ao=null`; the music is synthetic noise served from loopback). This file reuses that probe's rig
(tests/probes/listening-o14l-acceptance.py: Fakes, Server, Mpv, Rig, hybrid_backend) and the oracles in
tests/test_listening_o16r_oracles.py. Nothing reaches the network, the desktop session or credentials.

The hour is pinned by LISTENING_HOURS_AT (scripts/listening-dev.sh sets a summer afternoon in Helsinki for probes).

Children (each a subprocess; a crash is a result), run in this order by the parent; a state folder is carried from one
child to the next to make "a later launch":
  first    fresh state, window shown: the doorway appears (1), Skip (4), "Find me a room" (6)        -> state S1
  again    S1 (the doorway was skipped): no doorway on this launch (5), doorway state `dismissed`
  enter    fresh state: Enter on the doorway enters its room (3), music plays, one arrival chime       -> state S2
  again    S2: no doorway, state `entered`
  upgrade  fresh doorway record but an existing session (a room entered before the window opens): no doorway (5)
  chimes   Now with real music: arrival chime (7), nothing for the room on Now or a preview (7), crossover (7, 12),
           reduced motion (12), room volume 0 and low (11), the sleep timer's bell (8), cancelled timer and Stop (8),
           the timer ending during a room change (12), the process log (15), the switch off (11)       -> state S3
  again    S3: the "Arrival chimes" switch is still off after a relaunch (11)

Reads by meaning where the plan leaves the surface open (each also noted where used):
  * The doorway is found by its buttons: a mapped button whose label begins "Enter" and one labelled "Skip" or "Not now"
    (in the window or its visible dialog), plus a mapped label naming the proposed room. "Find me a room" is a button.
  * The chime log is inspect's `arrival.chimes.log` (criterion 15), read from roomctl's own code in this process. A played
    entry must be matched by exactly one new non-music player process (the fake systemd-run's spawn log) within 1.5 s of
    its `started`; a skipped entry by none.
  * Music levels: mpv volume/mute/pause/idle-active of each music player (effective level 0..1); "audible" is above 5 %.
  * "The timer ends" is the first reading with no music audible after the wind-down began; a wind-down the room change
    cancelled (inspect's `timers` has no `wind_down` after the change) expects no bell, as criterion 12 says.
NOT EXERCISED: Escape on the doorway (Xvfb without a window manager gives no reliable key focus: the Skip button is
tested); a real sound card (the player runs with --ao=null, so level is the player's own volume property); a window
closed while the doorway is open (the once-only record is read after Skip and after Enter only); criterion 16 (the integration owner's full run) and 17 (tests/test_listening_o16r_oracles.py).

Writes OUTPUT/o16r-acceptance.json (judged by acceptance_verdict.py against expected/o16r.checks). Ends with
"N passed, M failed".   scripts/listening-dev.sh acceptance OUT o16r
"""
import argparse
import faulthandler
import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = Path(__file__).resolve()
REPO = HERE.parents[2]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, str(HERE.parent / filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


o14l = load('o14l_method', 'listening-o14l-acceptance.py')
oracles = load('o16r_oracles', '../test_listening_o16r_oracles.py')
no_core_dumps, uptime = o14l.no_core_dumps, o14l.uptime
effective, wait = o14l.effective, o14l.wait

ROOM_NAMES = {'midnight-library': 'Midnight library', 'night-drive': 'Night drive', 'northern-quiet': 'Northern quiet',
              'velvet-circuit': 'Velvet circuit', 'after-hours': 'After hours', 'atomic-lounge': 'Atomic lounge',
              'finnish-discoveries': 'Finnish discoveries', 'wizard-valley': 'Wizard valley', 'long-chant': 'Long chant'}
SEQUENCE = [('first', {'state_out': 'S1'}), ('again', {'state_in': 'S1', 'expect': 'dismissed'}),
            ('enter', {'state_out': 'S2'}), ('again', {'state_in': 'S2', 'expect': 'entered'}),
            ('upgrade', {}), ('chimes', {'state_out': 'S3'}), ('again', {'state_in': 'S3', 'expect': 'chimes-off'})]
DOORWAY_S = 3.         # plan: within 3 s of the window appearing
CHIME_WAIT_S = 12.     # author: how long a chime may take to show in the log after the room change settles
QUIET_S = 6.           # author: how long "nothing rings" is watched
CRASHES = {signal.SIGSEGV, signal.SIGABRT, signal.SIGBUS, signal.SIGILL, signal.SIGFPE, signal.SIGTRAP}


def parse():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    for flag, default in (('--source', str(REPO / 'src')), ('--output', '/tmp/listening-o16r-acceptance'), ('--repo', ''),
                          ('--child', ''), ('--only', ''), ('--state-in', ''), ('--state-out', ''), ('--expect', '')):
        parser.add_argument(flag, default=default)
    return parser.parse_known_args(sys.argv[1:] + shlex.split(os.environ.get('LISTENING_O16R_ARGS', '')))[0]


def reexec_isolated():
    o14l.reexec_isolated()


# ---------------------------------------------------------------------------------------------- the window helpers

def roots(env):
    found = list(env.app.get_windows())
    for window in list(found):
        dialog = getattr(window, 'get_visible_dialog', lambda: None)()
        if dialog is not None:
            found.append(dialog)
    return found


def button_label(env, widget):
    label = widget.get_label()
    if label is None:
        label = ' '.join(w.get_text() for w in env.widgets(widget) if isinstance(w, env.Gtk.Label) and w.get_text())
    return (label or widget.get_tooltip_text() or '').strip()


def mapped_buttons(env):
    return [(button_label(env, w), w) for root in roots(env) for w in env.widgets(root)
            if isinstance(w, env.Gtk.Button) and w.get_mapped()]


def doorway(env, room=None):
    """(enter button, skip button, room name shown, texts) for the doorway on screen, or Nones."""
    buttons = mapped_buttons(env)
    enter = next((w for label, w in buttons if label.startswith('Enter') and not label.startswith('Enter room')), None)
    skip = next((w for label, w in buttons if label in ('Skip', 'Not now')), None)
    texts = [w.get_text() for root in roots(env) for w in env.widgets(root) if isinstance(w, env.Gtk.Label) and w.get_mapped()]
    named = bool(room) and any(ROOM_NAMES.get(room, room).lower() in t.lower() for t in texts)
    return enter, skip, named, texts


def find_me_a_room(env):
    return next((w for label, w in mapped_buttons(env) if label == 'Find me a room'), None)


def wait_doorway(env, limit=DOORWAY_S):
    return wait(env, lambda: doorway(env)[0] is not None and doorway(env)[1] is not None, limit, .1)


def arrival():
    return o14l.inspect_doc().get('arrival') or {}


def proposal_room():
    return ((arrival().get('doorway') or {}).get('proposal') or {}).get('room')


def chime_log():
    return (((arrival().get('chimes') or {}).get('log')) or [])


def non_music_spawns(fakes):
    return [s for s in fakes.spawns() if not s['unit'].startswith('listening-hub-radio')]


def new_window(env, width=1200, height=800):
    window = env.next_window.NextWindow(env.app)
    window.set_default_size(width, height)
    window.present()
    return window


STATE_DIRS = ('state', 'config', 'data')        # not the cache: font caches and the like are not the product's state


def save_state(env, target):
    shutil.rmtree(target, ignore_errors=True)
    Path(target).mkdir(parents=True)
    for name in STATE_DIRS:
        if (Path(env.folder) / name).is_dir():
            shutil.copytree(Path(env.folder) / name, Path(target) / name, symlinks=True,
                            ignore=shutil.ignore_patterns('*.sock', '*.pid'), dirs_exist_ok=True)


def restore_state(env, source):
    for name in STATE_DIRS:
        if (Path(source) / name).is_dir():
            shutil.copytree(Path(source) / name, Path(env.folder) / name, symlinks=True, dirs_exist_ok=True)


def doorway_feature():
    """The doorway exists in this build (inspect reports it): checks that hold trivially without it are not measured."""
    return bool(arrival().get('doorway'))


def chime_seen():
    """A chime has rung in this run: "nothing rings" is only evidence once something can ring."""
    return any(e.get('outcome') == 'played' for e in chime_log())


def chimes_switch(env, window):
    """(dialog, the "Arrival chimes" SwitchRow on any Preferences page or None)."""
    window.activate_action('win.preferences', None)
    env.pump(1.2)
    dialog = getattr(window, 'preferences', None)
    if dialog is None:
        dialog = next((w for w in env.widgets(window) if isinstance(w, env.Adw.PreferencesDialog)), None)
    if dialog is None:
        return None, None
    row = next((w for w in env.widgets(dialog) if isinstance(w, env.Adw.SwitchRow) and w.get_title() == 'Arrival chimes'), None)
    return dialog, row


# ------------------------------------------------------------------------------------------------ doorway children

def child_first(env, check, info, step, args):
    step('first launch, fresh state')
    began = time.monotonic()
    window = new_window(env)
    shown = wait_doorway(env)
    took = time.monotonic() - began
    enter, skip, named, texts = doorway(env, proposal_room())
    room = proposal_room()
    doc = arrival().get('doorway') or {}
    check('A1a the first launch shows the doorway within 3 s with an Enter button and a Skip or Not now button',
          bool(shown) and enter is not None and skip is not None and took <= DOORWAY_S + .5, (took, [t for t in texts][:20]))
    check('A1b it names the proposed room and gives a reason naming the hour or the season in plain words',
          named and any(((doc.get('proposal') or {}).get('reason') or '').lower() in t.lower() or
                        any(w in t.lower() for w in ('night', 'morning', 'afternoon', 'evening', 'dawn', 'dusk', 'summer', 'winter', 'spring', 'autumn'))
                        for t in texts), (room, texts[:20]))
    check('A1c no room is entered and no music starts until the listener acts',
          bool(shown) and not any(c[0] in ('enter', 'music') for c in env.commands()) and not env.controller.active,
          [c[0] for c in env.commands()][:10])
    check('A15a inspect reports the doorway as shown with the proposal on screen',
          doc.get('state') == 'shown' and room in ROOM_NAMES, doc)
    page = window.current_page()
    before = len(env.log)
    if skip is not None:
        skip.emit('clicked')
    env.pump(1.)
    gone = doorway(env)[1] is None and doorway(env)[0] is None
    check('A4 Skip closes the doorway, enters no room, starts no music and keeps the page',
          bool(shown) and gone and window.current_page() == page and not any(c[0] in ('enter', 'music') for c in env.commands(before)) and
          not env.controller.active, (gone, page, window.current_page(), [c[0] for c in env.commands(before)]))
    window.show_rooms()
    env.pump(1.2)
    button = find_me_a_room(env)
    check('A6a Rooms has a "Find me a room" control', button is not None, [l for l, _ in mapped_buttons(env)][:30])
    if button is not None:
        button.emit('clicked')
        env.pump(1.2)
        enter2, skip2, named2, texts2 = doorway(env, proposal_room())
        check('A6b it opens the doorway with a proposal for the hour', enter2 is not None and skip2 is not None and named2, texts2[:20])
        if skip2 is not None:
            skip2.emit('clicked')
            env.pump(1.)
    check('A6c asking left the once-only record as it was (dismissed)',
          (arrival().get('doorway') or {}).get('state') == 'dismissed', arrival().get('doorway'))
    save_state(env, Path(args.state_out))
    for w in list(env.app.get_windows()):
        w.close()


def child_enter(env, check, info, step, args):
    step('first launch, enter the proposal')
    window = new_window(env)
    shown = wait_doorway(env)
    enter, skip, named, texts = doorway(env, proposal_room())
    room = proposal_room()
    if not shown or enter is None:
        check('A3 pressing Enter on the doorway enters its room: Now shows it and its music is playing', False, 'no doorway: %s' % texts[:20])
        return
    before = len(env.log)
    enter.emit('clicked')
    env.settle(1.)
    wait(env, lambda: not env.controller.transition, 15.)
    env.pump(1.5)
    entered = [c for c in env.commands(before) if c[0] == 'enter']
    active = str(env.controller.active).lower()
    music = ((env.controller.live or {}).get('music') or {}).get('status')
    check('A3 pressing Enter on the doorway enters its room: Now shows it and its music is playing',
          window.current_page() == 'now' and bool(entered) and (room in active or ROOM_NAMES.get(room, '?').lower() in active)
          and music == 'Playing', (room, window.current_page(), entered[:2], music, active[:200]))
    check('A5a the doorway is gone after entering and inspect says entered',
          doorway(env)[1] is None and (arrival().get('doorway') or {}).get('state') == 'entered', arrival().get('doorway'))
    save_state(env, Path(args.state_out))
    for w in list(env.app.get_windows()):
        w.close()


def child_again(env, check, info, step, args):
    step('later launch (%s)' % args.expect)
    window = new_window(env)
    env.pump(DOORWAY_S + .5)
    enter, skip, named, texts = doorway(env)
    state = (arrival().get('doorway') or {}).get('state')
    if args.expect in ('dismissed', 'entered'):
        check('A5b a later launch after the doorway was %s shows no doorway and inspect still says %s' % (args.expect, args.expect),
              enter is None and skip is None and state == args.expect, (state, texts[:20]))
    else:
        row = chimes_switch(env, window)[1]
        enabled = (arrival().get('chimes') or {}).get('enabled')
        check('A11e the Arrival chimes switch is still off after a relaunch (inspect and Preferences agree)',
              enabled is False and row is not None and not row.get_active(), (enabled, row is not None and row.get_active()))
    for w in list(env.app.get_windows()):
        w.close()


def child_upgrade(env, check, info, step, args):
    step('an existing session, then the first window')
    env.service.execute('enter', {'room_id': 'midnight-library'})
    env.settle(1.5)
    wait(env, lambda: not env.controller.transition, 15.)
    window = new_window(env)
    env.pump(DOORWAY_S + 1.5)
    enter, skip, named, texts = doorway(env)
    check('A5c a state already in use before this version (a saved session, no doorway record) never shows the doorway',
          doorway_feature() and enter is None and skip is None, ('feature present: %s' % doorway_feature(), texts[:20]))
    for w in list(env.app.get_windows()):
        w.close()


# ------------------------------------------------------------------------------------------------- chimes child

class Recorder:
    """Polls every music player's effective level and keeps (wall time, level) series per unit."""
    def __init__(self, rig):
        self.rig, self.players, self.series = rig, {}, {}

    def poll(self):
        for unit in self.rig.fakes.music_units():
            if unit not in self.players:
                player = self.rig.player(unit)
                if player is not None:
                    self.players[unit], self.series[unit] = player, []
        for unit, player in self.players.items():
            self.series[unit].append((time.time(), effective(player.state()) or 0.))

    def run(self, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.rig.env.pump(.1)
            self.poll()

    def until(self, cond, limit):
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            self.rig.env.pump(.1)
            self.poll()
            if cond():
                return True
        return cond()


def entries(since, kind=None):
    return [e for e in chime_log() if e.get('started', 0) >= since and (kind is None or e.get('kind') == kind)]


def played(since, kind=None):
    return [e for e in entries(since, kind) if e.get('outcome') == 'played']


def child_chimes(env, check, info, step, args, rig):
    fakes, window = rig.fakes, rig.window
    # the doorway shows first in a fresh state: skip it, as a listener would
    if wait_doorway(env, 4.):
        doorway(env)[1].emit('clicked')
        env.pump(1.)
    recorder = Recorder(rig)

    step('Midnight library from Rooms')
    since = time.time()
    clicked = []
    execute = env.service.execute

    def timed(action, arguments=None, *a, **k):          # the moment the application asks the session to enter
        if action == 'enter' and not clicked:
            clicked.append(time.time())
        return execute(action, arguments, *a, **k)
    env.service.execute = timed
    rig.enter_ui('Midnight library')
    env.service.execute = execute
    unit, player = rig.wait_music()
    check('P0 Midnight library is on Now and its music plays from the local stream in a real mpv (probe premise)',
          unit is not None and window.current_page() == 'now', (unit, window.current_page()))
    if unit is None:
        return
    recorder.poll()
    recorder.until(lambda: played(since, 'arrival'), CHIME_WAIT_S)
    rings = played(since, 'arrival')
    check('B7a entering a room rings one arrival chime', len(rings) == 1, chime_log())
    if rings:
        problems = oracles.judge_arrival(clicked[0] if clicked else since, {'started': rings[0]['started'], 'duration': rings[0]['duration']},
                                         recorder.series, music_was_playing=False)
        info('arrival %s, problems %s' % (rings[0], problems))
        check('B7b the chime is 0.8-6 s long and rings after the room music starts, not over a crossover',
              not problems and oracles.ARRIVAL_S[0] <= rings[0]['duration'] <= oracles.ARRIVAL_S[1], (problems, rings[0]))
    else:
        check('B7b the chime is 0.8-6 s long and rings after the room music starts, not over a crossover', False, 'no chime')

    step('the room already on Now')
    mark, spawns = time.time(), len(non_music_spawns(fakes))
    rig.enter_cli('midnight-library')
    recorder.run(QUIET_S)
    check('B7c entering the room already on Now rings nothing',
          chime_seen() and not played(mark) and len(non_music_spawns(fakes)) == spawns, (chime_seen(), entries(mark), non_music_spawns(fakes)[spawns:]))

    step('a preview in Rooms')
    window.show_rooms()
    env.pump(1.)
    mark, spawns = time.time(), len(non_music_spawns(fakes))
    card = rig.scene.rooms.card_named('Atomic lounge')
    if card is not None:
        rig.scene.rooms.click(card)
    recorder.run(QUIET_S)
    check('B7d browsing and previewing a room rings nothing',
          chime_seen() and card is not None and not entries(mark) and len(non_music_spawns(fakes)) == spawns, (chime_seen(), card is not None, entries(mark)))
    rig.ensure_now()

    step('a room change while music plays')
    mark = time.time()
    rig.enter_cli('night-drive')
    recorder.until(lambda: played(mark, 'arrival'), CHIME_WAIT_S + 8)
    rings = played(mark, 'arrival')
    window_x = oracles.crossover_window(recorder.series)
    problems = oracles.judge_arrival(mark, {'started': rings[0]['started'], 'duration': rings[0]['duration']} if rings else None,
                                     {u: [(t, l) for t, l in s if t >= mark - 1.5] for u, s in recorder.series.items()}, True)
    info('crossover window %s, arrival %s' % (window_x, rings[:1]))
    check('B12a the room change crosses over two audible players and the chime rings after it, not during it',
          len(rings) == 1 and window_x is not None and not problems, (problems, window_x, rings))
    recorder.run(2.)

    step('reduced motion')
    env.service.execute('settings', {'values': {'reduced_motion': True}})
    env.pump(1.5)
    mark = time.time()
    rig.enter_cli('atomic-lounge')
    recorder.until(lambda: played(mark, 'arrival'), CHIME_WAIT_S + 8)
    check('B12b with reduced motion (no dissolve) the chime still rings', len(played(mark, 'arrival')) == 1, entries(mark))
    env.service.execute('settings', {'values': {'reduced_motion': False}})
    env.pump(1.)

    step('room volume 0')
    env.service.execute('room_volume', {'value': 0})
    env.pump(1.)
    mark, spawns = time.time(), len(non_music_spawns(fakes))
    rig.enter_cli('after-hours')
    recorder.run(CHIME_WAIT_S)
    bad = [p for e in entries(mark, 'arrival') for p in oracles.judge_silence(0, False, e)]
    check('B11a with the room volume at 0 an entered room rings nothing', chime_seen() and not played(mark) and not bad and
          len(non_music_spawns(fakes)) == spawns, (entries(mark), bad))
    unmuted = time.time()
    env.service.execute('room_volume', {'value': 60})
    recorder.run(QUIET_S)
    check('B11b raising the volume afterwards does not release a delayed ring', chime_seen() and not played(unmuted - .1), entries(unmuted - .1))

    step('a low room volume')
    env.service.execute('room_volume', {'value': 20})
    env.pump(1.)
    mark = time.time()
    rig.enter_cli('velvet-circuit')
    recorder.until(lambda: entries(mark, 'arrival'), CHIME_WAIT_S + 8)
    low = entries(mark, 'arrival')
    bad = [p for e in low for p in oracles.judge_silence(20, False, e)]
    check('B11c at room volume 20 the chime is never louder than 0.2', bool(low) and not bad and low[0]['outcome'] == 'played', (low, bad))
    env.service.execute('room_volume', {'value': 60})
    env.pump(1.)

    step('the sleep timer runs out')
    mark = time.time()
    rig.enter_cli('midnight-library')
    recorder.until(lambda: played(mark, 'arrival'), CHIME_WAIT_S + 8)
    recorder.run(1.)
    timer_start = time.time()
    env.service.execute('wind_down', {'minutes': .25})
    recorder.until(lambda: played(timer_start, 'closing'), 15 + 12)
    recorder.run(2.)
    bells = played(timer_start, 'closing')
    silent = oracles.music_silent_at({u: s for u, s in recorder.series.items()}, after=timer_start)
    problems = oracles.judge_bell(silent, bells, recorder.series)
    info('timer start %.1f, silence at %s, bells %s' % (timer_start, silent, bells))
    check('B8a when the sleep timer ends one closing bell rings, 8-40 s long, with the music at silence',
          silent is not None and not problems and bells and oracles.CLOSING_S[0] <= bells[0]['duration'] <= oracles.CLOSING_S[1],
          (problems, silent, bells))
    recorder.run(max(0., (bells[0]['duration'] if bells else 0) - 2))

    step('a cancelled timer')
    mark = time.time()
    rig.enter_cli('night-drive')
    recorder.until(lambda: played(mark, 'arrival'), CHIME_WAIT_S + 8)
    start = time.time()
    env.service.execute('wind_down', {'minutes': .25})
    recorder.run(4.)
    env.service.execute('wind_down', {'minutes': 0})
    recorder.run(14.)
    check('B8b a timer the listener cancels rings no bell', chime_seen() and not played(start, 'closing'), entries(start))

    step('a manual stop')
    start = time.time()
    env.service.execute('stop', {})
    recorder.run(QUIET_S + 2)
    check('B8c a manual Stop rings no bell', chime_seen() and not played(start, 'closing'), entries(start))

    step('the timer ends during a room change')
    mark = time.time()
    rig.enter_cli('atomic-lounge')
    recorder.until(lambda: played(mark, 'arrival'), CHIME_WAIT_S + 8)
    recorder.run(1.)
    t0 = time.time()
    env.service.execute('wind_down', {'minutes': .3})
    recorder.run(16.2)
    before = time.time()
    rig.enter_cli('night-drive')
    recorder.run(.6)
    survived = 'wind_down' in (env.service.execute('inspect', {}).get('timers') or {})
    recorder.until(lambda: played(t0, 'closing'), 40 if survived else 12)
    recorder.run(3.)
    window_x = oracles.crossover_window({u: [(t, l) for t, l in s if t >= before - 1.] for u, s in recorder.series.items()})
    bells = played(t0, 'closing')
    arrivals = played(before - .2, 'arrival')
    timer_end = oracles.music_silent_at(recorder.series, after=before + .6) if survived else None
    problems = oracles.judge_bell(timer_end, bells, recorder.series, crossover=window_x, arrivals=arrivals)
    info('timer survived the room change: %s; crossover %s; bells %s; arrivals %s; problems %s' % (survived, window_x, bells, arrivals, problems))
    check('B12c a sleep timer ending during a room change: one bell after the crossover, or none when the change cancelled the timer; never over an arrival chime',
          chime_seen() and not problems, (chime_seen(), survived, problems, window_x, bells, arrivals))
    recorder.run(max(0., (bells[0]['duration'] if bells else 0) - 1))

    step('the process log')
    log = chime_log()
    spawns = non_music_spawns(fakes)
    wrong = []
    for entry in log:
        near = [s for s in spawns if abs(s['t'] - entry.get('started', 0)) <= 1.5]
        want = 1 if entry.get('outcome') == 'played' else 0
        if len(near) != want:
            wrong.append((entry, len(near)))
    check('L15a every played chime started exactly one player process and every skipped one none',
          bool(log) and not wrong, wrong[:3] or 'empty log')
    check('L15b the log holds only kinds arrival and closing and outcomes played and skipped, with a level 0-1',
          bool(log) and all(e.get('kind') in ('arrival', 'closing') and e.get('outcome') in ('played', 'skipped') and
              isinstance(e.get('level'), (int, float)) and 0 <= e['level'] <= 1 for e in log), log[:3])

    step('the switch off')
    dialog, row = chimes_switch(env, window)
    check('B11d Preferences has a switch "Arrival chimes", on by default', row is not None and row.get_active(), row is not None)
    if row is not None:
        row.set_active(False)
        env.pump(.5)
        o14l.close_dialog(env, dialog)
        rig.ensure_now()
        mark, spawns = time.time(), len(non_music_spawns(fakes))
        rig.enter_cli('midnight-library')
        recorder.run(CHIME_WAIT_S)
        enabled = (arrival().get('chimes') or {}).get('enabled')
        check('B11e with the switch off an entered room rings nothing and inspect says so',
              enabled is False and chime_seen() and not played(mark) and len(non_music_spawns(fakes)) == spawns, (enabled, entries(mark)))
        start = time.time()
        env.service.execute('wind_down', {'minutes': .2})
        recorder.run(12 + 6)
        check('B11f with the switch off the sleep timer rings no bell either', chime_seen() and not played(start, 'closing'), entries(start))
    save_state(env, Path(args.state_out))


# ------------------------------------------------------------------------------------------------- child runner

MUSIC = {key: 'steady.flac' for key in ('dark-academia-piano', 'truckersfm', 'somafm-drone-zone', 'somafm-secret-agent',
                                        'lautfm-electro-swing', 'ylex', 'radio-rivendell', 'lautfm-nightcore')}


def run_child(args):
    no_core_dumps()
    faulthandler.enable(all_threads=True)
    sys.path.insert(0, str(HERE.parent))
    mode = args.child
    work = Path(tempfile.mkdtemp(prefix='o16r-%s-' % mode))
    began = time.monotonic()
    failures = [0]

    def step(text):
        print('STEP %s  @%.1fs' % (text, time.monotonic() - began), flush=True)

    def check(name, ok, detail=''):
        failures[0] += 0 if ok else 1
        print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else '  ' + str(detail)[:600]), flush=True)

    def info(text):
        print('INFO ' + text, flush=True)

    server = fakes = None
    if mode == 'chimes':
        audio = work / 'audio'
        audio.mkdir()
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                        "aevalsrc='0.3*(2*random(0)-1)*(0.7+0.3*sin(2*PI*0.5*t))':s=22050:d=420", '-ac', '1', str(audio / 'steady.flac')],
                       check=True, timeout=120)
        server = o14l.Server(audio)
        server.folder = audio
        o14l.write_catalogue(work / 'catalogue.json', server.base, MUSIC)
        os.environ['LISTENING_HUB_CATALOG'] = str(work / 'catalogue.json')
        fakes = o14l.Fakes(work)
    import o6_env
    env = o6_env.Env(__doc__, '/tmp/listening-o16r-acceptance', extra_args={
        '--child': {'default': ''}, '--only': {'default': ''}, '--repo': {'default': ''},
        '--state-in': {'default': ''}, '--state-out': {'default': ''}, '--expect': {'default': ''}})
    try:
        with env:
            if args.state_in and Path(args.state_in).is_dir():
                restore_state(env, args.state_in)
            rig = None
            if mode == 'chimes':
                o14l.hybrid_backend(env)
            try:
                if mode == 'chimes':
                    window = new_window(env)
                    env.pump(1.5)
                    rig = o14l.Rig(env, window, fakes, server)
                    child_chimes(env, check, info, step, args, rig)
                else:
                    {'first': child_first, 'enter': child_enter, 'again': child_again, 'upgrade': child_upgrade}[mode](
                        env, check, info, step, args)
            except Exception as failure:          # an exception is a failed check, the rest still reported
                import traceback
                traceback.print_exc()
                check('E %s child finished its scenario without an exception' % mode, False, repr(failure))
            for window in list(env.app.get_windows()):
                window.close()
            env.pump(.3)
            print('CHECKS-DONE %d failed' % failures[0], flush=True)
    finally:
        if fakes:
            fakes.stop_all()
        if server:
            server.close()
        if not os.environ.get('O16R_KEEP'):
            shutil.rmtree(work, ignore_errors=True)
    print('EXITING %f' % time.time(), flush=True)


# ------------------------------------------------------------------------------------------------------- parent

def run_parent(args):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit('terminated'))
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    checks, summary = [], {'uptime_start': uptime(), 'source': str(Path(args.source).resolve()), 'children': {}}

    def check(name, ok, detail=''):
        checks.append({'criterion': name, 'pass': bool(ok), 'detail': '' if ok else str(detail)[:1500]})
        print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else '  ' + str(detail)[:700]), flush=True)

    parts = set(filter(None, args.only.split(',')))
    states = Path(tempfile.mkdtemp(prefix='o16r-states-'))
    for index, (mode, options) in enumerate(SEQUENCE):
        label = '%s-%d' % (mode, index)
        if parts and mode not in parts:
            continue
        runtime = tempfile.mkdtemp(prefix='o16r-', dir='/tmp')           # short: mpv's socket path must fit a unix address
        os.chmod(runtime, 0o700)
        environment = dict(os.environ, PYTHONFAULTHANDLER='1', XDG_RUNTIME_DIR=runtime)
        command = ['dbus-run-session', '--', sys.executable, str(HERE), '--child', mode, '--source', args.source,
                   '--output', str(output / label)]
        if 'state_out' in options:
            command += ['--state-out', str(states / options['state_out'])]
        if 'state_in' in options:
            command += ['--state-in', str(states / options['state_in'])]
        if 'expect' in options:
            command += ['--expect', options['expect']]
        log = output / (label + '.log')
        with open(log, 'w') as handle:
            process = subprocess.Popen(command, stdout=handle, stderr=subprocess.STDOUT, env=environment, preexec_fn=no_core_dumps)
            try:
                code = process.wait(timeout=1500)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                code = 'timeout'
        shutil.rmtree(runtime, ignore_errors=True)
        text = log.read_text(errors='replace')
        seen = 0
        for line in text.splitlines():
            if line.startswith(('PASS ', 'FAIL ')):
                name, _, detail = line[5:].partition('  ')
                check(name, line.startswith('PASS '), detail)
                seen += 1
            elif line.startswith('INFO '):
                print(line, flush=True)
        crashed = not isinstance(code, int) or code < 0
        name = mode + (' ' + options['expect'] if 'expect' in options else '')
        check('C the %s child ran its checks and exited without crashing' % name,
              seen > 0 and not crashed and 'CHECKS-DONE' in text, 'exit %s: %s' % (code, text[-800:]))
        summary['children'][label] = {'exit': code}
    shutil.rmtree(states, ignore_errors=True)
    summary['uptime_end'] = uptime()
    (output / 'o16r-acceptance.json').write_text(json.dumps(checks, indent=1))
    (output / 'o16r-summary.json').write_text(json.dumps(summary, indent=1, default=str))
    failed = sum(1 for c in checks if not c['pass'])
    print('%d passed, %d failed' % (len(checks) - failed, failed), flush=True)
    return 1 if failed else 0


if __name__ == '__main__':
    arguments = parse()
    if arguments.child:
        sys.exit(run_child(arguments) or 0)
    if 'DISPLAY' not in os.environ or os.environ.get('LISTENING_PROBE_ISOLATED') != '1':
        reexec_isolated()
    sys.exit(run_parent(arguments))
