"""O14L acceptance, criteria 1-9 in the real window: Living light and continuous room changes.

Written by the independent acceptance author from docs/plans/listening-room-living-light.md, not from the
implementation. Real GTK on a private Xvfb with its own D-Bus (this file re-executes itself there once), the o6_env
fixtures (fake providers, session test double) with ONE change: the music layer is the product's real music path
(room_session.Backend.start_music -> player_core.start_radio -> `systemd-run ... mpv --input-ipc-server=...`). A fake
`systemd-run`/`systemctl` on PATH runs that real mpv (with `--ao=null`: nothing is heard on the host) behind a logging
proxy on the very socket path the product chose, so the probe sees every IPC line the application sends to its music
player and reads mpv's state itself from the real socket behind it. The music is SYNTHETIC audio made here with ffmpeg
and served from a loopback HTTP server through a private catalogue (LISTENING_HUB_CATALOG):
  dynamics.flac  4 s loud / 4 s quiet noise with 2 Hz onsets, digital silence at 60-70 s     (Velvet circuit)
  clicks.flac    full-scale 3 ms clicks at 10, 15 and 20 Hz, 10 s each                         (After hours)
  steady.flac    steady noise music; slow.flac the same served after 0.8 s; missing.flac 404 (other rooms)
Nothing reaches the network, the desktop session, systemd or credentials; children disable core dumps.

Children (each a subprocess, so a crash is a result):
  light   Velvet circuit on Now: criteria 1, 2, 3, 5, 6, 7 (pixels against the scene tuning's light zones, the music
          mpv's IPC traffic, Preferences, inspect, CPU); After hours with the click train (3); every tuned room with
          light zones, Long chant (derived zones, 4) and Finnish discoveries (no light zones).
  change  Midnight library -> Night drive on Now (8 dissolve, 9 crossover), -> Northern quiet whose stream fails
          (9: the old one is kept), and with reduced motion -> Atomic lounge (8: immediate).
  season  (revision 2026-12-11, XMAS) every seasonal room with light zones (4), pinned in season (20 December
          13:00 Helsinki), since out of season it refuses entry; the same check and bar as the light child's.

Reads by meaning where the plan leaves the surface open (each also noted where used):
  * inspect is what `listening-roomctl inspect` prints: roomctl.main() run in the window's process, whose
    session_client is the o6_env test double (the same document the CLI prints).
  * Level reads are the music player's IPC lines naming metadata/lavfi/ebur128/astats/af (requests from the
    application, and property-change events mpv pushes back carrying lavfi values).
  * The light zones are the tuning's light-kind polygons (rect when there is none, a fire's spill polygons) mapped onto
    the on-screen scene by cover fit, the crop offset found by matching the frame to the scene video's first frame;
    feather = 3 x the tuning feather x the painting's short side + 3 px.
  * Effective music level = mpv volume/100, 0 when muted, paused or idle (a fade done any other way reads as a cut).
  * The scene on screen is the largest mapped next_widgets.Scene (as the O10P/O13W probes find it), else the window.
NOT EXERCISED: "no timers, no wakeups" beyond what the IPC traffic and the pixels show; minimised (Xvfb has no window
manager: hidden is tested); criterion 10 (the integration owner's full run) and 11 (tests/test_listening_o14l_oracles.py).

Writes OUTPUT/o14l-acceptance.json (judged by acceptance_verdict.py against expected/o14l.checks). Ends with
"N passed, M failed".   scripts/listening-dev.sh acceptance OUT o14l   (LISTENING_O14L_ARGS='--only light')
"""
import argparse
import contextlib
import faulthandler
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve()
REPO = HERE.parents[2]


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, str(HERE.parent / filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


o10p = load('o10p_method', 'listening-o10p-acceptance.py')
oracles = load('o14l_oracles', '../test_listening_o14l_oracles.py')
no_core_dumps, uptime = o10p.no_core_dumps, o10p.uptime
np = oracles.np

MODES = ('light', 'change', 'season')
READY_S = 25.         # author: from a room's enter until its music plays
SETTLE_S = 3.         # author: a report may be saved on a worker thread and lag
OFF_WINDOW_S = 3.     # author: how long "no sampling" is watched in each off state
LEVEL_WORDS = ('metadata', 'lavfi', 'ebur128', 'astats', '"af"')
CRASHES = {signal.SIGSEGV, signal.SIGABRT, signal.SIGBUS, signal.SIGILL, signal.SIGFPE, signal.SIGTRAP}
ROOM_NAMES = {'velvet-circuit': 'Velvet circuit', 'midnight-library': 'Midnight library'}


def parse():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--source', default=str(REPO / 'src'))
    parser.add_argument('--output', default='/tmp/listening-o14l-acceptance')
    parser.add_argument('--repo', default='')
    parser.add_argument('--child', default='')
    parser.add_argument('--only', default='')
    return parser.parse_known_args(sys.argv[1:] + shlex.split(os.environ.get('LISTENING_O14L_ARGS', '')))[0]


def reexec_isolated():
    runtime = tempfile.mkdtemp(prefix='listening-o14l-runtime-')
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


# ------------------------------------------------------------------------------------------------- audio fixtures

AUDIO = {
    # 4 s loud / 4 s quiet, onsets twice a second in the loud part, digital silence from 60 to 70 s
    'dynamics.flac': (180, "if(between(t,60,70),0,if(lt(mod(t,8),4),0.5*(0.6+0.4*exp(-8*mod(t,0.5))),0.006))"
                           "*(2*random(0)-1)"),
    # full-scale bipolar 3 ms clicks: 10 Hz for 10 s, 15 Hz for 10 s, 20 Hz for 10 s, repeated
    'clicks.flac': (90, "if(lt(mod(t,1/if(lt(mod(t,30),10),10,if(lt(mod(t,30),20),15,20))),0.0015),0.99,"
                        "if(lt(mod(t,1/if(lt(mod(t,30),10),10,if(lt(mod(t,30),20),15,20))),0.003),-0.99,0))"),
    'steady.flac': (180, "0.3*(2*random(0)-1)*(0.7+0.3*sin(2*PI*0.5*t))"),
}
DYNAMICS_SILENCE = (60., 70.)


def make_audio(folder):
    for name, (seconds, expression) in AUDIO.items():
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i',
                        "aevalsrc='%s':s=44100:d=%d" % (expression, seconds), '-ac', '1', str(folder / name)],
                       check=True, timeout=120)


class Server:
    """Loopback HTTP for the music, with Range support; logs every request (time, path, user agent)."""
    def __init__(self, folder, delays=None, missing=()):
        self.log, server_self = [], self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                name = self.path.lstrip('/').split('?')[0]
                server_self.log.append({'t': time.time(), 'path': name, 'ua': self.headers.get('User-Agent', ''),
                                        'range': self.headers.get('Range', '')})
                time.sleep((delays or {}).get(name, 0.))
                target = folder / name.replace('slow-', '')
                if name in missing or not target.is_file():
                    self.send_error(404)
                    return
                data = target.read_bytes()
                start, end, status = 0, len(data) - 1, 200
                spec = self.headers.get('Range', '')
                if spec.startswith('bytes='):
                    first, _, last = spec[6:].partition('-')
                    start = int(first or 0)
                    end = int(last) if last else end
                    status = 206
                self.send_response(status)
                self.send_header('Content-Type', 'audio/flac')
                self.send_header('Accept-Ranges', 'bytes')
                self.send_header('Content-Length', str(end - start + 1))
                if status == 206:
                    self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, end, len(data)))
                self.end_headers()
                try:
                    self.wfile.write(data[start:end + 1])
                except (BrokenPipeError, ConnectionResetError):
                    pass
        self.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = 'http://127.0.0.1:%d/' % self.httpd.server_address[1]

    def close(self):
        self.httpd.shutdown()


def write_catalogue(path, base, mapping):
    """The product catalogue with the rooms' stations pointed at the loopback files."""
    data = json.loads((REPO / 'src/catalogue.json').read_text())
    for item in data['sources']:
        if item.get('id') in mapping:
            item['url'] = base + mapping[item['id']]
    missing = set(mapping) - {item.get('id') for item in data['sources']}
    assert not missing, 'catalogue has no %s' % missing
    path.write_text(json.dumps(data))


# --------------------------------------------------------------------------- fake systemd: real mpv behind a proxy

SYSTEMD_RUN = r'''#!%(python)s
import json, os, subprocess, sys, time
work = os.environ['O14L_WORK']
args = sys.argv[1:]
unit = next((a.split('=', 1)[1] for a in args if a.startswith('--unit=')), 'scope-%%d' %% time.time_ns())
command = args[args.index('--') + 1:] if '--' in args else [a for a in args if not a.startswith('-')]
if '--scope' in args:
    os.execvp(command[0], command)
with open(os.path.join(work, 'spawns.jsonl'), 'a') as handle:
    handle.write(json.dumps({'t': time.time(), 'unit': unit, 'argv': command}) + '\n')
log = open(os.path.join(work, 'units', unit + '.log'), 'w')
process = subprocess.Popen([sys.executable, %(wrap)r, unit] + command, start_new_session=True,
                           stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
with open(os.path.join(work, 'units', unit), 'w') as handle:
    handle.write(str(process.pid))
'''

SYSTEMCTL = r'''#!%(python)s
import json, os, signal, sys, time
work = os.environ['O14L_WORK']
words = [a for a in sys.argv[1:] if not a.startswith('-')]
verb, unit = (words + ['', ''])[:2]
pidfile = os.path.join(work, 'units', unit) if unit else ''
def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False
if verb == 'stop':
    if not pidfile or not os.path.isfile(pidfile):
        sys.exit(5)
    pid = int(open(pidfile).read())
    with open(os.path.join(work, 'spawns.jsonl'), 'a') as handle:
        handle.write(json.dumps({'t': time.time(), 'stop': unit}) + '\n')
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    deadline = time.time() + 3
    while alive(pid) and time.time() < deadline:
        time.sleep(.02)
    if alive(pid):
        os.kill(pid, signal.SIGKILL)
    os.unlink(pidfile)
    sys.exit(0)
if verb == 'show':
    print('loaded' if pidfile and os.path.isfile(pidfile) else 'not-found')
    sys.exit(0)
if verb == 'is-active':
    up = pidfile and os.path.isfile(pidfile)
    print('active' if up else 'inactive')
    sys.exit(0 if up else 3)
sys.exit(0)
'''

WRAP = r'''
import json, os, signal, socket, subprocess, sys, threading, time
work = os.environ['O14L_WORK']
unit, command = sys.argv[1], sys.argv[2:]
flag = next((a for a in command if a.startswith('--input-ipc-server=')), None)
if 'mpv' not in os.path.basename(command[0]) or flag is None:
    os.execvp(command[0], command)
path = flag.split('=', 1)[1]
real = path + '.mpv'
command = [command[0], '--ao=null'] + [('--input-ipc-server=' + real if a == flag else a) for a in command[1:]]
mpv = subprocess.Popen(command, stdin=subprocess.DEVNULL)
with open(os.path.join(work, 'units', unit + '.mpv'), 'w') as handle:
    handle.write(str(mpv.pid))
lock = threading.Lock()
traffic = open(os.path.join(work, 'traffic.jsonl'), 'a')
def note(conn, direction, line):
    with lock:
        traffic.write(json.dumps({'t': time.time(), 'unit': unit, 'conn': conn, 'dir': direction,
                                  'line': line[:400].decode(errors='replace')}) + '\n')
        traffic.flush()
def finish(*_):
    try:
        mpv.terminate()
        mpv.wait(3)
    except Exception:
        mpv.kill()
    for name in (path, real):
        try:
            os.unlink(name)
        except OSError:
            pass
    os._exit(0)
signal.signal(signal.SIGTERM, finish)
deadline = time.time() + 15
while not os.path.exists(real) and time.time() < deadline and mpv.poll() is None:
    time.sleep(.02)
try:
    os.unlink(path)
except OSError:
    pass
server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
server.bind(path)
server.listen(16)
threading.Thread(target=lambda: (mpv.wait(), finish()), daemon=True).start()
def pump(source, sink, conn, direction):
    buffer = b''
    try:
        while True:
            data = source.recv(65536)
            if not data:
                break
            sink.sendall(data)
            buffer += data
            while b'\n' in buffer:
                line, buffer = buffer.split(b'\n', 1)
                if direction == 'c2s' or b'metadata' in line or b'lavfi' in line:
                    note(conn, direction, line)
    except OSError:
        pass
    for s in (source, sink):
        try:
            s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
count = 0
while True:
    client, _ = server.accept()
    count += 1
    upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        upstream.connect(real)
    except OSError:
        client.close()
        continue
    threading.Thread(target=pump, args=(client, upstream, count, 'c2s'), daemon=True).start()
    threading.Thread(target=pump, args=(upstream, client, count, 's2c'), daemon=True).start()
'''


class Fakes:
    """The fake systemd on PATH, and readers of what it recorded."""
    def __init__(self, work):
        self.work = work
        (work / 'units').mkdir(parents=True, exist_ok=True)
        self.bin = work / 'bin'
        self.bin.mkdir()
        wrap = work / 'wrap.py'
        wrap.write_text(WRAP)
        for name, text in (('systemd-run', SYSTEMD_RUN), ('systemctl', SYSTEMCTL)):
            path = self.bin / name
            path.write_text(text % {'python': sys.executable, 'wrap': str(wrap)})
            path.chmod(0o755)
        os.environ['O14L_WORK'] = str(work)
        os.environ['PATH'] = str(self.bin) + os.pathsep + os.environ['PATH']

    def lines(self, name):
        path = self.work / name
        if not path.exists():
            return []
        out = []
        for line in path.read_text(errors='replace').splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    def spawns(self):
        return [s for s in self.lines('spawns.jsonl') if 'argv' in s]

    def socket_of(self, unit):
        for spawn in self.spawns():
            if spawn['unit'] == unit:
                flag = next((a for a in spawn['argv'] if a.startswith('--input-ipc-server=')), '')
                return flag.split('=', 1)[1] + '.mpv' if flag else None
        return None

    def music_units(self):
        return [s['unit'] for s in self.spawns() if s['unit'].startswith('listening-hub-radio')]

    def pids(self, unit):
        found = []
        for suffix in ('', '.mpv'):
            try:
                found.append(int((self.work / 'units' / (unit + suffix)).read_text()))
            except (OSError, ValueError):
                pass
        return found

    def level_traffic(self, start, end, unit=None):
        """IPC lines in [start, end) that read a level (see LEVEL_WORDS), per unit."""
        hits = {}
        for item in self.lines('traffic.jsonl'):
            if start <= item['t'] < end and (unit is None or item['unit'] == unit):
                text = item['line']
                if item['dir'] == 'c2s' and any(word in text for word in LEVEL_WORDS) or \
                        item['dir'] == 's2c' and 'lavfi' in text:
                    hits[item['unit']] = hits.get(item['unit'], 0) + 1
        return hits

    def stop_all(self):
        for path in (self.work / 'units').glob('*'):
            if path.suffix in ('.log', '.mpv'):
                continue
            subprocess.run([str(self.bin / 'systemctl'), '--user', 'stop', path.name], capture_output=True)


class Mpv:
    """Reads a music player's state from its REAL socket (behind the proxy, so the reads are not in its traffic)."""
    PROPS = ('volume', 'mute', 'pause', 'idle-active', 'playback-time', 'af')

    def __init__(self, path):
        self.path, self.conn, self.buffer, self.counter = path, None, b'', 0

    def command(self, *commands):
        try:
            if self.conn is None:
                self.conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.conn.settimeout(.5)
                self.conn.connect(self.path)
            ids = []
            for command in commands:
                self.counter += 1
                ids.append(self.counter)
                self.conn.sendall((json.dumps({'command': command, 'request_id': self.counter}) + '\n').encode())
            answers = {}
            while len(answers) < len(ids):
                while b'\n' not in self.buffer:
                    data = self.conn.recv(65536)
                    if not data:
                        raise OSError('closed')
                    self.buffer += data
                line, self.buffer = self.buffer.split(b'\n', 1)
                message = json.loads(line)
                if message.get('request_id') in ids:
                    answers[message['request_id']] = message.get('data') if message.get('error') == 'success' else None
            return [answers[i] for i in ids]
        except (OSError, ValueError):
            self.close()
            return None

    def state(self):
        values = self.command(*[['get_property', p] for p in self.PROPS])
        return dict(zip(self.PROPS, values)) if values is not None else None

    def close(self):
        if self.conn is not None:
            try:
                self.conn.close()
            except OSError:
                pass
        self.conn, self.buffer = None, b''


def effective(state):
    """0..1: what reaches the output, as far as mpv's own properties say."""
    if state is None:
        return None
    if state.get('mute') or state.get('pause') or state.get('idle-active') or state.get('volume') is None:
        return 0.
    return float(state['volume']) / 100.


# -------------------------------------------------------------------------------------------- the window helpers

def hybrid_backend(env):
    """Keep o6_env's test double for everything but music, which goes to the product's real Backend."""
    import room_session
    real = room_session.Backend()
    fake_class = type(env.backend)
    explicit = {'layers', 'start_music', 'start_verified_music', 'music_control', 'stop_owned_identity', 'media_details'}
    route = {name for name in dir(room_session.Backend) if not name.startswith('__') and name not in explicit
             and any(word in name for word in ('music', 'level', 'light', 'radio', 'cross', 'fade'))} | {'remote'}

    class Hybrid(fake_class):
        def __getattribute__(self, name):
            if name in route:
                return getattr(real, name)
            return object.__getattribute__(self, name)

        def __getattr__(self, name):
            return getattr(real, name)

        def layers(self):
            layers = fake_class.layers(self)
            layers['music'] = real.layers()['music']
            return layers

        def start_music(self, source, cancel):
            return real.start_music(source, cancel)

        def start_verified_music(self, *a, **k):
            return real.start_verified_music(*a, **k)

        def music_control(self, action, value=None):
            return real.music_control(action, value)

        def stop_owned_identity(self, unit):
            return real.stop_owned_identity(unit)

        def media_details(self):
            try:
                return real.media_details()
            except Exception:
                return {}
    env.backend.__class__ = Hybrid
    return real


def inspect_doc():
    """What `listening-roomctl inspect` prints, from roomctl's own code in this (the window's) process."""
    import roomctl
    out, argv = io.StringIO(), sys.argv
    sys.argv = ['listening-roomctl', 'inspect']
    try:
        with contextlib.redirect_stdout(out):
            roomctl.main()
    except SystemExit:
        pass
    finally:
        sys.argv = argv
    text = out.getvalue().strip()
    try:
        return json.loads(text.splitlines()[-1]) if text else {}
    except ValueError:
        return {}


def living(env, want=None, limit=SETTLE_S):
    """(state, reason, rate, zones, problems) from inspect, waiting up to `limit` for `want(state, reason)`."""
    deadline = time.monotonic() + limit
    while True:
        report = oracles.living_light_report(inspect_doc())
        if want is None or want(report[0], report[1]) or time.monotonic() > deadline:
            return report
        env.pump(.2)


def listening_sockets():
    """Inodes of listening sockets (unix and TCP) this process holds."""
    mine = set()
    for fd in os.listdir('/proc/self/fd'):
        try:
            target = os.readlink('/proc/self/fd/' + fd)
        except OSError:
            continue
        if target.startswith('socket:['):
            mine.add(target[8:-1])
    found = set()
    with open('/proc/self/net/unix') as handle:
        next(handle)
        for line in handle:
            parts = line.split()
            if len(parts) >= 7 and int(parts[3], 16) & 0x10000 and parts[6] in mine:
                found.add('unix:' + (parts[7] if len(parts) > 7 else parts[6]))
    for name in ('tcp', 'tcp6', 'udp', 'udp6'):
        try:
            with open('/proc/self/net/' + name) as handle:
                next(handle)
                for line in handle:
                    parts = line.split()
                    if parts[9] in mine and (parts[3] == '0A' or name.startswith('udp')):
                        found.add(name + ':' + parts[1])
        except OSError:
            pass
    return found


def cpu_ticks():
    """(this process's GTK thread, this whole process) in seconds of CPU."""
    tick = os.sysconf('SC_CLK_TCK')

    def read(path):
        fields = open(path).read().rsplit(')', 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / tick
    return read('/proc/self/task/%d/stat' % os.getpid()), read('/proc/self/stat')


def process_cpu(pid):
    tick = os.sysconf('SC_CLK_TCK')
    try:
        fields = open('/proc/%d/stat' % pid).read().rsplit(')', 1)[1].split()
        return (int(fields[11]) + int(fields[12])) / tick
    except OSError:
        return 0.


class Scene:
    """The on-screen scene box, its geometry against the painting, and frame capture."""
    def __init__(self, env, window):
        self.env, self.window = env, window
        self.rooms = o10p.Rooms(env, window)
        self.layouts = {}

    def box(self):
        scene, box = self.rooms.scene_box(2.)
        if box is None:
            print('INFO no next_widgets.Scene on screen; using the whole window', flush=True)
            box = (0, 0, self.window.get_width(), self.window.get_height())
        return box

    def grab(self, box, half=True):
        image = o10p.grab(box)
        if half:
            image = image.reduce(2)
        return oracles.luma(image)

    def still(self, room_id):
        """The painting, from the first frame of the room's scene video (ffmpeg), as luminance."""
        import room_catalogue
        import ambience
        room = next(r for r in room_catalogue.rooms() if r['id'] == room_id)
        preset = next((p for p in ambience.presets() if p.get('id') == room.get('view_id')), {})
        url = preset.get('url')
        target = Path(tempfile.mkdtemp(prefix='o14l-still-')) / 'still.png'
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', str(url), '-frames:v', '1', '-vf', 'scale=480:-2',
                        str(target)], check=True, timeout=60)
        from PIL import Image
        return oracles.luma(Image.open(target).convert('RGB')), url

    def geometry(self, room_id, zones_from=None):
        """(box, outer mask with feather, inner mask, layout) for a room on screen (half resolution)."""
        box = self.box()
        frame = self.grab(box)
        h, w = frame.shape
        still, _url = self.still(room_id)
        layout = oracles.fit_layout(frame, still, w, h)
        zones = oracles.light_zones(oracles.tuning(zones_from or room_id))
        outer = oracles.zone_mask(zones, w, h, layout) if zones else np.zeros((h, w), bool)
        inner = oracles.inner_mask(zones, w, h, layout) if zones else np.zeros((h, w), bool)
        print('INFO %s: box %s, fit error %.1f, layout %s, zones %d, inner %.3f%%, outer %.3f%% of the frame' % (
            room_id, box, layout[4], [round(v, 1) for v in layout[:4]], len(zones), 100 * inner.mean(), 100 * outer.mean()),
            flush=True)
        return box, outer, inner, layout

    def capture(self, seconds, box, inner, player=None, small=False, poll=None, keep=False, quiet=None):
        """Frames for `seconds`: times, zone means (inner mask), mean and std images, playback times, small frames.

        With `quiet` (a callable) and `keep`, 'quiet_mean'/'quiet_std' are the mean and std images of only the frames
        for which quiet() held at this and the previous grab (one frame of slack for the draw after a change), and
        'kept' counts them. 'mean', 'std' and the zone series always take every frame."""
        env = self.env
        context = env.context
        times, zone, ptimes, smalls, polls = [], [], [], [], []
        total = squares = None
        count, last_refresh, last_poll = 0, 0., 0.
        calm_total = calm_squares = None
        kept, was_quiet = 0, False
        zone_quiet = []     # the zone means of the frames counted in 'kept' (Z-R1, revision 2026-12-17)
        start = time.monotonic()
        while time.monotonic() - start < seconds:
            while context.pending():
                context.iteration(False)
            now = time.monotonic()
            if now - last_refresh > .25:
                last_refresh = now
                env.controller.refresh()
            frame = self.grab(box)
            t = time.time()
            times.append(t)
            zone.append(float(frame[inner].mean()) if inner is not None and inner.any() else float(frame.mean()))
            if keep:
                total = frame.astype(np.float64) if total is None else total + frame
                squares = frame.astype(np.float64) ** 2 if squares is None else squares + frame.astype(np.float64) ** 2
                count += 1
                if quiet is not None:
                    now_quiet = bool(quiet())
                    if now_quiet and was_quiet:
                        calm_total = frame.astype(np.float64) if calm_total is None else calm_total + frame
                        square = frame.astype(np.float64) ** 2
                        calm_squares = square if calm_squares is None else calm_squares + square
                        kept += 1
                        zone_quiet.append(zone[-1])
                    was_quiet = now_quiet
            if small:
                from PIL import Image
                smalls.append(np.asarray(Image.fromarray(frame.astype(np.uint8)).resize((128, 72), Image.BOX), float))
            if player is not None and now - last_poll > .1:
                last_poll = now
                state = player.state()
                ptimes.append((t, (state or {}).get('playback-time')))
            if poll is not None and now - last_poll > .05:
                last_poll = now
                polls.append((t, poll()))
            time.sleep(.01)       # leave the GTK frame clock room to draw; ~50 captures a second
        mean = total / count if count else None
        std = np.sqrt(np.maximum(squares / count - mean ** 2, 0)) if count else None
        quiet_mean = calm_total / kept if kept else None
        quiet_std = np.sqrt(np.maximum(calm_squares / kept - quiet_mean ** 2, 0)) if kept else None
        return {'times': times, 'zone': zone, 'mean': mean, 'std': std, 'ptimes': ptimes, 'small': smalls,
                'polls': polls, 'quiet_mean': quiet_mean, 'quiet_std': quiet_std, 'kept': kept, 'zone_quiet': zone_quiet}


def playback_at(ptimes, t):
    """Interpolated playback time at wall time t."""
    known = [(a, b) for a, b in ptimes if b is not None]
    if not known:
        return None
    before = [k for k in known if k[0] <= t]
    after = [k for k in known if k[0] > t]
    if before and after:
        (t0, p0), (t1, p1) = before[-1], after[0]
        return p0 + (p1 - p0) * (t - t0) / (t1 - t0) if t1 > t0 else p0
    (t0, p0) = before[-1] if before else after[0]
    return p0 + (t - t0)


def wait(env, cond, limit, tick=.2):
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        value = cond()
        if value:
            return value
        env.pump(tick)
    return cond()


class Rig:
    """Everything a child needs: env, window, fakes, players."""
    def __init__(self, env, window, fakes, server):
        self.env, self.window, self.fakes, self.server = env, window, fakes, server
        self.scene = Scene(env, window)

    def player(self, unit):
        path = self.fakes.socket_of(unit)
        return Mpv(path) if path else None

    def current_unit(self):
        units = self.fakes.music_units()
        alive = [u for u in units if (self.fakes.work / 'units' / u).exists()]
        return alive[-1] if alive else None

    def wait_music(self, known=()):
        """A new music unit that is playing; returns (unit, Mpv) or (None, None)."""
        def ready():
            unit = self.current_unit()
            if unit is None or unit in known:
                return None
            player = self.player(unit)
            state = player and player.state()
            if state and (state.get('playback-time') or 0) > .3 and not state.get('pause'):
                return unit, player
            return None
        return wait(self.env, ready, READY_S) or (None, None)

    def unit_logs(self):
        return {p.name: p.read_text(errors='replace')[-600:] for p in (self.fakes.work / 'units').glob('*.log')}

    def enter_ui(self, name):
        """Rooms grid -> the card -> Enter room -> Now (as a listener does)."""
        window, env = self.window, self.env
        rooms = self.scene.rooms
        window.show_rooms()
        env.pump(1.)
        card = rooms.card_named(name)
        assert card is not None, 'no room %r in the Rooms grid' % name
        rooms.click(card)
        env.pump(1.5)
        widgets = window.rooms.preview_widgets
        widgets['enter'].emit('clicked')
        env.settle(1.)
        wait(env, lambda: not env.controller.transition, 10.)
        if window.current_page() != 'now':
            window.show_now()
        env.pump(1.)

    def enter_cli(self, room_id):
        """`listening-roomctl enter ROOM` while the window stays where it is."""
        return self.env.service.execute('enter', {'room_id': room_id})

    def transport(self, action):
        self.env.service.execute('transport', {'action': action})

    def ensure_now(self):
        if self.window.current_page() != 'now':
            print('INFO the window left Now (page %s); showing Now again' % self.window.current_page(), flush=True)
            self.window.show_now()
            self.env.pump(1.)


def preferences_switch(env, window):
    """(dialog, the "Living light" SwitchRow on the Scene and motion page or None)."""
    Adw = env.Adw
    window.activate_action('win.preferences', None)
    env.pump(1.2)
    dialog = getattr(window, 'preferences', None)
    if dialog is None:
        dialog = next((w for w in env.widgets(window) if isinstance(w, Adw.PreferencesDialog)), None)
    if dialog is None:
        return None, None
    page = next((w for w in env.widgets(dialog) if isinstance(w, Adw.PreferencesPage) and w.get_title() == 'Scene and motion'), None)
    row = next((w for w in env.widgets(page) if isinstance(w, Adw.SwitchRow) and w.get_title() == 'Living light'), None) \
        if page is not None else None
    return dialog, row


def close_dialog(env, dialog):
    if dialog is not None:
        env.Adw.Dialog.close(dialog)
    env.pump(.8)


def set_living_light(rig, active):
    dialog, row = preferences_switch(rig.env, rig.window)
    if row is not None:
        row.set_active(active)
        rig.env.pump(.3)
    close_dialog(rig.env, dialog)
    return row is not None


# ---------------------------------------------------------------------------------------------------- child: light

def light(rig, check, info, step):
    env, window, fakes, scene = rig.env, rig.window, rig.fakes, rig.scene
    sockets_before = listening_sockets()

    step('enter Velvet circuit')
    rig.enter_ui('Velvet circuit')
    unit, player = rig.wait_music()
    check('P0 Velvet circuit is on Now and its music plays from the local stream in a real mpv (probe premise)',
          unit is not None and window.current_page() == 'now', (unit, window.current_page(), fakes.spawns()[-2:]))
    if unit is None:
        info('unit logs: %s' % rig.unit_logs())
        info('controller errors: %s' % (getattr(env.controller, 'errors', None),))
        return
    env.pump(3.)
    box, outer, inner, layout = scene.geometry('velvet-circuit')
    check('P1 the scene on screen aligns with the room\'s painting (cover-fit offset found; probe premise)',
          layout[4] < 25 and inner.any(), layout)

    # ---- criterion 7: active
    state, reason, rate, zones, problems = living(env, lambda s, r: s == 'active')
    check('I1 inspect: living_light is active on Now with music, reports a sample rate of 10 Hz or more and the room\'s '
          'zone count (1 or more)', state == 'active' and isinstance(rate, (int, float)) and rate >= 10 and
          isinstance(zones, int) and zones >= 1 and not problems, (state, reason, rate, zones, problems))

    # ---- criterion 1: the level, from the existing socket
    step('level traffic')
    t0 = time.time()
    env.pump(4.)
    traffic = fakes.level_traffic(t0, time.time())
    reads = traffic.get(unit, 0) / (time.time() - t0)
    info('level reads per second by unit: %s' % {u: round(c / (time.time() - t0), 1) for u, c in traffic.items()})
    check('L1a the application reads the music player\'s level through its existing IPC socket at 10 Hz or more '
          '(level lines on the music socket, measured @@ /s)'.replace('@@', '%.1f' % reads), reads >= 10, traffic)
    # The constraints below hold trivially while nothing samples; they are only judged once sampling was seen.
    sampled = reads >= 1
    unexercised = 'not exercised: no level read was seen on the music socket'
    new_sockets = listening_sockets() - sockets_before
    check('L1b no new listening socket in the application while Living light is active', sampled and not new_sockets,
          new_sockets if sampled else unexercised)
    foreign = [r for r in rig.server.log if 'mpv' not in r['ua'].lower()]
    spawned = [s['unit'] for s in fakes.spawns() if s['t'] > t0 - 5]
    check('L1c no second decoder: every request for the stream comes from mpv, and no other player was started',
          sampled and not foreign and not spawned, (foreign[:3], spawned) if sampled else unexercised)
    state0 = player.state() or {}
    info('music mpv af: %r' % (state0.get('af'),))

    # ---- criterion 2: rest, response, confinement, settle
    # Every play/pause command shows Now's controls and header for 4 s (the idle fade), and the play and pause icons
    # differ: L2c-R1 compares on with off only over frames where both are hidden (revision of 2026-12-05).
    def chrome_hidden():
        return window.controls.get_opacity() == 0 and window.header.get_opacity() == 0

    step('rest and response')
    rig.transport('pause')
    env.pump(2.5)
    off1 = scene.capture(20., box, inner, player, keep=True, quiet=chrome_hidden)       # a whole 20 s scene loop: rest and its own flicker
    rest = float(np.mean(off1['zone']))
    noise = float(np.std(oracles.relative(off1['zone'], rest)))
    threshold = max(.02, 3 * noise)
    info('rest zone mean %.1f, noise %.4f, rise threshold %.3f, capture interval %.0f ms' % (
        rest, noise, threshold, 1000 * float(np.median(np.diff(off1['times'])))))
    rig.transport('play')
    env.pump(1.5)
    player.command(['seek', 1, 'absolute'])
    on1 = scene.capture(17., box, inner, player, keep=True, quiet=chrome_hidden)

    def phases(capture):
        loud, quiet = [], []
        for t, value in zip(capture['times'], oracles.relative(capture['zone'], rest)):
            p = playback_at(capture['ptimes'], t)
            if p is None or DYNAMICS_SILENCE[0] - 1 <= p <= DYNAMICS_SILENCE[1] + 1:
                continue
            phase = p % 8
            if 1. <= phase <= 3.8:
                loud.append(value)
            elif 5. <= phase <= 7.8:
                quiet.append(value)
        return loud, quiet
    loud, quiet = phases(on1)
    ok, detail = oracles.loud_brighter(loud, quiet, noise)
    check('L2a louder passages give a brighter mean in the light zones than quiet ones of the same track', ok, detail)
    responds = ok         # L3a, L2c and L2d are judged only on a scene that was really modulated
    report = oracles.flash_report(on1['times'], oracles.relative(on1['zone'], rest), threshold)
    check('L3a on music the modulation stays comfortable: gain <= 25 %, <= 3 rises/s, no single-frame jump',
          responds and oracles.flash_ok(report), report if responds else 'not exercised: the zones did not respond (L2a)')

    # pause during a loud passage, then watch it settle
    wait(env, lambda: 1.5 <= ((player.state() or {}).get('playback-time') or 0) % 8 <= 3., 9., tick=.05)
    paused_at = time.time()
    before = [v for t, v in zip(on1['times'], oracles.relative(on1['zone'], rest)) if t > on1['times'][-1] - .6]
    rig.transport('pause')
    settle = scene.capture(4., box, inner)
    off2 = scene.capture(16., box, inner, keep=True, quiet=chrome_hidden)
    rest2 = float(np.mean(off2['zone']))
    tolerance = max(.01, 3 * noise)
    settled = oracles.settle_time(settle['times'] + off2['times'], oracles.relative(settle['zone'] + off2['zone'], rest2),
                                  paused_at, tolerance)
    modulated = max(oracles.relative(settle['zone'][:3], rest2) + [0]) >= threshold or max(before + [0]) >= threshold
    check('L2b with the music paused the zones settle to the unmodulated scene within 1.5 s (there was modulation to settle)',
          modulated and settled is not None and settled <= oracles.SETTLE_S, (settled, modulated, tolerance))
    rig.transport('play')
    env.pump(1.5)
    on2 = scene.capture(8., box, inner, keep=True, quiet=chrome_hidden)
    # ORIGINAL oracle, kept running (see L2c-R1): its means mix frames with and without Now's controls.
    ok, detail = oracles.confinement([(on1['mean'], off1['mean']), (on2['mean'], off2['mean'])], outer, off1['std'])
    check('L2c [ORIGINAL, superseded by L2c-R1] pixels outside the light zones (with their feather) do not change with '
          'the music', responds and ok, detail if responds else 'not exercised: the zones did not respond (L2a)')
    # REVISION L2c-R1: the same oracle and limits on the same captures, each mean and the rest std taken only over
    # frames with Now's controls and header hidden (equal state); at least 20 such frames in every capture.
    captures = (off1, on1, off2, on2)
    kept = [c['kept'] for c in captures]
    info('L2c-R1 frames with the controls hidden (of all) off1, on1, off2, on2: %s' % (
        [(c['kept'], len(c['times'])) for c in captures],))
    if not responds:
        ok, detail = False, 'not exercised: the zones did not respond (L2a)'
    elif min(kept) < 20:
        ok, detail = False, 'not measured: fewer than 20 frames with the controls hidden in a capture %s' % kept
    else:
        pairs = [(on1['quiet_mean'], off1['quiet_mean']), (on2['quiet_mean'], off2['quiet_mean'])]
        ok, detail = oracles.confinement(pairs, outer, off1['quiet_std'])
        detail = dict(detail, kept=kept)
        info('L2c-R1 %s' % detail)
        # Control: the same measurement on these frames must catch a leak of 3 levels (over the static 2-level limit)
        # added outside the zones to both on means.
        leak = [(on + 3. * ~outer, off) for on, off in pairs]
        caught, control = oracles.confinement(leak, outer, off1['quiet_std'])
        check('L2c-R1 control: the same frames with a 3-level leak added outside the zones to the on means fail the '
              'confinement oracle (the measurement can see a leak)', not caught, control)
    check('L2c-R1 pixels outside the light zones (with their feather) do not change with the music (on and off compared '
          'with Now\'s controls and header hidden in both)', ok, detail)

    # the track's digital silence
    step('silence')
    player.command(['seek', DYNAMICS_SILENCE[0] - 3.5, 'absolute'])
    silent = scene.capture(9., box, inner, player)
    onset = next((t - (p - DYNAMICS_SILENCE[0]) for t, p in silent['ptimes'] if p is not None and p >= DYNAMICS_SILENCE[0]), None)
    settled = oracles.settle_time(silent['times'], oracles.relative(silent['zone'], rest), onset, tolerance) if onset else None
    lead = [v for t, v in zip(silent['times'], oracles.relative(silent['zone'], rest)) if onset and onset - 1.2 <= t < onset]
    lit_before = bool(lead) and float(np.mean(lead)) >= threshold
    check('L2d when the music goes silent the zones settle within 1.5 s (they were modulated just before)',
          lit_before and settled is not None and settled <= oracles.SETTLE_S, (settled, onset, lit_before))

    # ---- criterion 1: only the music drives the lights (decoy ambience, bed and presenter players)
    step('decoys')
    import player_core
    import presenter
    rig.transport('pause')
    env.pump(2.)
    decoys = []
    for name, folder in (('overlay.sock', player_core.RUNTIME), ('ambience.sock', player_core.RUNTIME),
                         ('player-0123456789ab.sock', presenter.runtime_dir())):
        Path(folder).mkdir(parents=True, exist_ok=True)
        decoy = 'o14l-decoy-' + name.split('.')[0]
        subprocess.run([str(fakes.bin / 'systemd-run'), '--user', '--unit=' + decoy, '--', shutil.which('mpv'), '--no-config',
                        '--idle=yes', '--no-video', '--input-ipc-server=' + str(Path(folder) / name), '--loop-file=inf',
                        '--volume=100', str(rig.server.folder / 'dynamics.flac')], check=True)
        decoys.append(decoy)
    env.pump(2.)
    t0 = time.time()
    quiet_run = scene.capture(4., box, inner)
    hits = fakes.level_traffic(t0, time.time())
    worst = max(abs(v) for v in oracles.relative(quiet_run['zone'], rest2))
    check('L1d ambience, sound bed and presenter players playing loud do not drive the lights (music paused: zones at '
          'rest, no level read from them)', sampled and worst <= tolerance and not any(u in hits for u in decoys),
          (round(worst, 4), tolerance, hits) if sampled else unexercised)
    for decoy in decoys:
        subprocess.run([str(fakes.bin / 'systemctl'), '--user', 'stop', decoy], capture_output=True)
    rig.transport('play')
    env.pump(1.5)

    # ---- criterion 5: off paths
    step('preferences')
    dialog, row = preferences_switch(env, window)
    check('O1a Preferences > Scene and motion has a "Living light" switch, on by default', row is not None and row.get_active(),
          None if row is None else row.get_active())
    if row is not None:
        row.set_active(False)
        env.pump(.3)
        state, reason, *_ = living(env, lambda s, r: s == 'off', limit=.5)
        check('O1b turning "Living light" off takes effect at once: inspect says off (preference) within 0.5 s',
              state == 'off' and reason == 'preference', (state, reason))
    close_dialog(env, dialog)
    if row is not None:
        t0 = time.time()
        plain = scene.capture(OFF_WINDOW_S, box, inner)
        worst = max(abs(v) for v in oracles.relative(plain['zone'], rest2))
        hits = fakes.level_traffic(t0, time.time())
        check('O1c with the switch off the plain scene is back and nothing samples the level (music playing)',
              worst <= tolerance and not hits, (round(worst, 4), tolerance, hits))
        # ---- criterion 6 needs both states: measure here, alternating
        step('cost')
        samples = {True: [], False: []}
        mpv_pids = fakes.pids(unit)[1:]
        for active in (True, False, True, False):
            set_living_light(rig, active)
            env.pump(1.5)
            gtk0, proc0 = cpu_ticks()
            mpv0 = sum(process_cpu(p) for p in mpv_pids)
            w0 = time.monotonic()
            env.pump(8.)
            gtk1, proc1 = cpu_ticks()
            mpv1 = sum(process_cpu(p) for p in mpv_pids)
            span = time.monotonic() - w0
            samples[active].append(((gtk1 - gtk0) / span, (proc1 - proc0 + mpv1 - mpv0) / span))
        gtk_delta = 1000 * (np.mean([s[0] for s in samples[True]]) - np.mean([s[0] for s in samples[False]]))
        tree_delta = 100 * (np.mean([s[1] for s in samples[True]]) - np.mean([s[1] for s in samples[False]]))
        info('cost samples (GTK thread s/s, process tree s/s): on %s off %s' % (samples[True], samples[False]))
        check('K1 GTK thread time on Living light under 3 ms/s (probe host: on minus off @@ ms/s)'.replace(
            '@@', '%.2f' % gtk_delta), gtk_delta < 3., samples)
        check('K2 process tree CPU rises by no more than 3 % of one core (probe host: on minus off @@ %)'.replace(
            '@@', '%.2f' % tree_delta), tree_delta <= 3., samples)
        set_living_light(rig, True)
        state, *_ = living(env, lambda s, r: s == 'active')
        check('O1d switched on again, Living light is active again', state == 'active', state)
    else:      # no switch: the checks that need it are reported as failed, not dropped
        for name in ('O1b turning "Living light" off takes effect at once: inspect says off (preference) within 0.5 s',
                     'O1c with the switch off the plain scene is back and nothing samples the level (music playing)',
                     'K1 GTK thread time on Living light under 3 ms/s (probe host: on minus off not measured ms/s)',
                     'K2 process tree CPU rises by no more than 3 % of one core (probe host: on minus off not measured %)',
                     'O1d switched on again, Living light is active again'):
            check(name, False, 'no "Living light" switch in Preferences > Scene and motion')

    step('reduced motion')
    env.service.execute('settings', {'values': {'reduced_motion': True}})
    env.pump(1.5)
    state, reason, *_ = living(env, lambda s, r: s == 'off')
    t0 = time.time()
    env.pump(OFF_WINDOW_S)
    hits = fakes.level_traffic(t0, time.time())
    check('O2 reduced motion: inspect says off (reduced motion) and nothing samples the level',
          state == 'off' and reason == 'reduced motion' and not hits, (state, reason, hits))
    env.service.execute('settings', {'values': {'reduced_motion': False}})
    env.pump(1.5)

    step('not on Now')
    window.show_rooms()
    env.pump(1.5)
    state, reason, *_ = living(env, lambda s, r: s != 'active')
    t0 = time.time()
    env.pump(OFF_WINDOW_S)
    hits = fakes.level_traffic(t0, time.time())
    check('O3 with the room not on Now (Rooms page) nothing samples the level and inspect is not active',
          state in ('idle', 'off') and not hits, (state, reason, hits))
    window.show_now()
    env.pump(1.5)

    step('hidden')
    window.set_visible(False)
    env.pump(1.5)
    state, reason, *_ = living(env, lambda s, r: s != 'active')
    t0 = time.time()
    env.pump(OFF_WINDOW_S)
    hits = fakes.level_traffic(t0, time.time())
    check('O4 with the window hidden nothing samples the level and inspect is not active',
          state in ('idle', 'off') and not hits, (state, reason, hits))
    window.present()
    env.pump(2.)
    rig.ensure_now()
    state, *_ = living(env, lambda s, r: s == 'active', limit=5.)
    check('O4b shown again on Now, Living light is active again', state == 'active', state)

    step('no music')
    env.service.execute('layer', {'layer': 'music', 'action': 'stop'})
    env.pump(2.)
    state, reason, *_ = living(env, lambda s, r: s != 'active')
    t0 = time.time()
    still_run = scene.capture(OFF_WINDOW_S, box, inner)
    hits = fakes.level_traffic(t0, time.time())
    worst = max(abs(v) for v in oracles.relative(still_run['zone'], rest2))
    check('O5 with no music: no sampling, no modulation, inspect idle or off (no level)',
          (state == 'idle' or (state == 'off' and reason == 'no level')) and not hits and worst <= tolerance,
          (state, reason, hits, round(worst, 4)))

    # ---- criterion 3 worst case: the click train
    step('click train')
    known = set(fakes.music_units())
    rig.enter_cli('after-hours')
    env.settle(1.)
    wait(env, lambda: not env.controller.transition, 10.)
    rig.ensure_now()
    unit, player = rig.wait_music(known)
    if unit is None:
        check('L3b full-scale clicks at 10-20 Hz hold the bounds: gain <= 25 %, <= 3 rises/s, no single-frame jump',
              False, 'After hours music did not start')
    else:
        env.pump(2.)
        box, outer, inner, layout = scene.geometry('after-hours')
        rig.transport('pause')
        env.pump(2.5)
        base = scene.capture(5., box, inner)
        rest_c = float(np.mean(base['zone']))
        noise_c = float(np.std(oracles.relative(base['zone'], rest_c)))
        rig.transport('play')
        player.command(['seek', 0, 'absolute'])
        clicks = scene.capture(30., box, inner, player)
        report = oracles.flash_report(clicks['times'], oracles.relative(clicks['zone'], rest_c), max(.02, 3 * noise_c))
        exercised = max(oracles.relative(clicks['zone'], rest_c)) >= max(.02, 3 * noise_c)
        check('L3b full-scale clicks at 10-20 Hz hold the bounds: gain <= 25 %, <= 3 rises/s, no single-frame jump',
              exercised and oracles.flash_ok(report), report if exercised else 'not exercised: see L3c')
        check('L3c the click train does modulate the lights (the worst case was really exercised)', exercised, report)

    # ---- criterion 4: every room
    step('every room')
    lit, unlit = oracles.tuned_rooms()
    # Revision 2026-12-11 (XMAS): seasonal rooms are entered by the 'season' child on an in-season pin (they refuse
    # entry out of season, XMAS D1); this child's June pin keeps the year-round rooms exactly as before.
    lit = [r for r in lit if r not in seasonal_rooms()]
    every_room(rig, check, info, [r for r in lit if r not in ('velvet-circuit', 'after-hours')] + ['long-chant'] + unlit,
               lit)


def every_room(rig, check, info, rooms, lit):
    """Criterion 4 for each room in `rooms`: a lit room's zones brighten with the music, Long chant's derived zones
    respond, a tuned room without zones does not modulate."""
    env, fakes, scene = rig.env, rig.fakes, rig.scene
    for room_id in rooms:
        known = set(fakes.music_units())
        rig.enter_cli(room_id)
        env.settle(1.)
        wait(env, lambda: not env.controller.transition, 10.)
        rig.ensure_now()
        unit, player = rig.wait_music(known)
        if unit is None:
            check('Z %s responds as criterion 4 says' % room_id, False, 'music did not start')
            continue
        env.pump(2.)
        tuned = oracles.tuning(room_id) is not None
        box, outer, inner, layout = scene.geometry(room_id) if tuned else scene.geometry(room_id, zones_from='no-such-room')
        pairs, zone_on, zone_off, offs = [], [], [], []
        quiet_on, quiet_off, kept = [], [], []

        def at_rest():
            # Revision 2026-12-17 (AMB, decision D4, docs/plans/listening-room-amb.md criterion 7): every play/pause
            # wakes Now for 4 s, and in ambient mode the chips and the music line fade with the controls and header.
            # Both sit over the bottom-left light zones of some rooms (midnight-library's fire, blue-hour-snow's
            # candle), so each capture mixed two looks of the scene. "At rest" is every faded part at opacity 0.
            parts = rig.window.ambient_widgets() if hasattr(rig.window, 'ambient_widgets') else [rig.window.controls, rig.window.header]
            return all(w.get_opacity() == 0 for w in parts)
        for _ in range(3 if room_id == 'long-chant' else 2):
            on = scene.capture(5., box, inner if inner.any() else None, keep=True, quiet=at_rest)
            rig.transport('pause')
            env.pump(2.)
            off = scene.capture(5., box, inner if inner.any() else None, keep=True, quiet=at_rest)
            quiet_on += on['zone_quiet']
            quiet_off += off['zone_quiet']
            kept += [on['kept'], off['kept']]
            rig.transport('play')
            env.pump(1.5)
            pairs.append((on['mean'], off['mean']))
            offs.append(off['mean'])
            zone_on += on['zone']
            zone_off += off['zone']
        state, reason, rate, zones, problems = living(env)
        if room_id in lit:
            rest_r = float(np.mean(zone_off))
            noise_r = float(np.std(oracles.relative(zone_off, rest_r)))
            rise = float(np.mean(oracles.relative(zone_on, rest_r)))
            # ORIGINAL (2026-12-04), now logged only, over every frame of each capture:
            #   check('Z %s: its light zones brighten with the music, and inspect counts its zones' % room_id,
            #         rise >= max(.02, 3 * noise_r / 2) and isinstance(zones, int) and zones >= 1, ...)
            # It passed on main 74ac876 and 7c62884 and failed on feat/amb by turns for midnight-library and
            # blue-hour-snow (rise 0.028-0.030 against 1.5 x noise 0.036-0.045), because the fading text raised the
            # off-capture noise (implementer's case: amb-2026-12/impl/o14l-case.md). It cannot run as a known failure:
            # it passes in some runs. Z-R1 is the same oracle and limits (rest, noise, rise >= max(.02, 1.5 x noise)),
            # taken only over frames with every faded part of Now at rest, as L2c-R1 (2026-12-05) did for the
            # controls, with at least 20 such frames in every capture.
            info('Z %s [ORIGINAL, superseded by Z-R1] all frames: rise %.4f, noise %.4f, passes %s'
                 % (room_id, rise, noise_r, rise >= max(.02, 3 * noise_r / 2)))
            if quiet_off and quiet_on:
                rest_q = float(np.mean(quiet_off))
                noise_q = float(np.std(oracles.relative(quiet_off, rest_q)))
                rise_q = float(np.mean(oracles.relative(quiet_on, rest_q)))
            else:
                rest_q = noise_q = rise_q = float('nan')
            check('Z-R1 %s: its light zones brighten with the music (Now at rest in every frame compared), and inspect counts its zones' % room_id,
                  min(kept) >= 20 and rise_q >= max(.02, 3 * noise_q / 2) and isinstance(zones, int) and zones >= 1,
                  (round(rise_q, 4), round(noise_q, 4), kept, state, reason, zones))
        elif room_id == 'long-chant':
            fraction, _ = oracles.changed_fraction(pairs)
            # Null control: the same measure between paused windows only (the 48 s loop's own lightning and sigils).
            null = max(oracles.changed_fraction([(offs[i + 1], offs[i]) for i in range(len(offs) - 1)])[0],
                       oracles.changed_fraction([(offs[i], offs[i + 1]) for i in range(len(offs) - 1)])[0])
            info('long-chant changed fraction %.4f, paused-vs-paused null %.4f' % (fraction, null))
            check('Z long-chant (no tuning): derived zones respond and cover at most 15 % of the frame (measured @@ %)'
                  .replace('@@', '%.2f' % (100 * fraction)), 2 * null + .002 < fraction <= oracles.DERIVED_FRACTION and
                  isinstance(zones, int) and zones >= 1, (fraction, null, state, zones))
        else:
            fraction, _ = oracles.changed_fraction(pairs)
            check('Z %s (no light zones in its tuning) does not modulate, and inspect says so (no zones or 0 zones)' % room_id,
                  fraction <= .002 and (zones == 0 or (state == 'off' and reason == 'no zones')),
                  (fraction, state, reason, zones))


# -------------------------------------------------------------------------------------------------- child: season

# Revision 2026-12-11 (XMAS escalation B2): a seasonal room (a recipe with a 'season') is offered and entered only in
# its season, so its criterion 4 check runs in its own child pinned to an in-season winter afternoon (20 December,
# 13:00 Helsinki: every Christmas room is offered, none is featured, daylight). Same check, same bar as above.
SEASON_PIN = '2026-12-20T13:00:00+02:00 Europe/Helsinki'


def seasonal_rooms():
    import room_catalogue
    return [recipe['id'] for recipe in room_catalogue.RECIPES if 'season' in recipe]


def season(rig, check, info, step):
    import room_catalogue
    step('every seasonal room')
    lit, _ = oracles.tuned_rooms()
    rooms = seasonal_rooms()
    offered = {room['id'] for room in room_catalogue.rooms()}
    check('S0 the season child runs in season: every seasonal room is offered at the pin (probe premise)',
          os.environ.get('LISTENING_HOURS_AT') == SEASON_PIN and bool(rooms) and set(rooms) <= offered,
          (os.environ.get('LISTENING_HOURS_AT'), rooms, sorted(offered)))
    # In December the hours layer draws snow: under Xvfb's software renderer its frame clock starves the window's
    # main loop (the 4dbd57f effect; XMAS plan, "Found on main") so the living-light sampler reads 'no level', and
    # flakes cross the outdoor light zones. Follow the hour is turned off for this child: no grade and no weather,
    # which is what the light child's June midday shows (a day grade, no weather). Measured 2026-12-11: with it on,
    # year-round controls (Atomic lounge, Night drive) fail the same check in this child; with it off they pass.
    rig.env.service.execute('settings', {'values': {'follow_hours': False}})
    rig.env.pump(1.)
    every_room(rig, check, info, rooms, lit)


# --------------------------------------------------------------------------------------------------- child: change

def change(rig, check, info, step):
    env, window, fakes, scene = rig.env, rig.window, rig.fakes, rig.scene
    step('enter Midnight library')
    rig.enter_ui('Midnight library')
    old, old_player = rig.wait_music()
    check('P2 Midnight library is on Now with its music playing in a real mpv (probe premise)',
          old is not None and window.current_page() == 'now', (old, window.current_page()))
    if old is None:
        return
    env.pump(4.)
    box = scene.box()
    old_level = effective(old_player.state())
    info('old music level %.2f' % (old_level or -1))

    step('change to Night drive')
    players = {old: old_player}

    def poll():
        units = [u for u in fakes.music_units() if u not in players]
        for unit in units:
            player = rig.player(unit)
            if player is not None:
                players[unit] = player
        return {unit: player.state() for unit, player in players.items()}
    before = scene.capture(1.2, box, None, small=True, poll=poll)
    enter_at = time.time()
    rig.enter_cli('night-drive')
    after = scene.capture(6., box, None, small=True, poll=poll)
    wait(env, lambda: not env.controller.transition, 10.)
    env.pump(2.)
    tail = scene.capture(1.2, box, None, small=True, poll=poll)
    new = next((u for u in fakes.music_units() if u != old and u in players), None)
    a_ref = np.mean(before['small'], axis=0)
    b_ref = np.mean(tail['small'], axis=0)
    noise = float(np.mean([np.sqrt(np.mean((f - a_ref) ** 2)) for f in before['small']]))
    times = before['times'][-5:] + after['times']
    frames = before['small'][-5:] + after['small']
    report = oracles.dissolve_report(times, frames, a_ref, b_ref, noise)
    interval = float(np.median(np.diff(after['times'])))
    info('dissolve: %s (capture interval %.0f ms, scene noise %.1f)' % (
        {k: report[k] for k in ('duration', 'mixes', 'blank')}, 1000 * interval, noise))
    duration = report['duration']
    check('D1 on Now the room change cross-dissolves over 0.6-1.5 s (measured @@ s)'.replace(
        '@@', '%.2f' % duration if duration is not None else 'none'),
        duration is not None and oracles.DISSOLVE_S[0] <= duration <= oracles.DISSOLVE_S[1] and report['mixes'] >= 3, report)
    check('D2 no frame of the change is black, blank or the bare window background', not report['blank'] and
          report['left'] is not None, report['blank'][:6])

    # ---- the music crossover
    samples = []
    for t, states in before['polls'] + after['polls'] + tail['polls']:
        samples.append((t, {u: effective(s) for u, s in states.items()}))
    started = None
    for t, states in after['polls'] + tail['polls']:
        state = states.get(new) if new else None
        if state and (state.get('playback-time') or 0) > 0 and not state.get('idle-active'):
            started = t
            break
    new_level = max((r.get(new) or 0 for _, r in samples), default=0) if new else 0
    levels = {old: old_level or 1., new: new_level or 1.}
    if new is None:
        for name in ('X1 the music crosses over with no silent gap longer than the new stream\'s start-up, never both at full level',
                     'X2 the old music fades out (no cut from full level)', 'X3 the fade length matches the dissolve'):
            check(name, False, 'no new music player started: %s' % fakes.spawns()[-3:])
    else:
        cross = oracles.crossover_report(samples, old, new, enter_at, levels, started)
        info('crossover: %s' % cross)
        check('X1 the music crosses over with no silent gap longer than the new stream\'s start-up, never both at full level',
              oracles.crossover_ok(cross), cross)
        check('X2 the old music fades out (no cut from full level)', cross['fade_out'] is not None and
              cross['fade_out']['intermediate'] >= 2, cross['fade_out'])
        check('X3 the fade length matches the dissolve', oracles.fade_matches(cross['fade_out'], duration) and
              oracles.fade_matches(cross['fade_in'], duration), (cross['fade_out'], cross['fade_in'], duration))

    # ---- a failing new source keeps the old one
    step('failing source')
    current = rig.current_unit()
    current_player = rig.player(current) if current else None
    level0 = effective(current_player.state()) if current_player else None
    room0 = (env.controller.active or {}).get('name')
    rig.enter_cli('northern-quiet')
    env.settle(1.)
    wait(env, lambda: not env.controller.transition, 20.)
    env.pump(3.)
    state = current_player.state() if current_player else None
    level1 = effective(state)
    room1 = (env.controller.active or {}).get('name')
    alive = [u for u in fakes.music_units() if (fakes.work / 'units' / u).exists()]
    check('X4 when the new stream fails the old music keeps playing at its level and the room stays (previous state kept)',
          current is not None and level0 and level1 is not None and level1 >= .9 * level0 and room1 == room0 and
          alive == [current], (current, level0, level1, room0, room1, alive))

    # ---- reduced motion: immediate
    step('reduced motion change')
    env.service.execute('settings', {'values': {'reduced_motion': True}})
    env.pump(2.)
    rig.ensure_now()
    before = scene.capture(1.2, box, None, small=True)
    rig.enter_cli('atomic-lounge')
    after = scene.capture(5., box, None, small=True)
    wait(env, lambda: not env.controller.transition, 15.)
    env.pump(2.)
    tail = scene.capture(1., box, None, small=True)
    a_ref, b_ref = np.mean(before['small'], axis=0), np.mean(tail['small'], axis=0)
    noise = max(1., float(np.mean([np.sqrt(np.mean((f - a_ref) ** 2)) for f in before['small']])))
    report = oracles.dissolve_report(before['times'][-3:] + after['times'] + tail['times'],
                                     before['small'][-3:] + after['small'] + tail['small'], a_ref, b_ref, noise)
    interval = float(np.median(np.diff(after['times'])))
    check('D3 with reduced motion the room change is immediate (no dissolve, no blank frame)',
          oracles.immediate_ok(report, interval), dict(report, interval=round(interval, 3)))
    env.service.execute('settings', {'values': {'reduced_motion': False}})


# ------------------------------------------------------------------------------------------------- child runner

MAPPINGS = {
    'light': {'lautfm-electro-swing': 'dynamics.flac', 'lautfm-nightcore': 'clicks.flac',
              'dark-academia-piano': 'steady.flac', 'truckersfm': 'steady.flac', 'somafm-drone-zone': 'steady.flac',
              'somafm-secret-agent': 'steady.flac', 'ylex': 'steady.flac', 'radio-rivendell': 'steady.flac'},
    'season': {'somafm-christmas-lounge': 'steady.flac', 'yle-klassinen': 'steady.flac',
               'yle-radio-suomi': 'steady.flac', '181fm-christmas-soundtracks': 'steady.flac'},
    'change': {'dark-academia-piano': 'steady.flac', 'truckersfm': 'slow-steady.flac',
               'somafm-drone-zone': 'missing.flac', 'somafm-secret-agent': 'steady.flac',
               'lautfm-electro-swing': 'steady.flac'},
}


def run_child(mode, args):
    no_core_dumps()
    faulthandler.enable(all_threads=True)
    sys.path.insert(0, str(HERE.parent))
    work = Path(tempfile.mkdtemp(prefix='o14l-%s-' % mode))
    began = time.monotonic()
    failures = [0]

    def step(text):
        print('STEP %s  @%.1fs' % (text, time.monotonic() - began), flush=True)

    def check(name, ok, detail=''):
        failures[0] += 0 if ok else 1
        print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else '  ' + str(detail)[:600]), flush=True)

    def info(text):
        print('INFO ' + text, flush=True)

    audio = work / 'audio'
    audio.mkdir()
    make_audio(audio)
    server = Server(audio, delays={'slow-steady.flac': .8}, missing=('missing.flac',))
    server.folder = audio
    write_catalogue(work / 'catalogue.json', server.base, MAPPINGS[mode])
    os.environ['LISTENING_HUB_CATALOG'] = str(work / 'catalogue.json')
    fakes = Fakes(work)
    import o6_env
    env = o6_env.Env(__doc__, '/tmp/listening-o14l-acceptance', extra_args={
        '--child': {'default': ''}, '--only': {'default': ''}, '--repo': {'default': ''}})
    try:
        with env:
            hybrid_backend(env)
            window = env.launch(page='rooms')
            rig = Rig(env, window, fakes, server)
            try:
                {'light': light, 'change': change, 'season': season}[mode](rig, check, info, step)
            except Exception as failure:          # an exception is a failed check, the rest still reported
                import traceback
                traceback.print_exc()
                check('E %s child finished its scenario without an exception' % mode, False, repr(failure))
            for window in list(env.app.get_windows()):
                window.close()
            env.pump(.3)
            print('CHECKS-DONE %d failed' % failures[0], flush=True)
    finally:
        fakes.stop_all()
        server.close()
        if not os.environ.get('O14L_KEEP'):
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

    parts = set(filter(None, args.only.split(','))) or set(MODES)
    for mode in MODES:
        if mode not in parts:
            continue
        # A short path: mpv's socket (plus the proxy's '.mpv') must fit a unix socket address (107 bytes).
        runtime = tempfile.mkdtemp(prefix='o14l-', dir='/tmp')
        os.chmod(runtime, 0o700)
        environment = dict(os.environ, PYTHONFAULTHANDLER='1', XDG_RUNTIME_DIR=runtime)
        if mode == 'season':
            environment['LISTENING_HOURS_AT'] = SEASON_PIN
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
    summary['uptime_end'] = uptime()
    (output / 'o14l-acceptance.json').write_text(json.dumps(checks, indent=1))
    (output / 'o14l-summary.json').write_text(json.dumps(summary, indent=1, default=str))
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
