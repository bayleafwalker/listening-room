"""Independent acceptance oracles for O20V (video in the window, with a pop-out toggle).

Owned by the O20V acceptance author, written from docs/plans/listening-room-feedback-2026-12-06.md section "O20V"
(criteria 1-7) and the "### O20V acceptance revisions" oracle contract beside it, without the implementation. Two kinds
of test live here, as in the earlier oracle suites (O14L):

* The ORACLES: pure functions that judge measurements (position carry-over, audio gap, dropped frames, frames drawn
  while hidden, decoder count, leftover players, placement documents). The GUI probe
  tests/probes/listening-o20v-acceptance.py feeds them real readings. Each has NEGATIVE CONTROLS below: a synthetic
  violation it must reject next to a compliant input it must accept. These pass before the feature exists: they test the
  oracles, not the product.
* PRODUCT checks reachable without a window, through the session's public surfaces only (the `video` command and the
  `settings` command on the controller with a permissive backend double, the snapshot, `listening-roomctl video ...`
  and `listening-roomctl inspect`), plus the documentation. These FAIL until the feature exists. The backend double
  accepts any backend method whose name mentions video, placement or pop, so the checks do not depend on how the
  implementation splits its work between controller and backend.

Criteria 1, 2 (in the running window), 3 (Preferences), 4, 5, 6 (processes, exit paths) and 7 (frames, GTK thread) are the
probe's, with the adversarial cases there: pop out during seek, close the popped window while paused, stop while popped,
room change while watching, exit and Ctrl+C while popped, window hidden.

Author-set numbers (the plan leaves the measurement open; each is named where used):
  CARRY_S 1.0          "position carries over within 1 s"                      (plan)
  GAP_MS 300           "the audio gap is at most 300 ms"                        (plan)
  DROP_FRACTION 0.02   "drops at most 2 % of frames"                            (plan)
  HIDDEN_FRAMES 2      frames that may still be drawn while hiding settles      (author: one in flight per surface)
  PLACEMENTS           ('window', 'popped')                                     (plan, criterion 6)
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(Path(__file__).resolve().parent))

CARRY_S = 1.0
GAP_MS = 300
DROP_FRACTION = .02
HIDDEN_FRAMES = 2
PLACEMENTS = ('window', 'popped')
VIDEO = 'https://www.youtube.com/watch?v=abcdefghijk'


# ------------------------------------------------------------------------------------------------- oracles

def carry_over_ok(position_before_s, position_after_s, elapsed_s):
    """Criterion 2: after a placement change the position is where uninterrupted playback would be, within 1 s.
    Playback is expected to advance by the elapsed wall time (a paused video: pass elapsed_s=0)."""
    return abs(position_after_s - (position_before_s + elapsed_s)) <= CARRY_S


def audio_gap_ok(gap_ms):
    """Criterion 2: the audio is silent for at most 300 ms across the move."""
    return gap_ms is not None and 0 <= gap_ms <= GAP_MS


def stall_ms(samples):
    """Longest stretch (ms) in [(t_s, position_s), ...] during which the position did not advance while time did."""
    longest, since = 0., None
    for (t0, p0), (t1, p1) in zip(samples, samples[1:]):
        if p1 <= p0 + 1e-6:
            since = t0 if since is None else since
            longest = max(longest, (t1 - since) * 1000)
        else:
            since = None
    return longest


def drop_ok(shown, dropped):
    """Criterion 7: at most 2 % of the frames dropped (a run with no frames at all is not a pass)."""
    total = shown + dropped
    return total > 0 and dropped / total <= DROP_FRACTION


def hidden_render_ok(frames_at_hidden, frames_after_settle, frames_end):
    """Criterion 5: after hiding settles no frames are drawn off screen: the counter may grow by HIDDEN_FRAMES while
    settling and by nothing afterwards."""
    return (frames_after_settle - frames_at_hidden) <= HIDDEN_FRAMES and frames_end - frames_after_settle <= 0


def audio_continues_ok(positions):
    """Criterion 5: [(t_s, position_s)] while hidden advances at about real time (0.8x-1.2x)."""
    if len(positions) < 2:
        return False
    (t0, p0), (t1, p1) = positions[0], positions[-1]
    return t1 > t0 and .8 <= (p1 - p0) / (t1 - t0) <= 1.2


def decoders_ok(holders):
    """Criteria 1, 6: at most one process (the app's own or one player) decodes the video: the processes that hold
    the video file open. [] while nothing plays is also fine."""
    return len(set(holders)) <= 1


def players_left(processes, ours):
    """Criterion 6: player processes (name contains mpv) still alive that belong to this run."""
    return sorted(pid for pid, name in processes if pid in ours and 'mpv' in name)


def placement_document_ok(video):
    """Criterion 6: a snapshot / inspect `video` object names its placement; None (nothing playing) is fine."""
    if video is None:
        return []
    if not isinstance(video, dict):
        return ['video is %s, not an object or null' % type(video).__name__]
    return [] if video.get('placement') in PLACEMENTS else [
        'video.placement is %r, want one of %s' % (video.get('placement'), PLACEMENTS)]


def move_report_ok(report):
    """Criterion 2: `video.last_move` after a placement change: {from, to, audio_gap_ms, position_shift_s, restarted}."""
    if not isinstance(report, dict):
        return ['video.last_move is %r, not an object' % (report,)]
    problems = []
    if report.get('from') not in PLACEMENTS or report.get('to') not in PLACEMENTS or report.get('from') == report.get('to'):
        problems.append('last_move from/to %r -> %r is not a move between placements' % (report.get('from'), report.get('to')))
    if not audio_gap_ok(report.get('audio_gap_ms')):
        problems.append('audio gap %r ms exceeds %d ms' % (report.get('audio_gap_ms'), GAP_MS))
    shift = report.get('position_shift_s')
    if not isinstance(shift, (int, float)) or abs(shift) > CARRY_S:
        problems.append('position shift %r s exceeds %.1f s' % (shift, CARRY_S))
    if report.get('restarted') is not False:
        problems.append('the move restarted the stream (restarted=%r)' % (report.get('restarted'),))
    return problems


class OracleControls(unittest.TestCase):
    """Negative controls: each oracle rejects a synthetic violation and accepts a compliant input."""

    def test_carry_over(self):
        self.assertTrue(carry_over_ok(30., 30.8, .5))
        self.assertTrue(carry_over_ok(30., 30., 0.))            # paused video: unchanged
        self.assertFalse(carry_over_ok(30., 0., .5), 'a restart from zero')
        self.assertFalse(carry_over_ok(30., 32.1, .5), 'a jump forward of 1.6 s')
        self.assertFalse(carry_over_ok(30., 28.9, 0.), 'a jump back of 1.1 s')

    def test_audio_gap(self):
        self.assertTrue(audio_gap_ok(0) and audio_gap_ok(300))
        self.assertFalse(audio_gap_ok(301))
        self.assertFalse(audio_gap_ok(None), 'an unmeasured gap is not a pass')

    def test_stall(self):
        flowing = [(i * .05, i * .05) for i in range(40)]
        self.assertEqual(stall_ms(flowing), 0)
        stalled = [(i * .05, i * .05 if i < 10 else (10 if i < 20 else i - 10) * .05) for i in range(40)]
        self.assertGreaterEqual(stall_ms(stalled), 400)
        self.assertFalse(audio_gap_ok(stall_ms([(0, 1), (.4, 1), (.45, 1.05)]) + 1), 'a 400 ms stall is a gap')

    def test_drop(self):
        self.assertTrue(drop_ok(980, 20))
        self.assertFalse(drop_ok(970, 30))
        self.assertFalse(drop_ok(0, 0))

    def test_hidden_render(self):
        self.assertTrue(hidden_render_ok(100, 101, 101))
        self.assertFalse(hidden_render_ok(100, 101, 160), 'frames keep being drawn while hidden')
        self.assertFalse(hidden_render_ok(100, 190, 190), 'frames drawn long after hiding')

    def test_audio_continues(self):
        self.assertTrue(audio_continues_ok([(0, 10), (2, 12.05)]))
        self.assertFalse(audio_continues_ok([(0, 10), (2, 10)]), 'silence / paused')
        self.assertFalse(audio_continues_ok([(0, 10)]))

    def test_decoders(self):
        self.assertTrue(decoders_ok([]) and decoders_ok([101]) and decoders_ok([101, 101]))
        self.assertFalse(decoders_ok([101, 102]), 'a second decoder')

    def test_players_left(self):
        procs = [(10, 'mpv'), (11, 'python3'), (12, 'mpv')]
        self.assertEqual(players_left(procs, {10, 11}), [10])
        self.assertEqual(players_left(procs, {11}), [])

    def test_placement_document(self):
        self.assertEqual(placement_document_ok(None), [])
        self.assertEqual(placement_document_ok({'placement': 'popped'}), [])
        self.assertTrue(placement_document_ok({'placement': 'floating'}))
        self.assertTrue(placement_document_ok({'status': 'Playing'}), 'main today: no placement')

    def test_move_report(self):
        good = {'from': 'window', 'to': 'popped', 'audio_gap_ms': 120, 'position_shift_s': .2, 'restarted': False}
        self.assertEqual(move_report_ok(good), [])
        for bad in (dict(good, audio_gap_ms=900), dict(good, position_shift_s=3), dict(good, restarted=True),
                    dict(good, to='window'), dict(good, audio_gap_ms=None), None):
            with self.subTest(bad=bad):
                self.assertTrue(move_report_ok(bad))


# ------------------------------------------------------------------------------------------ product (controller)

import room_session as sessions          # noqa: E402
import session_service                   # noqa: E402
from test_listening_watch import WatchBackend      # noqa: E402


class PermissiveBackend(WatchBackend):
    """The Watch backend double, plus any backend method that mentions video, placement or pop (what a controller might
    call to move the video): it records the call and answers with an empty result."""

    def __init__(self):
        super().__init__()
        self.moves = []

    def extra_video_control(self, action):
        if self.video and action in ('pause', 'play'):
            self.video['status'] = 'Paused' if action == 'pause' else 'Playing'

    def __getattr__(self, name):
        if name.startswith('_') or not re.search(r'video|placement|pop', name):
            raise AttributeError(name)

        def call(*args, **kwargs):
            self.moves.append((name, args, kwargs))
            return {}
        return call


class Env(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        environment = mock.patch.dict(os.environ, {
            'XDG_CONFIG_HOME': str(Path(self.tmp.name) / 'config'), 'XDG_STATE_HOME': str(Path(self.tmp.name) / 'state'),
            'XDG_CACHE_HOME': str(Path(self.tmp.name) / 'cache')})
        environment.start()
        self.addCleanup(environment.stop)
        self.start_controller()

    def start_controller(self):
        self.backend = PermissiveBackend()
        self.controller = sessions.Controller(self.backend, self.tmp.name)
        self.addCleanup(self.controller.close)
        sources = [{'id': 'piano', 'name': 'Piano', 'kind': 'radio', 'url': 'https://example.test/piano'}]
        rooms = [{'id': 'library', 'name': 'Midnight library', 'source_id': 'piano', 'view_id': 'room-library'},
                 {'id': 'drive', 'name': 'Night drive', 'source_id': 'piano', 'view_id': 'room-drive'}]
        for patcher in (mock.patch.object(sessions.hub, 'sources', return_value=sources),
                        mock.patch.object(sessions.room_catalogue, 'rooms', return_value=rooms),
                        mock.patch.object(self.controller, '_home_action'),
                        mock.patch.object(self.controller, '_route_preferred')):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.service = session_service.Service(self.controller)

    def settle(self):
        self.controller.worker.submit(lambda: None).result(timeout=5)
        self.controller.refresh()

    def run_command(self, action, arguments=None):
        try:
            result = self.service.execute(action, arguments or {})
        except Exception as error:      # the session's refusal is data: the assertions after it fail with its text
            result = {'error': str(error)}
            self.refusals = getattr(self, 'refusals', []) + [str(error)]
        self.settle()
        return result

    def watch(self):
        self.run_command('video', {'action': 'start', 'url': VIDEO, 'name': 'Rain on a tin roof'})
        return self.video()

    def video(self):
        return self.controller.snapshot().get('video')

    def placement(self, value):
        return self.run_command('video', {'action': 'placement', 'placement': value})

    def setting(self):
        return (self.controller.snapshot().get('settings') or {}).get('video_placement')

    def starts(self):
        return [call for call in self.backend.calls if call[0] == 'start_video']


class Placement(Env):
    """Criteria 2, 3, 4, 6 through the session: the `video` command's `placement` action and the `video_placement`
    setting, and what the snapshot's `video` says."""

    def test_video_starts_in_the_window_by_default(self):                      # criteria 1, 3
        self.assertEqual(self.setting(), 'window', 'the remembered placement defaults to the main window')
        video = self.watch()
        self.assertEqual(placement_document_ok(video), [])
        self.assertEqual((video or {}).get('placement'), 'window')

    def test_one_toggle_moves_both_ways_without_restarting(self):               # criteria 2, 6
        self.watch()
        before = self.starts()
        self.placement('popped')
        self.assertEqual((self.video() or {}).get('placement'), 'popped')
        self.assertEqual(self.video()['status'], 'Playing', 'popping out does not pause or stop')
        self.placement('window')
        self.assertEqual((self.video() or {}).get('placement'), 'window')
        self.assertEqual(self.starts(), before,
                         'moving the video must not start it again (no second decoder, no restart)')

    def test_toggle_value_flips_the_placement(self):                           # criterion 2: one toggle
        self.watch()
        self.placement('toggle')
        self.assertEqual((self.video() or {}).get('placement'), 'popped')
        self.placement('toggle')
        self.assertEqual((self.video() or {}).get('placement'), 'window')

    def refused(self, value):
        with self.assertRaises(sessions.SessionError) as caught:
            self.service.execute('video', {'action': 'placement', 'placement': value})
        self.assertNotIn('start or stop', str(caught.exception), 'the action is unknown to the session')

    def test_unknown_placement_and_no_video_are_refused(self):                  # criterion 6
        self.refused('popped')                                                   # nothing plays yet
        self.watch()
        self.refused('floating')
        self.assertEqual((self.video() or {}).get('placement'), 'window')

    def test_placement_is_remembered_between_videos_and_launches(self):         # criterion 3
        self.watch()
        self.placement('popped')
        self.assertEqual(self.setting(), 'popped', 'moving the video is remembered as the setting Preferences shows')
        self.run_command('video', {'action': 'stop'})
        self.assertIsNone(self.video())
        self.assertEqual(self.setting(), 'popped', 'Stop does not forget the placement')
        self.assertEqual((self.watch() or {}).get('placement'), 'popped', 'the next video opens popped out')
        self.controller.close()
        self.start_controller()                                                  # a new launch, same state folder
        self.assertEqual(self.setting(), 'popped')
        self.assertEqual((self.watch() or {}).get('placement'), 'popped')

    def test_the_setting_is_a_setting(self):                                    # criterion 3: Preferences writes it
        self.run_command('settings', {'values': {'video_placement': 'popped'}})
        self.assertEqual(self.setting(), 'popped')
        self.assertEqual((self.watch() or {}).get('placement'), 'popped')
        with self.assertRaises(Exception):
            self.service.execute('settings', {'values': {'video_placement': 'floating'}})

    def test_stop_while_popped_stops_it(self):                                  # criterion 4 (adversarial)
        self.watch()
        self.placement('popped')
        self.run_command('video', {'action': 'stop'})
        self.assertIsNone(self.video())
        self.assertIn(('stop_video',), self.backend.calls)

    def test_a_closed_popped_window_comes_back_and_does_not_stop(self):          # criterion 4 (adversarial)
        """Closing the popped window is `video placement window` (what the window's close does): the video keeps
        playing, with no stop_video."""
        self.watch()
        self.placement('popped')
        self.placement('window')
        self.assertEqual(self.video()['status'], 'Playing')
        self.assertNotIn(('stop_video',), self.backend.calls)

    def test_rapid_toggles_settle_on_the_last_request_and_start_once(self):      # criterion 2 (adversarial)
        self.watch()
        for index in range(25):
            try:
                self.service.execute('video', {'action': 'placement', 'placement': 'popped' if index % 2 == 0 else 'window'})
            except sessions.SessionError:       # main refuses the action: the assertions below fail with the evidence
                pass
        self.settle()
        self.assertEqual((self.video() or {}).get('placement'), 'popped', 'the last request (index 24) asked for popped')
        self.assertEqual(len(self.starts()), 1)

    def test_pop_out_during_seek_keeps_the_seek(self):                         # criterion 2 (adversarial)
        """`video` `seek` (absolute seconds) is the in-window seek bar's command; a pop-out around it must not undo
        or reject it: both are accepted in either order and the video ends popped, still Playing."""
        self.watch()
        self.run_command('video', {'action': 'seek', 'position': 42.})
        self.placement('popped')
        self.run_command('video', {'action': 'seek', 'position': 43.})
        self.assertEqual((self.video() or {}).get('placement'), 'popped')
        self.assertEqual(self.video()['status'], 'Playing')

    def test_move_while_paused_stays_paused(self):                              # criterion 4 (adversarial)
        self.watch()
        self.run_command('transport', {'action': 'pause'})
        self.assertEqual(self.video()['status'], 'Paused')
        self.placement('popped')
        self.assertEqual(self.video()['status'], 'Paused', 'moving a paused video does not play it')
        self.placement('window')
        self.assertEqual(self.video()['status'], 'Paused')

    def test_room_change_while_watching_keeps_placement_and_decoder(self):       # criterion 6 (adversarial)
        room = {'atmosphere': {'kind': 'radio', 'source_id': 'rain', 'url': 'https://example.test/rain'}}
        self.controller.enter(dict(room, room_id='library'))
        self.settle()
        self.watch()
        self.placement('popped')
        self.controller.enter(dict(room, room_id='drive'))
        self.settle()
        video = self.video()
        if video is not None:       # a room change may end Watch (as Leave does); if it does not, nothing moved
            self.assertEqual((video or {}).get('placement'), 'popped', 'a room change does not move the video')
            self.assertEqual(len(self.starts()), 1)
        self.assertEqual(self.setting(), 'popped')

    def test_video_document_without_video(self):                                # criterion 6
        self.assertEqual(placement_document_ok(self.video()), [])

    def test_a_move_reports_what_it_cost(self):                                 # criterion 2: audio gap, no restart
        self.watch()
        self.placement('popped')
        report = (self.video() or {}).get('last_move')
        self.assertEqual(move_report_ok(report), [], 'video.last_move after the move: %r' % (report,))


# ----------------------------------------------------------------------------------------------------- roomctl

ROOMCTL_CHILD = r'''
import contextlib, io, json, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
from test_listening_o20v_oracles import PermissiveBackend
import room_session, session_service, session_client
controller = room_session.Controller(PermissiveBackend(), Path(tempfile.mkdtemp()) / 'controller')
service = session_service.Service(controller)
session_client.request = lambda action, arguments=None, *a, **k: service.execute(action, arguments or {})
import roomctl
def run(*words):
    sys.argv = ['listening-roomctl'] + list(words)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = roomctl.main()
    controller.worker.submit(lambda: None).result(timeout=5); controller.refresh()
    return {'words': list(words), 'code': code, 'out': out.getvalue().strip(), 'err': err.getvalue().strip()}
results = [run('video', sys.argv[3]), run('video', 'pop-out'), run('inspect'), run('video', 'bring-back'), run('inspect')]
controller.close()
print('RESULTS', json.dumps(results))
'''


class Roomctl(unittest.TestCase):
    """Criteria 2 and 6 through `listening-roomctl`: `video pop-out`, `video bring-back`, and `inspect` naming the
    placement (roomctl's own code, a session test double in a child process with its own HOME)."""

    def test_pop_out_bring_back_and_inspect(self):
        with tempfile.TemporaryDirectory(prefix='o20v-roomctl-') as home:
            runtime = Path(home) / 'run'
            runtime.mkdir(mode=0o700)
            environment = dict(os.environ, HOME=home, XDG_RUNTIME_DIR=str(runtime), XDG_STATE_HOME=home + '/state',
                               XDG_CONFIG_HOME=home + '/config', XDG_CACHE_HOME=home + '/cache',
                               XDG_DATA_HOME=home + '/data', LISTENING_HUB_CATALOG=str(SOURCE / 'catalogue.json'))
            result = subprocess.run([sys.executable, '-c', ROOMCTL_CHILD, str(SOURCE), str(ROOT / 'tests'), VIDEO],
                                    env=environment, capture_output=True, text=True, timeout=120)
        line = next((l[8:] for l in result.stdout.splitlines() if l.startswith('RESULTS ')), '')
        self.assertTrue(line, 'roomctl child printed nothing: %s %s' % (result.stdout[-400:], result.stderr[-800:]))
        start, pop, inspected, back, inspected_back = json.loads(line)
        self.assertEqual(start['code'], 0, start)
        self.assertEqual(pop['code'], 0, 'listening-roomctl video pop-out must be accepted: %s' % pop['err'])
        self.assertEqual(back['code'], 0, 'listening-roomctl video bring-back must be accepted: %s' % back['err'])
        self.assertEqual(inspected['code'], 0)
        self.assertEqual((json.loads(inspected['out']).get('video') or {}).get('placement'), 'popped',
                         'inspect reports the video placement (window | popped)')
        self.assertEqual((json.loads(inspected_back['out']).get('video') or {}).get('placement'), 'window')


# --------------------------------------------------------------------------------------------- documentation

class Documentation(unittest.TestCase):
    """Criteria 1 and 2 as the user reads them: README and CHANGELOG ([Unreleased], or the release that shipped it)."""

    def test_readme(self):
        text = (ROOT / 'README.md').read_text()
        self.assertTrue(re.search(r'(?i)pop out', text), 'README names Pop out')
        self.assertTrue(re.search(r'(?i)bring back', text), 'README names Bring back')

    def test_changelog(self):
        text = (ROOT / 'CHANGELOG.md').read_text()
        sections = re.split(r'\n## \[', '\n' + text)[1:]
        # Revision at release (2026-12-09, integration owner): this read only the first two sections, i.e.
        # [Unreleased] and the latest release, so it failed once 2.13.1 followed the release that shipped O20V
        # (2.13.0). As the class docstring says, [Unreleased] or the release that shipped it counts: any release
        # from 2.13.0 on. The required content (in-window video and Pop out) is unchanged.
        def counts(section):
            version = re.match(r'(\d+)\.(\d+)\.(\d+)\]', section)
            return section.startswith('Unreleased]') or bool(version and tuple(map(int, version.groups())) >= (2, 13, 0))
        self.assertTrue(any(re.search(r'(?i)pop out', s) and re.search(r'(?i)in the (main )?window|in-window', s)
                            for s in sections if counts(s)),
                        'CHANGELOG [Unreleased] (or a release from 2.13.0 on) describes in-window video and Pop out')


if __name__ == '__main__':
    unittest.main()
