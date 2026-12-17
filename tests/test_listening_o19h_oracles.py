"""Independent acceptance oracles for O19H (play history marks; taste the listener can inspect and correct).

Owned by the O19H acceptance author, written from docs/plans/listening-room-history.md alone, before the
implementation. Two kinds of test live here:

* ORACLE self-tests (class Oracle): the pre-O19H state fixture really is what 2.11.0 reads, the fixture desk plays
  what the tests say it plays, and the scripted desktop and canary scanner work. They pass before the feature exists.
* PRODUCT checks: everything else. They FAIL (not error) until the implementation exists.

What runs:
  Desk            the real `room_session.Controller` over the session suite's FakeBackend, in its own state folder;
                  `restart()` is "a later launch", `crash_restart()` a launch after the process died without closing.
  LinkedDesk      the real `mcp_service.py serve`, the real `desktop_link.py` and the real session socket server over
                  a Desk: an MCP `play` travels the whole way to the session (criteria 3, 4, 12, 13, 15).
  ScriptedDesktop a fake desktop that speaks the link protocol to the real service and answers from a script
                  (criteria 11-13: what the service sends, and to whom).
  LinkOnly        the real `desktop_link.py` against the O18M fake service and a Desk (criteria 3, 4, 14, 15).
The fakes, the MCP client and the process runners are the O18M oracles' (tests/test_listening_o18m_oracles.py, same
owner role); nothing here changes them. Everything runs on loopback (tests/netguard.py).

Revision 2026-12-09 (strengthening; source: independent review of feat/o19h 2f40b02): DamagedHistory (criterion 9a)
and LocalOnlyOverTheLink (criterion 15) at the end of this file. Recorded in the plan's Acceptance revisions.

Revision 2026-12-10 (strengthening; source: independent review of feat/o19h 1be8781): HeavyNames (criteria 11 and 14:
a full history of long multibyte names, recorded or stored, still fits a link frame) and LoneSurrogate (criteria 9
and 9a) after those. Recorded in the plan's Acceptance revisions.

The room rule of criterion 2 and criteria 16-17 are the probe's (tests/probes/listening-o19h-acceptance.py); criterion
19 is the integration owner's full run.

Author-set numbers: PLAY_S 10 (an MCP play reaches the desk's history within 10 s), CONNECT_S 15 (the link is up within
15 s), KEPT 60 (more plays than any pre-O19H cap of 20 runs or 40 tracks must all be kept; the plan's floor is 1000).
"""
import copy
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
PLAN = ROOT / 'docs/plans/listening-room-history.md'
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import room_session  # noqa: E402
import session_service  # noqa: E402
from test_listening_session import FakeBackend  # noqa: E402
import test_listening_o18m_oracles as o18m  # noqa: E402  (a module, so its test classes are not collected here)

MARKS = ('chosen', 'station', 'someone_else')
NEW_ACTIONS = ('history.list', 'history.correct', 'taste.list', 'taste.correct')
NEW_TOOLS = {'list_history': 'read', 'list_taste': 'read', 'correct_history': 'configure', 'correct_taste': 'configure'}
NEW_LINK_OPS = ('history', 'taste', 'history.correct', 'taste.correct')
PLAY_S, CONNECT_S, KEPT = 10, 15, 60
NOT_YET = 'O19H is not implemented yet: '
NONE = type(None)
PLAY_FIELDS = {'id': str, 'time': (int, float), 'mark': str, 'attributed': str, 'corrected': bool,
               'corrected_by': (str, NONE), 'by': (str, NONE), 'name': (str, NONE), 'artist': (str, NONE),
               'station': (str, NONE), 'may_leave': bool, 'migrated': bool}
ARTIST_FIELDS = {'id': str, 'name': str, 'plays': int, 'removed': bool}

# A stream that must stay on this machine (Decision 4): its name, id and address are canaries over the link and MCP.
STREAM = {'id': 'radio-canary-9f31', 'name': 'Canary Harbour FM', 'url': 'https://stream.example.test/canary-9f31',
          'kind': 'radio', 'group': 'Radio'}
LOCAL_CANARIES = ('radio-canary-9f31', 'Canary Harbour', 'stream.example.test', 'canary-9f31')


def track(identity, name, artist=None):
    value = {'provider': 'jellyfin', 'id': identity, 'type': 'Audio', 'name': name, 'album': 'Fixture album'}
    if artist:
        value['artist'] = artist
    return value


CHOSEN = [track('c%d' % n, 'Chosen piece %d' % n, 'Chosen Quartet') for n in range(1, 5)]
OTHER = track('d1', 'Another choice', 'Other Singer')
STATION = [track('s%d' % n, 'Station piece %d' % n, 'Station Ensemble') for n in range(1, 5)]
GUEST = [track('g%d' % n, 'Guest piece %d' % n, 'Guest Trio') for n in range(1, 5)]
SHARED = track('x1', 'Shared piece', 'Shared Duo')


def station_recipe(name='Evening fixture'):
    return {'name': name, 'sources': [{'source_id': 'library', 'reference': {
        'provider': 'jellyfin', 'id': 'album-' + re.sub(r'\W', '', name.lower()), 'type': 'MusicAlbum', 'name': name + ' album'}}],
        'end_policy': 'stop'}


# ------------------------------------------------------------------------------------------------- the desk

class Desk:
    """The listener's session: the real controller, a fake player, a library the test sets, a clock the test moves."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.now = [1_800_000_000.]
        self.queue = mock.patch('online_services.jellyfin_queue', return_value=[])
        self.library = self.queue.start()
        self.controller = self.backend = None
        self.closed = []
        self._open()

    def _open(self):
        self.backend = FakeBackend()
        self.controller = room_session.Controller(self.backend, self.directory, clock=lambda: self.now[0])
        self.controller._home_action = lambda *_: None
        self.controller._route_preferred = lambda: None

    def settle(self):
        self.controller.worker.submit(lambda: None).result(timeout=10)

    def restart(self):
        self.controller.close()
        self._open()
        self.settle()

    def crash_restart(self):
        """A new launch on the same folder while the old controller was never closed (the process died)."""
        self.closed.append(self.controller)
        self._open()
        self.settle()

    def close(self):
        for controller in self.closed + [self.controller]:
            try:
                controller.close()
            except Exception:
                pass
        self.queue.stop()

    # -- session actions ---------------------------------------------------------------------------------------
    def act(self, action, args=None):
        self.now[0] += 60
        try:
            result = self.controller.dispatch(action, args or {})
        except room_session.SessionError as error:
            if action in NEW_ACTIONS and 'Unknown listening session action' in str(error):
                raise AssertionError(NOT_YET + 'the session has no %s action' % action)
            raise AssertionError('%s %r was refused: %s' % (action, args, error))
        self.settle()
        return result

    def refused(self, action, args):
        """The refusal text of an action that must be refused, or None when it was accepted."""
        try:
            self.controller.dispatch(action, args)
        except (ValueError, TypeError, KeyError) as error:      # SessionError is a ValueError
            return str(error) or type(error).__name__
        return None

    # -- playing -----------------------------------------------------------------------------------------------
    def choose(self, item):
        """The listener picks one library item, as Listen's library rows do."""
        return self.act('online', {'service': 'jellyfin', 'item': copy.deepcopy(item)})

    def choose_stream(self, item=None):
        """The listener tunes one stream, as Listen's radio rows do."""
        return self.act('music', {'item': copy.deepcopy(item or STREAM)})

    def start_station(self, tracks, name='Evening fixture'):
        self.library.return_value = copy.deepcopy(tracks)
        saved = self.act('station.save', {'station': station_recipe(name)})['station']
        self.act('station.start', {'id': saved['id']})
        return saved

    def track_ends(self):
        self.now[0] += 180
        self.backend.media = {'eof_reached': True}
        self.controller.refresh()
        self.settle()

    def next(self):
        return self.act('layer', {'layer': 'music', 'action': 'next'})

    def playing(self):
        music = (self.controller.active or {}).get('music') or {}
        return (music.get('reference') or {}).get('name') or music.get('name')

    # -- reading -----------------------------------------------------------------------------------------------
    def plays(self):
        answer = self.act('history.list', {})
        plays = answer.get('plays') if isinstance(answer, dict) else None
        if not isinstance(plays, list):
            raise AssertionError('history.list answers {"plays": [...]}: %r' % (answer,))
        for play in plays:
            well_formed(play, PLAY_FIELDS, 'play')
            if play['mark'] not in MARKS or play['attributed'] not in MARKS:
                raise AssertionError('a mark is one of %s: %r' % (MARKS, play))
            if play['corrected'] != (play['mark'] != play['attributed']):
                raise AssertionError('corrected says whether the mark differs from the attributed one: %r' % (play,))
        times = [play['time'] for play in plays]
        if times != sorted(times, reverse=True):
            raise AssertionError('history.list is newest first: %r' % times)
        if len({play['id'] for play in plays}) != len(plays):
            raise AssertionError('play ids are unique')
        return plays

    def play_named(self, name):
        found = [play for play in self.plays() if play['name'] == name]
        if not found:
            raise AssertionError('history has no play named %r: %r' % (name, [p['name'] for p in self.plays()]))
        return found[0]

    def marks(self):
        """[(name, mark)] oldest first."""
        return [(play['name'], play['mark']) for play in reversed(self.plays())]

    def taste(self):
        answer = self.act('taste.list', {})
        if not (isinstance(answer, dict) and isinstance(answer.get('artists'), list)
                and isinstance(answer.get('from_chosen'), list) and isinstance(answer.get('counts'), dict)):
            raise AssertionError('taste.list answers {"artists": [...], "from_chosen": [...], "counts": {...}}: %r' % (answer,))
        for artist in answer['artists']:
            well_formed(artist, ARTIST_FIELDS, 'artist')
        for entry in answer['from_chosen']:
            if not isinstance(entry, dict) or not isinstance(entry.get('name'), (str, NONE)) or 'artist' not in entry:
                raise AssertionError('a from_chosen entry has name and artist: %r' % (entry,))
        return answer

    def liked(self):
        """{artist name: plays} of the artists that are not removed."""
        return {a['name']: a['plays'] for a in self.taste()['artists'] if not a['removed']}

    def from_chosen(self):
        return [entry['name'] for entry in self.taste()['from_chosen']]

    def artist(self, name):
        found = [a for a in self.taste()['artists'] if a['name'].casefold() == name.casefold()]
        if not found:
            raise AssertionError('taste lists no artist %r: %r' % (name, self.taste()['artists']))
        return found[0]

    def everything(self):
        return json.dumps({'plays': self.plays(), 'taste': self.taste()}, sort_keys=True)


def well_formed(value, fields, what):
    if not isinstance(value, dict):
        raise AssertionError('a %s is an object: %r' % (what, value))
    for key, kind in fields.items():
        kinds = kind if isinstance(kind, tuple) else (kind,)
        if key not in value or not isinstance(value[key], kinds) or (isinstance(value[key], bool) and bool not in kinds):
            raise AssertionError('a %s carries %s (%s): %r' % (what, key, '/'.join(k.__name__ for k in kinds), value))


class DeskCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        os.chmod(self.dir, 0o700)
        self.desk = self.new_desk()

    def new_desk(self, name='desk'):
        desk = Desk(self.dir / name)
        self.addCleanup(desk.close)
        return desk


# ------------------------------------------------------------------------------------------------- pre-O19H state

LEGACY_STATION = {'id': 'station-0123456789abcdef', 'name': 'Old evening', 'sources': [{'source_id': 'library', 'reference': {
    'provider': 'jellyfin', 'id': 'old-album', 'type': 'MusicAlbum', 'name': 'Old album'}}], 'fallbacks': [],
    'preferences': {}, 'end_policy': 'stop', 'arc': 'none', 'generation': {'kind': 'collection'},
    'presenter': {'enabled': False, 'budget': {'every_tracks': 4, 'max_seconds': 18}}, 'speech': False}
LEGACY_OTHER = dict(LEGACY_STATION, id='station-fedcba9876543210', name='Old morning')
OLD = [track('o%d' % n, 'Old piece %d' % n, 'Old Favourite' if n < 4 else None) for n in range(1, 6)]


def legacy_session(now):
    """session.json as 2.11.0 writes it: station runs with their tracks, station memory, settings."""
    return {'version': 1, 'last_session': None,
            'settings': {'placement': 'here', 'still': False, 'reduced_motion': True, 'living_light': True,
                         'pause_on_disconnect': True, 'duck_on_call': False, 'keep_controls': False,
                         'follow_hours': True, 'captions': None},
            'recent': ['midnight-library'],
            'station_history': [
                {'id': 'aaaaaaaaaaaaaaaa', 'station': LEGACY_STATION, 'time': now - 3600, 'source_index': 0,
                 'tracks': OLD[:3]},
                {'id': 'bbbbbbbbbbbbbbbb', 'station': LEGACY_OTHER, 'time': now - 3 * 86400, 'source_index': 0,
                 'tracks': [OLD[3], 'not a track', OLD[4]]},
                {'id': 'cccccccccccccccc', 'station': LEGACY_STATION, 'time': now - 40 * 86400, 'source_index': 0,
                 'tracks': []}],
            'station_memory': {LEGACY_STATION['id']: {'liked_artists': ['old favourite'],
                                                      'disliked': [['Old piece 9', 'Somebody', None]], 'reset_at': -1}},
            'room_volume': 80., 'last_entered_at': now - 3600, 'placement': {'chosen': False, 'migrated': True}}


def plant_legacy(directory, now=1_800_000_000.):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    document = legacy_session(now)
    (directory / 'session.json').write_text(json.dumps(document))
    (directory / 'stations.json').write_text(json.dumps([LEGACY_STATION, LEGACY_OTHER]))
    return document


# ------------------------------------------------------------------------------------------------- the linked desk

class RealSession:
    """The real session socket server over a Desk's controller (the listener's running session)."""

    def __init__(self, directory, desk):
        self.path = Path(directory) / 'runtime' / 'session.sock'
        self.service = session_service.Service(desk.controller)
        self.server, self.descriptor = session_service.make_server(self.path, self.service)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.service.close()
        self.server.shutdown()
        self.server.server_close()
        self.path.unlink(missing_ok=True)
        os.close(self.descriptor)


def tool(client, name, arguments):
    """(value, refusal text): one of them is None."""
    status, body = client.call(name, arguments)
    text = o18m.refusal_text(status, body)
    return (None, text) if text is not None else (o18m.tool_value(body), None)


def tool_ok(client, name, arguments):
    value, text = tool(client, name, arguments)
    if text is not None:
        if name in NEW_TOOLS and re.search(r'-32601|-32602|unknown tool|not found', text, re.I):
            raise AssertionError(NOT_YET + 'the service has no %s tool (%s)' % (name, text[:200]))
        raise AssertionError('%s %r failed: %s' % (name, arguments, text[:400]))
    if not isinstance(value, dict):
        raise AssertionError('%s answers an object: %r' % (name, value))
    return value


class LinkedDesk(o18m.ServiceCase):
    """Service, link and session, all real; the desk's library and player are the fixtures."""

    def setUp(self):
        super().setUp()
        if not o18m.LINK.is_file():
            self.fail(o18m.missing(o18m.LINK))
        os.chmod(self.dir, 0o700)
        self.desk = Desk(self.dir / 'desk')
        self.addCleanup(self.desk.close)
        self.session = RealSession(self.dir, self.desk)
        self.addCleanup(self.session.stop)
        self.service = self.start()
        token = self.service.token('den-desktop', desktop='den')
        self.link = o18m.RunningLink(self.dir, 'http://127.0.0.1:%d' % self.service.port,
                                     o18m.token_file(self.dir, token, name='desktop-token'), self.session.path)
        self.addCleanup(self.link.stop)
        self.reader = self.client('reader', ('read',))
        up = o18m.wait_until(lambda: self.connected(self.service, self.reader, 'desktop:den'), CONNECT_S, .2)
        self.assertTrue(up, 'premise: the real link connected the desk to the service: %s' % self.link.output()[-800:])

    def client(self, name, grants, targets=('desktop:den',)):
        return o18m.McpClient(self.service.port, self.service.token(name, grants, targets))

    def guest_station(self, composer, tracks=GUEST):
        self.desk.library.return_value = copy.deepcopy(tracks)
        created = tool_ok(composer, 'create_station', {'name': 'Guest station', 'sources': [
            {'source_id': 'library', 'reference': o18m.station_definition()['sources'][0]['reference']}]})
        return created['id']

    def guest_play(self, client, station_id, extra=None):
        before = self.desk.playing()
        tool_ok(client, 'play', dict({'target': 'desktop:den', 'station_id': station_id}, **(extra or {})))
        started = o18m.wait_until(lambda: self.desk.playing() not in (None, before), PLAY_S, .1)
        self.assertTrue(started, 'premise: the MCP play started music on the desk: %s' % self.link.output()[-600:])
        self.desk.settle()
        return self.desk.playing()


class ScriptedDesktop(o18m.FakeDesktop):
    """A fake desktop for the real service that answers each request from `script(op, args) -> (ok, value)`."""

    def __init__(self, port, token, script):
        super().__init__(port, token, answer=False)
        self.script, self.answered = script, 0
        threading.Thread(target=self._answer, daemon=True).start()

    def _answer(self):
        while not self.closed.is_set():
            while self.answered < len(self.requests):
                message = self.requests[self.answered]
                self.answered += 1
                ok, value = self.script(message.get('op'), message.get('args') or {})
                reply = {'type': 'response', 'id': message.get('id'), 'ok': ok}
                reply['result' if ok else 'error'] = value
                try:
                    self.send(reply)
                except OSError:
                    return
            time.sleep(.02)

    def ops(self, since=0):
        return [(message.get('op'), message.get('args') or {}) for message in self.requests[since:]]


def scripted_play(identity='p-1', mark='station', **extra):
    return dict({'id': identity, 'time': 1_800_000_000., 'mark': mark, 'attributed': 'station', 'corrected': mark != 'station',
                 'corrected_by': None, 'by': None, 'name': 'Scripted piece', 'artist': 'Scripted Artist',
                 'station': 'Scripted station', 'may_leave': True, 'migrated': False}, **extra)


def desktop_script(op, args):
    if op == 'history':
        return True, {'plays': [scripted_play('p-2', 'chosen', attributed='chosen', station=None), scripted_play()], 'total': 2}
    if op == 'taste':
        return True, {'artists': [{'id': 'a-1', 'name': 'Scripted Artist', 'plays': 1, 'removed': False}],
                      'from_chosen': [{'name': 'Scripted piece', 'artist': 'Scripted Artist', 'play': 'p-2', 'may_leave': True}],
                      'counts': {'chosen': 1, 'station': 1, 'someone_else': 0}}
    if op == 'history.correct':
        return True, {'play': scripted_play(args.get('id'), args.get('mark'), corrected_by=args.get('client'))}
    if op == 'taste.correct':
        return True, {'artist': {'id': args.get('id'), 'name': 'Scripted Artist', 'plays': 1, 'removed': args.get('removed')}}
    if op in o18m.LINK_OPS:
        return True, {'message': 'ok', 'available': True}
    return False, 'this desktop answers only play, transport and status'


# ================================================================================================= ORACLE self-tests

class Oracle(DeskCase):
    """Premises. These pass on a build without O19H."""

    def test_legacy_fixture_is_what_2_11_reads(self):
        folder = self.dir / 'legacy'
        document = plant_legacy(folder)
        desk = self.new_desk('legacy')
        recent = desk.controller.dispatch('station.recent', {})['recent']
        self.assertEqual(recent, document['station_history'], 'the session reads the planted runs as they are')
        self.assertEqual(desk.controller.settings.get('reduced_motion'), True)
        self.assertIn(LEGACY_STATION['id'], desk.controller.station_memory)

    def test_fixture_desk_plays_what_the_tests_say(self):
        self.desk.choose(CHOSEN[0])
        self.assertEqual(self.desk.playing(), CHOSEN[0]['name'])
        self.desk.choose_stream()
        self.assertEqual(self.desk.playing(), STREAM['name'])
        self.desk.start_station(STATION)
        first = self.desk.playing()
        self.assertIn(first, [t['name'] for t in STATION])
        self.desk.track_ends()
        self.assertNotEqual(self.desk.playing(), first, 'a finished station track is followed by another')
        self.assertIn(self.desk.playing(), [t['name'] for t in STATION])
        self.desk.backend.fail_music = True
        self.desk.controller.dispatch('online', {'service': 'jellyfin', 'item': OTHER})
        self.desk.settle()
        self.assertNotEqual(self.desk.playing(), OTHER['name'], 'a failed start does not become the music')

    def test_scripted_desktop_and_canary_scanner(self):
        self.assertEqual(o18m.contains_canary({'name': 'Canary Harbour FM'}, LOCAL_CANARIES), ['Canary Harbour'])
        self.assertEqual(o18m.contains_canary({'name': CHOSEN[0]['name']}, LOCAL_CANARIES), [])
        self.assertEqual(desktop_script('history.correct', {'id': 'p-9', 'mark': 'chosen'})[1]['play']['mark'], 'chosen')
        self.assertFalse(desktop_script('history.delete', {})[0])
        with self.assertRaises(AssertionError):
            well_formed(dict(scripted_play(), corrected='yes'), PLAY_FIELDS, 'play')
        well_formed(scripted_play(), PLAY_FIELDS, 'play')


class OracleService(o18m.ServiceCase):
    def test_scripted_desktop_answers_the_real_service(self):
        service = self.start()
        desktop = ScriptedDesktop(service.port, service.token('den-desktop', desktop='den'), desktop_script)
        self.addCleanup(desktop.close)
        client = o18m.McpClient(service.port, service.token('all', o18m.GRANTS, ['desktop:den']))
        self.assertTrue(self.connected(service, client, 'desktop:den'))
        value = tool_ok(client, 'transport', {'target': 'desktop:den', 'action': 'pause'})
        self.assertEqual(value.get('done'), 'transport')
        self.assertEqual(desktop.ops()[-1][0], 'transport')


# ================================================================================================= A. marks

class Attribution(DeskCase):
    """Criteria 1, 2: who put each play on, as the session records it."""

    def test_what_the_listener_picks_is_chosen(self):
        self.assertEqual(self.desk.plays(), [], 'a new state has no plays')
        self.desk.choose(CHOSEN[0])
        self.desk.choose_stream()
        plays = self.desk.plays()
        self.assertEqual([(p['name'], p['mark'], p['attributed'], p['by'], p['station'], p['migrated']) for p in reversed(plays)],
                         [(CHOSEN[0]['name'], 'chosen', 'chosen', None, None, False),
                          (STREAM['name'], 'chosen', 'chosen', None, None, False)])
        library, stream = plays[1], plays[0]
        self.assertEqual(library['artist'], 'Chosen Quartet')
        self.assertTrue(library['may_leave'], 'a library item may leave the machine')
        self.assertFalse(stream['may_leave'], 'a stream stays local (Decision 4)')
        self.assertGreater(stream['time'], library['time'])

    def test_a_station_run_is_station_all_the_way(self):
        saved = self.desk.start_station(STATION)
        self.desk.track_ends()
        self.desk.next()
        marks = self.desk.marks()
        self.assertEqual(len(marks), 3, 'the first track, the one after it ended and the one after Next: %r' % marks)
        self.assertEqual({mark for _, mark in marks}, {'station'}, 'the station picked every one: %r' % marks)
        self.assertTrue({name for name, _ in marks} <= {t['name'] for t in STATION})
        self.assertEqual({p['station'] for p in self.desk.plays()}, {saved['name']}, 'each play names its station')
        self.assertEqual({p['by'] for p in self.desk.plays()}, {None})
        run = self.desk.controller.dispatch('station.recent', {})['recent'][0]
        self.desk.act('station.replay', {'id': run['id']})
        self.assertEqual(self.desk.plays()[0]['mark'], 'station', 'replaying a run is the station again')

    def test_an_item_the_listener_queues_into_a_station_is_chosen(self):
        self.desk.start_station(STATION)
        self.desk.act('station.play_next', {'item': copy.deepcopy(CHOSEN[1])})
        self.desk.track_ends()
        self.assertEqual(self.desk.playing(), CHOSEN[1]['name'], 'premise: Play next plays the queued item next')
        self.desk.track_ends()
        marks = self.desk.marks()
        self.assertEqual(marks[1], (CHOSEN[1]['name'], 'chosen'), 'the queued item is the listener\'s choice: %r' % marks)
        self.assertEqual([mark for _, mark in marks], ['station', 'chosen', 'station'],
                         'and the station\'s own picks around it stay station: %r' % marks)

    def test_marks_do_not_stick_to_the_next_play(self):
        self.desk.start_station(STATION)
        self.desk.choose(CHOSEN[0])
        self.desk.start_station(STATION, 'Second fixture')
        self.desk.choose_stream()
        self.assertEqual([mark for _, mark in self.desk.marks()], ['station', 'chosen', 'station', 'chosen'])

    def test_only_a_started_item_is_a_play(self):
        self.desk.choose(CHOSEN[0])
        self.desk.backend.fail_music = True
        self.desk.controller.dispatch('online', {'service': 'jellyfin', 'item': OTHER})
        self.desk.settle()
        self.desk.backend.fail_music = False
        self.assertEqual([name for name, _ in self.desk.marks()], [CHOSEN[0]['name']], 'a start that failed is no play')
        self.desk.choose(CHOSEN[1])
        self.desk.act('transport', {'action': 'pause'})
        self.desk.act('transport', {'action': 'play'})
        self.desk.controller.refresh()
        self.assertEqual([name for name, _ in self.desk.marks()], [CHOSEN[0]['name'], CHOSEN[1]['name']],
                         'pausing and resuming is the same play')

    def test_history_keeps_every_play_in_order(self):
        names = []
        for n in range(KEPT):
            item = track('k%d' % n, 'Kept piece %d' % n, 'Artist %d' % (n % 7))
            self.desk.choose(item)
            names.append(item['name'])
        before = self.desk.plays()
        self.assertEqual([p['name'] for p in reversed(before)], names, 'all %d plays, oldest to newest' % KEPT)
        self.desk.restart()
        self.assertEqual(self.desk.plays(), before, 'and the same list, ids and all, after a restart')
        limited = self.desk.act('history.list', {'limit': 5})
        self.assertEqual([p['id'] for p in limited['plays']], [p['id'] for p in before[:5]], 'limit gives the newest')
        self.assertEqual(limited.get('total'), KEPT, 'total counts the kept plays, whatever the limit')


class SomeoneElse(LinkedDesk):
    """Criteria 3, 4: a play that arrives over MCP is someone else's, however quiet the desk was."""

    def test_an_mcp_play_on_an_idle_desk_is_someone_else(self):
        self.assertIsNone(self.desk.controller.active, 'premise: the desk is idle, nothing was ever played')
        guest = self.client('guest-agent', ('read', 'compose', 'perform'))
        station_id = self.guest_station(guest)
        first = self.guest_play(guest, station_id)
        plays = self.desk.plays()
        self.assertEqual(len(plays), 1, plays)
        self.assertEqual((plays[0]['name'], plays[0]['mark'], plays[0]['attributed']), (first, 'someone_else', 'someone_else'))
        self.assertEqual(plays[0]['by'], 'guest-agent', 'the play names the client whose token started it')
        self.desk.track_ends()
        tool_ok(guest, 'transport', {'target': 'desktop:den', 'action': 'next'})
        o18m.wait_until(lambda: len(self.desk.plays()) >= 3, PLAY_S, .2)
        marks = self.desk.marks()
        self.assertEqual(len(marks), 3, 'the guest\'s station went on to two more tracks: %r' % marks)
        self.assertEqual({mark for _, mark in marks}, {'someone_else'}, 'what follows the guest\'s play is still not the '
                         'listener\'s: %r' % marks)
        self.desk.next()
        self.assertEqual(self.desk.plays()[0]['mark'], 'someone_else', 'the listener skipping ahead in the guest\'s '
                         'station chose no item')
        taste = self.desk.taste()
        self.assertEqual([a for a in taste['artists'] if not a['removed']], [], 'none of it is the listener\'s taste')
        self.assertEqual(taste['from_chosen'], [])
        self.assertEqual(taste['counts'].get('chosen'), 0)
        self.assertEqual(taste['counts'].get('someone_else'), len(self.desk.plays()))
        # The listener takes over: the mark does not stick.
        self.desk.start_station(STATION)
        self.assertEqual((self.desk.plays()[0]['mark'], self.desk.plays()[0]['by']), ('station', None),
                         'a station the listener starts right after the guest is the listener\'s station')
        tool_ok(guest, 'transport', {'target': 'desktop:den', 'action': 'next'})
        o18m.wait_until(lambda: len(self.desk.plays()) >= 6, PLAY_S, .2)
        self.assertEqual(len(self.desk.plays()), 6)
        self.assertEqual(self.desk.plays()[0]['mark'], 'station', 'a guest skipping ahead in the listener\'s station '
                         'does not make the next track the guest\'s')
        self.desk.choose(CHOSEN[0])
        self.assertEqual((self.desk.plays()[0]['mark'], self.desk.plays()[0]['by']), ('chosen', None))
        self.assertEqual(self.desk.liked(), {'Chosen Quartet': 1})

    def test_an_mcp_play_cannot_pose_as_the_listener(self):
        self.desk.choose(CHOSEN[0])
        guest = self.client('guest-agent', ('read', 'compose', 'perform'))
        station_id = self.guest_station(guest)
        name = self.guest_play(guest, station_id, {'mark': 'chosen', 'by': 'the listener', 'client': 'desktop',
                                                   'origin': 'desktop', 'attributed': 'chosen'})
        play = self.desk.play_named(name)
        self.assertEqual((play['mark'], play['attributed'], play['by']), ('someone_else', 'someone_else', 'guest-agent'),
                         'tool arguments cannot change who a play is attributed to')
        self.assertEqual(self.desk.liked(), {'Chosen Quartet': 1})


class LinkCase(DeskCase):
    """The real desktop link between the O18M fake service and a Desk. (Revision 2026-12-09: the fixture of LinkOnly,
    moved to a base class unchanged so that LocalOnlyOverTheLink can share it; LinkOnly's checks are what they were.)"""

    def setUp(self):
        super().setUp()
        self.token = 'desk-' + os.urandom(18).hex()
        self.session = RealSession(self.dir, self.desk)
        self.addCleanup(self.session.stop)
        self.service = o18m.FakeLinkService(self.token)
        self.addCleanup(self.service.stop)
        self.link = o18m.RunningLink(self.dir, self.service.url, o18m.token_file(self.dir, self.token), self.session.path)
        self.addCleanup(self.link.stop)
        if not self.service.hello.wait(CONNECT_S):
            self.fail('premise: the link connected: %s' % self.link.output()[-800:])

    def ask(self, op, args=None):
        answer = self.service.request(op, args or {})
        if answer is None:
            self.fail('the link did not answer %s within 5 s: %s' % (op, self.link.output()[-600:]))
        return answer

    def ask_ok(self, op, args=None):
        answer = self.ask(op, args)
        if not answer.get('ok'):
            self.fail((NOT_YET if op in NEW_LINK_OPS else '') + 'the link refused %s: %r' % (op, answer.get('error')))
        return answer.get('result') or {}

    def link_play(self, args):
        before = len(self.desk.plays())
        self.desk.library.return_value = copy.deepcopy(GUEST)
        self.ask_ok('play', dict({'station': o18m.station_definition()}, **args))
        o18m.wait_until(lambda: len(self.desk.plays()) > before, PLAY_S, .1)
        plays = self.desk.plays()
        self.assertEqual(len(plays), before + 1, 'the link play is one new play')
        return plays[0]


class LinkOnly(LinkCase):
    """Criteria 3, 4, 14, 15: the real desktop link between the O18M fake service and a Desk."""

    def test_a_link_play_is_someone_else_whatever_it_says(self):
        play = self.link_play({'client': 'fixture-agent'})
        self.assertEqual((play['mark'], play['by']), ('someone_else', 'fixture-agent'))
        play = self.link_play({})
        self.assertEqual((play['mark'], play['by']), ('someone_else', None), 'an older service names no client')
        for client in ('x' * 5000, {'name': 'fixture'}, 7, 'two\nlines', ''):
            play = self.link_play({'client': client, 'mark': 'chosen', 'origin': 'desktop'})
            self.assertEqual(play['mark'], 'someone_else', 'client %r' % (str(client)[:20],))
            self.assertTrue(play['by'] is None or (len(play['by']) <= 64 and play['by'].isprintable() and play['by']),
                            'by is a short printable name or nothing: %r' % (play['by'],))
        self.assertEqual(self.desk.liked(), {})

    def test_history_over_the_link_hides_what_must_stay_local(self):
        self.desk.choose(CHOSEN[0])
        self.desk.choose_stream()
        self.desk.start_station(STATION)
        local = self.desk.plays()
        result = self.ask_ok('history', {})
        self.assertEqual([p.get('id') for p in result.get('plays') or []], [p['id'] for p in local],
                         'the link lists every play, local-only ones too, so each can be corrected')
        by_id = {p['id']: p for p in result['plays']}
        for play in local:
            sent = by_id[play['id']]
            self.assertEqual((sent.get('mark'), sent.get('time'), sent.get('may_leave')), (play['mark'], play['time'], play['may_leave']))
            if play['may_leave']:
                self.assertEqual((sent.get('name'), sent.get('artist')), (play['name'], play['artist']))
            else:
                self.assertEqual((sent.get('name'), sent.get('artist'), sent.get('station')), (None, None, None),
                                 'a local-only play leaves without its name')
        taste = self.ask_ok('taste', {})
        self.assertEqual([e.get('name') for e in taste.get('from_chosen') or []], [CHOSEN[0]['name']],
                         'From what you chose, as the link sends it, leaves the stream out')
        self.ask_ok('history.correct', {'id': local[1]['id'], 'mark': 'someone_else', 'client': 'fixture-agent'})
        self.ask('status', {})
        time.sleep(1)
        for frame in self.service.frames:
            self.assertEqual(o18m.contains_canary(frame, LOCAL_CANARIES), [],
                             'a frame carries the local stream\'s name, id or address: %s' % frame[:300])

    def test_hostile_corrections_over_the_link_change_nothing(self):
        self.desk.choose(CHOSEN[0])
        self.desk.start_station(STATION)
        play = self.desk.play_named(CHOSEN[0]['name'])
        artist = self.desk.artist('Chosen Quartet')
        self.ask_ok('history', {})
        before = self.desk.everything()
        hostile = [('history.delete', {'id': play['id']}), ('history.clear', {}), ('history.forget', {'id': play['id']}),
                   ('taste.reset', {}), ('taste.delete', {'id': artist['id']}), ('station.reset_memory', {'id': 'any'}),
                   ('history.correct', {'id': play['id'], 'mark': 'deleted'}), ('history.correct', {'id': play['id']}),
                   ('history.correct', {'id': play['id'], 'mark': 'Chosen'}), ('history.correct', {'id': [play['id']], 'mark': 'station'}),
                   ('history.correct', {'id': 'no-such-play', 'mark': 'station'}), ('history.correct', {'mark': 'station'}),
                   ('history.correct', {'id': play['id'], 'mark': None}), ('history.correct', {'id': play['id'], 'mark': ['station']}),
                   ('taste.correct', {'id': artist['id'], 'removed': 'yes'}), ('taste.correct', {'id': artist['id']}),
                   ('taste.correct', {'id': 'no-such-artist', 'removed': True}), ('taste.correct', {'id': {'a': 1}, 'removed': True}),
                   ('HISTORY.CORRECT', {'id': play['id'], 'mark': 'station'})]
        for op, args in hostile:
            answer = self.ask(op, args)
            self.assertIs(answer.get('ok'), False, 'op %s %r was not refused: %r' % (op, args, answer))
        self.assertEqual(self.desk.everything(), before, 'refused requests changed no play and no taste')
        # Extra fields ride along with a valid correction: only the mark changes.
        answer = self.ask('history.correct', {'id': play['id'], 'mark': 'station', 'client': 'fixture-agent',
                                              'name': 'Renamed', 'time': 0, 'artist': 'Nobody', 'attributed': 'station'})
        after = self.desk.play_named(CHOSEN[0]['name'])
        if answer.get('ok'):
            self.assertEqual((after['mark'], after['attributed'], after['corrected_by']), ('station', 'chosen', 'fixture-agent'))
        else:
            self.assertEqual(after, play, 'a refused correction changed the play')
        self.assertEqual((after['id'], after['time'], after['artist']), (play['id'], play['time'], play['artist']))
        self.assertTrue(self.link.alive(), 'the link is still running')


# ================================================================================================= B. taste

class Taste(DeskCase):
    """Criteria 5-8: taste comes from chosen plays only, and the listener's corrections decide."""

    def listen(self):
        self.desk.choose(CHOSEN[0])
        self.desk.choose(CHOSEN[1])
        self.desk.choose_stream()
        self.desk.start_station(STATION[:2] + [SHARED])
        self.desk.track_ends()
        self.desk.track_ends()

    def test_station_plays_are_not_the_listeners_taste(self):
        self.listen()
        self.assertEqual([mark for _, mark in self.desk.marks()], ['chosen'] * 3 + ['station'] * 3)
        self.assertEqual(self.desk.liked(), {'Chosen Quartet': 2}, 'only the artists of chosen plays, counted by chosen plays')
        self.assertEqual(sorted(self.desk.from_chosen()), sorted([CHOSEN[0]['name'], CHOSEN[1]['name'], STREAM['name']]))
        taste = self.desk.taste()
        self.assertEqual({key: taste['counts'].get(key) for key in MARKS}, {'chosen': 3, 'station': 3, 'someone_else': 0})
        for name in ('Station Ensemble', 'Shared Duo', 'Station piece', 'Shared piece'):
            self.assertNotIn(name, json.dumps([taste['artists'], taste['from_chosen']]), 'a station pick shows in taste')
        # The same piece, once chosen: one chosen play counts, the station's three plays of that artist do not.
        self.desk.start_station([SHARED], 'Shared fixture')
        self.desk.choose(SHARED)
        self.assertEqual(self.desk.liked(), {'Chosen Quartet': 2, 'Shared Duo': 1})
        self.assertEqual(self.desk.from_chosen().count(SHARED['name']), 1, 'one entry for one item')
        self.assertEqual(self.desk.from_chosen()[0], SHARED['name'], 'From what you chose is newest first')

    def test_many_station_plays_never_outweigh_one_choice(self):
        self.desk.choose(OTHER)
        for round_ in range(3):
            self.desk.start_station(STATION, 'Heavy rotation %d' % round_)
            for _ in range(3):
                self.desk.track_ends()
        taste = self.desk.taste()
        self.assertGreaterEqual(taste['counts'].get('station'), 9)
        self.assertEqual(self.desk.liked(), {'Other Singer': 1})
        self.assertEqual(self.desk.from_chosen(), [OTHER['name']])

    def test_correcting_a_mark_moves_taste(self):
        self.listen()
        station_play = next(p for p in self.desk.plays() if p['artist'] == 'Station Ensemble')
        answer = self.desk.act('history.correct', {'id': station_play['id'], 'mark': 'chosen'})
        self.assertEqual(((answer or {}).get('play') or {}).get('mark'), 'chosen', 'history.correct answers the play')
        fixed = self.desk.play_named(station_play['name'])
        self.assertEqual((fixed['mark'], fixed['attributed'], fixed['corrected'], fixed['corrected_by']),
                         ('chosen', 'station', True, None), 'the play keeps what it was attributed as')
        self.assertEqual(self.desk.liked(), {'Chosen Quartet': 2, 'Station Ensemble': 1})
        self.assertIn(station_play['name'], self.desk.from_chosen())
        chosen_play = self.desk.play_named(CHOSEN[0]['name'])
        self.desk.act('history.correct', {'id': chosen_play['id'], 'mark': 'someone_else'})
        self.assertEqual(self.desk.liked(), {'Chosen Quartet': 1, 'Station Ensemble': 1})
        self.assertNotIn(CHOSEN[0]['name'], self.desk.from_chosen())
        self.assertEqual({k: self.desk.taste()['counts'].get(k) for k in MARKS}, {'chosen': 3, 'station': 2, 'someone_else': 1})
        self.desk.act('history.correct', {'id': chosen_play['id'], 'mark': 'chosen'})
        again = self.desk.play_named(CHOSEN[0]['name'])
        self.assertEqual((again['mark'], again['corrected']), ('chosen', False), 'correcting back is no correction')
        self.assertEqual(len(self.desk.plays()), 6, 'a correction adds and removes no play')

    def test_a_removed_artist_stays_out_of_later_recommendations(self):
        self.desk.choose(CHOSEN[0])
        self.desk.choose(CHOSEN[1])
        self.desk.choose(OTHER)
        quartet = self.desk.artist('Chosen Quartet')
        answer = self.desk.act('taste.correct', {'id': quartet['id'], 'removed': True})
        self.assertIs(((answer or {}).get('artist') or {}).get('removed'), True, 'taste.correct answers the artist')
        self.assertEqual(self.desk.liked(), {'Other Singer': 1})
        self.assertTrue(self.desk.artist('Chosen Quartet')['removed'], 'a removed artist stays listed, so it can be restored')
        self.assertEqual(self.desk.from_chosen(), [OTHER['name']])
        # Later listening does not bring it back, however the name is cased.
        self.desk.choose(track('c9', 'A later piece', 'CHOSEN QUARTET'))
        self.desk.choose(CHOSEN[2])
        self.assertEqual(self.desk.liked(), {'Other Singer': 1}, 'later chosen plays do not undo the listener\'s removal')
        self.assertEqual(self.desk.from_chosen(), [OTHER['name']])
        self.assertEqual(self.desk.plays()[0]['mark'], 'chosen', 'the plays themselves keep their marks')
        self.desk.act('taste.correct', {'id': quartet['id'], 'removed': False})
        self.assertEqual(self.desk.liked().get('Chosen Quartet'), 4, 'restored, with every chosen play counted')
        self.assertEqual(set(self.desk.from_chosen()), {OTHER['name'], 'A later piece', CHOSEN[0]['name'],
                                                         CHOSEN[1]['name'], CHOSEN[2]['name']})

    def test_invalid_corrections_are_refused_and_change_nothing(self):
        self.listen()
        play = self.desk.plays()[0]
        artist = self.desk.artist('Chosen Quartet')
        before = self.desk.everything()
        for action, args in [('history.correct', {'id': 'no-such-play', 'mark': 'chosen'}),
                             ('history.correct', {'id': play['id'], 'mark': 'deleted'}),
                             ('history.correct', {'id': play['id'], 'mark': 'Chosen'}),
                             ('history.correct', {'id': play['id'], 'mark': None}),
                             ('history.correct', {'id': play['id']}), ('history.correct', {'mark': 'chosen'}),
                             ('history.correct', {'id': play['id'], 'mark': 3}),
                             ('taste.correct', {'id': 'no-such-artist', 'removed': True}),
                             ('taste.correct', {'id': artist['id'], 'removed': 'yes'}),
                             ('taste.correct', {'id': artist['id']})]:
            self.assertIsNotNone(self.desk.refused(action, args), '%s %r was accepted' % (action, args))
        self.assertEqual(self.desk.everything(), before)


# ================================================================================================= C. persistence

class Persistence(DeskCase):
    """Criterion 9: marks, corrections and removals outlast the process, and steer what comes after."""

    def test_corrections_survive_a_restart_and_a_crash(self):
        self.desk.choose(CHOSEN[0])
        self.desk.choose(OTHER)
        self.desk.start_station(STATION)
        self.desk.track_ends()
        station_play = self.desk.plays()[0]
        chosen_play = self.desk.play_named(CHOSEN[0]['name'])
        self.desk.act('history.correct', {'id': station_play['id'], 'mark': 'chosen'})
        self.desk.act('history.correct', {'id': chosen_play['id'], 'mark': 'someone_else'})
        marked = self.desk.plays()
        self.desk.crash_restart()
        self.assertEqual(self.desk.plays(), marked, 'a corrected mark is on disk when the correction is answered')
        self.desk.act('taste.correct', {'id': self.desk.artist('Other Singer')['id'], 'removed': True})
        before = self.desk.everything()
        self.assertEqual(self.desk.liked(), {'Station Ensemble': 1})
        for how in ('crash_restart', 'restart'):
            getattr(self.desk, how)()
            self.assertEqual(self.desk.everything(), before, 'after a %s: the same plays, marks and taste' % how)
        # What comes later follows the corrections.
        self.desk.choose(track('d2', 'Another later choice', 'Other Singer'))
        self.desk.choose(CHOSEN[1])
        self.assertEqual(self.desk.liked(), {'Station Ensemble': 1, 'Chosen Quartet': 1},
                         'the removed artist stays removed after the restart; the corrected play still does not count')
        self.assertEqual(self.desk.from_chosen(), [CHOSEN[1]['name'], station_play['name']])
        self.desk.restart()
        self.assertEqual(self.desk.play_named(station_play['name'])['mark'], 'chosen')
        self.assertEqual(self.desk.play_named(CHOSEN[0]['name'])['corrected'], True)

    def test_a_second_session_folder_shares_nothing(self):
        self.desk.choose(CHOSEN[0])
        other = self.new_desk('other')
        self.assertEqual(other.plays(), [])
        self.assertEqual(other.taste()['artists'], [])


# ================================================================================================= D. migration

class Migration(DeskCase):
    """Criterion 10: the history a 2.11.0 state holds is all still there, and none of it is taken for taste."""

    def setUp(self):
        super().setUp()
        self.document = plant_legacy(self.dir / 'legacy')
        self.desk = self.new_desk('legacy')

    def expected(self):
        return sorted((entry['time'], t['name'], t.get('artist'), entry['station']['name'])
                      for entry in self.document['station_history'] for t in entry['tracks'] if isinstance(t, dict))

    def test_old_runs_become_station_plays_and_nothing_is_lost(self):
        plays = self.desk.plays()
        self.assertEqual(sorted((p['time'], p['name'], p['artist'], p['station']) for p in plays), self.expected(),
                         'one play for every track of every old run, at its run\'s time, under its station')
        self.assertEqual({(p['mark'], p['attributed'], p['migrated'], p['by']) for p in plays}, {('station', 'station', True, None)},
                         'old plays were station runs: they are marked station, and flagged as migrated')
        self.assertEqual([p['name'] for p in plays[:3]], [t['name'] for t in reversed(OLD[:3])],
                         'within a run the last track played is the newest')
        taste = self.desk.taste()
        self.assertEqual((taste['artists'], taste['from_chosen']), ([], []), 'no taste is inferred from old history')
        # The pre-O19H surfaces are untouched.
        self.assertEqual(self.desk.controller.dispatch('station.recent', {})['recent'], self.document['station_history'])
        self.assertEqual(self.desk.controller.station_memory, self.document['station_memory'])
        self.assertEqual(self.desk.controller.settings.get('reduced_motion'), True)
        self.assertEqual(self.desk.controller.snapshot().get('room_volume'), 80.)

    def test_migration_happens_once_and_corrections_to_old_plays_hold(self):
        first = self.desk.plays()
        self.assertEqual(len(first), 5)
        self.desk.restart()
        self.assertEqual(self.desk.plays(), first, 'a second launch migrates nothing again: same plays, same ids')
        old = self.desk.play_named(OLD[0]['name'])
        self.desk.act('history.correct', {'id': old['id'], 'mark': 'chosen'})
        self.desk.choose(CHOSEN[0])
        self.desk.crash_restart()
        self.desk.restart()
        plays = self.desk.plays()
        self.assertEqual(len(plays), 6, 'five old plays and the new one')
        self.assertEqual(plays[0]['name'], CHOSEN[0]['name'], 'new plays come before the old ones')
        self.assertFalse(plays[0]['migrated'])
        fixed = self.desk.play_named(OLD[0]['name'])
        self.assertEqual((fixed['mark'], fixed['attributed'], fixed['migrated']), ('chosen', 'station', True))
        self.assertEqual(self.desk.liked(), {'Old Favourite': 1, 'Chosen Quartet': 1})

    def test_the_old_state_still_works_and_can_be_read_by_2_11(self):
        self.desk.plays()
        self.desk.library.return_value = copy.deepcopy(OLD)
        self.desk.act('station.replay', {'id': 'aaaaaaaaaaaaaaaa'})
        self.assertEqual(self.desk.playing(), OLD[0]['name'], 'an old run still replays from its first track')
        self.assertEqual(self.desk.plays()[0]['mark'], 'station')
        self.desk.restart()
        stored = json.loads((self.dir / 'legacy' / 'session.json').read_text())
        kept = {entry['id']: entry for entry in stored.get('station_history') or [] if isinstance(entry, dict)}
        for entry in self.document['station_history']:
            self.assertIn(entry['id'], kept, 'session.json keeps the old runs, so 2.11.0 can still read this state')
            if entry['id'] != 'aaaaaaaaaaaaaaaa':
                self.assertEqual(kept[entry['id']], entry)
        self.assertEqual(stored.get('station_memory'), self.document['station_memory'])
        self.assertEqual((stored.get('settings') or {}).get('reduced_motion'), True)

    def test_a_state_without_history_starts_empty(self):
        folder = self.dir / 'bare'
        folder.mkdir()
        (folder / 'session.json').write_text(json.dumps({'version': 1, 'last_session': None, 'recent': []}))
        desk = self.new_desk('bare')
        self.assertEqual(desk.plays(), [])
        (self.dir / 'odd').mkdir()
        (self.dir / 'odd' / 'session.json').write_text(json.dumps(dict(legacy_session(1_800_000_000.), station_history=[
            {'id': 'dddddddddddddddd', 'station': LEGACY_STATION, 'time': 1_799_000_000., 'source_index': 0,
             'tracks': [OLD[0], None, 7, {'provider': 'jellyfin', 'id': 'nameless', 'type': 'Audio'}]}])))
        odd = self.new_desk('odd')
        names = [p['name'] for p in odd.plays()]
        self.assertIn(OLD[0]['name'], names, 'odd entries beside it do not cost a good track its place')
        self.assertLessEqual(len(names), 2)


# ================================================================================================= E. MCP

class McpTools(o18m.ServiceCase):
    """Criteria 11-13: the four tools, their grants and targets, and what reaches which desktop."""

    def setUp(self):
        super().setUp()
        self.service = self.start()
        self.den = ScriptedDesktop(self.service.port, self.service.token('den-desktop', desktop='den'), desktop_script)
        self.addCleanup(self.den.close)
        self.attic = ScriptedDesktop(self.service.port, self.service.token('attic-desktop', desktop='attic'), desktop_script)
        self.addCleanup(self.attic.close)
        self.all = self.client('all-grants', o18m.GRANTS)
        self.assertTrue(self.connected(self.service, self.all, 'desktop:den'), 'premise: the scripted desktop is connected')

    def client(self, name, grants, targets=('desktop:den',)):
        return o18m.McpClient(self.service.port, self.service.token(name, grants, targets))

    def require_tools(self):
        offered = {t['name'] for t in self.all.tools()}
        for name in NEW_TOOLS:
            self.assertIn(name, offered, NOT_YET + 'tools/list offers no ' + name)

    def arguments(self, name, target='desktop:den'):
        return dict({'list_history': {}, 'list_taste': {}, 'correct_history': {'id': 'p-1', 'mark': 'chosen'},
                     'correct_taste': {'id': 'a-1', 'removed': True}}[name], target=target)

    def test_the_tools_exist_with_their_grants(self):
        tools = {t['name']: t for t in self.all.tools()}
        for name, grant in NEW_TOOLS.items():
            self.assertIn(name, tools, NOT_YET + 'tools/list offers no ' + name)
            self.assertEqual((tools[name].get('_meta') or {}).get(o18m.GRANT_META), grant, name + ' declares its grant')
            self.assertIn('target', (tools[name].get('inputSchema') or {}).get('required') or [], name + ' requires a target')
        plays = tool_ok(self.all, 'list_history', self.arguments('list_history'))
        self.assertEqual([p.get('id') for p in plays.get('plays') or []], ['p-2', 'p-1'], 'list_history answers the desktop\'s plays')
        taste = tool_ok(self.all, 'list_taste', self.arguments('list_taste'))
        self.assertEqual([a.get('name') for a in taste.get('artists') or []], ['Scripted Artist'])
        self.assertEqual([e.get('name') for e in taste.get('from_chosen') or []], ['Scripted piece'])
        self.assertEqual([op for op, _ in self.den.ops() if op in NEW_LINK_OPS], ['history', 'taste'],
                         'each read is one request to the granted desktop')

    def test_read_cannot_correct_and_configure_can(self):
        self.require_tools()
        tool_ok(self.all, 'list_history', self.arguments('list_history'))
        reader = self.client('reader', ('read',))
        everything_but = self.client('all-but-configure', ('read', 'compose', 'perform'))
        tool_ok(reader, 'list_history', self.arguments('list_history'))
        tool_ok(reader, 'list_taste', self.arguments('list_taste'))
        sent = len(self.den.requests)
        for client, label in ((reader, 'read only'), (everything_but, 'read, compose and perform')):
            for name in ('correct_history', 'correct_taste'):
                for arguments in (self.arguments(name), {}, {'target': 'desktop:den'}):
                    value, text = tool(client, name, arguments)
                    self.assertIsNotNone(text, '%s with %s was not refused: %r' % (name, label, value))
                    self.assertIn('configure', text.lower(), '%s with %s: the refusal names the configure grant: %s' % (name, label, text))
        time.sleep(.3)
        self.assertEqual(len(self.den.requests), sent, 'a refused correction sent nothing to the desktop')
        configurer = self.client('curator', ('configure',))
        value = tool_ok(configurer, 'correct_history', self.arguments('correct_history'))
        self.assertEqual((value.get('play') or {}).get('mark'), 'chosen', 'correct_history answers the corrected play')
        value = tool_ok(configurer, 'correct_taste', self.arguments('correct_taste'))
        self.assertIs((value.get('artist') or {}).get('removed'), True)
        self.assertEqual(self.den.ops(sent), [('history.correct', {'id': 'p-1', 'mark': 'chosen', 'client': 'curator'}),
                                             ('taste.correct', {'id': 'a-1', 'removed': True, 'client': 'curator'})],
                         'configure reaches the desktop, with the client named by its token and nothing else')
        for name in ('list_history', 'list_taste'):
            value, text = tool(configurer, name, self.arguments(name))
            self.assertIsNotNone(text, 'configure alone does not read: ' + name)
            self.assertIn('read', text.lower())

    def test_only_the_granted_desktop_and_never_a_station_target(self):
        self.require_tools()
        tool_ok(self.all, 'list_history', self.arguments('list_history'))
        elsewhere = self.client('attic-only', o18m.GRANTS, ('desktop:attic', 'station:evening'))
        sent = len(self.den.requests)
        for name in NEW_TOOLS:
            value, text = tool(elsewhere, name, self.arguments(name))
            self.assertIsNotNone(text, '%s on a desktop the token does not name was not refused: %r' % (name, value))
            self.assertRegex(text.lower(), 'target|grant', name)
            value, text = tool(elsewhere, name, self.arguments(name, 'station:evening'))
            self.assertIsNotNone(text, '%s on a station target answered: %r' % (name, value))
            self.assertIn('unavailable', text.lower(), 'a station stream has no history yet: ' + text)
            value, text = tool(self.all, name, {k: v for k, v in self.arguments(name).items() if k != 'target'})
            self.assertIsNotNone(text, name + ' without a target was not refused')
        time.sleep(.3)
        self.assertEqual(len(self.den.requests), sent, 'the other desktop received nothing')
        tool_ok(elsewhere, 'correct_history', self.arguments('correct_history', 'desktop:attic'))
        self.assertEqual(self.attic.ops()[-1][0], 'history.correct')
        self.assertEqual(len(self.den.requests), sent)

    def test_bad_arguments_are_refused_on_the_service(self):
        self.require_tools()
        tool_ok(self.all, 'list_history', self.arguments('list_history'))
        sent = len(self.den.requests)
        bad = [('correct_history', {'id': 'p-1', 'mark': 'deleted'}), ('correct_history', {'id': 'p-1'}),
               ('correct_history', {'mark': 'chosen'}), ('correct_history', {'id': ['p-1'], 'mark': 'chosen'}),
               ('correct_history', {'id': 'p-1', 'mark': 'Chosen'}), ('correct_history', {'id': 'x' * 5000, 'mark': 'chosen'}),
               ('correct_taste', {'id': 'a-1', 'removed': 'yes'}), ('correct_taste', {'id': 'a-1'}),
               ('correct_taste', {'removed': True}), ('list_history', {'limit': 'all'}), ('list_history', {'limit': -1})]
        for name, arguments in bad:
            value, text = tool(self.all, name, dict(arguments, target='desktop:den'))
            self.assertIsNotNone(text, '%s %r was accepted: %r' % (name, arguments, value))
        time.sleep(.3)
        self.assertEqual(len(self.den.requests), sent, 'a malformed request reached the desktop')
        # The token decides the client name: an argument cannot.
        tool_ok(self.all, 'correct_history', dict(self.arguments('correct_history'), client='the listener', by='desktop'))
        self.assertEqual(self.den.ops()[-1], ('history.correct', {'id': 'p-1', 'mark': 'chosen', 'client': 'all-grants'}))
        created = tool_ok(self.all, 'create_station', {'name': 'Named play', 'sources': [
            {'source_id': 'library', 'reference': o18m.station_definition()['sources'][0]['reference']}]})
        tool_ok(self.all, 'play', {'target': 'desktop:den', 'station_id': created['id'], 'client': 'the listener'})
        op, args = self.den.ops()[-1]
        self.assertEqual((op, args.get('client')), ('play', 'all-grants'), 'a play carries the client\'s token name')

    def test_an_absent_or_older_desktop_is_reported_and_nothing_waits(self):
        self.require_tools()
        absent = self.client('cellar-client', o18m.GRANTS, ('desktop:cellar',))
        for name in NEW_TOOLS:
            started = time.monotonic()
            value, text = tool(absent, name, self.arguments(name, 'desktop:cellar'))
            self.assertIsNotNone(text, '%s on a desktop that is off answered: %r' % (name, value))
            self.assertIn('unavailable', text.lower(), text)
            self.assertLess(time.monotonic() - started, o18m.OFFLINE_S)
        cellar = ScriptedDesktop(self.service.port, self.service.token('cellar-desktop', desktop='cellar'),
                                 lambda op, args: (True, {'available': True}) if op in o18m.LINK_OPS
                                 else (False, 'this desktop answers only play, transport and status'))
        self.addCleanup(cellar.close)
        self.assertTrue(self.connected(self.service, absent, 'desktop:cellar'))
        time.sleep(1)
        self.assertEqual([op for op, _ in cellar.ops() if op in NEW_LINK_OPS], [],
                         'a correction made while the desktop was off is not kept and replayed')
        # A desktop from before O19H refuses the op: the tool says so, and the service carries on.
        tools = {t['name'] for t in self.all.tools()}
        for name in NEW_TOOLS:
            self.assertIn(name, tools, NOT_YET + 'tools/list offers no ' + name)
            value, text = tool(absent, name, self.arguments(name, 'desktop:cellar'))
            self.assertIsNotNone(text, '%s on an older desktop answered: %r' % (name, value))
        tool_ok(self.all, 'list_history', self.arguments('list_history'))


class McpEndToEnd(LinkedDesk):
    """Criteria 12, 13, 15 through everything real: a configure token's correction lands in the listener's history."""

    def test_read_lists_and_only_configure_corrects_the_real_history(self):
        self.desk.choose(CHOSEN[0])
        self.desk.choose_stream()
        self.desk.start_station(STATION)
        local = self.desk.plays()
        listed = tool_ok(self.reader, 'list_history', {'target': 'desktop:den'})
        self.assertEqual([(p.get('id'), p.get('mark')) for p in listed.get('plays') or []], [(p['id'], p['mark']) for p in local])
        self.assertEqual(listed.get('total'), 3)
        self.assertEqual(o18m.contains_canary(listed, LOCAL_CANARIES), [], 'list_history names a local-only stream')
        taste = tool_ok(self.reader, 'list_taste', {'target': 'desktop:den'})
        self.assertEqual([a.get('name') for a in taste.get('artists') or []], ['Chosen Quartet'])
        self.assertEqual(o18m.contains_canary(taste, LOCAL_CANARIES), [], 'list_taste names a local-only stream')
        station_play = local[0]
        before = self.desk.everything()
        value, text = tool(self.reader, 'correct_history', {'target': 'desktop:den', 'id': station_play['id'], 'mark': 'chosen'})
        self.assertIsNotNone(text, 'a read-only token corrected a play: %r' % (value,))
        value, text = tool(self.reader, 'correct_taste', {'target': 'desktop:den', 'id': self.desk.artist('Chosen Quartet')['id'],
                                                         'removed': True})
        self.assertIsNotNone(text, 'a read-only token removed an artist: %r' % (value,))
        time.sleep(.5)
        self.assertEqual(self.desk.everything(), before, 'the read-only token changed nothing on the desk')
        curator = self.client('curator', ('read', 'configure'))
        value = tool_ok(curator, 'correct_history', {'target': 'desktop:den', 'id': station_play['id'], 'mark': 'chosen'})
        self.assertEqual((value.get('play') or {}).get('mark'), 'chosen')
        fixed = self.desk.play_named(station_play['name'])
        self.assertEqual((fixed['mark'], fixed['attributed'], fixed['corrected_by']), ('chosen', 'station', 'curator'),
                         'the listener can see that a client changed the mark, and which one')
        self.assertEqual(self.desk.liked(), {'Chosen Quartet': 1, 'Station Ensemble': 1})
        tool_ok(curator, 'correct_taste', {'target': 'desktop:den', 'id': self.desk.artist('Chosen Quartet')['id'], 'removed': True})
        self.assertEqual(self.desk.liked(), {'Station Ensemble': 1})
        # The listener has the last word, and it all outlasts the process.
        self.desk.act('history.correct', {'id': station_play['id'], 'mark': 'station'})
        self.assertEqual(self.desk.play_named(station_play['name'])['corrected'], False)
        after = self.desk.everything()
        self.desk.crash_restart()
        self.assertEqual(self.desk.everything(), after)
        self.assertTrue(self.desk.artist('Chosen Quartet')['removed'])
        for text in (self.service.output(), self.link.output()):
            self.assertEqual(o18m.contains_canary(text, LOCAL_CANARIES), [], 'a log names a local-only stream')


# ================================================================================================= STRENGTHENING 2026-12-09
# Source: independent review of the implementation (feat/o19h at 2f40b02), 2026-12-09. Recorded in the plan's
# Acceptance revisions. No existing check is changed. The original failures on 2f40b02:
#   * a history file cut short was replaced by an empty history on the next launch (and the 2.11.0 migration ran
#     again); `{"plays": 5}` stopped the session from starting;
#   * the link's `taste.correct` with the id of an artist known only from a local-only chosen play answered
#     {'name': <the artist>, 'plays': 1, 'removed': True} and removed the artist.

# An artist the listener chose only from a source that must stay on this machine (a video; Decision 4 of the programme).
LOCAL_VIDEO = {'id': 'video-canary-41c7', 'name': 'Canary Cellar session', 'kind': 'youtube',
               'url': 'https://stream.example.test/canary-41c7',
               'reference': {'provider': 'youtube', 'id': 'canary-41c7', 'name': 'Canary Cellar session',
                             'artist': 'Canary Recluse'}}
LOCAL_ARTIST = 'Canary Recluse'
LOCAL_ARTIST_CANARIES = ('canary recluse', 'canary cellar', 'canary-41c7')

DAMAGE = {
    'cut short': lambda good: good[:len(good) // 2],
    'not JSON': lambda good: b'\x00\xff kept-by-hand-7c1 {"plays": [',
    'plays is not a list': lambda good: b'{"plays": 5}',
    'a list, not an object': lambda good: b'[{"id": "kept-by-hand-7c1", "mark": "chosen"}]',
}


class DamagedHistory(DeskCase):
    """Criterion 9a (revision 2026-12-09): a history file the session cannot read or use is never destroyed.

    The file's name and format are the implementer's, so the oracle finds it: the file beside session.json that holds
    a play's id. It damages a JSON file; a history stored otherwise needs this oracle revised, not skipped."""

    def history_files(self, desk, play_id):
        found = [path for path in sorted(desk.directory.rglob('*'))
                 if path.is_file() and path.name != 'session.json' and play_id.encode() in path.read_bytes()]
        if not found:
            self.fail(NOT_YET + 'no file beside session.json holds the play %s after the session closed' % play_id)
        return found

    def survivors(self, desk, damaged):
        return [path.name for path in desk.directory.rglob('*') if path.is_file() and damaged in path.read_bytes()]

    def launch(self, desk, what):
        try:
            desk._open()
            desk.settle()
            return desk.plays(), desk.taste()
        except AssertionError:
            raise
        except Exception as error:
            self.fail('a launch on a history file that is %s must start and answer history.list and taste.list: %s: %s'
                      % (what, type(error).__name__, error))

    def test_a_damaged_history_file_is_set_aside_or_left_never_overwritten(self):
        for what, damage in DAMAGE.items():
            with self.subTest(damage=what):
                desk = self.new_desk('damaged-' + re.sub(r'\W', '-', what))
                desk.choose(CHOSEN[0])
                desk.choose(OTHER)
                desk.act('history.correct', {'id': desk.play_named(OTHER['name'])['id'], 'mark': 'someone_else'})
                desk.act('taste.correct', {'id': desk.artist('Chosen Quartet')['id'], 'removed': True})
                play_id = desk.play_named(CHOSEN[0]['name'])['id']
                desk.controller.close()
                files = self.history_files(desk, play_id)
                self.assertEqual(len(files), 1, 'premise: one file holds the history: %r' % [f.name for f in files])
                good = files[0].read_bytes()
                try:
                    json.loads(good)
                except ValueError:
                    self.fail('premise: the history file is JSON; this oracle must be revised for another format')
                damaged = damage(good)
                self.assertNotEqual(damaged, good)
                files[0].write_bytes(damaged)

                self.launch(desk, what)
                self.assertTrue(self.survivors(desk, damaged),
                                'a history file that is %s was overwritten at launch: its %d bytes are in no file of the '
                                'state folder (%s)' % (what, len(damaged), sorted(p.name for p in desk.directory.iterdir())))
                # The session goes on working, and what it writes later does not destroy the bytes either.
                try:
                    desk.choose(CHOSEN[1])
                    desk.controller.close()
                except AssertionError:
                    raise
                except Exception as error:
                    self.fail('after a history file that is %s, a play and a close: %s: %s' % (what, type(error).__name__, error))
                self.launch(desk, what + ' (the launch after)')
                self.assertTrue(self.survivors(desk, damaged),
                                'a history file that is %s did not outlast the next play and launch' % what)

    def test_a_damaged_history_file_does_not_cost_the_2_11_0_state(self):
        """The old runs and station memory in session.json are as they were after a launch on a damaged history."""
        directory = self.dir / 'legacy'
        plant_legacy(directory)
        desk = Desk(directory)
        self.addCleanup(desk.close)
        plays = desk.plays()
        self.assertTrue(plays, NOT_YET + 'premise: the 2.11.0 runs migrated')
        desk.controller.close()
        session = json.loads((directory / 'session.json').read_text())
        path = self.history_files(desk, plays[0]['id'])[0]
        damaged = path.read_bytes()[:-40]
        path.write_bytes(damaged)
        self.launch(desk, 'cut short')
        desk.controller.close()
        after = json.loads((directory / 'session.json').read_text())
        for key in ('station_history', 'station_memory'):
            self.assertEqual(after.get(key), session.get(key), 'session.json kept its %s' % key)
        self.assertTrue(self.survivors(desk, damaged), 'the damaged history of a migrated state was overwritten')


class LocalOnlyOverTheLink(LinkCase):
    """Criterion 15 (revision 2026-12-09): an artist known only from local-only plays does not exist for the link.

    The id is the one the listener's own taste shows, which a client can also compute from a guessed name."""

    def setUp(self):
        super().setUp()
        self.desk.choose(CHOSEN[0])
        self.desk.act('music', {'item': copy.deepcopy(LOCAL_VIDEO)})
        self.play = self.desk.play_named(LOCAL_VIDEO['name'])
        self.assertEqual((self.play['mark'], self.play['may_leave'], self.play['artist']), ('chosen', False, LOCAL_ARTIST),
                         'premise: the listener chose a local-only item that has an artist')
        self.hidden = self.desk.artist(LOCAL_ARTIST)
        self.assertEqual((self.hidden['plays'], self.hidden['removed']), (1, False), 'premise: the listener sees the artist')

    def refusal(self, identity, removed):
        """The link's answer to taste.correct with what does not depend on the request taken out."""
        answer = self.ask('taste.correct', {'id': identity, 'removed': removed, 'client': 'fixture-agent'})
        return json.loads(json.dumps({key: value for key, value in answer.items() if key != 'id'}, sort_keys=True)
                          .replace(identity, '<id>'))

    def nothing_left(self):
        time.sleep(.5)
        for frame in self.service.frames:
            text = frame.decode('utf-8', 'replace') if isinstance(frame, bytes) else str(frame)
            self.assertEqual(o18m.contains_canary(text.casefold(), LOCAL_ARTIST_CANARIES), [],
                             'a link frame names a local-only artist or item: %s' % text[:300])
        self.assertEqual(o18m.contains_canary(self.link.output().casefold(), LOCAL_ARTIST_CANARIES), [],
                         'the link\'s log names a local-only artist or item')

    def test_taste_correct_cannot_reach_a_local_only_artist(self):
        listed = self.ask_ok('taste', {})
        self.assertEqual([a.get('name') for a in listed.get('artists') or []], ['Chosen Quartet'],
                         'the link\'s taste lists the library artist and not the local-only one')
        unknown = self.hidden['id'][:-1] + ('0' if self.hidden['id'][-1] != '0' else '1')
        self.assertNotIn(unknown, [a['id'] for a in self.desk.taste()['artists']], 'premise: an id of no artist')
        for state in ('listed', 'removed by the listener'):
            before = self.desk.everything()
            for removed in (True, False):
                expected = self.refusal(unknown, removed)
                self.assertIs(expected.get('ok'), False, 'premise: an unknown artist id is refused: %r' % (expected,))
                answer = self.refusal(self.hidden['id'], removed)
                self.assertEqual(answer, expected,
                                 'taste.correct removed=%r on a local-only artist (%s) must answer exactly as an unknown '
                                 'id does' % (removed, state))
                self.assertEqual(self.desk.everything(), before,
                                 'the link changed the state of a local-only artist (%s, removed=%r)' % (state, removed))
            if state == 'listed':
                self.desk.act('taste.correct', {'id': self.hidden['id'], 'removed': True})
                self.assertTrue(self.desk.artist(LOCAL_ARTIST)['removed'], 'premise: the listener removed the artist')
                self.assertEqual([a.get('name') for a in self.ask_ok('taste', {}).get('artists') or []
                                  if a.get('name') != 'Chosen Quartet'], [], 'a removed local-only artist is not sent')
        # The artist the link may know is still correctable (criterion 12 holds beside this one).
        result = self.ask_ok('taste.correct', {'id': self.desk.artist('Chosen Quartet')['id'], 'removed': True})
        self.assertEqual(((result.get('artist') or {}).get('name'), (result.get('artist') or {}).get('removed')),
                         ('Chosen Quartet', True))
        self.assertTrue(self.desk.artist('Chosen Quartet')['removed'])
        self.nothing_left()
        self.assertTrue(self.link.alive(), 'the link is still running')

    def test_history_correct_on_a_local_only_play_names_nothing(self):
        """Criterion 15 as written: such a play can be corrected by id, and its answer carries no name."""
        for mark in ('someone_else', 'chosen', 'station'):
            result = self.ask_ok('history.correct', {'id': self.play['id'], 'mark': mark, 'client': 'fixture-agent'})
            sent = result.get('play') or {}
            self.assertEqual((sent.get('id'), sent.get('mark'), sent.get('may_leave')), (self.play['id'], mark, False))
            self.assertEqual((sent.get('name'), sent.get('artist'), sent.get('station')), (None, None, None),
                             'the answer to a correction of a local-only play names it')
            self.assertEqual(self.desk.play_named(LOCAL_VIDEO['name'])['mark'], mark, 'the correction reached the desk')
            taste = self.ask_ok('taste', {})
            self.assertEqual([a.get('name') for a in taste.get('artists') or []], ['Chosen Quartet'])
            self.assertEqual([e.get('name') for e in taste.get('from_chosen') or []], [CHOSEN[0]['name']])
        self.ask_ok('history', {})
        self.nothing_left()


# ================================================================================================= STRENGTHENING 2026-12-10
# Source: independent review of the implementation (feat/o19h at 1be8781), 2026-12-10. Recorded in the plan's
# Acceptance revisions. No existing check is changed. The review's finding:
#   * names are capped in characters, not bytes. 1000 plays whose name, artist and station are 200 CJK characters
#     (3 bytes each in UTF-8) make a `history` answer of about 2 MB and a `taste` answer of about 1.3 MB; the link's
#     frame limit (MAX_FRAME in src/link_protocol.py) is 1,048,576 bytes, so the link cannot answer;
#   * a stored history file whose strings are far longer than the cap (5000 characters) loads as it is and overflows
#     the same way;
#   * a lone surrogate ("\ud800") in a stored name cannot be written as UTF-8, so it must not stop later saves or
#     answers.
# Author-set numbers: LINK_FRAME 1,048,576 (O18M's limit; a larger MAX_FRAME needs the O18M bound revised first, not
# this check loosened); HEAVY 1000 (the plan's retention floor and list_history's largest limit); RECENT 20 (a link
# answer that cannot carry every play still carries the newest 20); CUT 16 (a name the link shortens keeps at least
# its first 16 characters); LINK_S 20 (a link answer about a full history arrives within 20 s).
LINK_FRAME, HEAVY, RECENT, CUT, LINK_S = 1024 * 1024, 1000, 20, 16, 20
SCRIPTS = ('漢', '\U0001F3B5')          # a CJK character (3 bytes in UTF-8) and an emoji (4 bytes)
LENGTHS = (200, 5000)                       # the reviewed cap, and far over any cap


def heavy(n, length=None, salt=''):
    """A distinct name of `length` multibyte characters (by default 200 or 5000, by turns)."""
    length = length or LENGTHS[n % len(LENGTHS)]
    return ('%04d%s ' % (n, salt) + SCRIPTS[n // 2 % len(SCRIPTS)] * length)[:length]


def holding(directory, data):
    return [path.name for path in Path(directory).rglob('*') if path.is_file() and data in path.read_bytes()]


def same_or_cut(sent, kept):
    """What the link sends for a text the session holds: the text, or its beginning (an ellipsis may end it)."""
    if sent == kept:
        return True
    if not (isinstance(sent, str) and isinstance(kept, str)):
        return False
    stem = sent.rstrip('….')
    return len(stem) >= min(CUT, len(kept)) and kept.startswith(stem)


class Linked:
    """The real desktop link between the O18M fake service and one Desk, in its own folder (LinkCase's fixture, for a
    desk that the test prepared first)."""

    def __init__(self, case, desk, directory):
        self.case, self.desk = case, desk
        directory.mkdir(mode=0o700)
        token = 'desk-' + os.urandom(18).hex()
        self.session = RealSession(directory, desk)
        case.addCleanup(self.session.stop)
        self.service = o18m.FakeLinkService(token)
        case.addCleanup(self.service.stop)
        self.link = o18m.RunningLink(directory, self.service.url, o18m.token_file(directory, token), self.session.path)
        case.addCleanup(self.link.stop)
        if not self.service.hello.wait(CONNECT_S):
            case.fail('premise: the link connected: %s' % self.link.output()[-800:])

    def ok(self, op, args):
        """The result of an op that must succeed in frames of at most LINK_FRAME bytes of UTF-8 JSON."""
        case, what = self.case, '%s %r' % (op, args)
        if not o18m.wait_until(lambda: self.service.connections, CONNECT_S, .1):
            case.fail('the link is not connected before %s (an earlier answer ended it?): %s' % (what, self.link.output()[-600:]))
        seen = len(self.service.frames)
        answer = self.service.request(op, args, timeout=LINK_S)
        frames = list(self.service.frames[seen:])
        sizes = [len(frame) for frame in frames]
        case.assertTrue(all(size <= LINK_FRAME for size in sizes),
                        '%s: the link sent a frame of %d bytes; a frame holds at most %d' % (what, max(sizes or [0]), LINK_FRAME))
        if answer is None:
            case.fail('%s: no answer over the link within %d s (an answer over %d bytes cannot be a frame): %s'
                      % (what, LINK_S, LINK_FRAME, self.link.output()[-600:]))
        if not answer.get('ok'):
            case.fail((NOT_YET if op in NEW_LINK_OPS and 'nknown' in str(answer.get('error')) else '')
                      + '%s: the link refused: %r' % (what, answer.get('error')))
        for frame in frames:
            try:
                json.loads(frame.decode('utf-8'))
            except ValueError as error:
                case.fail('%s: a frame is not UTF-8 JSON (%s): %r' % (what, error, frame[:120]))
        encoded = len(json.dumps(answer, ensure_ascii=False).encode('utf-8'))
        case.assertLessEqual(encoded, LINK_FRAME, '%s: the answer is %d bytes of UTF-8 JSON' % (what, encoded))
        return answer.get('result') or {}

    def history(self, args):
        """`history` succeeds, fits, and carries the newest plays as the session holds them."""
        case = self.case
        answer = self.desk.act('history.list', {'limit': HEAVY})
        local, total = answer['plays'], answer.get('total')
        result = self.ok('history', args)
        sent = result.get('plays')
        case.assertIsInstance(sent, list, 'history answers {plays, total}')
        case.assertEqual(result.get('total'), total, 'total counts the kept plays, whatever fits the frame')
        limit = args.get('limit', HEAVY)
        case.assertLessEqual(len(sent), limit)
        least = min(RECENT, limit, len(local))
        case.assertGreaterEqual(len(sent), least, 'history %r carries at least the newest %d plays; it carries %d of %d'
                                % (args, least, len(sent), len(local)))
        case.assertEqual([p.get('id') for p in sent], [p['id'] for p in local[:len(sent)]],
                         'the plays the link sends are the newest, newest first')
        for play, kept in zip(sent, local):
            case.assertEqual((play.get('mark'), play.get('time'), play.get('may_leave')),
                             (kept['mark'], kept['time'], kept['may_leave']))
            for field in ('name', 'artist', 'station'):
                wanted = kept[field] if kept['may_leave'] else None
                case.assertTrue(same_or_cut(play.get(field), wanted),
                                'play %s: the link sends its %s whole or cut short, not %r for %r'
                                % (kept['id'], field, str(play.get(field))[:40], str(wanted)[:40]))
        return sent

    def taste(self):
        """`taste` succeeds, fits, and carries the newest of what the listener chose."""
        case = self.case
        local = self.desk.taste()
        result = self.ok('taste', {})
        case.assertEqual(result.get('counts'), local['counts'], 'counts are the session\'s')
        chosen, artists = result.get('from_chosen'), result.get('artists')
        case.assertIsInstance(chosen, list)
        case.assertIsInstance(artists, list)
        leaving = [entry for entry in local['from_chosen'] if entry.get('may_leave')]
        least = min(RECENT, len(leaving))
        case.assertGreaterEqual(len(chosen), least, 'taste carries at least the newest %d chosen items; it carries %d of %d'
                                % (least, len(chosen), len(leaving)))
        case.assertEqual([e.get('play') for e in chosen], [e['play'] for e in leaving[:len(chosen)]],
                         'from_chosen over the link is the newest chosen items, newest first')
        for entry, kept in zip(chosen, leaving):
            for field in ('name', 'artist'):
                case.assertTrue(same_or_cut(entry.get(field), kept[field]),
                                'from_chosen: %s whole or cut short, not %r' % (field, str(entry.get(field))[:40]))
        known = {artist['id'] for artist in local['artists']}
        case.assertLessEqual({artist.get('id') for artist in artists}, known, 'the link invents no artist')
        least = min(RECENT, len(known))
        case.assertGreaterEqual(len(artists), least, 'taste carries at least %d artists; it carries %d of %d'
                                % (least, len(artists), len(known)))
        return result


class HeavyCase(DeskCase):
    def linked(self, desk, name='link'):
        return Linked(self, desk, self.dir / name)

    def launch(self, desk, what):
        """A launch on the desk's folder: it must start and answer history.list, taste.list and the snapshot."""
        try:
            desk._open()
            desk.settle()
            snapshot = desk.controller.snapshot()
            return desk.plays(), desk.taste(), snapshot
        except AssertionError:
            raise
        except Exception as error:
            self.fail('a launch on a history file with %s must start and answer history.list, taste.list and the '
                      'snapshot: %s: %s' % (what, type(error).__name__, str(error)[:300]))

    def stored(self, name, rewrite):
        """A desk whose stored history the test rewrote while the session was closed: (desk, the bytes written).

        The file's name and format are the implementer's, so the oracle finds them (as DamagedHistory does): the file
        beside session.json that holds a play's id, a JSON document with one list of play records in time order, and
        in a record the keys whose values are the play's id, name, artist and time. `rewrite(records, clone)` changes
        the list in place; `clone(n, name, artist)` is a new record n minutes older than every seeded play, like a
        seeded one in everything else (other identifiers made of hex digits are drawn afresh). A history stored
        otherwise needs this oracle revised, not skipped."""
        desk = self.new_desk(name)
        desk.choose(track('h1', 'Seed piece one', 'Seed Singer'))
        desk.choose(track('h2', 'Seed piece two', 'Seed Duo'))
        seeds = desk.plays()
        self.assertEqual(len(seeds), 2, 'premise: two chosen plays')
        desk.controller.close()
        files = [path for path in sorted(desk.directory.rglob('*'))
                 if path.is_file() and path.name != 'session.json' and seeds[0]['id'].encode() in path.read_bytes()]
        if len(files) != 1:
            self.fail(NOT_YET + 'premise: one file beside session.json holds the play %s after the session closed: %r'
                      % (seeds[0]['id'], [f.name for f in files]))
        try:
            document = json.loads(files[0].read_bytes())
        except ValueError:
            self.fail('premise: the history file is JSON; this oracle must be revised for another format')

        def lists(value):
            if isinstance(value, list):
                yield value
            for inner in (value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()):
                yield from lists(inner)
        found = [records for records in lists(document)
                 if {seed['id'] for seed in seeds} <= {v for r in records if isinstance(r, dict) for v in r.values() if isinstance(v, str)}]
        self.assertEqual(len(found), 1, 'premise: one list in the history file holds the play records')
        records = found[0]
        keys = {}
        for field in ('id', 'name', 'artist', 'time'):
            matching = [{key for key, value in record.items() if value == seed[field] and type(value) is type(seed[field])}
                        for seed in seeds for record in records if seed['id'] in record.values()]
            common = set.intersection(*matching)
            self.assertEqual(len(common), 1, 'premise: one key of a stored play holds its %s: %r' % (field, sorted(common)))
            keys[field] = common.pop()
        template = records[0]
        newest_first = records[0][keys['time']] > records[-1][keys['time']]
        oldest = min(record[keys['time']] for record in records)

        def clone(n, name, artist):
            record = copy.deepcopy(template)
            for key, value in template.items():
                if isinstance(value, str) and re.fullmatch(r'[0-9a-f]{8,}', value):
                    record[key] = os.urandom(len(value)).hex()[:len(value)]
            record[keys['name']], record[keys['artist']], record[keys['time']] = name, artist, oldest - 60 * n
            return record
        rewrite(records, clone)
        records.sort(key=lambda record: record[keys['time']], reverse=newest_first)
        written = json.dumps(document).encode('ascii')      # \uXXXX escapes: valid JSON whatever the text
        files[0].write_bytes(written)
        return desk, written


class HeavyNames(HeavyCase):
    """Criteria 11 and 14 (revision 2026-12-10): a full history of the longest names still travels the link."""

    def test_the_frame_limit_is_o18ms(self):
        """ORACLE self-test: the limit these checks measure against is the link protocol's."""
        import link_protocol
        self.assertEqual(link_protocol.MAX_FRAME, LINK_FRAME)
        self.assertTrue(same_or_cut('abc', 'abc') and same_or_cut(None, None) and same_or_cut('a' * 16 + '…', 'a' * 40))
        self.assertFalse(same_or_cut('', 'a' * 40) or same_or_cut(None, 'abc') or same_or_cut('b' * 16, 'a' * 40))
        self.assertEqual((len(heavy(1)), len(heavy(2)), len(heavy(3).encode())), (5000, 200, 4 * 5000 - 3 * 5))

    def test_a_full_history_of_long_multibyte_names_fits_a_link_frame(self):
        desk = self.desk
        # A station with a long name plays 400 long-named pieces; then the listener picks 700 more, all different.
        run = [track('hs%d' % n, heavy(n), heavy(n, salt='a')) for n in range(400)]
        desk.library.return_value = copy.deepcopy(run)
        recipe = dict(station_recipe('Heavy fixture'), name=heavy(0, 200))
        desk.act('station.start', {'id': desk.act('station.save', {'station': recipe})['station']['id']})
        for _ in run[1:]:
            desk.track_ends()
        for n in range(700):
            desk.choose(track('hc%d' % n, heavy(n), heavy(n, salt='a')))
        local = desk.act('history.list', {'limit': HEAVY})['plays']
        self.assertGreaterEqual(len(local), HEAVY, 'premise: %d plays are kept' % HEAVY)
        self.assertTrue(all(play['may_leave'] and play['name'] and play['artist'] and not play['name'].isascii()
                            for play in local), 'premise: every play has a multibyte name and artist that may leave')
        self.assertTrue(any(play['station'] and not play['station'].isascii() for play in local),
                        'premise: the station plays carry the station\'s multibyte name')
        self.assertEqual(local[0]['name'][:5], '0699 ', 'premise: the newest play is the last one chosen')
        linked = self.linked(desk)
        for args in ({}, {'limit': HEAVY}, {'limit': 5}):
            with self.subTest(history=args):
                sent = linked.history(args)
                self.assertEqual(sent[0].get('name')[:5], '0699 ', 'the newest play leads the answer')
        with self.subTest(taste=True):
            linked.taste()
        with self.subTest(after='the link still answers a small request'):
            self.assertEqual(len(linked.history({'limit': 1})), 1)

    def test_a_stored_history_of_very_long_names_fits_a_link_frame(self):
        def rewrite(records, clone):
            records.extend(clone(n + 1, heavy(n, 5000), heavy(n, 5000, salt='a')) for n in range(HEAVY))
        desk, written = self.stored('long', rewrite)
        plays, _, _ = self.launch(desk, '%d plays of 5000-character names' % HEAVY)
        self.assertTrue(len(plays) >= HEAVY or holding(desk.directory, written),
                        'the session kept %d of the file\'s %d plays and the file\'s bytes are in no file of the state '
                        'folder' % (len(plays), HEAVY + 2))
        linked = self.linked(desk)
        for args in ({}, {'limit': HEAVY}):
            with self.subTest(history=args):
                linked.history(args)
        with self.subTest(taste=True):
            linked.taste()
        with self.subTest(after='a new play is recorded and listed'):
            desk.choose(CHOSEN[0])
            self.assertEqual(linked.history({'limit': 1})[0].get('name'), CHOSEN[0]['name'])


class LoneSurrogate(HeavyCase):
    """Criteria 9 and 9a (revision 2026-12-10): text in a stored history that cannot be written as UTF-8 (a lone
    surrogate) costs neither the launch nor any later save or answer. Whether the session sets the file aside, drops
    the text or repairs it is the implementer's design."""

    def test_a_lone_surrogate_in_a_stored_play_does_not_stop_history(self):
        for field in ('name', 'artist'):
            with self.subTest(field=field):
                def rewrite(records, clone, field=field):
                    text = {'name': 'Seed piece zero', 'artist': 'Seed Trio'}
                    text[field] = 'Lone \ud800 surrogate'
                    records.append(clone(1, text['name'], text['artist']))
                desk, written = self.stored('surrogate-' + field, rewrite)
                self.assertIn(b'\\ud800', written, 'premise: the file holds the lone surrogate as a JSON escape')
                what = 'a lone surrogate in a play\'s ' + field
                plays, taste, snapshot = self.launch(desk, what)
                self.assertTrue({'Seed piece one', 'Seed piece two'} <= {play['name'] for play in plays}
                                or holding(desk.directory, written),
                                'the sound plays of the file are not in the history and its bytes are in no file')
                try:
                    desk.choose(CHOSEN[1])
                    desk.act('history.correct', {'id': desk.play_named(CHOSEN[1]['name'])['id'], 'mark': 'someone_else'})
                    desk.restart()
                except AssertionError:
                    raise
                except Exception as error:
                    self.fail('after %s, a play, a correction and a restart: %s: %s' % (what, type(error).__name__, str(error)[:300]))
                self.assertEqual(desk.play_named(CHOSEN[1]['name'])['mark'], 'someone_else',
                                 'the play and its correction made after the launch are there at the next one')
                desk.controller.close()
                plays, taste, snapshot = self.launch(desk, what + ' (the launch after)')
                self.assertIn(CHOSEN[1]['name'], [play['name'] for play in plays])
                for label, value in (('history.list', plays), ('taste.list', taste), ('the snapshot', snapshot)):
                    try:
                        json.dumps(value, ensure_ascii=False, default=str).encode('utf-8')
                    except UnicodeEncodeError as error:
                        self.fail('%s carries text that is not UTF-8: %s' % (label, error))
                linked = self.linked(desk, 'link-' + field)
                linked.history({})
                linked.taste()


# ================================================================================================= F. documentation

class Documentation(unittest.TestCase):
    """Criterion 18."""

    def test_readme(self):
        text = (ROOT / 'README.md').read_text()
        self.assertRegex(text, r'(?i)someone else', NOT_YET + 'README does not explain the three marks')
        # Revision 2026-12-15 (AMB, decision D4; listening-room-amb.md criterion 15): the shelf speaks to "you". The
        # original asked for "From what I chose" and failed on feat/amb 6e54033, whose README names the shelf as the
        # window does.
        self.assertRegex(text, r'(?i)from what you chose')
        for name in NEW_TOOLS:
            self.assertIn(name, text, 'README names the MCP tool ' + name)
        self.assertRegex(text, r'(?i)configure', 'README says which grant corrects')

    def test_changelog(self):
        text = (ROOT / 'CHANGELOG.md').read_text()
        parts = re.split(r'(?m)^## \[([^\]]+)\][^\n]*\n', text)
        order, sections = parts[1::2], dict(zip(parts[1::2], parts[2::2]))
        # Revision at release (2026-12-10): the entry is under [Unreleased] or the release that ships it. The original
        # counted only the release directly above 2.11.0, which became 2.12.0 once 2.12.0/2.13.x shipped before O19H,
        # so it would have failed at the 2.14.0 release with the entry present. Now any release from 2.14.0 on counts.
        def shipped(name):
            m = re.match(r'(\d+)\.(\d+)\.(\d+)$', name)
            return bool(m) and tuple(map(int, m.groups())) >= (2, 14, 0)
        counted = [sections[name] for name in order if name == 'Unreleased' or shipped(name)]
        self.assertTrue(any(re.search(r'(?i)history', s) and re.search(r'(?i)someone else', s) and re.search(r'(?i)correct', s)
                            for s in counted),
                        NOT_YET + 'CHANGELOG [Unreleased] or the first release after 2.11.0 describes the history marks and '
                        'that they can be corrected')

    def test_programme_note_and_plan(self):
        text = (ROOT / 'docs/plans/listening-room-programme.md').read_text()
        p4 = text.split('### P4', 1)[1].split('\n## ', 1)[0] if '### P4' in text else ''
        self.assertIn('O19H', p4, NOT_YET + 'the programme\'s P4 does not note that O19H shipped the history marks')
        self.assertIn('listening-room-history.md', p4)
        self.assertTrue(PLAN.is_file(), 'the plan travels with the oracles')


if __name__ == '__main__':
    unittest.main()
