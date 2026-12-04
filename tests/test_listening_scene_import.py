"""Importing a promoted WorldWindow release as a local room scene.

Every release here is synthetic: the tests make a tiny FFV1 Matroska master
with ffmpeg and the release and review YAML that describe it. Nothing is
fetched, and nothing outside the test's temporary data directory is touched.
"""
from contextlib import redirect_stderr, redirect_stdout
from fractions import Fraction
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault('LISTENING_HUB_CATALOG', str(ROOT / 'src' / 'catalogue.json'))

import ambience  # noqa: E402
import room_catalogue  # noqa: E402
import roomctl  # noqa: E402
import scene_import  # noqa: E402
import visual_scenes  # noqa: E402


def probe_count(path):
    result = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-count_frames',
                             '-show_entries', 'stream=nb_read_frames,avg_frame_rate,r_frame_rate,width,height',
                             '-of', 'json', str(path)], capture_output=True, text=True, check=True)
    return json.loads(result.stdout)['streams'][0]


def rate_of(stream):
    return Fraction(stream.get('avg_frame_rate') or stream.get('r_frame_rate'))


class SceneImportTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = self.root / 'data'
        self.home = self.root / 'home'
        self.assets = self.root / 'assets'
        self.assets.mkdir()
        for identity in list(visual_scenes.SCENES) + ['northern-lake', 'moonlit-lake']:
            for suffix in ('.mp4', '.png', '-still.jpg'):
                (self.assets / (identity + suffix)).write_bytes(b'')
        environment = mock.patch.dict(os.environ, {
            'XDG_DATA_HOME': str(self.data), 'HOME': str(self.home),
            'LISTENING_HUB_CATALOG': str(ROOT / 'src' / 'catalogue.json')})
        environment.start()
        self.addCleanup(environment.stop)
        assets = mock.patch.object(ambience, 'ASSETS', self.assets)
        assets.start()
        self.addCleanup(assets.stop)
        state = mock.patch.object(room_catalogue.hub, 'state', return_value={})
        state.start()
        self.addCleanup(state.stop)
        scene_import._HASH_CACHE.clear()

    def master(self, name='master.mkv', frames=6, pattern='testsrc=size=64x36:rate=12'):
        path = self.root / name
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', pattern,
                        '-frames:v', str(frames), '-c:v', 'ffv1', str(path)], check=True)
        return path

    def release(self, scene='winter-lake', master=None, checkout='checkout', release_schema='worldwindow.release/v1',
                review_schema='worldwindow.review/v1', decision='promote', digest='sha256:digest',
                review_digest=None, review_scene=None, review_master_sha=None, master_sha=None,
                record_value=None, promoted='2026-12-01', write_review=True, extra=''):
        master = Path(master or self.root / 'master.mkv')
        sha = master_sha or scene_import._sha256_file(master) if master.is_file() else (master_sha or '0' * 64)
        checkout = self.root / checkout
        (checkout / 'releases').mkdir(parents=True, exist_ok=True)
        (checkout / 'reviews').mkdir(parents=True, exist_ok=True)
        record_value = record_value or ('reviews/%s.yaml' % scene)
        release_path = checkout / 'releases' / (scene + '.yaml')
        release_path.write_text(
            'schema: %s\nscene: %s\nscene_digest: %s\nmaster_sha256: %s\nrecord: %s\npromoted: %s\n%s' % (
                release_schema, scene, digest, sha, record_value, promoted, extra), encoding='utf-8')
        if write_review:
            review_path = checkout / record_value
            review_path.parent.mkdir(parents=True, exist_ok=True)
            review_path.write_text(
                'schema: %s\ndecision: %s\nscene: %s\nscene_digest: %s\nmaster_sha256: %s\n' % (
                    review_schema, decision, review_scene or scene, review_digest or digest,
                    review_master_sha or sha), encoding='utf-8')
        return {'release': release_path, 'master': master, 'scene': scene, 'sha': sha,
                'checkout': checkout}

    def scenes(self):
        return self.data / 'listening-hub' / 'scenes'

    def test_import_writes_a_complete_playable_scene_with_provenance(self):
        master = self.master()
        case = self.release(master=master, extra='title: A winter lake\nnotes:\n  owner: ignored\n')
        result = scene_import.import_scene(case['release'], case['master'])
        self.assertEqual(result['status'], 'imported')
        directory = self.scenes() / 'winter-lake'
        self.assertTrue(directory.is_dir())
        for name in ('delivery.mp4', 'poster.png', 'still.png', 'provenance.json'):
            self.assertTrue((directory / name).is_file(), name)
        self.assertEqual((directory / 'still.png').read_bytes()[:8], b'\x89PNG\r\n\x1a\n')
        self.assertEqual((directory / 'poster.png').read_bytes()[:8], b'\x89PNG\r\n\x1a\n')

        provenance = json.loads((directory / 'provenance.json').read_text(encoding='utf-8'))
        self.assertEqual(provenance['scene'], 'winter-lake')
        self.assertEqual(provenance['scene_digest'], 'sha256:digest')
        self.assertEqual(provenance['master_sha256'], case['sha'])
        self.assertEqual(provenance['record'], 'reviews/winter-lake.yaml')
        self.assertEqual(provenance['record_decision'], 'promote')
        self.assertEqual(provenance['release']['title'], 'A winter lake')
        self.assertEqual(provenance['review']['decision'], 'promote')
        self.assertEqual(provenance['delivery_sha256'],
                         scene_import._sha256_file(directory / 'delivery.mp4'))
        self.assertTrue(provenance['transcode_command'])
        self.assertIn('ffmpeg version', provenance['ffmpeg_version'])

        master_frames = probe_count(master)
        delivery_frames = probe_count(directory / 'delivery.mp4')
        self.assertEqual(int(master_frames['nb_read_frames']), 6)
        self.assertEqual(int(delivery_frames['nb_read_frames']), int(master_frames['nb_read_frames']))
        self.assertEqual(rate_of(delivery_frames), rate_of(master_frames))
        self.assertEqual((int(delivery_frames['width']), int(delivery_frames['height'])), (1440, 810))

        listing = scene_import.list_scenes()
        self.assertEqual(len(listing), 1)
        self.assertTrue(listing[0]['verified'])
        self.assertIsNone(listing[0]['reason'])
        self.assertEqual(listing[0]['provenance']['master_sha256'], case['sha'])
        self.assertEqual([view['id'] for view in scene_import.scene_views()], ['scene-winter-lake'])
        self.assertIn('scene-winter-lake', [view['id'] for view in ambience.presets()])
        self.assertFalse(any(path.name.startswith('.scene-import-')
                             for path in (self.data / 'listening-hub').iterdir()))

    def test_reimporting_the_same_release_is_a_no_op(self):
        case = self.release(master=self.master())
        self.assertEqual(scene_import.import_scene(case['release'], case['master'])['status'], 'imported')
        delivery = self.scenes() / 'winter-lake' / 'delivery.mp4'
        before = (delivery.stat().st_mtime_ns, scene_import._sha256_file(delivery))
        result = scene_import.import_scene(case['release'], case['master'])
        self.assertEqual(result['status'], 'unchanged')
        self.assertIn('already imported', result['message'])
        self.assertEqual((delivery.stat().st_mtime_ns, scene_import._sha256_file(delivery)), before)

    def test_a_newer_release_replaces_the_delivery_and_keeps_the_room_choice(self):
        first = self.release(master=self.master())
        scene_import.import_scene(first['release'], first['master'], room='midnight-library')
        old_sha = scene_import._sha256_file(self.scenes() / 'winter-lake' / 'delivery.mp4')
        second_master = self.master('newer.mkv', frames=5, pattern='testsrc2=size=64x36:rate=12')
        second = self.release(master=second_master, checkout='newer-checkout', promoted='2026-12-02')
        result = scene_import.import_scene(second['release'], second['master'])
        self.assertEqual(result['status'], 'imported')
        new_sha = scene_import._sha256_file(self.scenes() / 'winter-lake' / 'delivery.mp4')
        self.assertNotEqual(new_sha, old_sha)
        provenance = json.loads((self.scenes() / 'winter-lake' / 'provenance.json').read_text())
        self.assertEqual(provenance['master_sha256'], second['sha'])
        self.assertEqual(provenance['room_id'], 'midnight-library')
        self.assertEqual(room_catalogue.rooms()[0]['view_id'], 'scene-winter-lake')

    def test_verification_failures_write_nothing(self):
        master = self.master()
        cases = {
            'release-schema': {'release_schema': 'worldwindow.release/v2'},
            'review-schema': {'review_schema': 'worldwindow.review/v2'},
            'decision': {'decision': 'revise'},
            'review-scene': {'review_scene': 'another-scene'},
            'review-digest': {'review_digest': 'sha256:other'},
            'review-master-sha': {'review_master_sha': '0' * 64},
            'master-sha': {'master_sha': '0' * 64},
            'record-escape': {'record_value': '../outside.yaml'},
            'record-absolute': {'record_value': str(self.root / 'outside.yaml')},
            'record-missing': {'write_review': False},
            'master-missing': {'master': self.root / 'not-here.mkv'},
        }
        for index, (name, overrides) in enumerate(cases.items()):
            scene = 'bad-%d-%s' % (index, name)
            arguments = dict({'scene': scene, 'master': master}, **overrides)
            case = self.release(**arguments)
            with self.subTest(name), self.assertRaises(scene_import.SceneImportError):
                scene_import.import_scene(case['release'], case['master'])
            self.assertFalse((self.scenes() / scene).exists(), name)
        self.assertFalse(self.scenes().exists())

    def test_a_master_that_is_not_video_leaves_no_scene(self):
        broken = self.root / 'broken.mkv'
        broken.write_bytes(b'this is not a Matroska file')
        case = self.release(master=broken)
        with self.assertRaises(scene_import.SceneImportError):
            scene_import.import_scene(case['release'], case['master'])
        self.assertFalse((self.scenes() / 'winter-lake').exists())

    def test_a_failed_transcode_or_interruption_leaves_no_scene_or_staging(self):
        case = self.release(master=self.master())
        with mock.patch.object(scene_import, '_transcode',
                               side_effect=scene_import.SceneImportError('The scene could not be transcoded: simulated')):
            with self.assertRaises(scene_import.SceneImportError):
                scene_import.import_scene(case['release'], case['master'])
        self.assertFalse((self.scenes() / 'winter-lake').exists())
        with mock.patch.object(scene_import, '_transcode', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                scene_import.import_scene(case['release'], case['master'])
        self.assertFalse((self.scenes() / 'winter-lake').exists())
        self.assertFalse(any(path.name.startswith('.scene-import-')
                             for path in (self.data / 'listening-hub').iterdir()))

    def test_sigterm_during_a_transcode_cleans_the_staging_folder(self):
        case = self.release(master=self.master())
        code = ('import sys, time\nimport scene_import\n'
                'scene_import._transcode = lambda *args, **kwargs: time.sleep(30)\n'
                'scene_import.import_scene(sys.argv[1], sys.argv[2])\n')
        process = subprocess.Popen([sys.executable, '-c', code, str(case['release']), str(case['master'])],
                                   env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(.5)
            process.send_signal(signal.SIGTERM)
            process.wait(timeout=10)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        self.assertFalse((self.scenes() / 'winter-lake').exists())
        self.assertFalse(any(path.name.startswith('.scene-import-')
                             for path in (self.data / 'listening-hub').iterdir()))

    def test_a_missing_or_changed_delivery_is_not_offered_and_reimport_repairs_it(self):
        case = self.release(master=self.master())
        scene_import.import_scene(case['release'], case['master'])
        delivery = self.scenes() / 'winter-lake' / 'delivery.mp4'

        delivery.write_bytes(delivery.read_bytes() + b'changed')
        entry = scene_import.list_scenes()[0]
        self.assertFalse(entry['verified'])
        self.assertIn('SHA-256', entry['reason'])
        self.assertEqual(scene_import.scene_views(), [])
        self.assertNotIn('scene-winter-lake', [preset['id'] for preset in ambience.presets()])

        self.assertEqual(scene_import.import_scene(case['release'], case['master'])['status'], 'imported')
        self.assertTrue(scene_import.list_scenes()[0]['verified'])

        delivery.unlink()
        entry = scene_import.list_scenes()[0]
        self.assertFalse(entry['verified'])
        self.assertIn('missing', entry['reason'])
        self.assertEqual(scene_import.scene_views(), [])

    def test_a_tall_painting_is_filled_without_a_black_bar(self):
        tall = self.master('tall.mkv', frames=3, pattern='color=c=0x206020:size=36x64:rate=12')
        case = self.release(master=tall)
        scene_import.import_scene(case['release'], case['master'])
        raw = subprocess.check_output(['ffmpeg', '-v', 'error', '-i',
                                       str(self.scenes() / 'winter-lake' / 'still.png'),
                                       '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'])
        self.assertEqual(len(raw), 1440 * 810 * 3)
        for x, y in ((8, 8), (1431, 8), (8, 801), (1431, 801)):
            offset = (y * 1440 + x) * 3
            red, green, blue = raw[offset:offset + 3]
            self.assertGreater(max(red, green, blue), 24, (x, y))   # a filled edge, not a hard black bar
            self.assertGreater(green, red + 4, (x, y))              # the blurred green fill

    def test_room_override_precedes_the_built_in_view_and_removal_restores_it(self):
        case = self.release(master=self.master())
        scene_import.import_scene(case['release'], case['master'], room='midnight-library')
        self.assertEqual(scene_import.room_overrides(), {'midnight-library': 'scene-winter-lake'})
        room = room_catalogue.rooms()[0]
        self.assertEqual((room['id'], room['view_id'], room['view_name']),
                         ('midnight-library', 'scene-winter-lake', 'Winter lake · WorldWindow loop'))

        scene_import.remove_scene('winter-lake')
        self.assertFalse((self.scenes() / 'winter-lake').exists())
        self.assertEqual(scene_import.room_overrides(), {})
        room = room_catalogue.rooms()[0]
        self.assertEqual(room['view_id'], 'room-midnight-library')

    def test_a_new_room_is_added_after_the_built_in_eight_and_removed_with_its_scene(self):
        case = self.release(master=self.master())
        with mock.patch.object(scene_import, '_sources',
                               return_value={'somafm-drone-zone': {'id': 'somafm-drone-zone', 'kind': 'radio'}}):
            result = scene_import.import_scene(case['release'], case['master'], new_room='My imported room',
                                               source='somafm-drone-zone')
        self.assertEqual(result['status'], 'imported')
        rooms = room_catalogue.rooms()
        self.assertEqual(len(rooms), len(room_catalogue.RECIPES) + 1)
        added = rooms[-1]
        self.assertEqual((added['id'], added['name'], added['source_id'], added['view_id']),
                         ('local-winter-lake', 'My imported room', 'somafm-drone-zone', 'scene-winter-lake'))
        self.assertTrue(added['available'])
        self.assertEqual(scene_import.local_rooms()[0]['id'], 'local-winter-lake')

        scene_import.remove_scene('winter-lake')
        self.assertEqual(len(room_catalogue.rooms()), len(room_catalogue.RECIPES))
        self.assertNotIn('local-winter-lake', [room['id'] for room in room_catalogue.rooms()])

    def test_roomctl_scene_commands_and_inspect(self):
        case = self.release(master=self.master())
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(roomctl.sys, 'argv',
                               ['listening-roomctl', 'scene-import', str(case['release']),
                                '--master', str(case['master'])]), redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(roomctl.main(), 0)
        self.assertIn('Imported scene winter-lake', out.getvalue())

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(roomctl.sys, 'argv', ['listening-roomctl', 'scene-list']), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(roomctl.main(), 0)
        listing = json.loads(out.getvalue())
        self.assertTrue(listing[0]['verified'])
        self.assertEqual(listing[0]['provenance']['record_decision'], 'promote')

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(roomctl.sys, 'argv', ['listening-roomctl', 'inspect']), \
                mock.patch.object(roomctl.session_client, 'request', return_value={}), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(roomctl.main(), 0)
        inspected = json.loads(out.getvalue())
        self.assertEqual(inspected['scenes'][0]['scene'], 'winter-lake')
        self.assertTrue(inspected['scenes'][0]['verified'])

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(roomctl.sys, 'argv', ['listening-roomctl', 'scene-remove', 'winter-lake']), \
                redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(roomctl.main(), 0)
        self.assertFalse((self.scenes() / 'winter-lake').exists())

    def test_roomctl_refuses_a_bad_release_with_one_plain_line(self):
        case = self.release(master=self.master(), release_schema='worldwindow.release/v2')
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(roomctl.sys, 'argv',
                               ['listening-roomctl', 'scene-import', str(case['release']),
                                '--master', str(case['master'])]), redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(roomctl.main(), 1)
        lines = err.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 1, err.getvalue())
        self.assertIn('schema', lines[0])
        self.assertFalse((self.scenes() / 'winter-lake').exists())


if __name__ == '__main__':
    unittest.main()
