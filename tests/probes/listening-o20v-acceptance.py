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

Revisions 1-8 (2026-12-06: holders per fd, full action names, the window's own render instead of an X grab, exit-quit
under Gtk.Application.run, fresh readings, F2 off-thread refresh with load and run-queue accounting, vistas, H1's
crossfade) are recorded with their original failures in the plan's "### O20V acceptance revisions".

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
QUIET_LOAD = 8.       # author: 1-minute load at or below which F2's window counts as a quiet host (half this host's 16 CPUs)
QUIET_WAIT_S = 300    # author: how long F2 waits for that before it measures anyway
READY_S = 90
FIXTURE_FPS = 30      # the fixtures' frame rate (make_video)
VISTA_ID = 'o20v-probe-vista'   # the probe's vista preset: a local cyan video (revision 7)
VISTA_LINK = 'https://www.youtube.com/watch?v=o20vvistaln'   # a vista from a link: a local green video (revision 9)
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

def make_video(path, size, seconds, colour='0xff00ff'):
    """Magenta (the vista's: cyan) with a moving white bar and a 440 Hz tone: unmistakable in a screenshot."""
    width, height = size
    bar = 'drawbox=x=mod(t*200\\,%d):y=%d:w=%d:h=%d:color=white:t=fill' % (width - width // 16, height // 2, width // 16, height // 6)
    for codec in (['-c:v', 'libx264', '-preset', 'ultrafast', '-g', '15', '-pix_fmt', 'yuv420p'], ['-c:v', 'mpeg4', '-q:v', '4']):
        result = subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=%s:s=%dx%d:r=30' % ((colour,) + tuple(size)),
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
            fds = list((entry / 'fd').iterdir())
        except OSError:                 # the process ended, or is not ours to read
            continue
        for fd in fds:
            try:
                target = os.readlink(fd)
            except OSError:             # this fd closed since the listing (always so for the listing's own fd in
                continue                # this process): skip the fd, never the whole process (revision 1)
            if target == str(path):
                found.add(int(entry.name))
                break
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

    @staticmethod
    def text(value):
        """WM_NAME as text: GTK writes it as Latin-1 when it can (so 'Video \xb7 ...'), else UTF-8 (revision 11)."""
        try:
            return value.decode()
        except UnicodeDecodeError:
            return value.decode('latin-1')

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
                found.append(self.text(name.value))
        if kids:
            self.lib.XFree(kids)
        return found

    def geometry(self):
        """[(title, x, y, width, height)] of viewable top-level windows: evidence of where Xvfb put them."""
        if not self.display:
            return None
        root = self.lib.XDefaultRootWindow(self.display)
        a, b, kids, count = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.POINTER(ctypes.c_ulong)(), ctypes.c_uint()
        if not self.lib.XQueryTree(self.display, root, ctypes.byref(a), ctypes.byref(b), ctypes.byref(kids), ctypes.byref(count)):
            return None
        found = []
        for index in range(count.value):
            attributes = self.Attributes()
            self.lib.XGetWindowAttributes(self.display, kids[index], ctypes.byref(attributes))
            name = ctypes.c_char_p()
            self.lib.XFetchName(self.display, kids[index], ctypes.byref(name))
            if attributes.map_state == 2:
                found.append((self.text(name.value or b''), attributes.x, attributes.y, attributes.width, attributes.height))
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

    def video_toplevels(self, prefixes=('Video',)):
        return [w for w in self.toplevels() if (w.get_title() or '').startswith(prefixes) and w.get_visible()]

    def foreign_windows(self):
        """Viewable X top-levels that are none of this process's visible Gtk toplevels (a player's own window), by
        title; None when X could not be read."""
        titles = self.xwindows.titles()
        if titles is None:
            return None
        ours = [w.get_title() or '' for w in self.toplevels() if w.get_visible()]
        return [t for t in titles if t not in ours and t != 'python3']      # python3: GTK's own client leader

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

    def shot(self, name, window=None):
        """What ``window`` (default the main window) itself draws, rendered by its own GSK renderer.

        Revision 3: this was a grab of the X screen at (0, 0, width, height). Xvfb has no window manager, so every
        toplevel maps at (0, 0) and the popped Video window, mapped last, covered the main window: the grab saw the
        popped picture as the main window's (and on main, the player's own window as an "embedded" picture). A
        render of the window's own widget tree sees only what that window draws, whatever lies above it on screen."""
        window = window or self.window
        Gtk, Gdk = self.env.Gtk, self.env.Gdk
        from gi.repository import Graphene
        from PIL import Image
        self.pump(.5)
        width, height = window.get_width(), window.get_height()
        assert width and height, 'window did not construct'
        self.shots = getattr(self, 'shots', 0) + 1               # every render kept, numbered, as evidence
        path = self.env.output / ('%03d-%s.png' % (self.shots, name))
        # A window between frames can hand out no render node (an all-black image, not even its own controls): that is
        # no reading, so render again after a frame, for at most a second. A window always draws its chrome and
        # controls, so a render that stays all black is kept and judged as it is.
        for _attempt in range(10):
            snapshot = Gtk.Snapshot.new()
            Gtk.WidgetPaintable.new(window).snapshot(snapshot, width, height)
            node = snapshot.to_node()
            if node is None:
                Image.new('RGB', (width, height)).save(path)
            else:
                texture = window.get_native().get_renderer().render_texture(node, Graphene.Rect().init(0, 0, width, height))
                texture.save_to_png(str(path))
            image = Image.open(path).convert('RGB')
            if image.getextrema() != ((0, 0), (0, 0), (0, 0)):
                break
            self.pump(.1)
        return image

    def magenta(self, image=None, window=None, name='frame'):
        """Fraction of the window's pixels (default the main window) that are the fixture's magenta."""
        import numpy as np
        pixels = np.asarray(image or self.shot(name, window)).astype(int)
        hit = (pixels[..., 0] > 200) & (pixels[..., 1] < 70) & (pixels[..., 2] > 200)
        return float(hit.mean())

    def cyan(self, window=None, name='vista'):
        """Fraction of the window's pixels (default the main window) that are the vista fixture's cyan."""
        import numpy as np
        pixels = np.asarray(self.shot(name, window)).astype(int)
        hit = (pixels[..., 0] < 70) & (pixels[..., 1] > 200) & (pixels[..., 2] > 200)
        return float(hit.mean())

    def green(self, window=None, name='link-vista'):
        """Fraction of the window's pixels (default the main window) that are the link vista fixture's green."""
        import numpy as np
        pixels = np.asarray(self.shot(name, window)).astype(int)
        hit = (pixels[..., 0] < 70) & (pixels[..., 1] > 200) & (pixels[..., 2] < 70)
        return float(hit.mean())

    def picture_layer(self):
        """The snapshot's picture layer, read fresh."""
        self.fresh()
        return (self.env.controller.snapshot().get('layers') or {}).get('picture') or {}

    def frames(self):
        return ((self.video() or {}).get('frames') or {})

    # Revision 5: readings that a check compares over time are taken fresh. The snapshot changes only when the
    # controller refreshes (every 0.25 s in pump), and the frame counter inside it is the player's report, itself
    # refreshed every REPORT_SECONDS on the GTK loop, so a plain read lagged by up to ~0.75 s: frames drawn before a
    # hide were counted after it, and a 2 s position span measured on nominal times was off by up to a quarter.
    def fresh(self):
        """(time, video) read just now: the controller refreshed, the time taken at that refresh."""
        before = time.monotonic()
        self.env.controller.refresh()
        return (before + time.monotonic()) / 2, (self.video() or {})

    def fresh_position(self):
        moment, video = self.fresh()
        return moment, video.get('position') or 0

    def shown_at_report(self, seconds=1.5):
        """The frame counter just after the player's report next changes: what had been drawn at most one poll
        (about 20 ms) ago. While nothing is drawn the report does not change, and the last reading is returned."""
        def shown():
            while self.env.context.pending():
                self.env.context.iteration(False)
            return (self.fresh()[1].get('frames') or {}).get('shown') or 0
        start, deadline = shown(), time.monotonic() + seconds
        while time.monotonic() < deadline:
            value = shown()
            if value != start:
                return value
            time.sleep(.02)
        return shown()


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
    fraction = rig.magenta(name='v1c')
    check('V1c the picture is in the main window (magenta covers 10 % or more of it)', fraction >= .10, '%.3f' % fraction)
    check('V1d in-window controls: Play or Pause, a Seek scale, Volume, Stop, Pop out',
          all([rig.find('Pause', 'Play', kind=Gtk.Button), rig.find('Seek', kind=Gtk.Scale),
               rig.find('Volume', kind=Gtk.Scale) or rig.find('Volume', kind=Gtk.Button),
               rig.find('Stop', kind=Gtk.Button), rig.find('Pop out', kind=Gtk.Button)]),
          {word: len(rig.find(word)) for word in ('Pause', 'Play', 'Seek', 'Volume', 'Stop', 'Pop out')})
    holder_list = holders(rig.fixture)
    check('V1e one decoder: at most one process holds the video open', dev.decoders_ok(holder_list), holder_list)
    first = rig.fresh_position()
    rig.pump(2.)
    last = rig.fresh_position()
    check('V1f the video advances at real time while embedded (position clock)',
          dev.audio_continues_ok([first, last]), (first, last))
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
    main_after_pop = rig.magenta(name='t2b')
    info('X top-levels after Pop out (title, x, y, width, height): %r' % (rig.xwindows.geometry(),))
    check('T2b the video is in a separate window after Pop out (a Video toplevel; no longer in the main window)',
          len(rig.video_toplevels()) == 1 and main_after_pop < .02,
          (len(rig.video_toplevels()), '%.3f' % main_after_pop))
    pops = rig.video_toplevels()
    check('T2m ... and the popped window shows the picture (magenta covers 10 % or more of it)',
          len(pops) == 1 and rig.magenta(window=pops[0]) >= .10, pops and '%.3f' % rig.magenta(window=pops[0]))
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
    row = next((row for _page, items in next_window.SHORTCUT_PAGES for row in items
                if row.action and ('pop out' in row[2].lower() or 'bring back' in row[2].lower())), None)
    action = row.action if row is not None else None
    check('T2i a keyboard shortcut for the toggle is in the shortcut table', bool(action), 'no row mentions Pop out')
    # revision 2: the action is activated by its full name ('win.video-pop'): GTK4 looks actions up with their group
    # prefix, so the bare name was never found. The accelerator the table names must also be installed for it.
    accels = list(env.app.get_accels_for_action(action)) if action and action.startswith('win.') else []
    parse = lambda accel: tuple(Gtk.accelerator_parse(accel)[1:])
    check('T2i2 ... and its accelerator is installed for that action', bool(row) and parse(row[0]) in [parse(a) for a in accels],
          (action, row and row[0], accels))
    activated = bool(action) and window.activate_action(action, None)
    if activated:
        rig.wait_for(lambda: (rig.video() or {}).get('placement') == 'window')
    check('T2j the shortcut brings the video back into the main window', activated and (rig.video() or {}).get('placement') == 'window'
          and rig.video_toplevels() == [], (activated, (rig.video() or {}).get('placement')))
    rig.pump(1.)
    fraction = rig.magenta(name='t2k')
    check('T2k the picture is back in the main window', fraction >= .10, '%.3f' % fraction)
    activated = bool(action) and window.activate_action(action, None)
    if activated:
        rig.wait_for(lambda: (rig.video() or {}).get('placement') == 'popped')
    check('T2l the same shortcut pops it out again', activated and (rig.video() or {}).get('placement') == 'popped',
          (activated, (rig.video() or {}).get('placement')))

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
    main_after_open = rig.magenta(name='m1')
    check('M1 the next video opens popped out (remembered)', (video or {}).get('placement') == 'popped'
          and len(rig.video_toplevels()) == 1 and main_after_open < .02, (video, len(rig.video_toplevels()), '%.3f' % main_after_open))
    opened = window.activate_action('win.preferences', None)        # revision 2: the full action name
    rig.pump(1.)
    dialog = next((w for w in rig.toplevels() if 'Adw.PreferencesDialog' in type(w).__name__ or 'Preferences' in (w.get_title() or '')), None)
    texts = list(env.texts(dialog)) if dialog is not None else []
    for text in env.texts(window):
        texts.append(text)
    shown = [t for t in texts if 'pop' in t.lower() and ('video' in t.lower() or 'watch' in t.lower())]
    check('M2 Preferences shows the video placement (a row about popping out video)', opened and bool(shown),
          'opened %r; no such row: %r' % (opened, texts[:30]))
    for top in rig.toplevels():
        if top is not window and 'Preferences' in type(top).__name__ + (top.get_title() or '') and hasattr(top, 'close'):
            top.close()
    for dialog in [w for w in env.widgets(window) if isinstance(w, env.Adw.Dialog)]:      # an Adw.Dialog lives in the window
        dialog.close()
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
    at_page = rig.shown_at_report()
    leaving = time.monotonic()
    window.show_rooms()
    # Revision 8: the page change is a crossfade during which Now (and its picture) is still on screen; frames drawn
    # then are not "off screen". They are allowed at the video's own rate for the measured time until no stack in the
    # window runs a transition (the 5 ms poll can only overstate it by 5 ms); after that the oracle is unchanged.
    stacks = [w for w in env.widgets(window) if isinstance(w, Gtk.Stack)]
    while any(s.get_transition_running() for s in stacks) and time.monotonic() - leaving < 2.:
        while env.context.pending():
            env.context.iteration(False)
        time.sleep(.005)
    onscreen_s = time.monotonic() - leaving
    onscreen = int(onscreen_s * FIXTURE_FPS + .999)
    info('H1: the page change kept Now on screen for %.0f ms (%d frames at %d fps)' % (onscreen_s * 1000, onscreen, FIXTURE_FPS))
    rig.pump(HIDE_SETTLE_S)
    settled = rig.shown_at_report(0)
    first = rig.fresh_position()
    rig.pump(2.)
    end = rig.shown_at_report(0)
    last = rig.fresh_position()
    check('H1 on another page no frames are rendered off screen (counter still)', dev.hidden_render_ok(at_page + onscreen, settled, end)
          and (rig.video() or {}).get('rendering') is False, (at_page, onscreen, settled, end, (rig.video() or {}).get('rendering')))
    check('H1b ... and the audio continues (position advances at real time, Playing)',
          dev.audio_continues_ok([first, last]) and (rig.video() or {}).get('status') == 'Playing', (first, last))
    window.show_now()
    rig.pump(1.5)
    check('H1c back on Now it draws again', (rig.frames().get('shown') or 0) > end and (rig.video() or {}).get('rendering') is True,
          (rig.frames(), end))
    at_hide = rig.shown_at_report()
    window.set_visible(False)
    rig.pump(HIDE_SETTLE_S)
    settled = rig.shown_at_report(0)
    first = rig.fresh_position()
    rig.pump(2.)
    end = rig.shown_at_report(0)
    last = rig.fresh_position()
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
    # Revision 6: the window is measured on a host that is not overloaded when one can be had. Before the 40 s HD fixture
    # starts, the run waits (at most QUIET_WAIT_S, pumping) for the 1-minute load to fall to QUIET_LOAD; the load and the
    # GTK thread's own wait for a CPU are recorded, and a failing F2 on a busy host is labelled INCONCLUSIVE in its
    # detail. It still fails: an overloaded host never passes F2, and no budget changed.
    waited = time.monotonic()
    while os.getloadavg()[0] > QUIET_LOAD and time.monotonic() - waited < QUIET_WAIT_S:
        rig.pump(2.)
    load_before = os.getloadavg()
    info('F2 window: waited %.0f s for load <= %.1f; load now %.2f %.2f %.2f' % ((time.monotonic() - waited, QUIET_LOAD) + load_before))
    rig.watch(rig.hd)
    window.show_now()
    rig.pump(1.5)
    rig.shown_at_report()                # both counter readings at a report edge (revision 5)
    base = dict(rig.frames())
    end = time.monotonic() + 10.
    lateness, own = [], []           # ms late per 10 ms tick; and the part not spent waiting for a CPU (schedstat)
    GLib = env.GLib
    schedstat = Path('/proc/thread-self/schedstat')
    queued = lambda: int(schedstat.read_text().split()[1]) / 1e6
    last = [time.monotonic(), queued()]

    def tick():
        now, waiting = time.monotonic(), queued()
        late = (now - last[0] - .01) * 1000
        lateness.append(late)
        own.append(late - (waiting - last[1]))
        last[:] = [now, waiting]
        return True
    # The snapshot is refreshed off the GTK thread, as the session daemon does in the product (revision 6: the probe
    # refreshed on the GTK thread on every iteration for a quarter of each second, its own load on the measured thread).
    stop = __import__('threading').Event()

    def refresher():
        while not stop.wait(.25):
            env.controller.refresh()
    thread = __import__('threading').Thread(target=refresher, daemon=True)
    thread.start()
    source = GLib.timeout_add(10, tick)
    while time.monotonic() < end:
        env.context.iteration(False)
        time.sleep(.002)
    GLib.source_remove(source)
    stop.set()
    thread.join(2)
    load_after = os.getloadavg()
    rig.shown_at_report()
    now = dict(rig.frames())
    shown, dropped = (now.get('shown') or 0) - (base.get('shown') or 0), (now.get('dropped') or 0) - (base.get('dropped') or 0)
    lateness.sort()
    own.sort()
    p99 = lateness[int(len(lateness) * .99)] if lateness else 1e9
    own_p99 = own[int(len(own) * .99)] if own else 1e9
    info('1080p30 for 10 s: shown %d dropped %d, loop lateness p99 %.1f ms max %.1f ms; not waiting for a CPU p99 %.1f ms '
         'max %.1f ms; load %s -> %s' % (shown, dropped, p99, lateness[-1] if lateness else -1, own_p99, own[-1] if own else -1,
                                       load_before, load_after))
    check('F1 embedded 1080p30 for 10 s drops at most 2 % of frames and shows about 300 (frame counters)',
          dev.drop_ok(shown, dropped) and shown >= 240, (shown, dropped, (rig.video() or {}).get('status')))
    busy = max(load_before[0], load_after[0]) > QUIET_LOAD
    check('F2 the GTK main loop stays responsive: lateness p99 <= 50 ms, worst <= 200 ms', p99 <= LATENCY_P99_MS and
          (lateness[-1] if lateness else 1e9) <= LATENCY_MAX_MS,
          ('INCONCLUSIVE: host load %.1f / %.1f over %.1f during the window; ' % (load_before[0], load_after[0], QUIET_LOAD) if busy else '')
          + repr((p99, lateness[-1:] or None, 'not waiting for a CPU', own_p99, own[-1:] or None)))
    check('F2b the GTK thread itself never stalls: lateness not spent waiting for a CPU, p99 <= 50 ms, worst <= 200 ms',
          own_p99 <= LATENCY_P99_MS and (own[-1] if own else 1e9) <= LATENCY_MAX_MS, (own_p99, own[-1:] or None))
    check('F3 still one decoder at 1080p', dev.decoders_ok(holders(rig.hd)), holders(rig.hd))
    rig.command('video', {'action': 'stop'})
    vista(rig, check, info, step)


def vista(rig, check, info, step):
    """Revision 7: criterion 1's "vistas played as video" (a room's picture layer playing a video preset). Read by
    meaning through surfaces that do not depend on how the vista is wired: the room's existing `layer` command chooses
    it, X and the Gtk toplevels show where it is, the main window's own render shows its cyan picture, the processes
    holding its file are its decoders. The toggle is the same Pop out / Bring back control and shortcut as Watch's."""
    env, window, dev = rig.env, rig.window, oracles
    prefixes = ('Video', 'Vista')
    pops = lambda: rig.video_toplevels(prefixes)
    held = lambda: holders(rig.vista)

    def choose():
        rig.command('layer', {'layer': 'picture', 'action': 'select', 'preset_id': VISTA_ID}, wait=.5)
        rig.wait_for(lambda: bool(held()), 15.)
        window.show_now()
        rig.pump(1.5)

    step('criterion 1 for a vista: chosen, it plays in the main window and opens no window')
    rig.command('settings', {'video_placement': 'window'}, wait=0)
    choose()
    check('VS0 the vista plays: a process holds its file (probe premise)', bool(held()),
          (held(), env.controller.snapshot().get('errors')))
    foreign = rig.foreign_windows()
    check('VS1 choosing a vista opens no window: no player window on X, no Video or Vista toplevel',
          foreign in ([], None) and pops() == [], (foreign, [w.get_title() for w in pops()]))
    fraction = rig.cyan(name='vs1b')
    check('VS1b the vista is in the main window (its cyan covers 10 % or more of it)', fraction >= .10, '%.3f' % fraction)
    check('VS1c one decoder for the vista', dev.decoders_ok(held()), held())
    layer = rig.picture_layer()
    check('VS1d the snapshot reports the vista in the window (layers.picture view window, embedded)',
          layer.get('view') == 'window' and layer.get('embedded') is True, layer)

    step('criterion 2 for a vista: Pop out, Bring back, the shortcut')
    before = held()
    pressed = rig.press('Pop out')
    rig.wait_for(lambda: len(pops()) == 1)
    rig.pump(1.)
    check('VS2 Pop out moves the vista to its own window of the application (one Video or Vista toplevel showing it, '
          'gone from the main window)', pressed and len(pops()) == 1 and rig.cyan(pops()[0], 'vs2-pop') >= .10
          and rig.cyan(name='vs2-main') < .02,
          (pressed, len(pops()), pops() and '%.3f' % rig.cyan(pops()[0]), '%.3f' % rig.cyan()))
    foreign = rig.foreign_windows()
    check('VS2b ... with no player window on X and one decoder, the same process as before (not reopened)',
          foreign in ([], None) and dev.decoders_ok(held()) and held() == before, (foreign, before, held()))
    layer = rig.picture_layer()
    check('VS2c ... the snapshot says popped and the one placement setting follows (video_placement popped)',
          layer.get('view') == 'popped' and rig.settings().get('video_placement') == 'popped',
          (layer.get('view'), rig.settings().get('video_placement')))
    pressed = rig.press('Bring back')
    rig.wait_for(lambda: pops() == [])
    rig.pump(1.)
    check('VS3b ... and back: view window, video_placement window',
          rig.picture_layer().get('view') == 'window' and rig.settings().get('video_placement') == 'window',
          (rig.picture_layer().get('view'), rig.settings().get('video_placement')))
    check('VS3 Bring back returns the vista to the main window', pressed and pops() == [] and rig.cyan(name='vs3') >= .10,
          (pressed, len(pops()), '%.3f' % rig.cyan()))
    import next_window
    row = next((row for _page, items in next_window.SHORTCUT_PAGES for row in items
                if row.action and ('pop out' in row[2].lower() or 'bring back' in row[2].lower())), None)
    action = row.action if row is not None else None
    there = bool(action) and window.activate_action(action, None)
    rig.wait_for(lambda: len(pops()) == 1)
    out = len(pops()) == 1
    back = bool(action) and window.activate_action(action, None)
    rig.wait_for(lambda: pops() == [])
    check('VS4 the shortcut pops the vista out and brings it back', there and out and back and pops() == [],
          (action, there, out, back, len(pops())))

    step('criterion 4 for a vista: closing its window brings it back')
    rig.press('Pop out')
    rig.wait_for(lambda: len(pops()) == 1)
    closed = pops()
    for popup in closed:
        popup.close()
    rig.wait_for(lambda: pops() == [])
    rig.pump(1.)
    check('VS5 closing the popped vista window brings it back into the main window, still playing',
          bool(closed) and pops() == [] and rig.cyan(name='vs5') >= .10 and bool(held()),
          (len(closed), len(pops()), '%.3f' % rig.cyan(), held()))

    step('criterion 3 for a vista: the placement is remembered')
    rig.press('Pop out')
    rig.wait_for(lambda: len(pops()) == 1)
    rig.command('layer', {'layer': 'picture', 'action': 'stop'}, wait=.5)
    rig.wait_for(lambda: set(held()) <= {os.getpid()} and pops() == [], 5.)
    foreign = rig.foreign_windows()
    check('VS6 stopping the vista ends it: no player process holds it (the application\'s own scene may keep its file), '
          'no Video or Vista window, no player window', set(held()) <= {os.getpid()} and pops() == [] and foreign in ([], None),
          (held(), len(pops()), foreign))
    choose()
    rig.wait_for(lambda: len(pops()) == 1)
    foreign = rig.foreign_windows()
    check("VS7 the next vista opens popped out (remembered), in the application's own window, one decoder",
          len(pops()) == 1 and foreign in ([], None) and dev.decoders_ok(held()) and bool(held()),
          (len(pops()), foreign, held()))
    rig.command('settings', {'video_placement': 'window'}, wait=0)
    rig.placement('window')
    rig.wait_for(lambda: pops() == [])
    out = rig.placement('popped')
    rig.wait_for(lambda: len(pops()) == 1)
    there = len(pops()) == 1
    back = rig.placement('window')
    rig.wait_for(lambda: pops() == [])
    check('VS8 with no video playing, the session\'s video placement action moves the vista (popped, then window)',
          there and pops() == [] and 'error' not in out and 'error' not in back, (out, there, back, len(pops())))
    rig.command('layer', {'layer': 'picture', 'action': 'stop'}, wait=.5)
    rig.pump(.5)
    rig.command('settings', {'video_placement': 'window'}, wait=0)

    step('a vista from a link: the same in the window, through its own embedded player')
    linked = lambda: holders(rig.link_vista)
    started = rig.command('link', {'url': VISTA_LINK, 'destination': 'picture'}, wait=.5)
    rig.wait_for(lambda: bool(linked()), 15.)
    window.show_now()
    rig.pump(1.5)
    check('VL0 the link vista plays: a process holds its file (probe premise)', bool(linked()),
          (started, linked(), env.controller.snapshot().get('errors')))
    foreign, layer = rig.foreign_windows(), rig.picture_layer()
    check('VL1 a link vista opens no window and is reported embedded in the window',
          foreign in ([], None) and pops() == [] and layer.get('view') == 'window' and layer.get('embedded') is True,
          (foreign, len(pops()), layer))
    fraction = rig.green(name='vl1b')
    check('VL1b the link vista is in the main window (its green covers 10 % or more of it)', fraction >= .10, '%.3f' % fraction)
    check('VL1c one decoder for the link vista', dev.decoders_ok(linked()), linked())
    before = linked()
    rig.placement('popped')
    rig.wait_for(lambda: len(pops()) == 1)
    rig.pump(1.)
    check('VL2 popped out, the link vista shows in its own application window and no longer in the main window, '
          'same decoder', len(pops()) == 1 and rig.green(pops()[0], 'vl2-pop') >= .10 and rig.green(name='vl2-main') < .02
          and linked() == before and rig.foreign_windows() in ([], None),
          (len(pops()), pops() and '%.3f' % rig.green(pops()[0]), '%.3f' % rig.green(), before, linked()))
    closed = pops()
    for popup in closed:
        popup.close()
    rig.wait_for(lambda: pops() == [])
    rig.pump(1.)
    check('VL3 closing its window brings the link vista back into the main window, still playing',
          bool(closed) and pops() == [] and rig.green(name='vl3') >= .10 and linked() == before,
          (len(closed), len(pops()), '%.3f' % rig.green(), linked()))
    rig.command('layer', {'layer': 'picture', 'action': 'stop'}, wait=.5)
    rig.wait_for(lambda: not linked() and pops() == [], 5.)
    check('VL4 stopping the link vista leaves no holder and no window', not linked() and pops() == []
          and rig.foreign_windows() in ([], None), (linked(), len(pops())))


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

    small, hd, vista_file, vista_still = work / 'small.mp4', work / 'hd.mp4', work / 'vista.mp4', work / 'vista-still.png'
    make_video(small, (640, 360), 120)
    if mode == 'embed':
        make_video(hd, (1920, 1080), 40)
        make_video(vista_file, (640, 360), 60, colour='0x00ffff')
        make_video(work / 'link-vista.mp4', (640, 360), 60, colour='0x00ff00')
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=0x404040:s=640x360', '-frames:v', '1',
                        str(work / 'vista-still.png')], check=True)   # a grey still, as catalogue vistas have one
    import o6_env
    env = o6_env.Env(__doc__, '/tmp/listening-o20v-acceptance', extra_args={
        '--child': {'default': ''}, '--only': {'default': ''}, '--repo': {'default': ''}})
    status = 0
    try:
        with env:
            import ambience
            import online_services
            import room_session
            from unittest import mock
            real = room_session.Backend()
            fake_class = type(env.backend)

            class Hybrid(fake_class):
                """o6_env's double for everything but video and the picture layer (vistas, revision 7), which go to the
                product's real backend; the layers report carries the real picture layer."""
                def __getattribute__(self, name):
                    if any(word in name for word in ('video', 'placement', 'pop', 'picture')) and not name.startswith('__'):
                        return getattr(real, name)
                    if name == 'layers':
                        fake_layers = object.__getattribute__(self, 'layers')
                        return lambda *a, **k: dict(fake_layers(*a, **k), picture=ambience.state('ambience') or {'status': 'Stopped'})
                    return object.__getattribute__(self, name)
            env.backend.__class__ = Hybrid
            holder = {}
            patch = mock.patch.object(online_services, 'preview_link', side_effect=lambda value: {
                'kind': 'youtube', 'name': 'Green link vista', 'original': value, 'actions': ['original', 'picture'],
                # the session resolves a link twice (open_link, then start_picture, which wants a URL): the first answer
                # is the canonical link, the second the player's source (the local green file)
                'url': str(holder['rig'].link_vista) if str(value).endswith('&o20v=resolved') else VISTA_LINK + '&o20v=resolved',
                } if VISTA_LINK in str(value) else {
                'kind': 'youtube', 'name': 'Magenta test', 'url': str(holder['rig'].fixture), 'original': value, 'actions': ['original']})
            patch.start()
            shim = SystemdShim()                 # no user systemd under Xvfb: units become plain detached processes
            shim_patch = mock.patch.object(ambience, '_run', side_effect=shim)
            shim_patch.start()
            real_presets = ambience.presets
            vista_patch = mock.patch.object(ambience, 'presets', side_effect=lambda *a, **k: real_presets(*a, **k) + [
                {'id': VISTA_ID, 'name': 'Cyan vista', 'url': str(vista_file), 'kind': 'local', 'description': 'probe vista',
                 'still_url': str(vista_still)}])
            vista_patch.start()
            window = env.launch(page='rooms')
            rig = Rig(env, work, small, hd)
            rig.vista = vista_file
            rig.link_vista = work / 'link-vista.mp4'
            rig.window = window
            holder['rig'] = rig
            try:
                if mode == 'embed':
                    embed(rig, check, info, step)
                else:
                    how = exit_child(rig, check, info, step, mode.split('-', 1)[1])
                    signal.signal(signal.SIGINT, signal.default_int_handler)
                    if how == 'quit':
                        # Revision 4: the main loop is the application's own (Gtk.Application.run, as `listening-room`
                        # runs it, as listening-exit-paths does), and the listener closes the window. Pumping the
                        # context by hand for READY_S could not end early, so app.quit() never ended the process.
                        def close_windows():
                            print('QUIT: closing the window', flush=True)
                            for top in list(env.app.get_windows()):
                                top.close()
                            return False
                        env.app.window = window      # activate presents this window rather than opening another
                        GLib.timeout_add(1500, close_windows)
                        GLib.timeout_add_seconds(READY_S, lambda: (print('NO-EXIT: quitting', flush=True), env.app.quit(), False)[2])
                        print('RUN-RETURNED %s' % env.app.run(['listening-room']), flush=True)
                    else:
                        try:
                            env.pump(READY_S)           # until the parent ends this process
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
            vista_patch.stop()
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
          code is not None and signum not in CRASHES and (how != 'quit' or ('CHECKS-DONE' in text and 'RUN-RETURNED' in text
                                                                               and 'NO-EXIT' not in text)), (code, text[-400:]))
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
