"""O16S acceptance, criteria 10 and 12 (and 2, 3, 5, 8 on the file the player really plays) in the real window.

Written by the independent acceptance author from docs/plans/listening-room-spatial.md, not from the implementation.
Real GTK on a private Xvfb with its own D-Bus (this file re-executes itself there once), the o6_env fixtures and the
o14l probe's fake `systemd-run`/`systemctl` that run the product's REAL mpv (`--ao=null`: nothing is heard on the host)
behind a logging proxy on the socket path the product chose. The sound bed is started through the product's own path
(room_session.Backend.start_atmosphere -> audio_layers.start_local); what mpv is told to play (its `path` property) is
decoded and measured with the oracle suite's own measures (tests/test_listening_o16s_oracles.py), so the probe judges the
sound a listener would get, not a file the probe chose. Helpers (Fakes, Mpv, Rig) are reused from
tests/probes/listening-o14l-acceptance.py, loaded as a module; nothing reaches the network or the desktop session.

Reads by meaning where the plan leaves the surface open:
  * "Headphones" is an Adw.SwitchRow titled "Headphones" anywhere in Preferences (any page).
  * The bed that plays is the file mpv reports as its `path`; after a toggle a replacement player or a reload both count:
    the newest overlay unit's `path` is read.
  * A gap is a poll (every 0.25 s) at which no overlay player is playing (not paused, not idle, not muted by the toggle).
  * Rain glass is the bed (a wash with events: every profile measure applies to it).
NOT EXERCISED here: the room scores in the window (the oracle suite covers their files and caches), detection of the
real audio output (the sandbox has none: the default must be speakers), minimised windows.

Writes OUTPUT/o16s-acceptance.json (judged by acceptance_verdict.py against expected/o16s.checks). Ends with
"N passed, M failed".   scripts/listening-dev.sh acceptance OUT o16s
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
oracles = load('o16s_oracles', '../test_listening_o16s_oracles.py')
np = oracles.np
BED = 'rain-glass'
READY_S = 25.         # author: from a start until the bed plays
SWITCH_S = 10.        # criterion 12: a running bed follows the switch within this
GAP_S = 1.5           # criterion 12: the longest silence a toggle may cause
POLL_S = .25


def parse():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--source', default=str(REPO / 'src'))
    parser.add_argument('--output', default='/tmp/listening-o16s-acceptance')
    parser.add_argument('--child', default='')
    return parser.parse_known_args(sys.argv[1:] + shlex.split(os.environ.get('LISTENING_O16S_ARGS', '')))[0]


def headphones_row(env, window):
    """(dialog, the "Headphones" SwitchRow or None) after opening Preferences."""
    Adw = env.Adw
    window.activate_action('win.preferences', None)
    env.pump(1.2)
    dialog = getattr(window, 'preferences', None)
    if dialog is None:
        dialog = next((w for w in env.widgets(window) if isinstance(w, Adw.PreferencesDialog)), None)
    if dialog is None:
        return None, None
    row = next((w for w in env.widgets(dialog) if isinstance(w, Adw.SwitchRow) and w.get_title() == 'Headphones'), None)
    return dialog, row


def close_dialog(env, dialog):
    if dialog is not None:
        env.Adw.Dialog.close(dialog)
    env.pump(.8)


def set_switch(env, window, on):
    dialog, row = headphones_row(env, window)
    if row is not None:
        row.set_active(on)
        env.pump(.4)
    close_dialog(env, dialog)
    return row is not None


def overlay_units(fakes):
    return [s['unit'] for s in fakes.spawns() if s['unit'].startswith('listening-hub-overlay')]


def playing_player(fakes):
    """(unit, Mpv, played file path) of the newest overlay player that is playing, else (None, None, None)."""
    for unit in reversed(overlay_units(fakes)):
        if not (fakes.work / 'units' / unit).exists():
            continue
        socket_path = fakes.socket_of(unit)
        if not socket_path:
            continue
        mpv = o14l.Mpv(socket_path)
        state = mpv.state()
        if state and not state.get('pause') and not state.get('idle-active') and (state.get('playback-time') or 0) > .2:
            played = mpv.command(['get_property', 'path'])
            return unit, mpv, (played[0] if played else None)
        mpv.close()
    return None, None, None


def local_path(value):
    if not value:
        return None
    return value[7:] if value.startswith('file://') else value


def measure(path):
    """(stereo samples, rate) of the played file, or (None, why)."""
    try:
        data, rate = oracles.decode(path)
    except Exception as error:          # noqa: BLE001 - an unreadable file is a failed check, not a crash
        return None, repr(error)
    return data, rate


def run_child(args):
    o14l.no_core_dumps()
    faulthandler.enable(all_threads=True)
    sys.path.insert(0, str(HERE.parent))
    work = Path(tempfile.mkdtemp(prefix='o16s-'))
    began = time.monotonic()
    failures = [0]

    def step(text):
        print('STEP %s  @%.1fs' % (text, time.monotonic() - began), flush=True)

    def check(name, ok, detail=''):
        failures[0] += 0 if ok else 1
        print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else '  ' + str(detail)[:600]), flush=True)

    def info(text):
        print('INFO ' + text, flush=True)

    fakes = o14l.Fakes(work)
    import o6_env
    env = o6_env.Env(__doc__, '/tmp/listening-o16s-acceptance', extra_args={'--child': {'default': ''}})
    try:
        with env:
            o14l.hybrid_backend(env)
            import room_session
            real = room_session.Backend()
            window = env.launch(page='rooms')
            try:
                scenario(env, window, real, fakes, check, info, step)
            except Exception as failure:     # an exception is a failed check, the rest still reported
                import traceback
                traceback.print_exc()
                check('E the child finished its scenario without an exception', False, repr(failure))
            for w in list(env.app.get_windows()):
                w.close()
            env.pump(.3)
            print('CHECKS-DONE %d failed' % failures[0], flush=True)
    finally:
        fakes.stop_all()
        if not os.environ.get('O16S_KEEP'):
            shutil.rmtree(work, ignore_errors=True)


def scenario(env, window, real, fakes, check, info, step):
    import threading

    def start_bed():
        known = set(overlay_units(fakes))
        real.start_atmosphere({'kind': 'local', 'source_id': BED, 'volume': 40, 'window_open': 100, 'muted': False},
                              threading.Event())
        return known

    def wait_playing(limit=READY_S, other_than=None):
        def ready():
            unit, mpv, played = playing_player(fakes)
            if unit and (other_than is None or local_path(played) != other_than):
                return unit, mpv, local_path(played)
            return None
        return o14l.wait(env, ready, limit) or (None, None, None)

    step('Preferences: the Headphones switch')
    dialog, row = headphones_row(env, window)
    check('H1 Preferences has a "Headphones" switch', row is not None, 'no Adw.SwitchRow titled "Headphones"')
    check('H2 it is off by default (no headphones detected in the probe sandbox: speakers)',
          row is not None and not row.get_active(), row and row.get_active())
    close_dialog(env, dialog)
    if row is None:
        return
    set_switch(env, window, True)
    dialog, row = headphones_row(env, window)
    check('H3 the switch stays on after Preferences is closed and opened again', row is not None and row.get_active())
    close_dialog(env, dialog)
    set_switch(env, window, False)

    step('speakers: a bed started with the switch off')
    start_bed()
    unit, mpv, played = wait_playing()
    check('P0 the bed plays in the product\'s real mpv and its file is known (probe premise)', bool(unit and played), played)
    if not played:
        return
    data, rate = measure(played)
    info('speakers file %s' % played)
    ok = data is not None and data.shape[1] == 2
    check('B1a switch off: the bed that plays is stereo', ok, rate if data is None else data.shape)
    sp_level = None
    if ok:
        problems = oracles.speaker_problems(data, rate) + oracles.fold_problems(data, rate, 'speakers')
        check('B1b switch off: the played bed passes the speaker measures (conservative, mono compatible)', not problems, problems)
        sp_level = oracles.a_level(data, rate)
        check('B1c switch off: its loudness is within 1 dB of the 2.9.2 bed',
              abs(sp_level - oracles.BASELINE_BED_A[BED]) <= oracles.LOUDNESS_DB, (sp_level, oracles.BASELINE_BED_A[BED]))
    volume_before = (mpv.state() or {}).get('volume')

    step('toggle while the bed plays: on')
    # A sampler thread watches the bed while set_switch blocks the main thread pumping the dialog (about 2.4 s); sampling
    # on the main thread only after it returned would start the clock before the toggle and read that block as silence
    # (acceptance revision 2026-12-06). A gap is the longest run of samples with no player playing.
    import threading
    samples, stop = [], threading.Event()

    def sampler():
        while not stop.is_set():
            unit_s, _, played_s = playing_player(fakes)
            samples.append((time.monotonic(), bool(unit_s), local_path(played_s)))
            stop.wait(POLL_S)
    watcher = threading.Thread(target=sampler, daemon=True)
    watcher.start()
    began = time.monotonic()
    set_switch(env, window, True)
    new_file = None
    while time.monotonic() - began < SWITCH_S + 3:
        env.pump(POLL_S)
        changed = [t for t, up, path in list(samples) if up and path and path != played]
        if changed:
            new_file = (next(p for t, up, p in samples if up and p and p != played), changed[0] - began)
            env.pump(2.)
            break
    stop.set()
    watcher.join(2)
    longest, down_since = 0., None
    for t, up, _ in samples:
        if not up and down_since is None:
            down_since = t
        elif up and down_since is not None:
            longest = max(longest, t - down_since)
            down_since = None
    if down_since is not None:
        longest = max(longest, samples[-1][0] - down_since)
    check('T1 the running bed moves to another file within %d s of the switch' % SWITCH_S,
          new_file is not None and new_file[1] <= SWITCH_S, new_file)
    check('T2 the toggle never silences the bed for more than %.1f s' % GAP_S, longest <= GAP_S + POLL_S, longest)
    if new_file:
        data2, rate2 = measure(new_file[0])
        ok2 = data2 is not None and data2.shape[1] == 2
        check('T3 after the toggle the played bed is stereo', ok2, rate2 if data2 is None else data2.shape)
        if ok2:
            problems = (oracles.headphone_width_problems(data2, rate2) + oracles.itd_problems(data2, rate2, 'headphones')
                        + oracles.fold_problems(data2, rate2, 'headphones') + oracles.seam_problems(data2, rate2))
            check('T4 after the toggle the played bed passes the headphone measures (width, time cues, fold-down, seam)',
                  not problems, problems)
            level = oracles.a_level(data2, rate2)
            check('T5 headphone and speaker bed are within 1 dB in loudness (both against the 2.9.2 bed)',
                  abs(level - oracles.BASELINE_BED_A[BED]) <= oracles.LOUDNESS_DB
                  and (sp_level is None or abs(level - sp_level) <= oracles.LOUDNESS_DB), (level, sp_level))
    unit3, mpv3, _ = playing_player(fakes)
    volume_after = (mpv3.state() or {}).get('volume') if mpv3 else None
    check('T6 the toggle leaves the volume as it was', volume_before is not None and volume_after == volume_before,
          (volume_before, volume_after))

    step('toggle back: off')
    set_switch(env, window, False)
    back = wait_playing(SWITCH_S, other_than=new_file[0] if new_file else None)
    check('T7 switching off moves the running bed back to a speaker file within %d s' % SWITCH_S, bool(back[0] and back[2]), back[2])
    if back[2]:
        data3, rate3 = measure(back[2])
        ok3 = data3 is not None and data3.shape[1] == 2
        check('T8 the bed after switching off passes the speaker measures', ok3 and not oracles.speaker_problems(data3, rate3),
              None if ok3 else rate3)

    step('a bed started with the switch on')
    set_switch(env, window, True)
    env.pump(2.)
    start_bed()
    unit4, mpv4, played4 = wait_playing()
    data4, rate4 = measure(played4) if played4 else (None, 'nothing plays')
    ok4 = data4 is not None and data4.shape[1] == 2
    check('B2 switch on: a bed started now is the headphone bed (passes the headphone measures)',
          ok4 and not oracles.headphone_width_problems(data4, rate4), None if ok4 else rate4)
    set_switch(env, window, False)


# ------------------------------------------------------------------------------------------------------- parent

def reexec_isolated():
    o14l.reexec_isolated()


def run_parent(args):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit('terminated'))
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    checks = []

    def check(name, ok, detail=''):
        checks.append({'criterion': name, 'pass': bool(ok), 'detail': '' if ok else str(detail)[:1500]})
        print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else '  ' + str(detail)[:700]), flush=True)

    # A short path: mpv's socket (plus the proxy's '.mpv') must fit a unix socket address (107 bytes).
    runtime = tempfile.mkdtemp(prefix='o16s-', dir='/tmp')
    os.chmod(runtime, 0o700)
    environment = dict(os.environ, PYTHONFAULTHANDLER='1', XDG_RUNTIME_DIR=runtime)
    log = output / 'child.log'
    with open(log, 'w') as handle:
        process = subprocess.Popen(['dbus-run-session', '--', sys.executable, str(HERE), '--child', 'run', '--source',
                                    args.source, '--output', str(output / 'child')], stdout=handle,
                                   stderr=subprocess.STDOUT, env=environment, preexec_fn=o14l.no_core_dumps)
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
    check('C the child ran its checks and exited without crashing (exit %s)' % code,
          seen > 0 and not crashed and 'CHECKS-DONE' in text, text[-800:])
    (output / 'o16s-acceptance.json').write_text(json.dumps(checks, indent=1))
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
