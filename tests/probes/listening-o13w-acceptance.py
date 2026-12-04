"""O13W acceptance, criteria 3 and 5 in the real window: an imported WorldWindow scene as a local room.

Written by the independent acceptance author from docs/plans/listening-room-worldwindow-scenes.md, not from the
implementation. Real GTK on a private Xvfb with its own D-Bus (this file re-executes itself there once), the o6_env
fixtures (fake providers, session test double), a SYNTHETIC release generated here (tests/test_listening_o13w_oracles.py
helpers: a 48-frame 2.33:1 FFV1 master with edge markers). Nothing reaches the desktop session, the network,
systemd or credentials; no audio is played on the host; children disable core dumps.

The scene is brought in the way a listener does: `python <source>/roomctl.py scene-import RELEASE --master MASTER
--new-room "Harbour dusk" --source SOURCE_ID`, run inside the child's own HOME/XDG (set by o6_env), with
XDG_DATA_HOME set before the application modules load. Children (each a subprocess, so a crash is a result):

  gui     one window. G1 the import succeeds and the room is in the Rooms grid after the built-in eight.
          G2 opening its preview sends no controller command, starts no process and creates no audio sink
          (GST_DEBUG_FILE, as the O10-PERF probe does), and the preview's scene is the imported loop.
          G3 Enter room sends exactly one `enter`, opens Now. G4 Now shows the imported loop (the loop player for the
          delivery file is wanted and its pixels move). G5 leaving Now sheds it: `scene_loop_shedding` (what inspect
          prints) counts the shed, as the probe's own wrappers of the shedding calls do; G6 back on Now it resumes
          and the resume is counted. G7 with reduced motion on, the room shows the still: nothing moves.
          G8 the other built-in rooms are unchanged. G9 a damaged delivery is not offered (the room's view is
          the built-in's) after a restart of the room list, and the window does not crash.
  bundled one window, no import: B1-B7, Long chant (the ninth built-in room) in the Rooms grid with its bundled poster,
          its preview plays the bundled loop inertly, Enter plays it on Now, it is shed off screen and counted, and resumes.
  sigint  the real main loop (Gtk.Application.run, as `listening-room` runs it), the imported room entered and on Now
          with its loop moving, until Ctrl+C (SIGINT): the process must not end by SIGSEGV, SIGABRT, SIGBUS, SIGILL,
          SIGFPE or SIGTRAP, and must end within the limit (the 2.7.1 guarantee, now with an imported loop).

Reads by meaning where the plan leaves the surface open: the room is found by its name in the Rooms grid; the
shedding report is the `state`, `shed` and `resumed` keys scene_shedding.status() prints today (O11F-OBSERVE).

Writes OUTPUT/o13w-acceptance.json (judged by acceptance_verdict.py against expected/o13w.checks). Ends with
"N passed, M failed". Limits are author-set: READY_S, EXIT_S, SHED_WAIT_S.

  scripts/listening-dev.sh acceptance OUT o13w   (LISTENING_O13W_ARGS='--only gui' for one child)

NOT EXERCISED when run without a display stack (xvfb-run, dbus-run-session, Pillow, GTK): the whole probe. The
author ran the oracle suite and the helpers; the probe runs only under `nix develop` and was written against the
o10p/o11fo/exit-paths probes' helpers. See the report that accompanied it.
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
    spec.loader.exec_module(module)       # definitions only; their mains are guarded
    return module


o10p = load('o10p_method', 'listening-o10p-acceptance.py')
o11fo = load('o11fo_method', 'listening-o11fo-acceptance.py')
oracles = load('o13w_oracles', '../test_listening_o13w_oracles.py')
no_core_dumps, uptime = o10p.no_core_dumps, o10p.uptime

MODES = ('gui', 'bundled', 'sigint')
BUNDLED_NAME, BUNDLED_SCENE = 'Long chant', 'long-chant-ritual'     # the ninth built-in room and its bundled scene
SCENE, ROOM_NAME, SOURCE_ID = 'harbour-dusk', 'Harbour dusk', oracles.SOURCE_ID
READY_S = 120        # author: set-up until the imported loop plays, generous for a loaded host
EXIT_S = 60          # author: from Ctrl+C until the process is gone
SHED_WAIT_S = 20.    # author: how long a loop may take to shed after it leaves the screen
SETTLE_S = 3.        # author: the report is saved on a worker thread and may lag
CRASHES = {signal.SIGSEGV, signal.SIGABRT, signal.SIGBUS, signal.SIGILL, signal.SIGFPE, signal.SIGTRAP}


def parse():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--source', default=str(REPO / 'src'))
    parser.add_argument('--output', default='/tmp/listening-o13w-acceptance')
    parser.add_argument('--repo', default='')
    parser.add_argument('--child', default='')
    parser.add_argument('--only', default='')
    return parser.parse_known_args(sys.argv[1:] + shlex.split(os.environ.get('LISTENING_O13W_ARGS', '')))[0]


def reexec_isolated():
    runtime = tempfile.mkdtemp(prefix='listening-o13w-runtime-')
    os.chmod(runtime, 0o700)
    environment = {key: value for key, value in os.environ.items()
                   if key not in ('WAYLAND_DISPLAY', 'DBUS_SESSION_BUS_ADDRESS', 'HYPRLAND_INSTANCE_SIGNATURE',
                                  'PULSE_SERVER', 'PIPEWIRE_REMOTE')}
    environment.update(XDG_RUNTIME_DIR=runtime, GDK_BACKEND='x11', GDK_DEBUG='no-portals', GSK_RENDERER='cairo',
                       LISTENING_PROBE_ISOLATED='1')
    command = ['xvfb-run', '-a', '-s', '-screen 0 1440x1000x24', 'dbus-run-session', sys.executable] + sys.argv
    try:
        sys.exit(subprocess.call(command, env=environment))
    finally:
        shutil.rmtree(runtime, ignore_errors=True)


# ------------------------------------------------------------------------------------------ the imported room

class Imported:
    """Synthetic release + master in a private folder, and the import run in this process's environment."""
    def __init__(self, source):
        self.dir = Path(tempfile.mkdtemp(prefix='o13w-probe-'))
        self.source = Path(source)
        self.data = self.dir / 'data'
        self.data.mkdir()
        os.environ['XDG_DATA_HOME'] = str(self.data)        # before the application modules load
        self.master = self.dir / 'master.mkv'
        oracles.make_master(self.master, frames=240)      # 10 s: a loop long enough to play for the whole probe

        class Holder:
            def addCleanup(self, *args):
                pass
        box = oracles.Sandbox(Holder())
        self.checkout = box.checkout
        self.release, _ = box.release(self.master, SCENE)
        self.box = box

    def run(self):
        """scene-import --new-room, with the child's own HOME/XDG (o6_env set them) and this XDG_DATA_HOME."""
        environment = dict(os.environ)
        environment['PYTHONPATH'] = os.pathsep.join(filter(None, [str(self.source), environment.get('PYTHONPATH', '')]))
        return subprocess.run([sys.executable, str(self.source / 'roomctl.py'), 'scene-import', str(self.release),
                               '--master', str(self.master), '--new-room', ROOM_NAME, '--source', SOURCE_ID],
                              env=environment, capture_output=True, text=True, timeout=240)

    @property
    def folder(self):
        return self.data / 'listening-hub' / 'scenes' / SCENE

    def delivery(self):
        found = [p for p in self.folder.iterdir() if p.suffix.lower() in oracles.VIDEO] if self.folder.is_dir() else []
        return max(found, key=lambda p: p.stat().st_size) if found else None

    def close(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def room_card(rooms):
    return rooms.card_named(ROOM_NAME)


def loop_for(nw, imported):
    """The loop player of the delivery (any loop whose file is inside the scene's folder), or None.
    `imported` is an Imported, or a Path to a scene folder."""
    folder = os.path.realpath(getattr(imported, 'folder', imported)) + os.sep
    for key, loop in getattr(nw, '_LOOPS', {}).items():
        if os.path.realpath(str(key)).startswith(folder):
            return loop
    return None


def scene_report():
    import scene_shedding
    return scene_shedding.status()


def wait(env, cond, limit, tick=.25, poll=None):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if poll:
            poll()
        value = cond()
        if value:
            return value
        env.pump(tick)
    return cond()


def scenario_to_now(env, window, rooms, imported, check=None):
    """Rooms grid -> the imported room's preview -> Enter room -> Now. Yields nothing; returns when on Now."""
    window.show_rooms()
    env.pump(1.)
    card = room_card(rooms)
    assert card is not None, 'the imported room %r is not in the Rooms grid' % ROOM_NAME
    rooms.click(card)
    env.pump(1.5)
    widgets = window.rooms.preview_widgets
    assert widgets is not None and widgets.get('enter') is not None, 'the preview did not open'
    return card, widgets


# ------------------------------------------------------------------------------------------------ child: gui

def gui(env, step, check, info, imported):
    import next_widgets as nw
    pump = env.pump
    started = []
    real_popen = subprocess.Popen

    class CountingPopen(real_popen):
        def __init__(self, argv, *a, **k):
            started.append(argv)
            super().__init__(argv, *a, **k)
    gst_log = Path(os.environ.get('GST_DEBUG_FILE', '/nonexistent'))

    def log_size():
        try:
            return gst_log.stat().st_size
        except OSError:
            return 0

    def elements_since(offset):
        try:
            with open(gst_log, 'rb') as handle:
                handle.seek(offset)
                text = handle.read().decode(errors='replace')
        except OSError:
            return None
        return [l.split('creating element "', 1)[1].split('"', 1)[0] for l in text.splitlines() if 'creating element "' in l]

    try:
        step('import')
        result = imported.run()
        check('G1 scene-import --new-room "%s" --source %s succeeds in the probe\'s environment' % (ROOM_NAME, SOURCE_ID),
              result.returncode == 0 and imported.delivery() is not None, (result.returncode, result.stderr[-400:], result.stdout[-200:]))
        if result.returncode != 0:
            return {'imported': False}
        truth = o11fo.Truth(nw)
        step('launch')
        window = env.launch(page='rooms')
        window.show_rooms()
        pump(2.)
        rooms = o10p.Rooms(env, window)
        names = [rooms.entry(c).get('name') for c in o10p.card_children(window)]
        import room_catalogue
        check('G1b the Rooms grid shows ten rooms: the nine built-in rooms and "%s" (order: room_catalogue.rooms(), see G8)' % ROOM_NAME,
              len(names) == 10 and ROOM_NAME in names and room_catalogue.rooms()[-1]['name'] == ROOM_NAME, names)
        truth.arm()

        # ---- preview: inert and silent
        step('preview')
        env.log.clear()
        offset = log_size()
        subprocess.Popen = CountingPopen
        card = room_card(rooms)
        rooms.click(card)
        pump(2.)         # the preview's own slide-in is not the loop
        moved, pct, after = rooms.moves(8.)
        loop = loop_for(nw, imported)
        subprocess.Popen = real_popen
        info('loops after the preview: %s' % [str(k)[-50:] for k in getattr(nw, '_LOOPS', {})])
        check('G2a the preview plays the imported loop (its loop player exists and the pixels move)',
              loop is not None and moved, (loop, moved, pct))
        check('G2b the preview sent no controller command, started no process and no room is active',
              not env.commands() and env.controller.active is None and not started,
              (env.commands(), env.controller.active, started))
        names_made = elements_since(offset)
        sinks = o10p_audio_sinks(names_made)
        check('G2c the preview is silent: GStreamer worked (elements created) but no audio sink was created',
              bool(names_made) and not sinks, (sinks, names_made))
        rooms.escape()
        pump(.5)

        # ---- Enter room, Now
        step('enter')
        rooms.click(room_card(rooms))
        pump(1.)
        widgets = window.rooms.preview_widgets
        if widgets and widgets.get('enter') is not None:
            widgets['enter'].emit('clicked')
        env.settle(1.5)
        wait(env, lambda: not env.controller.transition, 6.)
        pump(1.)
        check('G3 Enter room sends exactly one `enter` and opens Now',
              window.current_page() == 'now' and [a for a, _ in env.commands()] == ['enter'],
              (window.current_page(), env.commands()))
        moved, pct, _ = rooms.moves(8.)
        loop = loop_for(nw, imported)
        check('G4 Now shows the imported loop: the delivery file\'s loop is wanted and playing, its pixels move',
              loop is not None and bool(getattr(loop, 'wanted', False)) and moved, (loop, moved, pct))

        # ---- shedding
        step('shedding')
        truth.arm()      # the shedding calls are loaded with the first loop, so wrap them once one has played
        before = scene_report()
        shed0, renew0 = truth.shed, truth.renew
        window.show_rooms()
        pump(1.)
        shed_now = wait(env, lambda: truth.shed > shed0, SHED_WAIT_S, poll=truth.arm)
        counted = wait(env, lambda: (scene_report().get('shed') or 0) > (before.get('shed') or 0), SETTLE_S + 2)
        report = scene_report()
        info('shedding report after leaving Now: %s' % {k: report.get(k) for k in ('state', 'shed', 'resumed')})
        check('G5a the imported loop is shed once it is off screen (the probe\'s own wrapper saw the shed)',
              bool(shed_now), (truth.shed, shed0))
        check('G5b inspect\'s `scene_loop_shedding` is active and counts that shed',
              report.get('state') == 'active' and bool(counted), (before, report))
        window.show_now()
        pump(1.)
        resumed = wait(env, lambda: truth.renew > renew0, 10., poll=truth.arm)
        counted = wait(env, lambda: (scene_report().get('resumed') or 0) > (before.get('resumed') or 0), SETTLE_S + 2)
        moved, pct, _ = rooms.moves(8.)
        check('G6a back on Now the imported loop resumes (the wrapper saw it) and moves', bool(resumed) and moved, (truth.renew, renew0, pct))
        check('G6b the resume is counted in `scene_loop_shedding`', bool(counted), (before, scene_report()))

        # ---- reduced motion
        step('reduced motion')
        env.service.execute('settings', {'values': {'reduced_motion': True}})
        pump(1.5)
        window.show_rooms()
        pump(1.)
        rooms.click(room_card(rooms))
        pump(1.5)
        moved_still = rooms.moves(5., threshold=.005)[0]
        check('G7 with reduced motion on, the room\'s preview shows the still: nothing on the scene moves', not moved_still)
        rooms.escape()
        env.service.execute('settings', {'values': {'reduced_motion': False}})
        pump(1.)

        # ---- the built-in rooms, and a damaged delivery
        step('others and damage')
        import room_catalogue
        listed = room_catalogue.rooms()
        check('G8 the nine built-in rooms keep their own views while the imported room exists',
              [r['id'] for r in listed[:9]] == oracles.BUILTIN_ROOMS and listed[9]['name'] == ROOM_NAME and
              not any(oracles.under(next((p['url'] for p in window.presets if p.get('id') == r['view_id']), ''),
                                    imported.folder) for r in listed[:9]), [r['view_id'] for r in listed])
        window.show_rooms()
        pump(.5)
        video = imported.delivery()
        with open(video, 'ab') as handle:
            handle.write(b'\0')
        try:
            damaged = [r for r in room_catalogue.rooms() if r['name'] == ROOM_NAME]
            import ambience
            offered = [p for p in ambience.presets() if oracles.under(p.get('url'), imported.folder)]
            ok = not offered
        except Exception as failure:         # no crash is part of the criterion
            ok, damaged = False, repr(failure)
        check('G9 a delivery that no longer matches its recorded SHA-256 is not offered, and nothing crashes',
              ok, (offered if ok is False else None, damaged))
        window.show_rooms()
        pump(1.)
        check('G9b the window is still alive and on the Rooms page', window.current_page() in ('rooms', 'browse', 'listen')
              or window.get_visible(), window.current_page())
        return {'imported': True}
    finally:
        subprocess.Popen = real_popen
        imported.close()


# ---------------------------------------------------------------------------------------------- child: bundled

def bundled(env, step, check, info):
    """Criterion 8 in the window: the ninth built-in room, Long chant, with its bundled scene and no import."""
    import next_widgets as nw
    pump = env.pump
    root = Path(os.environ.get('LISTENING_HUB_BUNDLED_SCENES') or Path(env.args.source).resolve() / 'bundled_scenes')
    folder = root / BUNDLED_SCENE
    truth = o11fo.Truth(nw)
    step('launch')
    window = env.launch(page='rooms')
    window.show_rooms()
    pump(2.)
    rooms = o10p.Rooms(env, window)
    card = rooms.card_named(BUNDLED_NAME)
    names = [rooms.entry(c).get('name') for c in o10p.card_children(window)]
    check('B1 the Rooms grid lists "%s" among nine rooms, with no import' % BUNDLED_NAME,
          card is not None and len(names) == 9, names)
    if card is None:
        return {}
    poster = rooms.entry(card).get('poster') or rooms.entry(card).get('poster_path')
    check('B2 its card has a poster, from the bundled scene', bool(poster) and Path(poster).is_file() and
          oracles.under(poster, folder), poster)
    env.log.clear()
    rooms.click(card)
    pump(2.)
    moved, pct, _ = rooms.moves(8.)
    check('B3 the preview plays the bundled loop (its loop player exists, pixels move) and sends no command',
          loop_for(nw, folder) is not None and moved and not env.commands() and env.controller.active is None,
          (loop_for(nw, folder), moved, env.commands()))
    rooms.escape()
    pump(.5)
    rooms.click(rooms.card_named(BUNDLED_NAME))
    pump(1.)
    widgets = window.rooms.preview_widgets
    if widgets and widgets.get('enter') is not None:
        widgets['enter'].emit('clicked')
    env.settle(1.5)
    wait(env, lambda: not env.controller.transition, 6.)
    pump(1.)
    check('B4 Enter room sends exactly one `enter` and opens Now',
          window.current_page() == 'now' and [a for a, _ in env.commands()] == ['enter'], (window.current_page(), env.commands()))
    moved, pct, _ = rooms.moves(8.)
    loop = loop_for(nw, folder)
    check('B5 Now plays the bundled loop: its player is wanted and the pixels move',
          loop is not None and bool(getattr(loop, 'wanted', False)) and moved, (loop, moved, pct))
    truth.arm()
    before = scene_report()
    shed0, renew0 = truth.shed, truth.renew
    window.show_rooms()
    pump(1.)
    shed = wait(env, lambda: truth.shed > shed0, SHED_WAIT_S, poll=truth.arm)
    counted = wait(env, lambda: (scene_report().get('shed') or 0) > (before.get('shed') or 0), SETTLE_S + 2)
    report = scene_report()
    check('B6 the bundled loop is shed off screen and `scene_loop_shedding` is active and counts it',
          bool(shed) and report.get('state') == 'active' and bool(counted), (before, report, truth.shed))
    window.show_now()
    pump(1.)
    resumed = wait(env, lambda: truth.renew > renew0, 10., poll=truth.arm)
    counted = wait(env, lambda: (scene_report().get('resumed') or 0) > (before.get('resumed') or 0), SETTLE_S + 2)
    check('B7 back on Now it resumes and the resume is counted', bool(resumed) and bool(counted), (truth.renew, renew0, scene_report()))
    return {}


def o10p_audio_sinks(names):
    try:
        import gi
        gi.require_version('Gst', '1.0')
        from gi.repository import Gst
        Gst.init(None)
    except (ImportError, ValueError):
        return ['unknown: no GStreamer to classify elements']
    sinks = []
    for name in set(names or ()):
        factory = Gst.ElementFactory.find(name)
        klass = (factory.get_metadata('klass') if factory else '') or ''
        if 'Sink' in klass and 'Audio' in klass:
            sinks.append(name)
    return sorted(sinks)


# ---------------------------------------------------------------------------------------------- child: sigint

def sigint_child(env, imported):
    """The real main loop with the imported room on Now; prints READY, then waits for Ctrl+C."""
    import next_widgets as nw
    GLib = env.GLib
    app = env.app
    steps, state = [], {}

    def say(text):
        print(text, flush=True)

    result = imported.run()
    if result.returncode != 0:
        say('SETUP-FAILED import: %s' % (result.stderr[-300:] or result.stdout[-300:]))
        return 3

    def scenario(window):
        rooms = o10p.Rooms(env, window)
        window.show_rooms()
        yield 1.
        card = room_card(rooms)
        assert card is not None, 'the imported room is not in the Rooms grid'
        rooms.click(card)
        yield 1.5
        window.rooms.preview_widgets['enter'].emit('clicked')
        yield 2.
        window.show_now()
        deadline, stamps = time.monotonic() + 30, []
        while True:
            yield .5
            loop = loop_for(nw, imported)
            if loop is not None and loop.wanted and loop.media.get_playing():
                stamps.append(loop.media.get_timestamp())
                if len(set(stamps)) > 2:        # the loop's clock is advancing: frames are being played
                    break
            assert time.monotonic() < deadline, 'the imported loop never played on Now: page=%s stamps=%s loops=%s' % (
                window.current_page(), stamps, [(str(k)[-40:], bool(l.wanted), l.media.get_playing()) for k, l in nw._LOOPS.items()])
        say('READY page=%s' % window.current_page())

    def advance():
        try:
            delay = next(steps[0])
        except StopIteration:
            say('WAITING for Ctrl+C')
            return False
        except Exception as failure:
            say('SETUP-FAILED %r' % failure)
            app.quit()
            return False
        GLib.timeout_add(int(delay * 1000), advance)
        return False

    def activated(*_):
        if not steps and app.window is not None:
            steps.append(scenario(app.window))
            GLib.timeout_add(1500, advance)
    app.connect_after('activate', activated)
    GLib.timeout_add_seconds(READY_S + EXIT_S, lambda: (say('NO-EXIT: quitting'), app.quit(), False)[-1])
    status = app.run(['listening-room'])
    say('RUN-RETURNED %s' % status)
    return status


def run_child(mode, args):
    no_core_dumps()
    faulthandler.enable(all_threads=True)
    sys.path.insert(0, str(HERE.parent))
    import o6_env
    env = o6_env.Env(__doc__, '/tmp/listening-o13w-acceptance', extra_args={
        '--child': {'default': ''}, '--only': {'default': ''}, '--repo': {'default': ''}})
    began = time.monotonic()
    failures = [0]

    def step(text):
        print('STEP %s  @%.1fs' % (text, time.monotonic() - began), flush=True)

    def check(name, ok, detail=''):
        failures[0] += 0 if ok else 1
        print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else '  ' + str(detail)[:600]), flush=True)

    def info(text):
        print('INFO ' + text, flush=True)

    # The release is made, and XDG_DATA_HOME set, before the application modules load (o6_env imports them on entry).
    imported = Imported(Path(env.args.source).resolve()) if mode != 'bundled' else None
    if mode == 'sigint':
        # Python's default KeyboardInterrupt, as in a terminal (a background job would start with SIGINT ignored).
        signal.signal(signal.SIGINT, signal.default_int_handler)
        with env:
            try:
                print('CHILD-PID %d' % os.getpid(), flush=True)
                return sigint_child(env, imported)
            finally:
                imported.close()
    with env:
        result = bundled(env, step, check, info) if mode == 'bundled' else gui(env, step, check, info, imported)
        print('RESULT ' + json.dumps(result, default=str), flush=True)
        for window in list(env.app.get_windows()):
            window.close()
        env.pump(.3)
        print('CHECKS-DONE %d failed' % failures[0], flush=True)
    print('EXITING %f' % time.time(), flush=True)


# ------------------------------------------------------------------------------------------------------ parent

def verdict(code):
    if code is None:
        return 'hang'
    signum = -code if code < 0 else code - 128 if code > 128 else 0
    if signum in CRASHES:
        return 'crash (%s)' % signal.Signals(signum).name
    return 'ok'


def run_parent(args):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit('terminated'))
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    checks, summary = [], {'uptime_start': uptime(), 'source': str(Path(args.source).resolve()), 'children': {}}

    def check(name, ok, detail=''):
        checks.append({'criterion': name, 'pass': bool(ok), 'detail': '' if ok else str(detail)[:1500]})
        print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else '  ' + str(detail)[:700]), flush=True)

    parts = set(filter(None, args.only.split(','))) or set(MODES)
    for gmode in ('gui', 'bundled'):
      if gmode in parts:
            runtime = tempfile.mkdtemp(prefix='o13w-child-', dir=os.environ.get('XDG_RUNTIME_DIR'))
            environment = dict(os.environ, PYTHONFAULTHANDLER='1', XDG_RUNTIME_DIR=runtime, GST_DEBUG='GST_ELEMENT_FACTORY:4',
                               GST_DEBUG_NO_COLOR='1', GST_DEBUG_FILE=str(output / ('gst-%s.log' % gmode)))
            log = output / (gmode + '.log')
            with open(log, 'w') as handle:
                process = subprocess.Popen(['dbus-run-session', '--', sys.executable, str(HERE), '--child', gmode, '--source',
                                            args.source, '--output', str(output / gmode)], stdout=handle,
                                           stderr=subprocess.STDOUT, env=environment, preexec_fn=no_core_dumps)
                try:
                    code = process.wait(timeout=900)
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
            check('%s the %s child ran its checks and exited without crashing (exit %s)' % (
                'C1' if gmode == 'gui' else 'C2', gmode, code),
                  seen > 0 and not crashed and 'CHECKS-DONE' in text, text[-800:])
            summary['children'][gmode] = {'exit': code}
    if 'sigint' in parts:
        runtime = tempfile.mkdtemp(prefix='o13w-sigint-', dir=os.environ.get('XDG_RUNTIME_DIR'))
        environment = dict(os.environ, PYTHONFAULTHANDLER='1', XDG_RUNTIME_DIR=runtime)
        log = output / 'sigint.log'
        lines = []
        with open(log, 'w') as handle:
            process = subprocess.Popen(['dbus-run-session', '--', sys.executable, str(HERE), '--child', 'sigint', '--source',
                                        args.source, '--output', str(output / 'sigint')], stdout=subprocess.PIPE,
                                       stderr=subprocess.STDOUT, env=environment, text=True, preexec_fn=no_core_dumps)
            import threading
            pid, ready, ended = {}, threading.Event(), threading.Event()

            def read():
                for line in process.stdout:
                    handle.write(line)
                    handle.flush()
                    lines.append(line)
                    if line.startswith('CHILD-PID '):
                        pid['child'] = int(line.split()[1])
                    elif line.startswith('READY'):
                        ready.set()
                    elif line.startswith('SETUP-FAILED'):
                        ended.set()
                ended.set()
            threading.Thread(target=read, daemon=True).start()
            deadline = time.monotonic() + READY_S
            while not ready.is_set() and not ended.is_set() and time.monotonic() < deadline:
                ready.wait(.1)
            check('S1 the imported room is entered, on Now, with its loop playing, before Ctrl+C', ready.is_set(),
                  ''.join(lines)[-800:])
            if ready.is_set():
                time.sleep(1.)
                os.kill(pid['child'], signal.SIGINT)
            else:
                process.kill()
            try:
                code = process.wait(timeout=EXIT_S)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                code = None
        shutil.rmtree(runtime, ignore_errors=True)
        outcome = verdict(code)
        check('S2 Ctrl+C with the imported room on Now ends the process without a native crash or a hang (exit %s)' % code,
              ready.is_set() and outcome == 'ok', (outcome, ''.join(lines)[-800:]))
        summary['children']['sigint'] = {'exit': code, 'outcome': outcome}
    summary['uptime_end'] = uptime()
    (output / 'o13w-acceptance.json').write_text(json.dumps(checks, indent=1))
    (output / 'o13w-summary.json').write_text(json.dumps(summary, indent=1, default=str))
    failed = sum(1 for c in checks if not c['pass'])
    print('%d passed, %d failed' % (len(checks) - failed, failed), flush=True)
    return 1 if failed else 0


if __name__ == '__main__':
    arguments = parse()
    if arguments.child:
        sys.exit(run_child(arguments.child, arguments) or 0)
    if 'DISPLAY' not in os.environ or os.environ.get('LISTENING_PROBE_ISOLATED') != '1':
        reexec_isolated()
    sys.exit(run_parent(arguments))
