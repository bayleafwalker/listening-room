"""Independent acceptance oracles for O13W (room scenes from WorldWindow releases), criteria 1-4 and 6.

Owned by the O13W acceptance author, written from docs/plans/listening-room-worldwindow-scenes.md alone. The
GUI criteria (3 and 5 in a running window) live in tests/probes/listening-o13w-acceptance.py; criterion 7
(documentation) is a source-text check at the bottom, because documentation has no behaviour.

Black box: the only entry point is the shipped controller, ``python <source>/roomctl.py scene-import|scene-list|
scene-remove`` (what the ``listening-roomctl`` wrapper runs), in a sandbox with its own HOME and XDG_DATA_HOME /
XDG_STATE_HOME / XDG_CONFIG_HOME / XDG_CACHE_HOME and no XDG_RUNTIME_DIR (import needs no session). What a room
shows is read back in a fresh subprocess through ``room_catalogue.rooms()`` and ``ambience.presets()``, the
functions the window itself builds Rooms and Views from. Releases are synthetic and generated here: a tiny FFV1
Matroska master (48 frames, 24 fps, 280x120 = 2.33:1) of moving grey content with four saturated edge markers
(red left, green right, blue top, yellow bottom) so "the whole painting is in frame, not cropped or stretched" can be
measured on the delivered pixels, plus release and review YAML written by hand (PyYAML is not assumed).

Network: criterion 6 is covered by tests/netguard.py (the controller is a Python child started with an explicit
env, which the guard instruments). A new listener is not observable from outside without root tools; not tested.

ASSUMPTIONS where the plan is open (each is also noted at its test):
  * scene-list prints one JSON document (a list, or an object holding the list); an entry is found by a string equal
    to the scene name under the key scene/name/id/slug (or an object keyed by the scene name). The minimum read from it
    is: the scene name, the master's SHA-256 (provenance), some verification-state field (key matching
    verif|valid|state|status|ok|offer|avail), and for a bad scene the same entry carrying a reason of plain words.
  * The delivery is the only video file (.mp4 or .webm) directly in scenes/<scene>/; the images beside it are the
    poster and the still (.png .jpg .jpeg .webp). At least one image is the still (matches master frame 0).
  * Transcoding runs `ffmpeg` found on PATH with the output file as its last argument (the interception shim used for
    the interrupted/failing transcode tests depends on it; a run that never reaches the shim fails with that message).
  * A scene's room view appears in room_catalogue.rooms() as the room's view_id, whose ambience.presets() entry has
    `url` inside scenes/<scene>/; still_available is true when a still exists (the built-in rooms' own field).
"""
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
ROOMCTL = SOURCE / 'roomctl.py'

FRAMES, FPS = 48, 24
SIZE = (280, 120)                     # 2.33:1, not the 16:9 of the room frame
ASPECT = SIZE[0] / SIZE[1]
BUILTIN_ROOMS = ['midnight-library', 'night-drive', 'northern-quiet', 'velvet-circuit', 'after-hours',
                 'atomic-lounge', 'finnish-discoveries', 'wizard-valley', 'long-chant']    # nine; written out, not read from the product
BUNDLED_SCENE, BUNDLED_ROOM = 'long-chant-ritual', 'long-chant'
ROOM = 'midnight-library'
SOURCE_ID = 'truckersfm'              # an existing catalogue source (the Night drive room uses it)
VIDEO = ('.mp4', '.webm')
IMAGES = ('.png', '.jpg', '.jpeg', '.webp')
REAL_FFMPEG = shutil.which('ffmpeg')
MARKERS = ('drawbox=x=0:y=0:w=iw:h=10:color=blue:t=fill,drawbox=x=0:y=ih-10:w=iw:h=10:color=yellow:t=fill,'
           'drawbox=x=0:y=0:w=16:h=ih:color=red:t=fill,drawbox=x=iw-16:y=0:w=16:h=ih:color=lime:t=fill')


def sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def run(args, **kwargs):
    return subprocess.run(args, capture_output=True, text=True, timeout=kwargs.pop('timeout', 240), **kwargs)


def make_master(path, tint='', frames=FRAMES):
    """48 frames, 24 fps, FFV1 in Matroska. `tint` changes the pixels (and so the hash) for a different master."""
    chain = 'format=gray,format=yuv444p,' + (tint + ',' if tint else '') + MARKERS
    result = run([REAL_FFMPEG, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=%dx%d:rate=%d' % (*SIZE, FPS),
                  '-frames:v', str(frames), '-vf', chain, '-c:v', 'ffv1', '-level', '3', str(path)])
    assert result.returncode == 0, result.stderr


def probe(path):
    result = run(['ffprobe', '-v', 'error', '-count_frames', '-select_streams', 'v:0', '-show_entries',
                  'stream=nb_read_frames,r_frame_rate,avg_frame_rate,width,height,codec_name', '-of', 'json', str(path)])
    assert result.returncode == 0, result.stderr
    stream = json.loads(result.stdout)['streams'][0]
    return {'frames': int(stream['nb_read_frames']), 'r': Fraction(stream['r_frame_rate']),
            'avg': Fraction(stream['avg_frame_rate']), 'width': stream['width'], 'height': stream['height'],
            'codec': stream['codec_name']}


def raw(path, vf, pix_fmt, extra=()):
    result = subprocess.run([REAL_FFMPEG, '-v', 'error', '-i', str(path), *extra, '-vf', vf, '-fps_mode', 'passthrough',
                             '-f', 'rawvideo', '-pix_fmt', pix_fmt, '-'], capture_output=True, timeout=120)
    assert result.returncode == 0, result.stderr.decode(errors='replace')
    return result.stdout


# ------------------------------------------------------------------------------------------ measuring pixels

def components(mask, width, height, keep=3, minimum=30):
    """The `keep` largest 4-connected regions of a boolean mask, as bounding boxes (x0, y0, x1, y1, area)."""
    seen, found = bytearray(width * height), []
    for start in range(width * height):
        if seen[start] or not mask[start]:
            continue
        stack, area = [start], 0
        x0 = y0 = 10 ** 9
        x1 = y1 = -1
        seen[start] = 1
        while stack:
            index = stack.pop()
            x, y = index % width, index // width
            area += 1
            x0, x1, y0, y1 = min(x0, x), max(x1, x), min(y0, y), max(y1, y)
            for neighbour in ((index - 1) if x else -1, (index + 1) if x < width - 1 else -1,
                              index - width, index + width):
                if 0 <= neighbour < width * height and not seen[neighbour] and mask[neighbour]:
                    seen[neighbour] = 1
                    stack.append(neighbour)
        found.append((x0, y0, x1, y1, area))
    return sorted((box for box in found if box[4] >= minimum), key=lambda box: -box[4])[:keep]


def painting(frame, width, height):
    """Where the painting is in an RGB24 frame, from the sharp edge markers: ((x0, y0, x1, y1), boxes) or (None, why).

    A delivery may lay the painting over a blurred, enlarged copy of itself, and that copy can hold stronger
    markers than the painting (its top and bottom stripes survive a horizontal cover crop). So every colour keeps
    its few largest regions, and the painting is the SMALLEST set of one region per colour that is geometrically
    a painting: the left and right markers span the full height of the rectangle they bound, the top and bottom
    markers span most of its width. A cropped painting has no such set (its left/right markers are gone); a
    stretched one has such a set with the wrong aspect, which the caller measures.
    """
    import itertools
    pixels = [frame[i:i + 3] for i in range(0, len(frame), 3)]
    tests = {'red': lambda r, g, b: r > 200 and g < 60 and b < 60,
             'green': lambda r, g, b: g > 170 and r < 80 and b < 80,
             'blue': lambda r, g, b: b > 200 and r < 60 and g < 60,
             'yellow': lambda r, g, b: r > 200 and g > 200 and b < 70}
    found = {name: components([test(*p) for p in pixels], width, height) for name, test in tests.items()}
    if not all(found.values()):
        return None, found
    best = None
    for red, green, blue, yellow in itertools.product(found['red'], found['green'], found['blue'], found['yellow']):
        x0, y0, x1, y1 = red[0], blue[1], green[2] + 1, yellow[3] + 1
        w, h = x1 - x0, y1 - y0
        if w <= 0 or h <= 0:
            continue
        side = lambda box: .9 * h <= box[3] - box[1] + 1 <= 1.1 * h
        span = lambda box: .7 * w <= box[2] - box[0] + 1 <= 1.05 * w
        if side(red) and side(green) and span(blue) and span(yellow) and red[0] < green[0] and blue[1] < yellow[1]:
            if best is None or w * h < best[0]:
                best = (w * h, (x0, y0, x1, y1), dict(red=red, green=green, blue=blue, yellow=yellow))
    if best is None:
        return None, found
    return best[1], best[2]


def reduced(path, index=0, extra=()):
    """Frame `index` of a video or image as RGB24, scaled to at most 320 wide: (bytes, width, height, native size)."""
    info = probe(path)
    width = min(info['width'], 320)
    height = max(1, round(info['height'] * width / info['width']))
    select = '' if index == 0 else 'select=eq(n\\,%d),' % index
    data = raw(path, select + 'scale=%d:%d:flags=area' % (width, height), 'rgb24', extra)[:width * height * 3]
    return data, width, height, (info['width'], info['height'])


def gray_frames(path, crop, size=(140, 60)):
    """Every frame of `path`, cropped to `crop` (native x, y, w, h, or None) and scaled to `size`, as gray bytes."""
    vf = ('crop=%d:%d:%d:%d,' % (crop[2], crop[3], crop[0], crop[1]) if crop else '') + \
        'scale=%d:%d:flags=area,format=gray' % size
    data = raw(path, vf, 'gray')
    step = size[0] * size[1]
    return [data[i:i + step] for i in range(0, len(data) - step + 1, step)]


def distance(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


# ----------------------------------------------------------------------------------------------- the sandbox

class Sandbox:
    """A checkout, a master, and an isolated HOME/XDG for the controller."""

    def __init__(self, test):
        self.dir = Path(tempfile.mkdtemp(prefix='o13w-'))
        test.addCleanup(shutil.rmtree, self.dir, True)
        self.home = self.dir / 'home'
        self.data, self.state = self.dir / 'data', self.dir / 'state'
        for folder in (self.home, self.data, self.state, self.dir / 'config', self.dir / 'cache'):
            folder.mkdir()
        self.checkout = self.dir / 'ww'
        (self.checkout / 'releases').mkdir(parents=True)
        (self.checkout / 'records').mkdir()
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ('WAYLAND_DISPLAY', 'DISPLAY', 'DBUS_SESSION_BUS_ADDRESS', 'XDG_RUNTIME_DIR')}
        self.env.update(HOME=str(self.home), XDG_DATA_HOME=str(self.data), XDG_STATE_HOME=str(self.state),
                        XDG_CONFIG_HOME=str(self.dir / 'config'), XDG_CACHE_HOME=str(self.dir / 'cache'),
                        PYTHONPATH=os.pathsep.join(filter(None, [str(SOURCE), os.environ.get('PYTHONPATH', '')])),
                        PYTHONDONTWRITEBYTECODE='1')
        self.env.setdefault('LISTENING_HUB_CATALOG', str(SOURCE / 'catalogue.json'))    # the source list rooms use
        self.scenes = self.data / 'listening-hub' / 'scenes'

    # synthetic release -------------------------------------------------------------------------------------
    def release(self, master, scene='harbour-dusk', digest=None, promoted='2026-12-01', *, release_schema=None,
                record_schema=None, decision='promote', record_scene=None, record_digest=None, record_sha=None,
                release_sha=None, record_key='record', record_rel=None, extras=True, omit=(), write_record=True,
                release_scene=None):
        sha = sha256(master)
        digest = digest or hashlib.sha256(b'digest ' + sha.encode()).hexdigest()
        record_rel = record_rel or 'records/%s.yaml' % scene
        lines = ['schema: %s' % (release_schema or 'worldwindow.release/v1'),
                 'scene: %s' % (release_scene or scene), 'scene_digest: %s' % digest,
                 'master_sha256: %s' % (release_sha or sha), '%s: %s' % (record_key, record_rel),
                 'promoted: %s' % promoted]
        if extras:
            lines += ['curator: someone', 'notes: "free text, with: colons"', 'gates: {loop: pass, seam: [1, 2, 3]}',
                      'future_field:', '  nested: true']
        lines = [l for l in lines if l.split(':')[0] not in omit]
        release = self.checkout / 'releases' / ('%s.yaml' % scene)
        release.write_text('\n'.join(lines) + '\n')
        record = ['schema: %s' % (record_schema or 'worldwindow.review/v1'), 'decision: %s' % decision,
                  'scene: %s' % (record_scene or scene), 'scene_digest: %s' % (record_digest or digest),
                  'master_sha256: %s' % (record_sha or sha)]
        if extras:
            record += ['reviewer: someone', 'reasons: [a, b]', 'extra: {x: 1}']
        text = '\n'.join(record) + '\n'
        if write_record:
            target = self.checkout / record_rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        return release, text

    def roomctl(self, *args, env=None, **kwargs):
        return run([sys.executable, str(ROOMCTL), *map(str, args)], env=env or self.env, **kwargs)

    def import_(self, release, master, *flags, env=None):
        return self.roomctl('scene-import', release, '--master', master, *flags, env=env)

    def tree(self):
        """Every path under XDG_DATA_HOME (relative), as a sorted list."""
        return sorted(str(p.relative_to(self.data)) for p in self.data.rglob('*'))

    def scene_files(self):
        return sorted(str(p.relative_to(self.data)) for p in self.scenes.rglob('*') if p.is_file()) \
            if self.scenes.exists() else []

    def view(self):
        """(rooms, presets) as the app builds them, read in a fresh process with this sandbox's environment."""
        code = ('import json, ambience, room_catalogue\n'
                'print(json.dumps({"rooms": room_catalogue.rooms(), "presets": ambience.presets()}, default=str))')
        result = run([sys.executable, '-c', code], env=self.env)
        assert result.returncode == 0, 'room_catalogue.rooms()/ambience.presets() failed:\n' + result.stderr[-2000:]
        data = json.loads(result.stdout.splitlines()[-1])
        return data['rooms'], data['presets']

    def scene_list(self):
        result = self.roomctl('scene-list')
        assert result.returncode == 0, 'scene-list exit %s: %s' % (result.returncode, result.stderr)
        return json.loads(result.stdout)


def leaves(value, path=()):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from leaves(item, path + (str(key),))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from leaves(item, path + (str(index),))
    else:
        yield path, value


def find_entry(data, scene):
    """The scene-list entry for `scene` (see the ASSUMPTIONS), or None."""
    found = []

    def walk(value):
        if isinstance(value, dict):
            if any(isinstance(value.get(key), str) and value.get(key) == scene for key in ('scene', 'name', 'id', 'slug')):
                found.append(value)
            elif isinstance(value.get(scene), dict):
                found.append(value[scene])
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(data)
    return found[0] if found else None


STATE_KEY = re.compile(r'verif|valid|state|status|ok|offer|avail', re.I)
REASON = re.compile(r'sha|checksum|hash|digest|mismatch|differ|match|missing|changed|modified|tamper|not found|no longer',
                    re.I)


def good_state(entry):
    """True when the entry's state fields say verified: any boolean state field must be true (`verified: true`);
    with no boolean, the string states must be in the verified vocabulary (ready counts)."""
    states = [v for path, v in leaves(entry) if STATE_KEY.search(path[-1]) and isinstance(v, (bool, str))]
    flags = [v for v in states if isinstance(v, bool)]
    if flags:
        return all(flags) and not any(isinstance(v, str) and re.match(r'(fail|bad|damag|tamper|missing|mismatch|invalid|not|un)', v, re.I)
                                      for v in states)
    return bool(states) and all(re.match(r'(ok|verified|valid|offered|available|good|pass|true|yes|ready)', v, re.I) for v in states)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not REAL_FFMPEG or not shutil.which('ffprobe'):
            raise AssertionError('ffmpeg and ffprobe are required on PATH (nix develop / scripts/listening-dev.sh test)')
        cls.tmp = Path(tempfile.mkdtemp(prefix='o13w-masters-'))
        cls.master = cls.tmp / 'master-a.mkv'
        cls.master_b = cls.tmp / 'master-b.mkv'
        make_master(cls.master)
        make_master(cls.master_b, tint='eq=brightness=0.08')
        assert probe(cls.master)['frames'] == FRAMES

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def sandbox(self):
        return Sandbox(self)

    def imported(self, *flags, scene='harbour-dusk', master=None):
        box = self.sandbox()
        master = master or self.master
        release, _ = box.release(master, scene)
        result = box.import_(release, master, *flags)
        self.assertEqual(result.returncode, 0, 'import failed: ' + result.stderr + result.stdout)
        return box, release, master


# ------------------------------------------------------------------------------------------ criterion 1

class VerificationTests(Base):
    """Every disagreement is refused with one plain line and writes nothing."""

    def refused(self, why, pattern, build, **kwargs):
        box = self.sandbox()
        release, master = build(box)
        before = box.tree()
        result = box.import_(release, master, *kwargs.get('flags', ()))
        text = (result.stderr + result.stdout).strip()
        lines = [line for line in text.splitlines() if line.strip()]
        self.assertNotEqual(result.returncode, 0, why + ': import succeeded')
        self.assertEqual(len(lines), 1, why + ': expected exactly one plain-language line, got:\n' + text)
        self.assertNotIn('Traceback', text, why)
        self.assertRegex(text, re.compile(pattern, re.I), why + ': the line does not name what disagreed: ' + text)
        self.assertEqual(box.scene_files(), [], why + ': a partial scene was left behind')
        self.assertEqual(box.tree(), before, why + ': XDG_DATA_HOME changed')
        self.assertEqual(find_entry(box.scene_list(), 'harbour-dusk'), None, why + ': scene-list offers it')
        return box

    def case(self, why, pattern, **release_args):
        self.refused(why, pattern, lambda box: (box.release(self.master, **release_args)[0], self.master))

    def test_release_schema(self):
        self.case('release schema v2', r'schema', release_schema='worldwindow.release/v2')
        self.case('release schema of another kind', r'schema', release_schema='worldwindow.review/v1')

    def test_record_schema(self):
        self.case('record schema', r'schema', record_schema='worldwindow.review/v2')

    def test_decision(self):
        self.case('decision hold', r'decision|promote|hold', decision='hold')
        self.case('decision reject', r'decision|promote|reject', decision='reject')
        self.case('no decision at all', r'decision|promote', decision='')

    def test_record_disagrees(self):
        self.case('scene differs', r'scene', record_scene='another-scene')
        self.case('scene_digest differs', r'digest', record_digest='0' * 64)
        self.case('record master_sha256 differs', r'sha|master|checksum|hash', record_sha='1' * 64)

    def test_master_bytes_do_not_match(self):
        def build(box):
            master = box.dir / 'flipped.mkv'
            data = bytearray(self.master.read_bytes())
            data[len(data) // 2] ^= 0x01
            master.write_bytes(data)
            return box.release(self.master)[0], master      # release and record both name the original's hash
        self.refused('one flipped bit in the master', r'sha|master|checksum|hash|bytes|match', build)

        def other(box):
            return box.release(self.master)[0], self.master_b
        self.refused('a different master than the release names', r'sha|master|checksum|hash|match', other)

        def missing(box):
            return box.release(self.master)[0], box.dir / 'absent.mkv'
        self.refused('no such master file', r'master|found|exist|file|no such', missing)

    def test_release_incomplete(self):
        for key in ('scene_digest', 'master_sha256', 'record', 'scene'):
            self.case('release without %s' % key, re.escape(key) + r'|missing|required|record|scene', omit=(key,))

    def test_record_missing(self):
        self.case('the named record does not exist', r'record|found|exist|missing', write_record=False)

    def test_record_escapes_checkout(self):
        """A valid record outside the checkout, named three ways. Only containment can refuse these."""
        def outside(box, how):
            sha = sha256(self.master)
            digest = hashlib.sha256(b'd').hexdigest()
            target = box.dir / 'elsewhere' / 'review.yaml'
            target.parent.mkdir()
            target.write_text('schema: worldwindow.review/v1\ndecision: promote\nscene: harbour-dusk\n'
                              'scene_digest: %s\nmaster_sha256: %s\n' % (digest, sha))
            if how == 'dotdot':
                rel = '../elsewhere/review.yaml'
            elif how == 'absolute':
                rel = str(target)
            else:
                link = box.checkout / 'records' / 'link.yaml'
                link.symlink_to(target)
                rel = 'records/link.yaml'
            release, _ = box.release(self.master, digest=digest, record_rel=rel, write_record=False)
            return release, self.master
        for how in ('dotdot', 'absolute', 'symlink'):
            with self.subTest(how=how):
                self.refused('record path escaping by ' + how, r'record|checkout|outside|inside|escape|path',
                             lambda box, how=how: outside(box, how))

    def test_scene_name_is_one_path_component(self):
        """Not stated in the plan, needed by it: `scene` becomes a directory under scenes/. See 'Acceptance revisions'."""
        for scene in ('../escape', 'a/b', '/abs', '..', ''):
            with self.subTest(scene=scene):
                box = self.sandbox()
                release, _ = box.release(self.master, scene='harbour-dusk', release_scene=scene or "''",
                                         record_scene=scene or "''")
                before = box.tree()
                result = box.import_(release, self.master)
                self.assertNotEqual(result.returncode, 0, 'a scene named %r was accepted' % scene)
                self.assertEqual(box.tree(), before)
                self.assertFalse((box.dir / 'escape').exists() or (box.data / 'escape').exists())
                self.assertNotIn('Traceback', result.stderr)

    def test_unknown_extra_keys_are_ignored(self):
        box = self.sandbox()
        release, _ = box.release(self.master, extras=True)
        result = box.import_(release, self.master)
        self.assertEqual(result.returncode, 0, 'extra keys in release and record must be ignored: ' + result.stderr)

    def test_flags_are_checked_before_writing(self):
        box = self.sandbox()
        release, _ = box.release(self.master)
        before = box.tree()
        for flags in (('--room', 'no-such-room'), ('--new-room', 'Dusk'), ('--new-room', 'Dusk', '--source', 'no-such-source')):
            result = box.import_(release, self.master, *flags)
            self.assertNotEqual(result.returncode, 0, 'flags %s accepted' % (flags,))
            self.assertEqual(box.tree(), before, 'flags %s left something behind' % (flags,))
        self.assertNotIn('Traceback', result.stderr)


# ------------------------------------------------------------------------------------------ interrupted or failing

class Shim:
    """An `ffmpeg` first on PATH. For a transcode (video file as the last argument) it writes partial bytes and
    fails or hangs; every other call goes to the real ffmpeg."""

    def __init__(self, box, mode):
        self.dir = box.dir / 'shim'
        self.dir.mkdir()
        self.log = box.dir / 'shim.log'
        script = self.dir / 'ffmpeg'
        script.write_text('#!%s\nimport os, sys, time\nargs = sys.argv[1:]\nout = args[-1] if args else ""\n'
                          'if os.path.splitext(out)[1].lower() in (".mp4", ".webm", ".mkv", ".m4v", ".mov"):\n'
                          '    open(out, "wb").write(b"partial" * 1000)\n'
                          '    open(%r, "a").write("transcode " + out + "\\n")\n'
                          '    if %r == "fail":\n'
                          '        sys.stderr.write("ffmpeg: simulated failure\\n")\n'
                          '        sys.exit(1)\n'
                          '    time.sleep(120)\n'
                          'os.execv(%r, [%r] + args)\n' % (sys.executable, str(self.log), mode, REAL_FFMPEG, REAL_FFMPEG))
        script.chmod(0o755)
        self.env = dict(box.env, PATH=str(self.dir) + os.pathsep + box.env.get('PATH', ''))

    def reached(self):
        return self.log.exists() and 'transcode' in self.log.read_text()


class InterruptionTests(Base):
    def test_failing_transcode_leaves_no_scene(self):
        box = self.sandbox()
        release, _ = box.release(self.master)
        shim = Shim(box, 'fail')
        result = box.import_(release, self.master, env=shim.env)
        self.assertTrue(shim.reached(), 'the transcode never ran through `ffmpeg` on PATH (see ASSUMPTIONS); cannot judge')
        self.assertNotEqual(result.returncode, 0, 'a failed transcode was reported as success')
        self.assertNotIn('Traceback', result.stderr)
        self.assertEqual(box.scene_files(), [], 'partial files left under scenes/')
        self.assertEqual(find_entry(box.scene_list(), 'harbour-dusk'), None)
        again = box.import_(release, self.master)           # and a clean retry still works
        self.assertEqual(again.returncode, 0, again.stderr)

    def test_interrupt_leaves_no_scene_and_keeps_the_old_one(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=sig.name):
                box, release_a, _ = self.imported()
                before = {p: sha256(box.data / p) for p in box.scene_files()}
                release_b, _ = box.release(self.master_b, promoted='2026-12-02')
                shim = Shim(box, 'hang')
                process = subprocess.Popen([sys.executable, str(ROOMCTL), 'scene-import', str(release_b), '--master',
                                            str(self.master_b)], env=shim.env, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, text=True, start_new_session=True)
                try:
                    deadline = time.monotonic() + 90
                    while not shim.reached() and process.poll() is None and time.monotonic() < deadline:
                        time.sleep(.05)
                    self.assertTrue(shim.reached(), 'never reached the transcode (see ASSUMPTIONS); exit %s' % process.poll())
                    process.send_signal(sig)
                    try:
                        process.communicate(timeout=30)
                    except subprocess.TimeoutExpired:
                        self.fail('the importer did not stop within 30 s of %s' % sig.name)
                finally:
                    with_group = process.pid
                    try:
                        os.killpg(with_group, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                self.assertEqual({p: sha256(box.data / p) for p in box.scene_files()}, before,
                                 'the earlier scene changed, or partial files appeared, after %s' % sig.name)
                entry = find_entry(box.scene_list(), 'harbour-dusk')
                self.assertTrue(entry and good_state(entry), 'the earlier scene is no longer a verified scene')

    def test_failing_replacement_keeps_the_old_scene(self):
        box, _, _ = self.imported()
        before = {p: sha256(box.data / p) for p in box.scene_files()}
        release_b, _ = box.release(self.master_b, promoted='2026-12-02')
        shim = Shim(box, 'fail')
        result = box.import_(release_b, self.master_b, env=shim.env)
        self.assertTrue(shim.reached(), 'the transcode never ran through `ffmpeg` on PATH')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual({p: sha256(box.data / p) for p in box.scene_files()}, before)


# ------------------------------------------------------------------------------------------ criterion 2

class DeliveryTests(Base):
    def delivered(self):
        box, release, master = self.imported()
        folder = box.scenes / 'harbour-dusk'
        self.assertTrue(folder.is_dir(), 'no %s' % folder)
        return box, release, master, folder

    def video(self, folder):
        videos = [p for p in folder.iterdir() if p.suffix.lower() in VIDEO]
        self.assertTrue(videos, 'no delivery video (.mp4/.webm) in %s: %s' % (folder, sorted(p.name for p in folder.iterdir())))
        return max(videos, key=lambda p: p.stat().st_size)

    def test_files(self):
        _, _, _, folder = self.delivered()
        names = sorted(p.name for p in folder.iterdir())
        self.assertTrue((folder / 'provenance.json').is_file(), names)
        images = [p for p in folder.iterdir() if p.suffix.lower() in IMAGES]
        self.assertGreaterEqual(len(images), 2, 'poster and still expected, got ' + str(names))
        self.assertTrue(all(p.stat().st_size > 500 for p in images))
        video = self.video(folder)
        self.assertGreater(video.stat().st_size, 1000)
        self.assertNotEqual(probe(video)['codec'], 'ffv1', 'the delivery must be a playable codec, not the lossless master')

    def test_frames_and_rate_equal_the_master(self):
        _, _, master, folder = self.delivered()
        want, got = probe(master), probe(self.video(folder))
        self.assertEqual(want['frames'], FRAMES)
        self.assertEqual(got['frames'], FRAMES, 'delivered frame count differs from the master (a repeated or dropped frame at the seam)')
        self.assertEqual(got['avg'], Fraction(FPS), 'delivered average frame rate %s' % got['avg'])
        self.assertEqual(got['r'], Fraction(FPS), 'delivered r_frame_rate %s' % got['r'])

    def test_whole_painting_in_frame_without_bars_and_frames_are_the_masters(self):
        _, _, master, folder = self.delivered()
        video = self.video(folder)
        data, width, height, (native_w, native_h) = reduced(video)
        rect, boxes = painting(data, width, height)
        self.assertIsNotNone(rect, 'the four edge markers are not all in the delivered frame (painting cropped?): %s' % boxes)
        x0, y0, x1, y1 = rect
        self.assertAlmostEqual((x1 - x0) / (y1 - y0), ASPECT, delta=ASPECT * .06,
                               msg='the painting is stretched or squeezed: %dx%d in a %dx%d frame' % (x1 - x0, y1 - y0, width, height))
        self.assertGreaterEqual(boxes['red'][3] - boxes['red'][1] + 1, .9 * (y1 - y0), 'left marker does not span the painting')
        self.assertGreaterEqual(boxes['blue'][2] - boxes['blue'][0] + 1, .7 * (x1 - x0), 'top marker does not span the painting')
        # No hard black bar: every band of the frame outside the painting is filled.
        luma = [(data[i] * 299 + data[i + 1] * 587 + data[i + 2] * 114) // 1000 for i in range(0, len(data), 3)]
        bands = {'top': [(x, y) for y in range(0, y0) for x in range(width)],
                 'bottom': [(x, y) for y in range(y1, height) for x in range(width)],
                 'left': [(x, y) for y in range(height) for x in range(0, x0)],
                 'right': [(x, y) for y in range(height) for x in range(x1, width)]}
        for name, pixels in bands.items():
            if len(pixels) < 3 * max(width, height):                      # under 3 px thick: not a bar
                continue
            dark = sum(1 for x, y in pixels if luma[y * width + x] <= 16)
            self.assertLess(dark / len(pixels), .8, 'a near-black bar on the %s (%d%% of it) in %dx%d' % (
                name, 100 * dark / len(pixels), width, height))
        edge_rows = [range(width), range((height - 1) * width, height * width)]
        if y0 > 2:
            self.assertGreater(max(luma[i] for i in edge_rows[0]), 16, 'the top edge row is uniformly near-black')
        if y1 < height - 2:
            self.assertGreater(max(luma[i] for i in edge_rows[1]), 16, 'the bottom edge row is uniformly near-black')
        # The frames are the master's frames, in order, at both ends included.
        crop = (round(x0 * native_w / width), round(y0 * native_h / height),
                round((x1 - x0) * native_w / width), round((y1 - y0) * native_h / height))
        delivered = gray_frames(video, crop)
        original = gray_frames(master, None)
        self.assertEqual((len(delivered), len(original)), (FRAMES, FRAMES))
        self.assertLess(distance(delivered[0], original[0]), 14, 'the first delivered frame is not close to master frame 0')
        self.assertLess(distance(delivered[-1], original[-1]), 14, 'the last delivered frame is not close to the last master frame')
        self.assertGreater(distance(delivered[-1], original[0]), distance(delivered[-1], original[-1]) + 3,
                           'the last delivered frame looks like a duplicate of frame 0 (the seam frame must not be repeated)')
        for k, frame in enumerate(delivered):
            nearest = min(range(FRAMES), key=lambda j: distance(frame, original[j]))
            self.assertLessEqual(abs(nearest - k), 1, 'delivered frame %d is nearest master frame %d (dropped or repeated frames)' % (k, nearest))

    def test_still_is_master_frame_zero_and_poster_is_an_image(self):
        _, _, master, folder = self.delivered()
        original = gray_frames(master, None)[0]
        distances = []
        for image in (p for p in folder.iterdir() if p.suffix.lower() in IMAGES):
            data, width, height, _ = reduced(image)
            self.assertGreater(max(data), 40, '%s is blank' % image.name)
            rect, _ = painting(data, width, height)
            if rect is None:
                continue
            native_w, native_h = probe(image)['width'], probe(image)['height']
            x0, y0, x1, y1 = rect
            crop = (round(x0 * native_w / width), round(y0 * native_h / height),
                    round((x1 - x0) * native_w / width), round((y1 - y0) * native_h / height))
            distances.append(distance(gray_frames(image, crop)[0], original))
        self.assertTrue(distances and min(distances) < 14,
                        'no image beside the delivery is the master frame 0 with the whole painting (distances %s)' % distances)

    def test_provenance(self):
        box, release, master, folder = self.delivered()
        text = (folder / 'provenance.json').read_text()
        data = json.loads(text)
        found = list(leaves(data))
        sha = sha256(master)
        digest = hashlib.sha256(b'digest ' + sha.encode()).hexdigest()
        by_key = lambda pattern: [(p, v) for p, v in found if re.search(pattern, '/'.join(p), re.I)]
        self.assertTrue(any(v == 'harbour-dusk' for _, v in by_key('scene')), 'scene name')
        self.assertTrue(any(v == digest for _, v in by_key('scene_digest')), 'release scene_digest')
        self.assertTrue(any(v == sha for _, v in by_key('master')), 'the master SHA-256 under a key naming the master')
        self.assertIn('2026-12-01', text, 'the release date `promoted`')
        self.assertTrue(any(v == 'promote' for _, v in by_key('decision')), 'the record decision')
        self.assertTrue(any(isinstance(v, str) and 'records/harbour-dusk.yaml' in v for _, v in found), 'the record path')
        self.assertTrue(any(v == sha256(self.video(folder)) for _, v in by_key('deliver|video|output')),
                        'the SHA-256 of the delivery file, under a key naming the delivery')
        self.assertTrue(any(re.search(r'ffmpeg', ' '.join(map(str, v)) if isinstance(v, list) else str(v))
                            for _, v in by_key('command|transcode|argv|cmd')), 'the transcode command (naming ffmpeg)')
        self.assertTrue(any(re.search(r'\d+\.\d+', str(v)) for _, v in by_key('ffmpeg')) or
                        any(re.search(r'ffmpeg version \S*\d', str(v)) for _, v in found), 'the ffmpeg version')

    def test_reimport_is_a_no_op_that_says_so(self):
        box, release, master, folder = self.delivered()
        before = {p: (sha256(box.data / p), (box.data / p).stat().st_mtime_ns, (box.data / p).stat().st_ino)
                  for p in box.scene_files()}
        result = box.import_(release, master)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout + result.stderr, r'(?i)already|no-op|no op|unchanged|up to date|nothing to do')
        after = {p: (sha256(box.data / p), (box.data / p).stat().st_mtime_ns, (box.data / p).stat().st_ino)
                 for p in box.scene_files()}
        self.assertEqual(after, before, 're-import rewrote files')
        self.assertEqual(len([e for e in leaves(box.scene_list()) if e[1] == 'harbour-dusk']) >= 1, True)

    def test_newer_release_replaces_atomically(self):
        box, _, _, folder = self.delivered()
        old = (folder / 'provenance.json').read_bytes()
        release_b, _ = box.release(self.master_b, promoted='2026-12-02')
        violations, stop = [], threading.Event()

        def watch():
            strikes = 0
            while not stop.is_set():
                try:
                    if not folder.is_dir():
                        raise FileNotFoundError('the scene directory is absent')
                    first = (folder / 'provenance.json').read_bytes()
                    files = [p for p in folder.iterdir() if p.suffix.lower() in VIDEO]
                    digest = sha256(files[0])
                    second = (folder / 'provenance.json').read_bytes()
                    ok = first != second or digest in first.decode()
                    problem = None if ok else 'provenance does not match the delivery beside it'
                except (FileNotFoundError, IndexError, NotADirectoryError, ValueError) as failure:
                    problem = 'torn view: %r' % failure
                strikes = strikes + 1 if problem else 0
                if strikes >= 3:
                    violations.append(problem)
                    strikes = 0
                time.sleep(.002)
        thread = threading.Thread(target=watch)
        thread.start()
        try:
            result = box.import_(release_b, self.master_b)
        finally:
            stop.set()
            thread.join()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(violations, [], 'the replacement was visible half done: %s' % violations[:3])
        new = (folder / 'provenance.json').read_bytes()
        self.assertNotEqual(new, old)
        self.assertIn(sha256(self.master_b), new.decode(), 'the newer release is what is now delivered')
        self.assertIn(sha256(self.video(folder)), new.decode())
        self.assertEqual(probe(self.video(folder))['frames'], FRAMES)
        scenes = [e for e in [find_entry(box.scene_list(), 'harbour-dusk')] if e]
        self.assertEqual(len(scenes), 1)
        self.assertEqual(len([p for p in box.scenes.iterdir()]), 1, 'staging or old copies left beside the scene: %s' %
                         sorted(p.name for p in box.scenes.iterdir()))


# ------------------------------------------------------------------------------------------ criterion 3 and 4

def under(path, folder):
    try:
        return os.path.realpath(path).startswith(os.path.realpath(folder) + os.sep)
    except (TypeError, ValueError):
        return False


class UseTests(Base):
    def baseline(self, box):
        rooms, presets = box.view()
        self.assertEqual([r['id'] for r in rooms], BUILTIN_ROOMS)
        return rooms, presets

    def scene_presets(self, box, presets, scene='harbour-dusk'):
        return [p for p in presets if under(p.get('url'), box.scenes / scene)]

    def test_without_flags_the_scene_is_only_offered_in_views(self):
        box = self.sandbox()
        rooms0, presets0 = self.baseline(box)
        release, _ = box.release(self.master)
        self.assertEqual(box.import_(release, self.master).returncode, 0)
        rooms, presets = box.view()
        self.assertEqual(rooms, rooms0, 'importing without --room/--new-room changed the Rooms')
        offered = self.scene_presets(box, presets)
        self.assertEqual(len(offered), 1, 'the scene is not offered once in Views: %s' % [p.get('id') for p in presets])
        self.assertTrue(Path(offered[0]['url']).is_file())
        self.assertEqual([p['id'] for p in presets if p['id'] != offered[0]['id']], [p['id'] for p in presets0],
                         'built-in views changed')

    def test_room_flag_puts_the_scene_first_for_that_room_only(self):
        box = self.sandbox()
        rooms0, _ = self.baseline(box)
        release, _ = box.release(self.master)
        result = box.import_(release, self.master, '--room', ROOM)
        self.assertEqual(result.returncode, 0, result.stderr)
        rooms, presets = box.view()
        self.assertEqual([r['id'] for r in rooms], BUILTIN_ROOMS, 'no room may be added')
        before = next(r for r in rooms0 if r['id'] == ROOM)
        mine = next(r for r in rooms if r['id'] == ROOM)
        self.assertNotEqual(mine['view_id'], before['view_id'], 'the room still shows its built-in view')
        view = next(p for p in presets if p['id'] == mine['view_id'])
        self.assertTrue(under(view['url'], box.scenes / 'harbour-dusk') and Path(view['url']).is_file(), view)
        self.assertTrue(mine['still_available'], 'no still for reduced motion (still_available)')
        self.assertTrue(mine.get('poster_path') and Path(mine['poster_path']).is_file(), 'no poster for the room card')
        self.assertEqual([r for r in rooms if r['id'] != ROOM], [r for r in rooms0 if r['id'] != ROOM],
                         'another room changed')
        self.assertEqual(mine['source_id'], before['source_id'])

    def test_new_room_after_the_built_in_rooms(self):
        box = self.sandbox()
        rooms0, _ = self.baseline(box)
        release, _ = box.release(self.master)
        result = box.import_(release, self.master, '--new-room', 'Harbour dusk', '--source', SOURCE_ID)
        self.assertEqual(result.returncode, 0, result.stderr)
        rooms, presets = box.view()
        self.assertEqual(len(rooms), len(BUILTIN_ROOMS) + 1, [r['id'] for r in rooms])
        self.assertEqual(rooms[:len(BUILTIN_ROOMS)], rooms0, 'the built-in rooms changed or moved')
        new = rooms[len(BUILTIN_ROOMS)]
        self.assertEqual(new['name'], 'Harbour dusk')
        self.assertEqual(new['source_id'], SOURCE_ID)
        self.assertTrue(new['available'], 'the new room is not available')
        view = next(p for p in presets if p['id'] == new['view_id'])
        self.assertTrue(under(view['url'], box.scenes / 'harbour-dusk'), view)
        self.assertTrue(new['still_available'])
        self.assertNotIn(new['id'], BUILTIN_ROOMS)

    def test_remove_restores_everything(self):
        for flags in ((), ('--room', ROOM), ('--new-room', 'Harbour dusk', '--source', SOURCE_ID)):
            with self.subTest(flags=flags):
                box = self.sandbox()
                rooms0, presets0 = self.baseline(box)
                release, _ = box.release(self.master)
                self.assertEqual(box.import_(release, self.master, *flags).returncode, 0)
                self.assertTrue(find_entry(box.scene_list(), 'harbour-dusk'))
                result = box.roomctl('scene-remove', 'harbour-dusk')
                self.assertEqual(result.returncode, 0, result.stderr)
                rooms, presets = box.view()
                self.assertEqual(rooms, rooms0, 'a room still shows the scene, or the local room is still there')
                self.assertEqual(presets, presets0)
                self.assertEqual(box.scene_files(), [], 'files left after scene-remove')
                self.assertIsNone(find_entry(box.scene_list(), 'harbour-dusk'))
                again = box.roomctl('scene-remove', 'harbour-dusk')
                self.assertNotEqual(again.returncode, 0, 'removing a scene that is not there should say so')
                self.assertNotIn('Traceback', again.stderr)

    def test_scene_list_states_provenance_and_verification(self):
        box = self.sandbox()
        self.assertEqual([e for e in leaves(box.scene_list()) if e[1] == 'harbour-dusk'], [], 'nothing imported yet')
        release, _ = box.release(self.master)
        self.assertEqual(box.import_(release, self.master).returncode, 0)
        entry = find_entry(box.scene_list(), 'harbour-dusk')
        self.assertIsNotNone(entry, 'ASSUMPTION: an entry carries the scene name under scene/name/id/slug')
        self.assertIn(sha256(self.master), json.dumps(entry), 'provenance (master SHA-256) missing from the entry')
        self.assertTrue(good_state(entry), 'a verified scene must show a verified state: %s' % entry)

    def test_tampered_or_missing_delivery_is_not_offered_and_says_why(self):
        for damage in ('append a byte', 'flip a byte', 'delete the delivery', 'delete the still', 'truncate the delivery'):
            with self.subTest(damage=damage):
                box = self.sandbox()
                rooms0, presets0 = self.baseline(box)
                release, _ = box.release(self.master)
                self.assertEqual(box.import_(release, self.master, '--room', ROOM).returncode, 0)
                good = json.dumps(find_entry(box.scene_list(), 'harbour-dusk'), sort_keys=True)
                folder = box.scenes / 'harbour-dusk'
                video = max((p for p in folder.iterdir() if p.suffix.lower() in VIDEO), key=lambda p: p.stat().st_size)
                still = next(p for p in folder.iterdir() if p.suffix.lower() in IMAGES)
                if damage == 'append a byte':
                    with open(video, 'ab') as handle:
                        handle.write(b'\0')
                elif damage == 'flip a byte':
                    data = bytearray(video.read_bytes())
                    data[len(data) // 2] ^= 0xFF
                    video.write_bytes(data)
                elif damage == 'delete the delivery':
                    video.unlink()
                elif damage == 'truncate the delivery':
                    video.write_bytes(video.read_bytes()[:-100])
                else:
                    still.unlink()
                listed = box.roomctl('scene-list')
                self.assertEqual(listed.returncode, 0, 'scene-list must not fail on a damaged scene: ' + listed.stderr)
                entry = find_entry(json.loads(listed.stdout), 'harbour-dusk')
                self.assertIsNotNone(entry, 'a damaged scene must still be listed, with the reason')
                self.assertNotEqual(json.dumps(entry, sort_keys=True), good, 'the entry does not show the damage')
                self.assertFalse(good_state(entry), 'a damaged scene is still shown as verified: %s' % entry)
                reasons = [v for _, v in leaves(entry) if isinstance(v, str) and REASON.search(v)
                           and len(v.split()) >= 3]
                self.assertTrue(reasons, 'no reason in plain words in the entry: %s' % entry)
                rooms, presets = box.view()                  # no crash; nothing offered; other rooms unaffected
                self.assertEqual(rooms, rooms0, 'the room did not return to its built-in view, or another room changed')
                self.assertEqual(self.scene_presets(box, presets), [], 'a damaged scene is still offered in Views')
                self.assertEqual(presets, presets0)

    def test_damaged_scene_does_not_hide_a_good_one(self):
        box = self.sandbox()
        a, _ = box.release(self.master, scene='harbour-dusk')
        b, _ = box.release(self.master_b, scene='orchard-noon')
        self.assertEqual(box.import_(a, self.master).returncode, 0)
        self.assertEqual(box.import_(b, self.master_b).returncode, 0)
        video = next(p for p in (box.scenes / 'harbour-dusk').iterdir() if p.suffix.lower() in VIDEO)
        video.write_bytes(b'broken')
        _, presets = box.view()
        self.assertEqual(self.scene_presets(box, presets, 'harbour-dusk'), [])
        self.assertEqual(len(self.scene_presets(box, presets, 'orchard-noon')), 1)
        entries = {s: find_entry(box.scene_list(), s) for s in ('harbour-dusk', 'orchard-noon')}
        self.assertTrue(all(entries.values()))
        self.assertTrue(good_state(entries['orchard-noon']))
        self.assertFalse(good_state(entries['harbour-dusk']))


# ------------------------------------------------------------------------------------------ criterion 8

REAL_BUNDLED = Path(os.environ.get('LISTENING_HUB_BUNDLED_SCENES') or SOURCE / 'bundled_scenes')
LOCAL_PATH = re.compile(r'(^|[\s"\'=:(])/(home|projects|tmp|nix/store|media|Users|root|mnt|run|var)\b')


class BundledTests(Base):
    """Criterion 8: the bundled scene (a second, read-only root beside the user's imports). Every test that could
    change anything works on a COPY of the bundled root named by LISTENING_HUB_BUNDLED_SCENES; the real one is
    only read."""

    def copy_root(self, box):
        copy = box.dir / 'bundled'
        shutil.copytree(REAL_BUNDLED, copy)
        box.env['LISTENING_HUB_BUNDLED_SCENES'] = str(copy)
        return copy

    def tree_hashes(self, root):
        return {str(p.relative_to(root)): sha256(p) for p in sorted(Path(root).rglob('*')) if p.is_file()}

    def fallback(self, presets):
        """What long-chant shows when its scene is not offered: moonlit-lake, when that built-in view is available
        (it is a rendered asset, so a run without LISTENING_HUB_ASSETS has none: scripts/listening-dev.sh sets it)."""
        return 'moonlit-lake' if any(p['id'] == 'moonlit-lake' and p.get('available', True) for p in presets) else None

    def room(self, box):
        rooms, presets = box.view()
        room = next(r for r in rooms if r['id'] == BUNDLED_ROOM)
        return room, next((p for p in presets if p['id'] == room['view_id']), None), rooms, presets

    def test_the_real_root_is_there(self):
        self.assertTrue((REAL_BUNDLED / BUNDLED_SCENE / 'provenance.json').is_file(), REAL_BUNDLED)

    def test_offered_without_any_import(self):
        box = self.sandbox()
        root = self.copy_root(box)
        room, view, rooms, presets = self.room(box)
        self.assertEqual([r['id'] for r in rooms], BUILTIN_ROOMS)
        self.assertIsNotNone(view, 'long-chant has no view')
        self.assertNotEqual(room['view_id'], 'moonlit-lake', 'long-chant shows its fallback, not the bundled scene first')
        self.assertTrue(under(view['url'], root / BUNDLED_SCENE) and Path(view['url']).is_file(), view)
        self.assertTrue(room['still_available'] and room['available'], room)
        self.assertTrue(room.get('poster_path') and Path(room['poster_path']).is_file())
        self.assertEqual(room['source_id'], 'radio-rivendell')
        self.assertEqual(len([p for p in presets if under(p.get('url'), root / BUNDLED_SCENE)]), 1,
                         'the bundled scene is not offered exactly once in Views')
        entry = find_entry(box.scene_list(), BUNDLED_SCENE)
        self.assertIsNotNone(entry, 'scene-list does not list the bundled scene')
        self.assertTrue(good_state(entry), entry)
        self.assertEqual(box.scene_files(), [], 'nothing may be written to the user data for a bundled scene')
        # the other rooms are what they are with no bundled scenes at all
        empty = box.dir / 'empty-bundled'
        empty.mkdir()
        box.env['LISTENING_HUB_BUNDLED_SCENES'] = str(empty)
        bare_room, bare_view, bare_rooms, _ = self.room(box)
        self.assertEqual([r for r in rooms if r['id'] != BUNDLED_ROOM], [r for r in bare_rooms if r['id'] != BUNDLED_ROOM])
        self.assertEqual(bare_room['view_id'], self.fallback(self.room(box)[3]), 'with no bundled scene long-chant falls back to moonlit-lake')

    def test_bundled_files_are_what_provenance_says(self):
        folder = REAL_BUNDLED / BUNDLED_SCENE
        data = json.loads((folder / 'provenance.json').read_text())
        delivery = folder / data['delivery']['file']
        self.assertEqual(sha256(delivery), data['delivery']['sha256'], 'delivery.sha256 does not match the delivery')
        info = probe(delivery)
        self.assertEqual(info['frames'], data['master']['frames'], 'delivery frames differ from the master frames')
        self.assertEqual(info['frames'], data['delivery']['frames'])
        self.assertEqual(info['avg'], Fraction(data['master']['frame_rate']))
        self.assertEqual(info['r'], Fraction(data['master']['frame_rate']))
        self.assertEqual(data['master']['frames'] > 0 and info['codec'] != 'ffv1', True)
        for image in ('poster.png', 'still.png'):
            self.assertGreater((folder / image).stat().st_size, 500, image)
        self.assertEqual(data['record']['decision'], 'promote')

    def test_provenance_has_no_absolute_local_paths(self):
        found = sorted((ROOT / 'src' / 'bundled_scenes').glob('*/provenance.json')) + \
            sorted(REAL_BUNDLED.glob('*/provenance.json'))
        self.assertTrue(found)
        for path in found:
            text = path.read_text()
            for key, value in leaves(json.loads(text)):
                if isinstance(value, str):
                    self.assertIsNone(LOCAL_PATH.search(value), '%s: %s = %r names a local path' % (path, '/'.join(key), value))
            for word in ('/home', '/projects', '/tmp', '/nix/store'):
                self.assertNotIn(word, text, '%s mentions %s' % (path, word))

    def test_user_import_wins_and_remove_restores_the_bundled_scene(self):
        box = self.sandbox()
        root = self.copy_root(box)
        before = self.tree_hashes(root)
        release, _ = box.release(self.master, scene=BUNDLED_SCENE)
        result = box.import_(release, self.master)
        self.assertEqual(result.returncode, 0, result.stderr)
        room, view, _, presets = self.room(box)
        self.assertTrue(under(view['url'], box.scenes / BUNDLED_SCENE), 'the user import does not win: %s' % view)
        self.assertEqual([p for p in presets if under(p.get('url'), root / BUNDLED_SCENE)], [],
                         'the bundled scene is still offered beside the user import of the same name')
        entry = find_entry(box.scene_list(), BUNDLED_SCENE)
        self.assertIn(sha256(self.master), json.dumps(entry), 'scene-list shows the user import')
        self.assertEqual(box.roomctl('scene-remove', BUNDLED_SCENE).returncode, 0)
        self.assertEqual(box.scene_files(), [], 'the user import was not removed')
        room, view, _, presets = self.room(box)
        self.assertTrue(under(view['url'], root / BUNDLED_SCENE) and Path(view['url']).is_file(),
                        'removing the import does not restore the bundled scene: %s' % view)
        self.assertEqual(self.tree_hashes(root), before, 'the bundled root changed')
        self.assertTrue(good_state(find_entry(box.scene_list(), BUNDLED_SCENE)))

    def test_removing_a_bundled_only_scene_refuses(self):
        box = self.sandbox()
        root = self.copy_root(box)
        before, tree = self.tree_hashes(root), box.tree()
        result = box.roomctl('scene-remove', BUNDLED_SCENE)
        text = (result.stderr + result.stdout).strip()
        self.assertNotEqual(result.returncode, 0, 'removing a bundled scene succeeded')
        self.assertEqual(len([l for l in text.splitlines() if l.strip()]), 1, 'expected one plain line, got: ' + text)
        self.assertNotIn('Traceback', text)
        self.assertRegex(text, r'(?i)bundled|read-only|built.?in|cannot|can.t')
        self.assertEqual(self.tree_hashes(root), before, 'something in the bundled root was deleted or changed')
        self.assertEqual(box.scene_files(), [], 'a file was written under scenes/')
        self.assertTrue(set(tree) <= set(box.tree()), 'something was deleted from the user data')
        room, view, _, _ = self.room(box)
        self.assertTrue(under(view['url'], root / BUNDLED_SCENE), 'the bundled scene is no longer offered')

    def test_damaged_bundled_scene_is_not_offered_and_long_chant_falls_back(self):
        for damage in ('append a byte', 'flip a byte', 'truncate the delivery', 'delete the delivery', 'delete the still'):
            with self.subTest(damage=damage):
                box = self.sandbox()
                root = self.copy_root(box)
                folder = root / BUNDLED_SCENE
                rooms0 = [r for r in box.view()[0] if r['id'] != BUNDLED_ROOM]
                good = json.dumps(find_entry(box.scene_list(), BUNDLED_SCENE), sort_keys=True)
                video = folder / json.loads((folder / 'provenance.json').read_text())['delivery']['file']
                if damage == 'append a byte':
                    with open(video, 'ab') as handle:
                        handle.write(b'\0')
                elif damage == 'flip a byte':
                    with open(video, 'r+b') as handle:
                        handle.seek(video.stat().st_size // 2)
                        byte = handle.read(1)
                        handle.seek(-1, 1)
                        handle.write(bytes([byte[0] ^ 0xFF]))
                elif damage == 'truncate the delivery':
                    with open(video, 'r+b') as handle:
                        handle.truncate(video.stat().st_size - 100)
                elif damage == 'delete the delivery':
                    video.unlink()
                else:
                    (folder / 'still.png').unlink()
                listed = box.roomctl('scene-list')
                self.assertEqual(listed.returncode, 0, listed.stderr)
                entry = find_entry(json.loads(listed.stdout), BUNDLED_SCENE)
                self.assertIsNotNone(entry, 'a damaged bundled scene must still be listed, with its reason')
                self.assertNotEqual(json.dumps(entry, sort_keys=True), good)
                self.assertFalse(good_state(entry), entry)
                self.assertTrue([v for _, v in leaves(entry) if isinstance(v, str) and REASON.search(v) and len(v.split()) >= 3],
                                'no reason in plain words: %s' % entry)
                room, view, rooms, presets = self.room(box)
                self.assertEqual(room['view_id'], self.fallback(presets), 'long-chant did not fall back to moonlit-lake')
                self.assertEqual([p for p in presets if under(p.get('url'), folder)], [], 'a damaged scene is still offered')
                self.assertEqual([r for r in rooms if r['id'] != BUNDLED_ROOM], rooms0, 'another room changed')


# ------------------------------------------------------------------------------------------ criterion 7

class DocumentationTests(unittest.TestCase):
    """Documentation has no behaviour; these are source-text checks by necessity."""

    def test_documented(self):
        readme = (ROOT / 'README.md').read_text().lower()
        self.assertTrue('scene-import' in readme and 'worldwindow' in readme, 'README does not describe scene import')
        changelog = (ROOT / 'CHANGELOG.md').read_text()
        # Before the release the entry is under [Unreleased]; from 2.8.0 on, under the release that shipped it.
        sections = [m.group(1).lower() for heading in (r'Unreleased', r'2\.8\.0')
                    for m in [re.search(r'## \[' + heading + r'\][^\n]*(.*?)(?=\n## \[|\Z)', changelog, re.S)] if m]
        self.assertTrue(any('scene' in s and 'worldwindow' in s for s in sections),
                        'CHANGELOG [Unreleased] or [2.8.0] does not mention the feature')
        runbooks = [p for p in (ROOT / 'docs/runbooks').glob('*.md') if 'scene-import' in p.read_text()]
        self.assertTrue(runbooks, 'no runbook in docs/runbooks/ gives the scene-import steps')
        text = runbooks[0].read_text()
        for word in ('--master', 'scene-list', 'scene-remove', '--room', '--new-room'):
            self.assertIn(word, text, 'runbook %s lacks %s' % (runbooks[0].name, word))


if __name__ == '__main__':
    unittest.main()
