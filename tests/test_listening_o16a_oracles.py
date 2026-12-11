"""Independent acceptance oracles for O16A (accessibility: scene descriptions, captions, contrast).

Owned by the O16A acceptance author, written from docs/plans/listening-room-accessibility.md (criteria 1-13) alone,
without the implementation. Two kinds of test live here:

* The ORACLES: pure functions that judge a description (authored, fallback, hostile) and a caption timeline. Each has
  NEGATIVE CONTROLS next to a compliant input (a description that is the card text, markup, a cut mid-word, a stale
  caption after a room change, ...). These pass before the feature exists: they test the oracles, not the product.
* PRODUCT checks reachable without a window, reading the `accessibility` object of the session's inspect document (the
  plan's "Reading the outcome without a window"): scene descriptions of the built-in rooms, of imported and local rooms
  (a real `listening-roomctl scene-import` on a synthetic FFV1 master, in a sandbox HOME/XDG), hostile descriptions, the
  caption rule (a private GSettings keyfile backend stands for the system's screen-reader switch), captions on a
  Controller with the session test double (presenter segments, room changes, a late arrival, Pause), and the
  documentation. These FAIL until the feature exists, each for the missing feature (no `accessibility` key), not by
  crashing: a child that cannot run reports its error into the failing assertion.

Criteria 2 (the widget's accessible label), 5's Preferences switch, 6-10 on screen and 11 (contrast in every room) are the
GUI probe's (tests/probes/listening-o16a-acceptance.py); criterion 12 is the integration owner's full run.

Author-set numbers (the plan gives them; named where used): authored 80-500 characters, fallback 20-200, exposed
at most 600 (EXPOSED_MAX), a caption gone within 1 s of the end (GONE_S), the screen-reader flip seen within 2 s.
"""
import json
import os
from pathlib import Path
import hashlib
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
TESTS = ROOT / 'tests'
CATALOGUE = os.environ.get('LISTENING_HUB_CATALOG', str(SOURCE / 'catalogue.json'))

AUTHORED = (80, 500)
FALLBACK = (20, 200)
EXPOSED_MAX = 600
GONE_S = 1.
SOURCES = ('authored', 'release', 'fallback')
CHOICES = ('default', 'on', 'off')
BUILTIN_ROOMS = ('midnight-library', 'night-drive', 'northern-quiet', 'velvet-circuit', 'after-hours', 'atomic-lounge',
                 'finnish-discoveries', 'wizard-valley', 'long-chant')
# a card blurb the way room_catalogue.RECIPES writes one: read from the source file's text so a reworded card still counts
RECIPES_TEXT = (SOURCE / 'room_catalogue.py').read_text()


def card_text(room_id):
    match = re.search(r"'id': '%s'.*?'description': '([^']*)'" % re.escape(room_id), RECIPES_TEXT, re.S)
    return match.group(1) if match else None


# ------------------------------------------------------------------------------------------------ oracles (pure)

CONTROL = re.compile(r'[\x00-\x1f\x7f  ]')


def normalise(text):
    """What a hostile description must become: control characters and line breaks as single spaces."""
    return re.sub(r'\s+', ' ', CONTROL.sub(' ', text)).strip()


def authored_problems(entry, name, card, others):
    """Criterion 1 for one room: [] when the entry is an acceptable authored description."""
    problems = []
    text = entry.get('description') if isinstance(entry, dict) else None
    if not isinstance(text, str):
        return ['no description text: %r' % (entry,)]
    if entry.get('source') != 'authored':
        problems.append('source is %r, not authored' % (entry.get('source'),))
    if not AUTHORED[0] <= len(text) <= AUTHORED[1]:
        problems.append('%d characters, wanted %d-%d' % (len(text), *AUTHORED))
    if CONTROL.search(text) or re.search(r'[<>]', text):
        problems.append('not plain text (line break, control character or markup)')
    if text.strip().lower() in (name.lower(), (card or '').strip().lower()):
        problems.append('is the room name or the card text')
    if text in others:
        problems.append('same as another room')
    return problems


def fallback_problems(entry, name):
    """Criterion 3's fallback for one room."""
    text = entry.get('description') if isinstance(entry, dict) else None
    if not isinstance(text, str):
        return ['no description text: %r' % (entry,)]
    problems = []
    if entry.get('source') != 'fallback':
        problems.append('source is %r, not fallback' % (entry.get('source'),))
    if not FALLBACK[0] <= len(text) <= FALLBACK[1]:
        problems.append('%d characters, wanted %d-%d' % (len(text), *FALLBACK))
    if name.lower() not in text.lower():
        problems.append('does not name the room %r' % (name,))
    return problems


def hostile_problems(original, exposed):
    """Criterion 4: the exposed text of a very long or hostile release description."""
    if not isinstance(exposed, str):
        return ['no text']
    problems = []
    if len(exposed) > EXPOSED_MAX:
        problems.append('%d characters, at most %d' % (len(exposed), EXPOSED_MAX))
    if CONTROL.search(exposed):
        problems.append('control character or line break left in')
    wanted = normalise(original)
    if len(wanted) <= EXPOSED_MAX:
        if exposed != wanted:
            problems.append('a short description must come through as normalised: %r' % exposed[:80])
        return problems
    if not exposed or exposed[-1] not in '…' and not exposed.endswith('...'):
        problems.append('a long description ends with an ellipsis')
        return problems
    body = exposed[:-3] if exposed.endswith('...') else exposed[:-1]
    body = body.rstrip()
    if not wanted.startswith(body) or len(body) < 100:
        problems.append('does not start with the description\'s own words')
    elif wanted[len(body):len(body) + 1] != ' ':
        problems.append('cut inside a word')
    return problems


def caption_problems(samples, text, room, started, ended, gone=GONE_S):
    """Criteria 6/8 over a timeline of (time, caption dict or None): the text and room while the segment speaks
    (started <= t < ended), nothing from `gone` seconds after the end."""
    problems = []
    for t, caption in samples:
        shown = (caption or {}).get('text')
        if started <= t < ended and shown != text:
            problems.append('at %.2f s the caption is %r, wanted the spoken text' % (t, shown and shown[:40]))
        elif started <= t < ended and (caption or {}).get('room_id') != room:
            problems.append('at %.2f s the caption belongs to %r, wanted %r' % (t, caption.get('room_id'), room))
        elif t >= ended + gone and shown is not None:
            problems.append('at %.2f s the caption is still %r' % (t, shown[:40]))
    return problems


class OracleControls(unittest.TestCase):
    GOOD = ('A book-lined study seen through tall rain-streaked windows: a green reading lamp, stacked volumes and '
            'a piano in the corner under warm amber light.')

    def test_authored_accepts_and_rejects(self):
        entry = {'description': self.GOOD, 'source': 'authored'}
        self.assertEqual(authored_problems(entry, 'Midnight library', 'A study.', set()), [])
        for bad, why in (({'description': 'Short.', 'source': 'authored'}, 'characters'),
                         ({'description': self.GOOD, 'source': 'fallback'}, 'source'),
                         ({'description': self.GOOD + '\n' + self.GOOD, 'source': 'authored'}, 'plain text'),
                         ({'description': '<b>' + self.GOOD + '</b>', 'source': 'authored'}, 'plain text'),
                         ({'description': 'x' * 501, 'source': 'authored'}, 'characters'),
                         ({'source': 'authored'}, 'no description')):
            self.assertTrue(any(why in p for p in authored_problems(bad, 'Midnight library', 'A study.', set())), bad)
        self.assertTrue(authored_problems(entry, 'Midnight library', self.GOOD, set()))     # is the card text
        self.assertTrue(authored_problems(entry, 'Midnight library', 'x', {self.GOOD}))     # same as another room
        self.assertTrue(authored_problems(None, 'n', 'c', set()))

    def test_fallback_accepts_and_rejects(self):
        good = {'description': 'Scene of the room Harbour dusk; no description was provided.', 'source': 'fallback'}
        self.assertEqual(fallback_problems(good, 'Harbour dusk'), [])
        self.assertTrue(fallback_problems(dict(good, description='A picture.'), 'Harbour dusk'))        # no name
        self.assertTrue(fallback_problems(dict(good, source='authored'), 'Harbour dusk'))
        self.assertTrue(fallback_problems(dict(good, description='Harbour dusk'), 'Harbour dusk'))      # too short
        self.assertTrue(fallback_problems({}, 'Harbour dusk'))

    def test_hostile_text(self):
        original = 'Harbour <b>at</b>\tdusk\n' + 'lamp ' * 1200
        wanted = normalise(original)
        cut = wanted[:560].rsplit(' ', 1)[0]
        self.assertEqual(hostile_problems(original, cut + '…'), [])
        self.assertEqual(hostile_problems(original, cut + '...'), [])
        self.assertTrue(hostile_problems(original, wanted))                              # not shortened
        self.assertTrue(hostile_problems(original, cut + '\n…'))                    # line break left in
        self.assertTrue(hostile_problems(original, wanted[:555] + '…'))             # cut inside a word ('lam')
        self.assertTrue(hostile_problems(original, cut))                                 # no ellipsis
        self.assertTrue(hostile_problems(original, 'something else entirely ' * 8 + '…'))
        self.assertTrue(hostile_problems(original, None))
        self.assertEqual(hostile_problems('a\n\tb \x07 c', 'a b c'), [])                 # short ones: normalised only
        self.assertTrue(hostile_problems('a\n\tb', 'a\n\tb'))

    def test_caption_timeline(self):
        text = 'Next, a quiet piece.'
        shown = {'text': text, 'room_id': 'library'}
        ok = [(0.2, shown), (1.0, shown), (2.9, shown), (4.5, None)]
        self.assertEqual(caption_problems(ok, text, 'library', 0., 3.), [])
        self.assertTrue(caption_problems([(1., None)], text, 'library', 0., 3.))                  # not shown while speaking
        self.assertTrue(caption_problems([(1., dict(shown, text='other'))], text, 'library', 0., 3.))
        self.assertTrue(caption_problems([(1., dict(shown, room_id='north'))], text, 'library', 0., 3.))  # wrong room
        self.assertTrue(caption_problems([(5., shown)], text, 'library', 0., 3.))                 # stale after the end
        self.assertEqual(caption_problems([(3.5, shown)], text, 'library', 0., 3.), [])           # inside the 1 s allowance


# ------------------------------------------------------------------------------------------------ child processes

def run_child(code, *argv, env=None, timeout=240):
    return subprocess.run([sys.executable, '-c', code, str(SOURCE), str(TESTS), *map(str, argv)], env=env,
                          capture_output=True, text=True, timeout=timeout)


def sandbox_env(home, **extra):
    runtime = Path(home) / 'run'
    runtime.mkdir(mode=0o700, exist_ok=True)
    environment = {k: v for k, v in os.environ.items()
                   if k not in ('WAYLAND_DISPLAY', 'DISPLAY', 'DBUS_SESSION_BUS_ADDRESS')}
    environment.update(HOME=home, XDG_RUNTIME_DIR=str(runtime), XDG_STATE_HOME=home + '/state',
                       XDG_CONFIG_HOME=home + '/config', XDG_CACHE_HOME=home + '/cache', XDG_DATA_HOME=home + '/data',
                       LISTENING_HUB_CATALOG=CATALOGUE, PYTHONDONTWRITEBYTECODE='1',
                       PYTHONPATH=os.pathsep.join(filter(None, [str(SOURCE), environment.get('PYTHONPATH', '')])))
    environment.update(extra)
    return environment


def accessibility_of(snapshot):
    """(the accessibility object, problems) from an inspect document."""
    report = snapshot.get('accessibility') if isinstance(snapshot, dict) else None
    if not isinstance(report, dict):
        return None, ['inspect has no `accessibility` object (keys: %s)' % sorted(snapshot or {})[:12]]
    return report, []


# ------------------------------------------------------------------------------------- scene descriptions (1-4)

INSPECT_CHILD = r'''
import contextlib, io, json, sys, tempfile, time
from pathlib import Path
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
from test_listening_session import FakeBackend
import room_session, session_service, session_client
controller = room_session.Controller(FakeBackend(), Path(tempfile.mkdtemp()) / 'controller')
controller._home_action = lambda *_: None
controller._route_preferred = lambda: None
service = session_service.Service(controller)
session_client.request = lambda action, arguments=None, *a, **k: service.execute(action, arguments or {})
import roomctl
ROOMS = sys.argv[3:]
def inspect():
    sys.argv = ['listening-roomctl', 'inspect']
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = roomctl.main()
    lines = out.getvalue().strip().splitlines()
    return json.loads(lines[-1]) if lines else {'roomctl_code': code}
result = {'idle': inspect(), 'entered': {}}
for room in ROOMS:
    try:
        controller.enter({'room_id': room})
        controller.worker.submit(lambda: None).result(timeout=20)
        time.sleep(.3)
        result['entered'][room] = inspect()
    except Exception as error:
        result['entered'][room] = {'child_error': repr(error)}
print('JSON', json.dumps(result))
'''


def make_master(path, frames=6):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc=size=64x36:rate=12',
                    '-frames:v', str(frames), '-c:v', 'ffv1', str(path)], check=True, capture_output=True)


def write_release(checkout, master, scene, description=None, raw_description=None):
    """A synthetic promoted release; `description` is written as a YAML text, `raw_description` as given (YAML)."""
    (checkout / 'releases').mkdir(parents=True, exist_ok=True)
    (checkout / 'records').mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(Path(master).read_bytes()).hexdigest()
    digest = hashlib.sha256(b'digest ' + scene.encode()).hexdigest()
    lines = ['schema: worldwindow.release/v1', 'scene: %s' % scene, 'scene_digest: %s' % digest,
             'master_sha256: %s' % sha, 'record: records/%s.yaml' % scene, 'promoted: 2026-12-01']
    if description is not None:
        lines.append('description: %s' % json.dumps(description))     # a JSON string is a YAML double-quoted scalar
    if raw_description is not None:
        lines.append('description: %s' % raw_description)
    release = checkout / 'releases' / ('%s.yaml' % scene)
    release.write_text('\n'.join(lines) + '\n')
    (checkout / 'records' / ('%s.yaml' % scene)).write_text(
        '\n'.join(['schema: worldwindow.review/v1', 'decision: promote', 'scene: %s' % scene, 'scene_digest: %s' % digest,
                   'master_sha256: %s' % sha]) + '\n')
    return release


LONG_DESCRIPTION = ('Harbour at dusk: <b>boats</b>\tin a line,\nlanterns\x07 on the pier.\r\n' + 'lamp ' * 1000)
BLANK_DESCRIPTION = '   \t  '


class SceneDescriptionTests(unittest.TestCase):
    """Criteria 1, 3 and 4 through `listening-roomctl inspect`. One sandbox with: the built-in rooms only (idle), then
    imports: Harbour dusk (a local room, no description: fallback), Winter lake (Night drive's view, with a description),
    Long words (a local room, a 5000-character hostile description), Blank room (blank), List room (a list)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='o16a-scenes-')
        cls.addClassCleanup(cls.tmp.cleanup)
        home = cls.tmp.name
        cls.env = sandbox_env(home)
        cls.errors, cls.imports = [], {}
        master = Path(home) / 'master.mkv'
        checkout = Path(home) / 'ww'
        try:
            make_master(master)
        except (OSError, subprocess.CalledProcessError) as error:
            cls.errors.append('ffmpeg could not make the synthetic master: %r' % (error,))
        cls.winter = 'A frozen lake under a pale sky; snow drifts toward a line of distant pines.'
        plan = [('harbour-dusk', {}, ['--new-room', 'Harbour dusk', '--source', 'somafm-drone-zone']),
                ('winter-lake', {'description': cls.winter}, ['--room', 'night-drive']),
                ('long-words', {'description': LONG_DESCRIPTION}, ['--new-room', 'Long words', '--source', 'somafm-drone-zone']),
                ('blank-room', {'description': BLANK_DESCRIPTION}, ['--new-room', 'Blank room', '--source', 'somafm-drone-zone']),
                ('list-room', {'raw_description': '[a, b]'}, ['--new-room', 'List room', '--source', 'somafm-drone-zone'])]
        if not cls.errors:
            cls.idle = cls.run_inspect(home)       # before any import: the built-in rooms alone
            for scene, kwargs, flags in plan:
                release = write_release(checkout, master, scene, **kwargs)
                done = subprocess.run([sys.executable, str(SOURCE / 'roomctl.py'), 'scene-import', str(release),
                                       '--master', str(master), *flags], env=cls.env, capture_output=True, text=True, timeout=180)
                cls.imports[scene] = (done.returncode, (done.stdout + done.stderr)[-300:])
            cls.after = cls.run_inspect(home, 'midnight-library', 'night-drive')
        else:
            cls.idle = cls.after = {'child_error': cls.errors[0]}

    @classmethod
    def run_inspect(cls, home, *rooms):
        done = run_child(INSPECT_CHILD, *rooms, env=cls.env)
        line = next((l[5:] for l in done.stdout.splitlines() if l.startswith('JSON ')), '')
        if not line:
            return {'child_error': 'roomctl inspect child printed nothing: %s %s' % (done.stdout[-300:], done.stderr[-900:])}
        return json.loads(line)

    def snapshot(self, result, room=None):
        self.assertEqual(self.errors, [])
        self.assertNotIn('child_error', result, result.get('child_error'))
        snap = result['idle'] if room is None else result['entered'].get(room, {})
        self.assertNotIn('child_error', snap, snap.get('child_error'))
        return snap

    def scenes(self, result):
        report, problems = accessibility_of(self.snapshot(result))
        self.assertEqual(problems, [], problems)
        scenes = report.get('scenes')
        self.assertIsInstance(scenes, list, 'accessibility.scenes is a list of every room offered: %r' % (type(scenes).__name__,))
        return scenes

    def entry(self, scenes, room_id=None, name=None):
        found = [s for s in scenes if (room_id and s.get('room_id') == room_id) or (name and s.get('name') == name)]
        self.assertEqual(len(found), 1, 'one scenes entry for %r/%r among %r' % (room_id, name, [s.get('room_id') for s in scenes]))
        return found[0]

    # -- criterion 1
    def test_every_builtin_room_has_an_authored_description(self):
        scenes = self.scenes(self.idle)
        by_id = {s.get('room_id'): s for s in scenes}
        problems, seen = {}, set()
        for room_id in BUILTIN_ROOMS:
            entry = by_id.get(room_id)
            if entry is None:
                problems[room_id] = ['no entry in accessibility.scenes']
                continue
            found = authored_problems(entry, entry.get('name') or room_id, card_text(room_id), seen)
            seen.add(entry.get('description'))
            if found:
                problems[room_id] = found
        self.assertEqual(problems, {}, 'built-in rooms without a good authored description')

    def test_scenes_lists_each_room_once(self):
        ids = [s.get('room_id') for s in self.scenes(self.idle)]
        self.assertEqual(len(ids), len(set(ids)), 'duplicate rooms in accessibility.scenes: %r' % ids)
        self.assertEqual(set(ids), set(BUILTIN_ROOMS), 'before any import exactly the nine built-in rooms are listed')

    def test_nothing_on_now_reports_no_scene(self):
        report, problems = accessibility_of(self.snapshot(self.idle))
        self.assertEqual(problems, [], problems)
        self.assertIn('scene', report, 'accessibility has a `scene` key (null with no room on Now)')
        self.assertIsNone(report['scene'])

    def test_scene_on_now_is_the_entered_room_description(self):
        for room in ('midnight-library',):
            report, problems = accessibility_of(self.snapshot(self.after, room))
            self.assertEqual(problems, [], problems)
            scene = report.get('scene')
            self.assertIsInstance(scene, dict, 'with %s on Now `scene` describes it' % room)
            self.assertEqual(scene.get('room_id'), room)
            self.assertEqual(scene, next(s for s in report['scenes'] if s['room_id'] == room))

    # -- criterion 3
    def test_imports_happened(self):
        self.assertEqual(self.errors, [])
        for scene, (code, tail) in self.imports.items():
            self.assertEqual(code, 0, 'scene-import %s must succeed whatever its description holds: %s' % (scene, tail))

    def test_local_room_without_description_gets_the_fallback(self):
        entry = self.entry(self.scenes(self.after), name='Harbour dusk')
        self.assertEqual(fallback_problems(entry, 'Harbour dusk'), [])

    def test_blank_and_non_text_descriptions_get_the_fallback(self):
        scenes = self.scenes(self.after)
        for name in ('Blank room', 'List room'):
            self.assertEqual(fallback_problems(self.entry(scenes, name=name), name), [], name)

    def test_imported_view_of_a_builtin_room_reports_the_release_text(self):
        scenes = self.scenes(self.after)
        entry = self.entry(scenes, room_id='night-drive')
        self.assertEqual((entry.get('source'), entry.get('description')), ('release', self.winter))
        authored = next(s for s in self.scenes(self.idle) if s.get('room_id') == 'night-drive')
        self.assertNotEqual(entry['description'], authored.get('description'),
                            'the authored Night drive text describes a painting that is no longer shown')

    def test_entering_the_room_with_the_imported_view_exposes_the_release_text(self):
        report, problems = accessibility_of(self.snapshot(self.after, 'night-drive'))
        self.assertEqual(problems, [], problems)
        scene = report.get('scene') or {}
        self.assertEqual((scene.get('room_id'), scene.get('source'), scene.get('description')),
                         ('night-drive', 'release', self.winter))

    def test_other_builtin_rooms_are_unchanged_by_imports(self):
        before = {s['room_id']: s['description'] for s in self.scenes(self.idle) if s.get('room_id') in BUILTIN_ROOMS}
        after = {s['room_id']: s['description'] for s in self.scenes(self.after) if s.get('room_id') in BUILTIN_ROOMS}
        self.assertTrue(before)
        for room_id, text in before.items():
            if room_id != 'night-drive':
                self.assertEqual(after.get(room_id), text, room_id)

    # -- criterion 4
    def test_hostile_long_description_is_exposed_shortened_and_clean(self):
        entry = self.entry(self.scenes(self.after), name='Long words')
        self.assertEqual(entry.get('source'), 'release')
        self.assertEqual(hostile_problems(LONG_DESCRIPTION, entry.get('description')), [])
        self.assertGreater(len(LONG_DESCRIPTION), 5000)

    def test_list_covers_the_local_rooms_too(self):
        names = {s.get('name') for s in self.scenes(self.after)}
        self.assertTrue({'Harbour dusk', 'Long words', 'Blank room', 'List room'} <= names, names)


# --------------------------------------------------------------------------------------------- captions (5-9)

CAPTION_CHILD = r'''
import json, math, os, sys, tempfile, threading, time, traceback
from pathlib import Path
from unittest import mock
tmp = tempfile.mkdtemp(prefix='o16a-captions-')
for key, sub in (('XDG_CONFIG_HOME', 'config'), ('XDG_STATE_HOME', 'state'), ('XDG_CACHE_HOME', 'cache'), ('XDG_DATA_HOME', 'data')):
    os.environ[key] = tmp + '/' + sub
os.environ['HOME'] = tmp
os.environ['GSETTINGS_BACKEND'] = 'keyfile'        # the system's switch is a private keyfile, never the user's dconf
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
from gi.repository import Gio
import room_session as sessions, session_service
from test_listening_session import FakeBackend

SCHEMA, KEY = 'org.gnome.desktop.a11y.applications', 'screen-reader-enabled'
results = {}
schema = Gio.SettingsSchemaSource.get_default().lookup(SCHEMA, True)
results['schema'] = bool(schema and schema.has_key(KEY))
system = Gio.Settings.new(SCHEMA) if results['schema'] else None
def screen_reader(value):
    system.set_boolean(KEY, value); Gio.Settings.sync()

SOURCES = [{'id': 'piano', 'name': 'Piano', 'kind': 'radio', 'url': 'https://example.test/piano'},
           {'id': 'ambient', 'name': 'Ambient', 'kind': 'radio', 'url': 'https://example.test/ambient'}]
ROOMS = [{'id': 'library', 'name': 'Midnight library', 'source_id': 'piano', 'view_id': 'room-library', 'accent': '#c79b68'},
         {'id': 'north', 'name': 'Northern quiet', 'source_id': 'ambient', 'view_id': 'room-north'}]


class Backend(FakeBackend):
    gate = None
    def start_presenter(self, segment, level, muted):
        if self.gate is not None:
            self.gate.wait(10)
        return super().start_presenter(segment, level, muted)


def fresh():
    backend = Backend()
    controller = sessions.Controller(backend, tempfile.mkdtemp(dir=tmp))
    mock.patch.object(sessions.hub, 'sources', return_value=SOURCES).start()
    mock.patch.object(sessions.room_catalogue, 'rooms', return_value=ROOMS).start()
    mock.patch.object(controller, '_home_action').start()
    mock.patch.object(controller, '_route_preferred').start()
    return backend, controller, session_service.Service(controller)

def flush(controller):
    controller.worker.submit(lambda: None).result(timeout=20)
    time.sleep(.2)

def enter(controller, room):
    controller.enter({'room_id': room}); flush(controller)

def caps(service):
    report = service.execute('inspect', {}).get('accessibility')
    return (report or {}).get('captions') if isinstance(report, dict) else {'missing': True}

def setting(service, **values):
    return service.execute('settings', {'values': values})

def speak(controller, text, seconds, unit_wait=True):
    """The presenter slot of session tests: a prepared segment played at the end of a track."""
    station = {'id': 'spoken', 'presenter': {'enabled': True, 'budget': {'every_tracks': 4, 'max_seconds': max(5, math.ceil(seconds))}}}
    controller.active.setdefault('music', {})['station'] = station
    controller.program = mock.Mock(station=station, override=None, queue=[], recent=[], hold=False, can_next=lambda: False)
    controller.presenter_ends = 0
    controller.presenter_slot = {'state': 'ready', 'segment': {'text': text, 'sources': [], 'outcome': 'played', 'duration': seconds,
                                 '_max_seconds': max(5, math.ceil(seconds)), '_audio_path': '', '_station_id': 'spoken'}}
    controller.queue_step = mock.Mock()
    generation = controller.generation
    controller._presenter_then_next(generation)
    if unit_wait:
        with controller.presenter_pause:
            controller.presenter_pause.wait_for(lambda: controller.presenter_unit is not None, timeout=3)
    return generation

def watch(service, seconds, step=.1):
    start, samples = time.monotonic(), []
    while time.monotonic() - start < seconds:
        samples.append((round(time.monotonic() - start, 2), caps(service)))
        time.sleep(step)
    return samples

def scenario(fn):
    try:
        results[fn.__name__] = fn()
    except Exception:
        results[fn.__name__] = {'error': traceback.format_exc()[-1800:]}
    return fn

TEXT = 'That was Example Quartet. Next, a quiet piece to read by.'

@scenario
def rule():
    if not results['schema']:
        return {'no_schema': True}
    backend, controller, service = fresh()
    out = {}
    screen_reader(False); out['sr_off'] = caps(service)
    screen_reader(True)
    for _ in range(25):
        out['sr_on'] = caps(service)
        if out['sr_on'].get('enabled'): break
        time.sleep(.1)
    setting(service, captions=False); out['sr_on_user_off'] = caps(service)
    screen_reader(False)
    setting(service, captions=True); out['sr_off_user_on'] = caps(service)
    setting(service, captions=None); out['reset_sr_off'] = caps(service)
    screen_reader(True); out['reset_sr_on'] = caps(service)
    screen_reader(False); setting(service, captions=True)
    try:
        setting(service, captions='maybe'); out['refused'] = False
    except Exception as error:
        out['refused'] = type(error).__name__
    out['after_refused'] = caps(service)
    out['stored'] = service.execute('inspect', {}).get('settings', {}).get('captions')
    return out

@scenario
def speaking_on():
    backend, controller, service = fresh()
    setting(service, captions=True); enter(controller, 'library')
    speak(controller, TEXT, 1.5)
    t0 = time.monotonic()
    samples = watch(service, 3.4)
    return {'samples': samples, 'speech_started': any(c[0] == 'start_presenter' for c in backend.calls)}

@scenario
def long_text():
    backend, controller, service = fresh()
    setting(service, captions=True); enter(controller, 'library')
    text = ('A long, careful introduction. ' * 60)[:1600]
    speak(controller, text, 1.2)
    return {'text': text, 'caption': caps(service)}

@scenario
def captions_off():
    backend, controller, service = fresh()
    setting(service, captions=False); enter(controller, 'library')
    speak(controller, TEXT, 1.2)
    during = caps(service)
    time.sleep(.4)
    return {'during': during, 'speech_started': any(c[0] == 'start_presenter' for c in backend.calls)}

@scenario
def toggle_mid_speech():
    backend, controller, service = fresh()
    setting(service, captions=True); enter(controller, 'library')
    speak(controller, TEXT, 4)
    out = {'before': caps(service)}
    setting(service, captions=False); out['off'] = caps(service)
    setting(service, captions=True); out['on_again'] = caps(service)
    return out

@scenario
def paused():
    backend, controller, service = fresh()
    setting(service, captions=True); enter(controller, 'library')
    speak(controller, TEXT, 1.5)
    controller.transport('pause')
    time.sleep(2.0)
    held = caps(service)
    controller.transport('play')
    return {'held': held}

@scenario
def room_change_mid_speech():
    backend, controller, service = fresh()
    setting(service, captions=True); enter(controller, 'library')
    speak(controller, TEXT, 6)
    out = {'during': caps(service)}
    controller.enter({'room_id': 'north'})
    out['right_after_call'] = caps(service)
    flush(controller)
    out['after_flush'] = caps(service)
    out['later'] = watch(service, 1.5)
    return out

@scenario
def late_arrival():
    backend, controller, service = fresh()
    setting(service, captions=True); enter(controller, 'library')
    backend.gate = threading.Event()
    speak(controller, TEXT, 1.0, unit_wait=False)       # the voice is still being prepared/started in room A
    time.sleep(.3)
    controller.enter({'room_id': 'north'}); flush(controller)
    before = caps(service)
    backend.gate.set()                                  # ... and only now arrives
    samples = watch(service, 2.5, .05)
    return {'before_release': before, 'samples': samples}

@scenario
def new_room_speaks():
    backend, controller, service = fresh()
    setting(service, captions=True); enter(controller, 'library')
    speak(controller, TEXT, 3)
    enter(controller, 'north')
    speak(controller, 'Welcome to the north.', 2)
    return {'caption': caps(service)}

@scenario
def reduced_motion():
    backend, controller, service = fresh()
    setting(service, captions=True, reduced_motion=True); enter(controller, 'library')
    speak(controller, TEXT, 1.5)
    return {'caption': caps(service)}

@scenario
def fallback_scene():
    backend, controller, service = fresh()
    idle = service.execute('inspect', {}).get('accessibility')
    enter(controller, 'library')
    entered = service.execute('inspect', {}).get('accessibility')
    enter(controller, 'north')
    other = service.execute('inspect', {}).get('accessibility')
    controller.leave(0); flush(controller)
    left = service.execute('inspect', {}).get('accessibility')
    return {'idle': idle, 'entered': entered, 'other': other, 'left': left}

print('JSON', json.dumps(results, default=str), flush=True)
os._exit(0)
'''


class CaptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='o16a-cap-')
        cls.addClassCleanup(cls.tmp.cleanup)
        done = run_child(CAPTION_CHILD, env=sandbox_env(cls.tmp.name), timeout=300)
        line = next((l[5:] for l in done.stdout.splitlines() if l.startswith('JSON ')), '')
        cls.child_error = None if line else 'caption child printed nothing: %s %s' % (done.stdout[-300:], done.stderr[-1200:])
        cls.results = json.loads(line) if line else {}

    def got(self, name):
        self.assertIsNone(self.child_error, self.child_error)
        result = self.results.get(name)
        self.assertIsNotNone(result, 'scenario %s did not run' % name)
        self.assertNotIn('error', result, result.get('error'))
        return result

    def no_missing(self, *captions):
        for caption in captions:
            self.assertIsInstance(caption, dict, 'accessibility.captions is an object: %r' % (caption,))
            self.assertNotIn('missing', caption, 'inspect has no `accessibility` object')

    # criterion 5
    def test_system_screen_reader_available_to_the_test(self):
        self.assertIsNone(self.child_error, self.child_error)
        self.assertTrue(self.results.get('schema'), 'org.gnome.desktop.a11y.applications is not installed in this environment')

    def test_default_follows_the_system_screen_reader_live(self):
        out = self.got('rule')
        self.assertFalse(out.get('no_schema'), 'GSettings schema missing')
        self.no_missing(out['sr_off'], out['sr_on'])
        self.assertEqual((out['sr_off'].get('default'), out['sr_off'].get('enabled'), out['sr_off'].get('choice')),
                         (False, False, 'default'))
        self.assertEqual((out['sr_on'].get('default'), out['sr_on'].get('enabled'), out['sr_on'].get('choice')),
                         (True, True, 'default'), 'the screen reader started while the application ran')

    def test_listeners_choice_overrides_the_system_both_ways(self):
        out = self.got('rule')
        self.no_missing(out['sr_on_user_off'], out['sr_off_user_on'])
        self.assertEqual((out['sr_on_user_off'].get('enabled'), out['sr_on_user_off'].get('choice'), out['sr_on_user_off'].get('default')),
                         (False, 'off', True))
        self.assertEqual((out['sr_off_user_on'].get('enabled'), out['sr_off_user_on'].get('choice'), out['sr_off_user_on'].get('default')),
                         (True, 'on', False))

    def test_null_returns_to_the_system_answer(self):
        out = self.got('rule')
        self.no_missing(out['reset_sr_off'], out['reset_sr_on'])
        self.assertEqual((out['reset_sr_off'].get('choice'), out['reset_sr_off'].get('enabled')), ('default', False))
        self.assertEqual((out['reset_sr_on'].get('choice'), out['reset_sr_on'].get('enabled')), ('default', True))

    def test_a_bad_value_is_refused_and_changes_nothing(self):
        out = self.got('rule')
        self.no_missing(out['after_refused'])
        self.assertIsInstance(out['refused'], str, 'captions=\'maybe\' must be refused, it was accepted')
        self.assertEqual((out['after_refused'].get('choice'), out['after_refused'].get('enabled')), ('on', True))
        self.assertIs(out['stored'], True, 'the choice is kept with the room settings')

    # criterion 6
    def test_text_shows_while_the_segment_speaks_and_goes_when_it_ends(self):
        out = self.got('speaking_on')
        self.assertTrue(out['speech_started'])
        self.no_missing(*[c for _, c in out['samples']])
        # the segment is audible from the first sample for 1.5 s
        problems = caption_problems(out['samples'], TEXT_OF_CHILD, 'library', 0., 1.4)
        self.assertEqual(problems, [], problems[:4])

    def test_a_very_long_text_is_carried_whole(self):
        out = self.got('long_text')
        self.no_missing(out['caption'])
        self.assertEqual(len(out['text']), 1600)
        self.assertEqual(out['caption'].get('text'), out['text'])

    def test_text_is_held_while_room_pause_holds_the_segment(self):
        out = self.got('paused')
        self.no_missing(out['held'])
        self.assertEqual(out['held'].get('text'), TEXT_OF_CHILD, 'the segment is paused unfinished, its words stay')

    # criterion 7
    def test_off_shows_nothing_and_the_speech_is_unchanged(self):
        out = self.got('captions_off')
        self.no_missing(out['during'])
        self.assertTrue(out['speech_started'], 'with captions off the presenter still speaks')
        self.assertIsNone(out['during'].get('text'))
        self.assertIs(out['during'].get('enabled'), False)

    def test_flipping_mid_speech_takes_effect_at_once(self):
        out = self.got('toggle_mid_speech')
        self.no_missing(out['before'], out['off'], out['on_again'])
        self.assertEqual(out['before'].get('text'), TEXT_OF_CHILD)
        self.assertIsNone(out['off'].get('text'))
        self.assertEqual(out['on_again'].get('text'), TEXT_OF_CHILD, 'turning it on shows the words still being spoken')

    # criterion 8
    def test_room_change_removes_the_old_rooms_caption_at_once(self):
        out = self.got('room_change_mid_speech')
        self.no_missing(out['during'], out['after_flush'])
        self.assertEqual(out['during'].get('text'), TEXT_OF_CHILD)
        self.assertIsNone(out['right_after_call'].get('text'), 'by the time enter() returned')
        self.assertIsNone(out['after_flush'].get('text'))
        later = [c.get('text') for _, c in out['later'] if c.get('text')]
        self.assertEqual(later, [], 'the previous room\'s words came back')

    def test_late_arrival_from_the_previous_room_is_never_shown(self):
        out = self.got('late_arrival')
        self.no_missing(out['before_release'])
        shown = [(t, c.get('text')) for t, c in out['samples'] if c.get('text')]
        self.assertEqual(shown, [], 'text that started after the room changed was shown: %r' % shown[:3])

    def test_a_segment_in_the_new_room_shows_its_own_text_and_room(self):
        out = self.got('new_room_speaks')
        self.no_missing(out['caption'])
        self.assertEqual((out['caption'].get('text'), out['caption'].get('room_id')), ('Welcome to the north.', 'north'))

    # criterion 9
    def test_reduced_motion_does_not_hide_captions(self):
        out = self.got('reduced_motion')
        self.no_missing(out['caption'])
        self.assertEqual(out['caption'].get('text'), TEXT_OF_CHILD)

    # criterion 3, missing description (a room recipe with no authored text)
    def test_a_room_without_authored_text_gets_the_fallback_not_an_error(self):
        out = self.got('fallback_scene')
        for key in ('idle', 'entered', 'other', 'left'):
            self.assertIsInstance(out[key], dict, 'inspect has no `accessibility` object (%s)' % key)
        entered = out['entered']['scene']
        self.assertEqual(fallback_problems(entered, 'Midnight library'), [])
        self.assertEqual(entered.get('room_id'), 'library')
        self.assertEqual(fallback_problems(out['other']['scene'], 'Northern quiet'), [])
        self.assertEqual(out['other']['scene'].get('room_id'), 'north', 'the new room replaces the old description')
        self.assertIsNone(out['idle'].get('scene'))
        self.assertIsNone(out['left'].get('scene'), 'with no room on Now no scene description is exposed')
        self.assertEqual({s.get('room_id') for s in out['entered']['scenes']} >= {'library', 'north'}, True)


TEXT_OF_CHILD = 'That was Example Quartet. Next, a quiet piece to read by.'


# ------------------------------------------------------------------------------------------- documentation (13)

class Documentation(unittest.TestCase):
    """Criterion 13: README and CHANGELOG ([Unreleased], or the release that ships it: a version after 2.9.2)."""

    def changelog_sections(self):
        text = (ROOT / 'CHANGELOG.md').read_text()
        sections = []
        for match in re.finditer(r'## \[([^\]]+)\][^\n]*(.*?)(?=\n## \[|\Z)', text, re.S):
            name = match.group(1)
            version = tuple(int(n) for n in re.findall(r'\d+', name)) if re.fullmatch(r'\d+(\.\d+)*', name) else None
            if name == 'Unreleased' or (version and version > (2, 9, 2)):
                sections.append(match.group(2))
        return sections

    def test_readme(self):
        text = (ROOT / 'README.md').read_text()
        for pattern, what in ((r'(?i)screen reader', 'how a screen reader reads a scene'),
                              (r'(?i)caption', 'the presenter captions'),
                              (r'Captions', 'the Captions switch in the preferences'),
                              (r'(?i)scene description|describes? (the|each|every) scene', 'scene descriptions'),
                              (r'`description`|description:', 'the optional release `description`')):
            self.assertTrue(re.search(pattern, text), 'README describes %s' % what)

    def test_changelog(self):
        sections = self.changelog_sections()
        self.assertTrue(any(re.search(r'(?i)caption', s) and re.search(r'(?i)descri', s) and re.search(r'(?i)fallback', s)
                            for s in sections),
                        'CHANGELOG [Unreleased] (or the release after 2.9.2) describes scene descriptions, captions and the fallback')


class Premises(unittest.TestCase):
    """The probe's and the oracles' premises, from the product's own data (these pass before the feature exists)."""

    def test_nine_builtin_rooms_with_card_text(self):
        # XMAS acceptance revision R2 (docs/plans/listening-room-christmas-rooms.md): the nine are the YEAR-ROUND
        # recipes, those without a `season` field; seasonal rooms have their own oracles (test_listening_xmas_oracles).
        # Original, which any seasonal recipe in room_catalogue.py would fail whatever the date:
        #     ids = re.findall(r"\{'id': '([a-z-]+)', 'name'", RECIPES_TEXT)
        import ast
        recipes = []
        for node in ast.walk(ast.parse(RECIPES_TEXT)):
            if isinstance(node, ast.Dict):
                keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
                if keys[:2] == ['id', 'name'] and isinstance(node.values[0], ast.Constant):
                    recipes.append((node.lineno, node.col_offset, node.values[0].value, 'season' in keys))
        ids = [room_id for _, _, room_id, seasonal in sorted(recipes) if not seasonal]
        self.assertEqual(tuple(ids), BUILTIN_ROOMS)
        for room_id in ids:
            self.assertTrue(card_text(room_id), room_id)

    def test_plan_names_the_system_key(self):
        self.assertIn("screen-reader-enabled", (ROOT / "docs/plans/listening-room-accessibility.md").read_text())


if __name__ == '__main__':
    unittest.main()
