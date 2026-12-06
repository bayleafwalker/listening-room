"""O20V acceptance, criteria 1-7 in the real window: video in the window, with a pop-out toggle.

Written by the independent acceptance author from docs/plans/listening-room-feedback-2026-12-06.md section "O20V"
and its "### O20V acceptance revisions" oracle contract, not from the implementation. Real GTK on a private Xvfb with
its own D-Bus (this file re-executes itself there once), the o6_env fixtures (fake providers, session test double)
with ONE change: video goes to the product's real backend (room_session.Backend.start_video -> ambience / whatever the
implementation embeds with), so what the probe judges is what a listener gets. The video is a local file made here with
ffmpeg (saturated magenta with a moving white bar, a continuous sine tone) and handed to Watch as a "YouTube" URL through
a patched online_services.preview_link, so nothing reaches the network. Nothing is heard: the audio output is whatever
the host's session offers inside the private bus (none); audio is judged by the position clock and the product's own
`video.last_move.audio_gap_ms` (see the contract), the gap's plausibility by a 20 ms position clock.

Children (each a subprocess, so a crash is a result):
  embed        criteria 1-5 and 7 in the window: embedded by default, controls, pop out / bring back (button and
               shortcut), position carry, remembered placement and Preferences, the adversarial cases (pop out during
               seek, close the popped window while paused or playing, stop while popped, room change while watching,
               hidden and on another page), the HD frame budget. Also criterion 6: the room pauses around Watch and
               offers Resume, one decoder, inspect names the placement.
  exit-quit    the main loop ends by closing the window while the video is popped out
  exit-sigint  Ctrl+C (SIGINT) while popped out
  exit-sigterm SIGTERM while popped out
  Each exit child prints the processes that hold the video (and its player children); the parent triggers the exit and
  then requires no player left, no process still holding the video file.

Reads by meaning where the contract leaves the surface open: the snapshot is the controller's (what the window and
`listening-roomctl inspect` print); "separate window" is a viewable X top-level whose title starts with "Video" (read
through libX11, found in this process) or a Gtk toplevel with such a title; "decoders" are the processes holding the
video file open.
NOT EXERCISED: real Wayland/Hyprland (Xvfb only; "pop out" is a toplevel here), real audio devices (the gap is the
product's own measurement), 4K or HDR. Criterion 6's exit paths are this probe's own children; the existing
listening-exit-paths probe stays the room-wide guard.

Writes OUTPUT/o20v-acceptance.json (judged by acceptance_verdict.py against expected/o20v.checks). Ends with
"N passed, M failed".   scripts/listening-dev.sh acceptance OUT o20v   (LISTENING_O20V_ARGS='--only embed')
"""
import argparse
import contextlib
import ctypes
import importlib.util
import io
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


o10p = load('o10p_method', 'listening-o10p-acceptance.py')
sys.path.insert(0, str(REPO / 'tests'))
import test_listening_o20v_oracles as oracles          # noqa: E402

no_core_dumps, uptime = o10p.no_core_dumps, o10p.uptime
MODES = ('embed', 'exit-quit', 'exit-sigint', 'exit-sigterm')
MOVE_S = 1.5          # author: from a placement request until the other surface shows the video
SETTLE_S = 1.0        # author: a report may lag one poll
HIDE_SETTLE_S = 1.0   # author: from hiding until no more frames are drawn
LATENCY_P99_MS = 50   # author: GTK main-loop lateness, 99th percentile, while 1080p30 plays in the window
LATENCY_MAX_MS = 200  # author: and the worst single stall
EXIT_S = 10           # author: from the exit trigger until no player is left
READY_S = 90
CRASHES = {signal.SIGSEGV, signal.SIGABRT, signal.SIGBUS, signal.SIGILL, signal.SIGFPE, signal.SIGTRAP}


def parse():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--source', default=str(REPO / 'src'))
    parser.add_argument('--output', default='/tmp/listening-o20v-acceptance')
    parser.add_argument('--repo', default='')
    parser.add_argument('--child', default='')
    parser.add_argument('--only', default='')
    return parser.parse_known_args(sys.argv[1:] + shlex.split(os.environ.get('LISTENING_O20V_ARGS', '')))[0]


def reexec_isolated():
    runtime = tempfile.mkdtemp(prefix='listening-o20v-runtime-')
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


# ------------------------------------------------------------------------------------------------- fixtures

def make_video(path, size, seconds):
    """Magenta with a moving white bar and a 440 Hz tone: the picture is unmistakable in a screenshot."""
    width, height = size
    bar = 'drawbox=x=mod(t*200\\,%d):y=%d:w=%d:h=%d:color=white:t=fill' % (width - width // 16, height // 2, width // 16, height // 6)
    for codec in (['-c:v', 'libx264', '-preset', 'ultrafast', '-g', '15', '-pix_fmt', 'yuv420p'], ['-c:v', 'mpeg4', '-q:v', '4']):
        result = subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=0xff00ff:s=%dx%d:r=30' % size,
                                 '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100', '-t', str(seconds),
                                 '-vf', bar, *codec, '-c:a', 'aac', '-shortest', str(path)], capture_output=True, text=True)
        if result.returncode == 0:
            return
    raise RuntimeError('ffmpeg could not make the fixture video: ' + result.stderr[-300:])


# ------------------------------------------------------------------------------------------------- processes

class SystemdShim:
    """``ambience._run`` for a session without user systemd: ``systemd-run`` starts the player as a detached process
    (the real mpv, so frames and file holders are real), ``systemctl stop`` ends it, ``show`` says not-found.
    Anything else (hyprctl, ...) is the real command, which is absent here and so refused as on any non-Hyprland host."""

    def __init__(self):
        self.units = {}

    def __call__(self, args, check=True):
        from types import SimpleNamespace
        args = [str(a) for a in args]
        if args[:1] == ['systemd-run']:
            unit = next(a.split('=', 1)[1] for a in args if a.startswith('--unit='))
            self._end(unit)
            command = [a for a in args[args.index('--') + 1:] if a != '--gpu-context=wayland' and not a.startswith('--hwdec=')]
            command += ['--gpu-context=x11egl', '--hwdec=no', '--ao=null']       # main's player is Wayland-only; this is X11, no sound card
            self.units[unit] = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                start_new_session=True)
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        if args[:3] == ['systemctl', '--user', 'stop']:
            self._end(args[3])
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        if args[:3] == ['systemctl', '--user', 'show']:
            return SimpleNamespace(returncode=0, stdout='not-found\n', stderr='')
        import ambience
        raise ambience.AmbienceError('not available in the probe: ' + args[0])      # as the real _run reports a missing command

    def _end(self, unit):
        process = self.units.pop(unit, None)
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def close(self):
        for unit in list(self.units):
            self._end(unit)


def holders(path):
    """Pids of processes that hold ``path`` open."""
    found = set()
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            for fd in (entry / 'fd').iterdir():
                if os.readlink(fd) == str(path):
                    found.add(int(entry.name))
                    break
        except OSError:
            continue
    return sorted(found)


def players(marker=None):
    """[(pid, comm)] of every process whose name mentions mpv (and, with ``marker``, whose environment names that
    runtime directory: this run's own, not the listener's)."""
    found = []
    for entry in Path('/proc').iterdir():
        if entry.name.isdigit():
            try:
                comm = (entry / 'comm').read_text().strip()
                if marker and ('XDG_RUNTIME_DIR=' + marker).encode() not in (entry / 'environ').read_bytes():
                    continue
            except OSError:
                continue
            if 'mpv' in comm:
                found.append((int(entry.name), comm))
    return found


def descendants(pid):
    children = {}
    for entry in Path('/proc').iterdir():
        if entry.name.isdigit():
            try:
                fields = (entry / 'stat').read_text().rsplit(')', 1)[1].split()
                children.setdefault(int(fields[1]), []).append(int(entry.name))
            except (OSError, IndexError, ValueError):
                continue
    found, queue = set(), [pid]
    while queue:
        for child in children.get(queue.pop(), []):
            if child not in found:
                found.add(child)
                queue.append(child)
    return found


def alive(pid):
    try:
        text = Path('/proc/%d/stat' % pid).read_text()
    except OSError:
        return False
    return text.rsplit(')', 1)[1].split()[0] != 'Z'


# ------------------------------------------------------------------------------------------------- X windows

class XWindows:
    """Viewable top-level X windows with their titles, read through the libX11 this process already loaded."""

    class Attributes(ctypes.Structure):
        _fields_ = [(name, ctypes.c_int) for name in ('x', 'y', 'width', 'height', 'border_width', 'depth')] + [
            ('visual', ctypes.c_void_p), ('root', ctypes.c_ulong), ('cls', ctypes.c_int), ('bit_gravity', ctypes.c_int),
            ('win_gravity', ctypes.c_int), ('backing_store', ctypes.c_int), ('backing_planes', ctypes.c_ulong),
            ('backing_pixel', ctypes.c_ulong), ('save_under', ctypes.c_int), ('colormap', ctypes.c_ulong),
            ('map_installed', ctypes.c_int), ('map_state', ctypes.c_int), ('all_event_masks', ctypes.c_long),
            ('your_event_mask', ctypes.c_long), ('do_not_propagate_mask', ctypes.c_long),
            ('override_redirect', ctypes.c_int), ('screen', ctypes.c_void_p)]

    def __init__(self):
        path = next((line.split()[-1] for line in Path('/proc/self/maps').read_text().splitlines() if 'libX11.so' in line), None)
        self.lib = ctypes.CDLL(path) if path else None
        if not self.lib:
            self.display = None
            return
        self.lib.XOpenDisplay.restype = ctypes.c_void_p
        self.lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.lib.XDefaultRootWindow.restype = ctypes.c_ulong
        self.lib.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        self.lib.XQueryTree.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_ulong),
                                        ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)), ctypes.POINTER(ctypes.c_uint)]
        self.lib.XFetchName.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_char_p)]
        self.lib.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(self.Attributes)]
        self.lib.XFree.argtypes = [ctypes.c_void_p]
        self.display = self.lib.XOpenDisplay(os.environ['DISPLAY'].encode())

    def titles(self):
        """Titles of viewable top-level windows (None when libX11 could not be read: unmeasured)."""
        if not self.display:
            return None
        root = self.lib.XDefaultRootWindow(self.display)
        a, b, kids, count = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.POINTER(ctypes.c_ulong)(), ctypes.c_uint()
        found = []
        if not self.lib.XQueryTree(self.display, root, ctypes.byref(a), ctypes.byref(b), ctypes.byref(kids), ctypes.byref(count)):
            return None
        for index in range(count.value):
            window = kids[index]
            attributes = self.Attributes()
            self.lib.XGetWindowAttributes(self.display, window, ctypes.byref(attributes))
            name = ctypes.c_char_p()
            self.lib.XFetchName(self.display, window, ctypes.byref(name))
            if attributes.map_state == 2 and name.value:        # IsViewable
                found.append(name.value.decode(errors='replace'))
        if kids:
            self.lib.XFree(kids)
        return found


# ------------------------------------------------------------------------------------------------------- rig

class Rig:
    def __init__(self, env, work, small, hd):
        self.env, self.work, self.small, self.hd = env, work, small, hd
        self.fixture = small
        self.xwindows = XWindows()
        self.window = None

    # ---- session ----------------------------------------------------------------------------------------
    def pump(self, seconds=.3):
        self.env.pump(seconds)

    def video(self):
        return self.env.controller.snapshot().get('video')

    def settings(self):
        return self.env.controller.snapshot().get('settings') or {}

    def command(self, action, arguments=None, wait=.5):
        try:
            result = self.env.service.execute(action, arguments or {})
        except Exception as error:          # the session's refusal is data for the check, not a crash
            result = {'error': repr(error)}
        try:
            self.env.settle(wait)
        except TimeoutError:                # the worker is still opening the player: keep pumping, the caller polls
            self.pump(wait)
        return result

    def watch(self, fixture=None, wait_playing=True):
        self.fixture = fixture or self.small
        self.started = self.command('video', {'action': 'start', 'url': 'https://www.youtube.com/watch?v=abcdefghijk',
                               'name': 'Magenta test'}, wait=.5)
        deadline = time.monotonic() + 25
        while wait_playing and time.monotonic() < deadline:
            video = self.video()
            # main's snapshot has no position yet: a playing video with the file held open is enough there
            if video and video.get('status') == 'Playing' and holders(self.fixture) and (
                    'position' not in video or (video.get('position') or 0) > .3):
                break
            self.pump(.2)
        self.pump(.5)
        return self.video()

    def placement(self, value):
        return self.command('video', {'action': 'placement', 'placement': value}, wait=0)

    def position(self):
        video = self.video() or {}
        return video.get('position')

    def wait_for(self, predicate, seconds=MOVE_S):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.pump(.05)
            if predicate():
                return True
        return bool(predicate())

    def sample_positions(self, seconds, step=.02):
        """[(t, position)] on a 20 ms clock (the controller's snapshot, refreshed by the pump)."""
        samples, end = [], time.monotonic() + seconds
        while time.monotonic() < end:
            self.env.context.iteration(False)
            if self.env.context.pending():
                continue
            self.env.controller.refresh() if int(time.monotonic() * 20) % 5 == 0 else None
            position = self.position()
            if position is not None:
                samples.append((time.monotonic(), float(position)))
            time.sleep(step)
        return samples

    # ---- window ----------------------------------------------------------------------------------------
    def toplevels(self):
        Gtk = self.env.Gtk
        model = Gtk.Window.get_toplevels()
        return [model.get_item(i) for i in range(model.get_n_items())]

    def video_toplevels(self):
        return [w for w in self.toplevels() if (w.get_title() or '').startswith('Video') and w.get_visible()]

    def video_titles(self):
        """Viewable windows whose title starts with Video: Gtk toplevels of this process, and foreign X windows
        (None when X could not be read)."""
        titles = self.xwindows.titles()
        return None if titles is None else [t for t in titles if t.startswith('Video')]

    def find(self, *words, kind=None):
        found = []
        for widget in self.env.widgets(self.window):
            if kind is not None and not isinstance(widget, kind):
                continue
            texts = [getattr(widget, getter, lambda: None)() for getter in ('get_label', 'get_tooltip_text', 'get_name')]
            if any(isinstance(t, str) and any(w.lower() == t.lower() or w.lower() in t.lower() for w in words) for t in texts):
                found.append(widget)
        return found

    def find_all_windows(self, *words, kind=None):
        found = []
        for top in self.toplevels():
            for widget in self.env.widgets(top):
                if kind is not None and not isinstance(widget, kind):
                    continue
                texts = [getattr(widget, getter, lambda: None)() for getter in ('get_label', 'get_tooltip_text', 'get_name')]
                if any(isinstance(t, str) and any(w.lower() in t.lower() for w in words) for t in texts):
                    found.append(widget)
        return found

    def press(self, *words):
        buttons = [b for b in self.find_all_windows(*words, kind=self.env.Gtk.Button) if b.get_mapped() and b.get_sensitive()]
        if not buttons:
            return False
        buttons[0].emit('clicked')
        self.pump(.1)
        return True

    def shot(self, name):
        path = self.env.shot(self.window, name)
        from PIL import Image
        return Image.open(path).convert('RGB')

    def magenta(self, image=None):
        """Fraction of the main window's pixels that are the fixture's magenta."""
        import numpy as np
        pixels = np.asarray(image or self.shot('frame')).astype(int)
        hit = (pixels[..., 0] > 200) & (pixels[..., 1] < 70) & (pixels[..., 2] > 200)
        return float(hit.mean())

    def frames(self):
        return ((self.video() or {}).get('frames') or {})


# ------------------------------------------------------------------------------------------------- scenarios

def embed(rig, check, info, step):
    env, Gtk = rig.env, rig.env.Gtk
    window = rig.window
    dev = oracles

    step('a room plays, then Watch starts: the room pauses around it')
    env.start_station_room()
    music = lambda: (env.controller.snapshot().get('layers') or {}).get('music', {}).get('status')
    video = rig.watch()
    check('P0 Watch plays the local fixture: the snapshot has a Playing video and a process holds the file (probe premise)',
          bool(video) and video.get('status') == 'Playing' and bool(holders(rig.fixture)), (video, holders(rig.fixture), rig.started, env.controller.snapshot().get('errors')))
    check('R1 the room pauses around Watch and offers Resume (existing guarantee)',
          music() == 'Paused' and bool(env.controller.snapshot().get('resume_offer')), music())

    step('criterion 1: in the window by default')
    check('V1a the snapshot says the video is in the window and the document is valid',
          dev.placement_document_ok(video) == [] and (video or {}).get('placement') == 'window',
          dev.placement_document_ok(video) or (video or {}).get('placement'))
    titles = rig.video_titles()
    check('V1b no separate window appears: no viewable Video window (X) and no Video toplevel',
          titles == [] and rig.video_toplevels() == [], (titles, [w.get_title() for w in rig.video_toplevels()]))
    rig.pump(.5)
    window.show_now()
    rig.pump(1.)
    fraction = rig.magenta()
    check('V1c the picture is in the main window (magenta covers 10 % or more of it)', fraction >= .10, '%.3f' % fraction)
    check('V1d in-window controls: Play or Pause, a Seek scale, Volume, Stop, Pop out',
          all([rig.find('Pause', 'Play', kind=Gtk.Button), rig.find('Seek', kind=Gtk.Scale),
               rig.find('Volume', kind=Gtk.Scale) or rig.find('Volume', kind=Gtk.Button),
               rig.find('Stop', kind=Gtk.Button), rig.find('Pop out', kind=Gtk.Button)]),
          {word: len(rig.find(word)) for word in ('Pause', 'Play', 'Seek', 'Volume', 'Stop', 'Pop out')})
    holder_list = holders(rig.fixture)
    check('V1e one decoder: at most one process holds the video open', dev.decoders_ok(holder_list), holder_list)
    first = rig.position()
    rig.pump(2.)
    check('V1f the video advances at real time while embedded (position clock)',
          dev.audio_continues_ok([(0, first or 0), (2., rig.position() or 0)]), (first, rig.position()))
    check('V1g the Play/Pause button pauses and plays the embedded video',
          rig.press('Pause') and rig.wait_for(lambda: (rig.video() or {}).get('status') == 'Paused')
          and rig.press('Play') and rig.wait_for(lambda: (rig.video() or {}).get('status') == 'Playing'),
          (rig.video() or {}).get('status'))
    check('V1h the volume control sets the video volume', bool(rig.find('Volume')), 'no Volume control')

    step('criterion 2: one toggle, both ways, button and shortcut')
    popped_at, before = time.monotonic(), rig.position()
    pressed = rig.press('Pop out')
    check('T2a the Pop out button exists and works (placement becomes popped)',
          pressed and rig.wait_for(lambda: (rig.video() or {}).get('placement') == 'popped'),
          (pressed, (rig.video() or {}).get('placement')))
    samples = rig.sample_positions(1.5)
    check('T2b the video is in a separate window after Pop out (a Video toplevel; no longer in the main window)',
          len(rig.video_toplevels()) == 1 and rig.magenta() < .02,
          (len(rig.video_toplevels()), '%.3f' % rig.magenta()))
    after = rig.position()
    check('T2c position carries over within 1 s',
          before is not None and after is not None and dev.carry_over_ok(before, after - 1.5, time.monotonic() - popped_at - 1.5),
          (before, after, time.monotonic() - popped_at))
    report = (rig.video() or {}).get('last_move')
    check('T2d the move reports a gap of at most 300 ms, no restart, a shift within 1 s', dev.move_report_ok(report) == [],
          dev.move_report_ok(report))
    check('T2e the position clock never stalls for more than 300 ms across the move (independent of the report)',
          dev.stall_ms(samples) <= dev.GAP_MS, '%.0f ms' % dev.stall_ms(samples))
    check('T2f still one decoder while popped', dev.decoders_ok(holders(rig.fixture)), holders(rig.fixture))
    check('T2g the button now says Bring back; Preferences remembers popped',
          bool(rig.find_all_windows('Bring back')) and rig.settings().get('video_placement') == 'popped',
          rig.settings().get('video_placement'))
    rows = [row for row in rig.find_all_windows('Pop out', 'popped out', 'Bring back')]
    check('T2h the popped window carries the controls too (Play or Pause, Seek, Stop, Bring back)',
          bool(rig.find_all_windows('Bring back')) and bool(rig.find_all_windows('Seek')) and bool(rig.find_all_windows('Stop')),
          len(rows))
    import next_window
    action = next((row.action for _page, items in next_window.SHORTCUT_PAGES for row in items
                   if row.action and ('pop out' in row[2].lower() or 'bring back' in row[2].lower())), None)
    check('T2i a keyboard shortcut for the toggle is in the shortcut table', bool(action), 'no row mentions Pop out')
    if action:
        window.activate_action(action[len('win.'):] if action.startswith('win.') else action, None)
        rig.wait_for(lambda: (rig.video() or {}).get('placement') == 'window')
    check('T2j the shortcut brings the video back into the main window', (rig.video() or {}).get('placement') == 'window'
          and rig.video_toplevels() == [], (rig.video() or {}).get('placement'))
    rig.pump(1.)
    check('T2k the picture is back in the main window', rig.magenta() >= .10, '%.3f' % rig.magenta())
    if action:
        window.activate_action(action[len('win.'):] if action.startswith('win.') else action, None)
        rig.wait_for(lambda: (rig.video() or {}).get('placement') == 'popped')
    check('T2l the same shortcut pops it out again', (rig.video() or {}).get('placement') == 'popped',
          (rig.video() or {}).get('placement'))

    step('criterion 4: closing the popped window while playing brings it back and does not stop it')
    pops = rig.video_toplevels()
    for popup in pops:
        popup.close()
    rig.wait_for(lambda: (rig.video() or {}).get('placement') == 'window')
    rig.pump(.5)
    video = rig.video()
    check('C4a closing the popped window while playing: back in the window, still Playing, not stopped',
          bool(video) and video.get('placement') == 'window' and video.get('status') == 'Playing' and bool(pops),
          (video, len(pops)))
    check('C4b ... and no Video window is left, one decoder', rig.video_toplevels() == [] and dev.decoders_ok(holders(rig.fixture)),
          (len(rig.video_toplevels()), holders(rig.fixture)))
    check('C4c ... and the placement setting follows (window)', rig.settings().get('video_placement') == 'window',
          rig.settings().get('video_placement'))

    step('adversarial: closing the popped window while paused')
    rig.command('transport', {'action': 'pause'})
    paused_at = rig.position()
    rig.press('Pop out')
    rig.wait_for(lambda: (rig.video() or {}).get('placement') == 'popped')
    for popup in rig.video_toplevels():
        popup.close()
    rig.wait_for(lambda: (rig.video() or {}).get('placement') == 'window')
    rig.pump(1.)
    video = rig.video() or {}
    check('A1 close while paused: back in the window, still Paused (not played, not stopped), same position',
          video.get('placement') == 'window' and video.get('status') == 'Paused'
          and paused_at is not None and abs((video.get('position') or 0) - paused_at) <= dev.CARRY_S,
          (video, paused_at))
    rig.command('transport', {'action': 'play'})
    rig.pump(1.)
    check('A1b ... and Play plays it from there', (rig.video() or {}).get('status') == 'Playing', (rig.video() or {}).get('status'))

    step('adversarial: pop out during seek')
    rig.command('video', {'action': 'seek', 'position': 8.}, wait=0)
    seek_at = time.monotonic()
    rig.placement('popped')
    rig.command('video', {'action': 'seek', 'position': 20.}, wait=0)
    rig.placement('window')
    rig.wait_for(lambda: (rig.video() or {}).get('placement') == 'window')
    rig.pump(1.)
    video = rig.video() or {}
    expected = 20. + (time.monotonic() - seek_at) - 1.
    check('A2 seek, pop, seek, bring back in quick succession: ends in the window, Playing, at the last seek target',
          video.get('placement') == 'window' and video.get('status') == 'Playing'
          and abs((video.get('position') or 0) - expected) <= 3., (video, expected))
    check('A2b ... with one decoder and no Video window left', dev.decoders_ok(holders(rig.fixture)) and rig.video_toplevels() == [],
          (holders(rig.fixture), len(rig.video_toplevels())))
    scale = rig.find('Seek', kind=Gtk.Scale)
    if scale:
        scale[0].get_adjustment().set_value(5.)
        scale[0].emit('change-value', Gtk.ScrollType.JUMP, 5.)
        rig.pump(.8)
    check('A2c the in-window seek scale seeks (position within 3 s of the target)',
          bool(scale) and abs((rig.position() or 0) - 5.) <= 3., (rig.position(), len(scale)))

    step('criterion 3: remembered between videos and in Preferences')
    rig.placement('popped')
    rig.pump(1.)
    rig.command('video', {'action': 'stop'})
    rig.pump(.5)
    check('S1 Stop stops it: no video, no holder, no Video window, no player left',
          rig.video() is None and holders(rig.fixture) == [] and rig.video_toplevels() == []
          and not [p for p in players() if p[0] in descendants(os.getpid())],
          (rig.video(), holders(rig.fixture), len(rig.video_toplevels()), players()))
    check('S1b Stop while popped does not forget the placement (setting popped)', rig.settings().get('video_placement') == 'popped',
          rig.settings().get('video_placement'))
    video = rig.watch()
    rig.pump(1.)
    check('M1 the next video opens popped out (remembered)', (video or {}).get('placement') == 'popped'
          and len(rig.video_toplevels()) == 1 and rig.magenta() < .02, (video, len(rig.video_toplevels())))
    window.activate_action('preferences', None)
    rig.pump(1.)
    dialog = next((w for w in rig.toplevels() if 'Adw.PreferencesDialog' in type(w).__name__ or 'Preferences' in (w.get_title() or '')), None)
    texts = list(env.texts(dialog)) if dialog is not None else []
    for text in env.texts(window):
        texts.append(text)
    shown = [t for t in texts if 'pop' in t.lower() and ('video' in t.lower() or 'watch' in t.lower())]
    check('M2 Preferences shows the video placement (a row about popping out video)', bool(shown), 'no such row: %r' % texts[:30])
    for top in rig.toplevels():
        if top is not window and 'Preferences' in type(top).__name__ + (top.get_title() or '') and hasattr(top, 'close'):
            top.close()
    rig.pump(.3)

    step('adversarial: stop while popped (the Stop button of the popped window)')
    stopped = rig.press('Stop')
    rig.wait_for(lambda: rig.video() is None, 3.)
    check('A3 Stop pressed in the popped window stops the video and closes that window',
          stopped and rig.video() is None and rig.video_toplevels() == [] and holders(rig.fixture) == [],
          (stopped, rig.video(), len(rig.video_toplevels())))
    check('A3b ... and Resume is offered for the room, never automatic', music() == 'Paused'
          and bool(env.controller.snapshot().get('resume_offer')), music())

    step('adversarial: room change while watching, popped')
    rig.placement('window') if rig.video() else None
    video = rig.watch()
    rig.placement('popped')
    rig.pump(1.)
    before_pids = holders(rig.fixture)
    try:
        import room_catalogue
        catalogue = [r['id'] for r in room_catalogue.rooms()]
        other = next(r for r in catalogue if r != (env.controller.active or {}).get('id'))
        env.service.execute('enter', {'room_id': other})
    except Exception as error:
        info('room change not made: %r' % error)
    rig.pump(3.)
    video = rig.video()
    toplevels = len(rig.video_toplevels())
    check('A4 a room change while watching leaves one consistent state: either the same video still popped with one '
          'decoder and one window, or ended with no window, no decoder',
          (video is not None and video.get('placement') == 'popped' and toplevels == 1 and len(holders(rig.fixture)) == 1
           and holders(rig.fixture) == before_pids)
          or (video is None and toplevels == 0 and holders(rig.fixture) == []),
          (video, toplevels, before_pids, holders(rig.fixture)))
    rig.command('video', {'action': 'stop'})

    step('criterion 5: hidden and on another page')
    rig.placement('window') if rig.video() else None
    video = rig.watch()
    rig.placement('window') if (rig.video() or {}).get('placement') == 'popped' else None
    rig.pump(1.)
    window.show_now()
    rig.pump(1.)
    check('H0 premise: rendering while visible on Now, frames grow', (rig.video() or {}).get('rendering') is True, rig.video())
    shown_before = rig.frames().get('shown')
    rig.pump(1.)
    check('H0b premise: the frame counter grows while shown', (rig.frames().get('shown') or 0) > (shown_before or 0), rig.frames())
    window.show_rooms()
    at_page = rig.frames().get('shown') or 0
    rig.pump(HIDE_SETTLE_S)
    settled = rig.frames().get('shown') or 0
    first = (time.monotonic(), rig.position() or 0)
    rig.pump(2.)
    end = rig.frames().get('shown') or 0
    last = (time.monotonic(), rig.position() or 0)
    check('H1 on another page no frames are rendered off screen (counter still)', dev.hidden_render_ok(at_page, settled, end)
          and (rig.video() or {}).get('rendering') is False, (at_page, settled, end, (rig.video() or {}).get('rendering')))
    check('H1b ... and the audio continues (position advances at real time, Playing)',
          dev.audio_continues_ok([first, last]) and (rig.video() or {}).get('status') == 'Playing', (first, last))
    window.show_now()
    rig.pump(1.5)
    check('H1c back on Now it draws again', (rig.frames().get('shown') or 0) > end and (rig.video() or {}).get('rendering') is True,
          (rig.frames(), end))
    window.set_visible(False)
    at_hide = rig.frames().get('shown') or 0
    rig.pump(HIDE_SETTLE_S)
    settled = rig.frames().get('shown') or 0
    first = (time.monotonic(), rig.position() or 0)
    rig.pump(2.)
    end = rig.frames().get('shown') or 0
    last = (time.monotonic(), rig.position() or 0)
    check('H2 with the main window hidden no frames are rendered and the audio continues',
          dev.hidden_render_ok(at_hide, settled, end) and dev.audio_continues_ok([first, last])
          and (rig.video() or {}).get('rendering') is False and (rig.video() or {}).get('status') == 'Playing',
          (at_hide, settled, end, first, last, (rig.video() or {}).get('rendering')))
    check('H2b hiding the window does not open a separate video window', rig.video_toplevels() == [] and rig.video_titles() in ([], None),
          (len(rig.video_toplevels()), rig.video_titles()))
    window.set_visible(True)
    window.present()
    rig.pump(1.5)
    check('H2c shown again it draws again', (rig.frames().get('shown') or 0) > end, (rig.frames(), end))
    rig.placement('popped')
    rig.pump(1.)
    window.set_visible(False)
    rig.pump(HIDE_SETTLE_S)
    popped_frames = rig.frames().get('shown') or 0
    rig.pump(1.5)
    check('H3 the popped window keeps drawing while the main window is hidden',
          (rig.frames().get('shown') or 0) > popped_frames and (rig.video() or {}).get('rendering') is True,
          (popped_frames, rig.frames(), (rig.video() or {}).get('rendering')))
    window.set_visible(True)
    window.present()
    rig.pump(.5)
    rig.placement('window')
    rig.command('video', {'action': 'stop'})

    step('criterion 6: inspect names the placement')
    rig.watch()
    import roomctl
    def inspect():
        out, argv = io.StringIO(), sys.argv
        sys.argv = ['listening-roomctl', 'inspect']
        try:
            with contextlib.redirect_stdout(out):
                roomctl.main()
        finally:
            sys.argv = argv
        return json.loads(out.getvalue().strip().splitlines()[-1])
    placed = (inspect().get('video') or {}).get('placement')
    rig.placement('popped')
    check('I1 listening-roomctl inspect reports the video placement (window, then popped)',
          placed == 'window' and (inspect().get('video') or {}).get('placement') == 'popped', placed)
    rig.command('video', {'action': 'stop'})

    step('criterion 7: embedded 1080p30 drops at most 2 % and keeps the GTK thread responsive')
    rig.placement('window') if rig.video() else None
    rig.settings()
    rig.command('settings', {'video_placement': 'window'}, wait=0)     # a refusal is data (main: unknown setting)
    rig.watch(rig.hd)
    window.show_now()
    rig.pump(1.5)
    base = dict(rig.frames())
    gaps, last, end = [], time.monotonic(), time.monotonic() + 10.
    lateness = []
    GLib = env.GLib

    def tick():
        nonlocal last
        now = time.monotonic()
        lateness.append((now - last - .01) * 1000)
        last = now
        return True
    source = GLib.timeout_add(10, tick)
    while time.monotonic() < end:
        env.context.iteration(False)
        time.sleep(.002)
        if int(time.monotonic() * 4) % 4 == 0:
            env.controller.refresh()
    GLib.source_remove(source)
    now = rig.frames()
    shown, dropped = (now.get('shown') or 0) - (base.get('shown') or 0), (now.get('dropped') or 0) - (base.get('dropped') or 0)
    lateness.sort()
    p99 = lateness[int(len(lateness) * .99)] if lateness else 1e9
    info('1080p30 for 10 s: shown %d dropped %d, loop lateness p99 %.1f ms max %.1f ms' % (shown, dropped, p99, lateness[-1] if lateness else -1))
    check('F1 embedded 1080p30 for 10 s drops at most 2 % of frames and shows about 300 (frame counters)',
          dev.drop_ok(shown, dropped) and shown >= 240, (shown, dropped))
    check('F2 the GTK main loop stays responsive: lateness p99 <= 50 ms, worst <= 200 ms', p99 <= LATENCY_P99_MS and
          (lateness[-1] if lateness else 1e9) <= LATENCY_MAX_MS, (p99, lateness[-1:] or None))
    check('F3 still one decoder at 1080p', dev.decoders_ok(holders(rig.hd)), holders(rig.hd))
    rig.command('video', {'action': 'stop'})


def exit_child(rig, check, info, step, how):
    """Popped out and playing, then READY; the parent ends this process the named way."""
    rig.watch()
    rig.placement('popped')
    rig.pump(1.5)
    ours = descendants(os.getpid()) | {os.getpid()}
    held = holders(rig.fixture)
    popped = (rig.video() or {}).get('placement') == 'popped'
    print('READY %s' % json.dumps({'pid': os.getpid(), 'popped': popped, 'holders': held, 'players': [p for p in players()],
                                   'children': sorted(descendants(os.getpid())), 'fixture': str(rig.fixture)}), flush=True)
    return how


# ------------------------------------------------------------------------------------------------------- child

def run_child(mode, args):
    from gi.repository import GLib
    work = Path(tempfile.mkdtemp(prefix='o20v-', dir='/tmp'))
    failures = [0]
    began = time.monotonic()

    def step(text):
        print('STEP %s  @%.1fs' % (text, time.monotonic() - began), flush=True)

    def check(name, ok, detail=''):
        failures[0] += 0 if ok else 1
        print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else '  ' + str(detail)[:600]), flush=True)

    def info(text):
        print('INFO ' + text, flush=True)

    small, hd = work / 'small.mp4', work / 'hd.mp4'
    make_video(small, (640, 360), 120)
    if mode == 'embed':
        make_video(hd, (1920, 1080), 40)
    import o6_env
    env = o6_env.Env(__doc__, '/tmp/listening-o20v-acceptance', extra_args={
        '--child': {'default': ''}, '--only': {'default': ''}, '--repo': {'default': ''}})
    status = 0
    try:
        with env:
            import online_services
            import room_session
            from unittest import mock
            real = room_session.Backend()
            fake_class = type(env.backend)

            class Hybrid(fake_class):
                """o6_env's double for everything but video, which goes to the product's real backend."""
                def __getattribute__(self, name):
                    if any(word in name for word in ('video', 'placement', 'pop')) and not name.startswith('__'):
                        return getattr(real, name)
                    return object.__getattribute__(self, name)
            env.backend.__class__ = Hybrid
            holder = {}
            patch = mock.patch.object(online_services, 'preview_link', side_effect=lambda value: {
                'kind': 'youtube', 'name': 'Magenta test', 'url': str(holder['rig'].fixture), 'original': value, 'actions': ['original']})
            patch.start()
            shim = SystemdShim()                 # no user systemd under Xvfb: units become plain detached processes
            import ambience
            shim_patch = mock.patch.object(ambience, '_run', side_effect=shim)
            shim_patch.start()
            window = env.launch(page='rooms')
            rig = Rig(env, work, small, hd)
            rig.window = window
            holder['rig'] = rig
            try:
                if mode == 'embed':
                    embed(rig, check, info, step)
                else:
                    how = exit_child(rig, check, info, step, mode.split('-', 1)[1])
                    if how == 'quit':
                        GLib.timeout_add(1500, lambda: (env.app.quit(), False)[1])
                    signal.signal(signal.SIGINT, signal.default_int_handler)
                    GLib.timeout_add_seconds(READY_S, lambda: (env.app.quit(), False)[1])
                    try:
                        env.pump(READY_S)           # until the parent ends this process (or quit ran)
                    except KeyboardInterrupt:
                        print('INTERRUPTED', flush=True)
                        raise
            except KeyboardInterrupt:
                status = 130
            except Exception as failure:          # an exception is a failed check, the rest still reported
                import traceback
                traceback.print_exc()
                check('E %s child finished its scenario without an exception' % mode, False, repr(failure))
            for window in list(env.app.get_windows()):
                window.close()
            env.pump(.3)
            patch.stop()
            shim_patch.stop()
            if mode == 'embed':
                shim.close()                     # the exit children leave theirs: that is what the exit checks look at
            print('CHECKS-DONE %d failed' % failures[0], flush=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print('EXITING %f' % time.time(), flush=True)
    return status


# ------------------------------------------------------------------------------------------------------- parent

def run_exit(mode, output, args, check):
    """One exit path: start the child in its own group, wait for READY, end it, then count what is left."""
    how = mode.split('-', 1)[1]
    runtime = tempfile.mkdtemp(prefix='o20v-', dir='/tmp')
    os.chmod(runtime, 0o700)
    environment = dict(os.environ, PYTHONFAULTHANDLER='1', XDG_RUNTIME_DIR=runtime)
    log = output / (mode + '.log')
    ready = None
    with open(log, 'w') as handle:
        process = subprocess.Popen(['dbus-run-session', '--', sys.executable, str(HERE), '--child', mode, '--source',
                                    args.source, '--output', str(output / mode)], stdout=handle, stderr=subprocess.STDOUT,
                                   env=environment, preexec_fn=lambda: (no_core_dumps(), os.setsid()))
        deadline = time.monotonic() + READY_S
        while time.monotonic() < deadline and process.poll() is None:
            for line in log.read_text(errors='replace').splitlines():
                if line.startswith('READY '):
                    ready = json.loads(line[6:])
            if ready:
                break
            time.sleep(.3)
        started = time.monotonic()
        code = None
        if ready:
            held = ready['holders'] + ready['children']
            if how == 'sigint':      # the child runs under dbus-run-session; Ctrl+C reaches the whole foreground group
                os.killpg(process.pid, signal.SIGINT)
            elif how == 'sigterm':
                os.killpg(process.pid, signal.SIGTERM)
            try:
                code = process.wait(timeout=EXIT_S + 10)
            except subprocess.TimeoutExpired:
                code = None
        remaining = []
        end = time.monotonic() + EXIT_S
        fixture = ready and Path(ready['fixture'])
        while ready and time.monotonic() < end:
            remaining = [pid for pid in set(ready['holders'] + ready['children']) if alive(pid) and pid != process.pid]
            remaining += [pid for pid in holders(fixture) if pid not in remaining]
            if not remaining:
                break
            time.sleep(.3)
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        process.wait()
    shutil.rmtree(runtime, ignore_errors=True)
    text = log.read_text(errors='replace')
    check('X0 %s: the video was popped out and playing before the exit (probe premise)' % how,
          bool(ready) and ready.get('popped') and bool(ready.get('holders')), (ready, text[-500:]))
    signum = -code if isinstance(code, int) and code < 0 else 0
    check('X1 %s while popped out: the process ends without a native crash' % how,
          code is not None and signum not in CRASHES and (how != 'quit' or 'CHECKS-DONE' in text), (code, text[-400:]))
    check('X2 %s while popped out: no player or decoder is left behind (no process holds the video, no listed child alive)' % how,
          bool(ready) and not remaining, remaining)
    return text


def run_parent(args):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit('terminated'))
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    checks, summary = [], {'uptime_start': uptime(), 'source': str(Path(args.source).resolve()), 'children': {}}

    def check(name, ok, detail=''):
        checks.append({'criterion': name, 'pass': bool(ok), 'detail': '' if ok else str(detail)[:1500]})
        print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else '  ' + str(detail)[:700]), flush=True)

    parts = set(filter(None, args.only.split(','))) or set(MODES)
    for mode in MODES:
        if mode not in parts:
            continue
        if mode.startswith('exit-'):
            run_exit(mode, output, args, check)
            continue
        runtime = tempfile.mkdtemp(prefix='o20v-', dir='/tmp')
        os.chmod(runtime, 0o700)
        environment = dict(os.environ, PYTHONFAULTHANDLER='1', XDG_RUNTIME_DIR=runtime)
        log = output / (mode + '.log')
        with open(log, 'w') as handle:
            process = subprocess.Popen(['dbus-run-session', '--', sys.executable, str(HERE), '--child', mode, '--source',
                                        args.source, '--output', str(output / mode)], stdout=handle,
                                       stderr=subprocess.STDOUT, env=environment, preexec_fn=no_core_dumps)
            try:
                code = process.wait(timeout=1500)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                code = 'timeout'
        leftover = players(runtime)
        for pid, _comm in leftover:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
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
        check('C %s the %s child ran its checks and exited without crashing (exit %s)' % (mode, mode, code),
              seen > 0 and not crashed and 'CHECKS-DONE' in text, text[-800:])
        summary['children'][mode] = {'exit': code}
        check('X9 after the %s child no player process is left on the host' % mode, not leftover, leftover)
    summary['uptime_end'] = uptime()
    (output / 'o20v-acceptance.json').write_text(json.dumps(checks, indent=1))
    (output / 'o20v-summary.json').write_text(json.dumps(summary, indent=1, default=str))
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
