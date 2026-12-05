"""Implementation tests for O14L: Living light and continuous room changes.

The acceptance author keeps the independent oracles in
tests/test_listening_o14l_oracles.py; these tests cover the implementation's
own contract (bounded envelope, zone masks, reading the existing mpv socket and
the crossover fade) so repair does not need to wait for a GUI probe.
"""
import json
import os
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest import mock

import living_light

ASSETS = Path(os.environ.get('LISTENING_HUB_ASSETS', '')) if os.environ.get('LISTENING_HUB_ASSETS') else None


class EnvelopeTests(unittest.TestCase):
    def test_worst_case_flashes_never_exceed_three_rises_in_a_second(self):
        envelope = living_light.Envelope(0.)
        times, last = [], envelope.rises
        for index in range(300):
            now = index / 30.
            level = 1. if int(now * 20) % 2 == 0 else 0.
            envelope.update(now, level, True)
            if envelope.rises != last:
                times.append(now)
                last = envelope.rises
        self.assertTrue(times)
        self.assertLessEqual(max(sum(1 for other in times if at <= other < at + 1.)
                                 for at in times), 3)
        self.assertLessEqual(envelope.opacity, 1.)

    def test_no_single_frame_jump_and_a_bounded_gain(self):
        envelope = living_light.Envelope(0.)
        previous = 0.
        biggest = 0.
        for index in range(120):
            now = index / 30.
            level = 1. if index == 2 else 0.
            opacity = envelope.update(now, level, True)
            biggest = max(biggest, abs(opacity - previous))
            previous = opacity
        self.assertLessEqual(biggest, living_light.MAX_OPACITY_RATE / 30. + 1e-9)
        # 25% gain over rest is the ceiling, including the overlay's own alpha.
        self.assertLessEqual(opacity, 1.)

    def test_paused_or_silent_settles_within_one_and_a_half_seconds(self):
        envelope = living_light.Envelope(0.)
        for index in range(120):
            envelope.update(index / 30., .9, True)
        started = 120 / 30.
        for step in range(1, 46):
            opacity = envelope.update(started + step / 30., 0., False)
        self.assertLess(opacity, .005)

    def test_louder_levels_drive_a_higher_opacity(self):
        quiet, loud = living_light.Envelope(0.), living_light.Envelope(0.)
        for index in range(90):
            quiet.update(index / 30., living_light.normalize_level(-38), True)
            loud.update(index / 30., living_light.normalize_level(-14), True)
        self.assertGreater(loud.opacity, quiet.opacity + .1)

    def test_a_delayed_tick_cannot_jump_more_than_one_step(self):
        # A GUI stall must not turn a held attack into a single-frame flash.
        envelope = living_light.Envelope(0.)
        envelope.update(0., 1., True)
        before = envelope.opacity
        for now in (0.5, 1.0, 1.5):
            envelope.update(now, 1., True)
            self.assertLessEqual(envelope.opacity - before,
                                 living_light.MAX_OPACITY_STEP + 1e-9)
            before = envelope.opacity


class LevelParseTests(unittest.TestCase):
    def test_momentary_loudness_maps_to_a_bounded_level(self):
        self.assertEqual(living_light.metadata_level({'lavfi.r128.M': '-120'}), 0.)
        self.assertEqual(living_light.metadata_level({'lavfi.r128.M': '-45'}), 0.)
        self.assertEqual(living_light.metadata_level({'lavfi.r128.M': '-8'}), 1.)
        middle = living_light.metadata_level({'lavfi.r128.M': '-24'})
        self.assertGreater(middle, .4)
        self.assertLess(middle, .7)
        self.assertEqual(living_light.metadata_level(None), 0.)

    def test_per_frame_astats_is_preferred_and_infinity_is_silence(self):
        self.assertEqual(living_light.metadata_level(
            {'lavfi.astats.Overall.RMS_level': '-inf'}), 0.)
        self.assertEqual(living_light.metadata_level(
            {'lavfi.astats.Overall.RMS_level': '-45'}), 0.)
        self.assertGreater(living_light.metadata_level(
            {'lavfi.astats.Overall.RMS_level': '-12'}), .8)
        stereo = {'lavfi.astats.1.RMS_level': '-45',
                  'lavfi.astats.2.RMS_level': '-6'}
        self.assertGreater(living_light.metadata_level(stereo), .8)


class AudibilityTests(unittest.TestCase):
    def test_only_audible_music_drives_the_lights(self):
        playing = {'status': 'Playing', 'volume': 60, 'muted': False}
        self.assertTrue(living_light.music_audible(playing))
        self.assertFalse(living_light.music_audible(dict(playing, status='Paused')))
        self.assertFalse(living_light.music_audible(dict(playing, status='Stopped')))
        self.assertFalse(living_light.music_audible(dict(playing, muted=True)))
        self.assertFalse(living_light.music_audible(dict(playing, volume=0)))
        self.assertFalse(living_light.music_audible(None))


class LevelTests(unittest.TestCase):
    def test_baked_levels_scale_the_premultiplied_glow(self):
        self.assertEqual(living_light.quantize(0.), 0)
        self.assertEqual(living_light.quantize(1.), living_light.LEVELS)
        self.assertEqual(living_light.scaled_rgba(bytes([200, 200, 200, 200]), living_light.LEVELS), bytes([200] * 4))
        half = living_light.scaled_rgba(bytes([200, 200, 200, 200]), living_light.LEVELS // 2)
        self.assertEqual(half, bytes([100] * 4))
        self.assertEqual(living_light.scaled_rgba(bytes([255] * 4), 0), bytes(4))


    def test_screen_tiles_land_on_their_cover_fitted_place(self):
        # A 100x50 source shown cover-fitted in 100x100: drawn 200x100, cropped 50 px left (focal .5).
        tile = (bytes([255] * 4) * 100, (10, 10), (50, 20, 60, 30))
        [(pixels, size, origin)] = living_light.screen_tiles([tile], (100, 50), 100, 100)
        self.assertEqual((size, origin), ((20, 20), (50, 40)))
        self.assertEqual(set(pixels), {255})
        self.assertEqual(living_light.screen_tiles([(bytes(400), (10, 10), (0, 0, 10, 10))], (100, 50), 100, 100), [],
                         'a tile cropped off screen draws nothing')


class ZoneTests(unittest.TestCase):
    def test_light_zone_counts_follow_the_tuning(self):
        self.assertEqual(living_light.zone_count_for_preset('room-midnight-library'), 3)
        self.assertEqual(living_light.zone_count_for_preset('room-finnish-discoveries'), 0)
        self.assertEqual(living_light.zone_count_for_preset('scene-long-chant-ritual'), 0)

    def test_overlay_is_zero_outside_the_mask_and_a_bounded_glow_inside(self):
        from PIL import Image, ImageDraw
        base = Image.new('RGB', (20, 20), (100, 100, 100))
        mask = Image.new('L', (20, 20))
        ImageDraw.Draw(mask).rectangle((5, 5, 9, 9), fill=255)
        rgba = living_light._overlay(base, mask)
        alpha = rgba[3::4]
        self.assertEqual(alpha[0], 0)
        self.assertGreater(alpha[5 * 20 + 5], 0)
        inside = list(rgba[(5 * 20 + 5) * 4:(5 * 20 + 5) * 4 + 3])
        self.assertEqual(inside, [alpha[5 * 20 + 5]] * 3, 'premultiplied white glow')
        # Composited over the base, the zone mean is brighter but inside the cap.
        composited = alpha[5 * 20 + 5] + round(100 * (1 - alpha[5 * 20 + 5] / 255))
        self.assertGreater(composited, 100)
        self.assertLessEqual(composited, 100 * (1 + living_light.MAX_GAIN) + 1)

    def test_a_glow_never_darkens_a_bright_pixel_the_still_does_not_have(self):
        from PIL import Image, ImageDraw
        base = Image.new('RGB', (20, 20), (10, 10, 10))
        mask = Image.new('L', (20, 20))
        ImageDraw.Draw(mask).rectangle((5, 5, 9, 9), fill=255)
        rgba = living_light._overlay(base, mask)
        alpha = rgba[3::4][5 * 20 + 5]
        # A moving glint is much brighter than the still at the same pixel; a
        # white screen blend still adds light, while multiplying would darken.
        bright = 240
        composited = alpha + bright * (1 - alpha / 255)
        self.assertGreaterEqual(composited, bright)

    def test_a_scene_without_tuning_derives_compact_feathered_zones(self):
        from PIL import Image, ImageDraw
        base = Image.new('RGB', (320, 180), (5, 5, 5))
        draw = ImageDraw.Draw(base)
        draw.rectangle((30, 30, 55, 55), fill=(255, 240, 220))
        draw.rectangle((240, 110, 270, 140), fill=(255, 220, 180))
        mask, regions = living_light.derive_mask(base)
        self.assertGreaterEqual(regions, 2)
        self.assertGreater(mask.getbbox()[2] - mask.getbbox()[0], 1)
        covered = sum(mask.histogram()[1:]) / (320 * 180)
        self.assertGreater(covered, 0.)
        self.assertLessEqual(covered, .15)
        self.assertNotEqual(mask.getbbox(), (0, 0, 320, 180))

    @unittest.skipUnless(ASSETS and (ASSETS / 'room-velvet-circuit-still.jpg').is_file(),
                         'scene assets are not installed')
    def test_a_tuned_room_builds_a_bounded_zone_overlay(self):
        zones = living_light.load_zones(
            {'id': 'room-velvet-circuit', 'still': str(ASSETS / 'room-velvet-circuit-still.jpg')})
        self.assertEqual(zones['zones'], 6)
        self.assertGreater(zones['coverage'], 0.)
        self.assertLessEqual(zones['coverage'], .15)
        self.assertEqual(len(zones['rgba']), zones['size'][0] * zones['size'][1] * 4)
        alpha = zones['rgba'][3::4]
        self.assertIn(0, alpha)
        self.assertGreater(max(alpha), 0)
        self.assertTrue(zones['tiles'])

    def test_a_wide_still_is_mapped_through_the_prepared_scene(self):
        # Wizard valley's plate is wider than 16:9: the render pads it, so the
        # loop-aligned zones must be built on that padded frame, not stretched.
        self.assertTrue(living_light._same_aspect((1672, 941)))
        self.assertFalse(living_light._same_aspect((1915, 821)))
        box = living_light._plate_box((1915, 821))
        self.assertEqual((box[0], box[2]), (0, 1440))
        self.assertGreater(box[1], 0)
        self.assertLess(box[3], 810)

    @unittest.skipUnless(ASSETS and (ASSETS / 'room-velvet-circuit-still.jpg').is_file(),
                         'scene assets are not installed')
    def test_light_tiles_paint_a_small_bounded_area(self):
        zones = living_light.load_zones(
            {'id': 'room-velvet-circuit', 'still': str(ASSETS / 'room-velvet-circuit-still.jpg')})
        painted = sum(tile['size'][0] * tile['size'][1] for tile in zones['tiles'])
        self.assertLessEqual(painted / (zones['size'][0] * zones['size'][1]), .02)
        self.assertTrue(all(max(tile['rgba'][3::4]) > 0 for tile in zones['tiles']))

    @unittest.skipUnless(ASSETS and (ASSETS / 'room-wizard-valley-still.jpg').is_file(),
                         'scene assets are not installed')
    def test_a_wide_plate_has_separate_still_and_scene_overlays(self):
        zones = living_light.load_zones(
            {'id': 'room-wizard-valley', 'still': str(ASSETS / 'room-wizard-valley-still.jpg')})
        self.assertEqual(zones['zones'], 1)
        self.assertEqual(zones['size'], (1915, 821))
        self.assertIsNotNone(zones['scene'])
        self.assertEqual(zones['scene']['size'], living_light.SCENE_SIZE)
        self.assertNotEqual(zones['rgba'], zones['scene']['rgba'])

    @unittest.skipUnless(ASSETS and (ASSETS / 'room-midnight-library-still.jpg').is_file(),
                         'scene assets are not installed')
    def test_every_tuned_room_with_light_zones_responds(self):
        rooms = [name for name in ('midnight-library', 'night-drive', 'northern-quiet',
                                   'velvet-circuit', 'after-hours', 'atomic-lounge', 'wizard-valley')]
        for room in rooms:
            still = ASSETS / ('room-' + room + '-still.jpg')
            if not still.is_file():
                continue
            with self.subTest(room=room):
                zones = living_light.load_zones({'id': 'room-' + room, 'still': str(still)})
                self.assertGreater(zones['zones'], 0)
                self.assertGreater(zones['coverage'], 0.)
                self.assertLessEqual(zones['coverage'], .15)
        finnish = living_light.load_zones(
            {'id': 'room-finnish-discoveries', 'still': str(ASSETS / 'room-finnish-discoveries-still.jpg')})
        self.assertEqual(finnish['zones'], 0, 'no authored light zones: the room stays still')


class DissolveTests(unittest.TestCase):
    class Picture:
        def __init__(self):
            self.paintable, self.opacity, self.fallback = None, 1., None
            self.source_size, self.tiles, self.level = (0, 0), [], 0

        def set_paintable(self, paintable):
            self.paintable = paintable

        def set_opacity(self, value):
            self.opacity = value

        def set_tiles(self, size, tiles):
            self.source_size, self.tiles = size or (0, 0), list(tiles or [])

        def set_light_level(self, level):
            self.level = level

    class Listener:
        def __init__(self):
            self.calls = []

        def started(self):
            self.calls.append('started')

        def progress(self, fraction):
            self.calls.append(fraction)

        def finished(self):
            self.calls.append('finished')

    class Media:
        def __init__(self, path):
            self.path, self.handlers, self.wanted = path, {}, set()

        def get_error(self):
            return None

        def get_playing(self):
            return True

        def connect(self, _signal, _callback, _scene):
            return 1

        def disconnect(self, _handler):
            pass

    class Loop:
        def __init__(self, path):
            self.path, self.media, self.wanted = path, DissolveTests.Media(path), set()

        def want(self, scene, playing):
            (self.wanted.add if playing else self.wanted.discard)(id(scene))

    def scene(self):
        import next_widgets
        scene = next_widgets.Scene.__new__(next_widgets.Scene)
        scene.picture, scene.base = self.Picture(), self.Picture()
        scene.light = scene.picture
        scene.media = scene.loop = scene.still = scene.key = None
        scene.error_handler, scene.want_motion = 0, False
        scene.mapped, scene.minimized = True, False
        scene.get_mapped = lambda: True
        scene.closed, scene.delayed = False, 0
        scene.on_now, scene.living_enabled, scene.living_reduced, scene.living_music = True, True, False, False
        scene._living_assets = None
        scene._living_zones = scene._living_zones_key = scene._living_request = scene._living_applied = None
        scene._living_sampler = None
        scene._living_retry = 0
        scene._living_last_status = None
        scene.dissolve_listener = self.Listener()
        scene._dissolve_id = 0
        scene._dissolve_start = 0
        scene._outgoing = None
        return scene

    def test_the_outgoing_scene_stays_under_the_incoming_one_until_the_fade_ends(self):
        import next_widgets
        loops = {}

        def loop_for(path):
            return loops.setdefault(path, self.Loop(path))

        with mock.patch.object(next_widgets, 'gst_ready', return_value=True), \
                mock.patch.object(next_widgets, 'texture_for', side_effect=lambda path: 'still:' + path), \
                mock.patch.object(next_widgets, 'shared_loop', side_effect=loop_for), \
                mock.patch.object(next_widgets.GLib, 'timeout_add', return_value=77), \
                mock.patch.object(next_widgets.GLib, 'source_remove'):
            scene = self.scene()
            scene.show_room({'still': 'old.jpg', 'loop': 'old.mp4'}, True)
            old = scene.loop
            self.assertEqual(scene.picture.paintable.path, 'old.mp4')
            scene.light.set_tiles((16, 9), [(b'\xff' * 4, (1, 1), (0, 0, 1, 1))])
            scene.light.set_light_level(7)
            scene.show_room({'still': 'new.jpg', 'loop': 'new.mp4'}, True)
            self.assertIs(scene.base.paintable, old.media, 'the outgoing frame stays as the backdrop')
            self.assertEqual((scene.base.level, len(scene.base.tiles)), (7, 1), 'with its light as it was')
            self.assertEqual(scene.picture.level, 0)
            self.assertEqual(scene.picture.fallback, 'still:new.jpg', 'the still shows until the loop has a frame')
            self.assertEqual(scene.dissolve_listener.calls, ['started'])
            self.assertEqual(scene.picture.opacity, 0.)
            self.assertEqual(scene.picture.paintable.path, 'new.mp4')
            self.assertEqual(old.wanted, {id(scene)}, 'the outgoing loop keeps playing during the fade')
            self.assertTrue(scene._dissolve_id)
            scene._finish_dissolve()
            self.assertIsNone(scene.base.paintable, 'no second full-frame layer outside a change')
            self.assertEqual((scene.base.level, scene.base.tiles), (0, []))
            self.assertEqual(scene.dissolve_listener.calls, ['started', 'finished'])
            self.assertEqual(scene.picture.opacity, 1.)
            self.assertEqual(old.wanted, set(), 'the old loop is released after the fade')
            self.assertEqual(scene.loop.wanted, {id(scene)})


class FakeMusicPlayer:
    """A small mpv JSON-IPC server for the properties Living light reads."""

    def __init__(self, root, momentary='-18', pause=False, idle=False, reject_filter=False):
        self.path = Path(root) / 'music.sock'
        self.momentary, self.pause, self.idle = momentary, pause, idle
        self.reject_filter = reject_filter
        self.commands = []
        self.connections = []
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(self.path))
        self.server.listen(8)
        self.server.settimeout(.2)
        self.running = True
        self.thread = threading.Thread(target=self._accept, daemon=True)
        self.thread.start()

    def _accept(self):
        while self.running:
            try:
                connection, _ = self.server.accept()
            except OSError:
                continue
            self.connections.append(connection)
            threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

    def _serve(self, connection):
        with connection, connection.makefile('rb') as reader:
            for line in reader:
                message = json.loads(line)
                command, identity = message['command'], message.get('request_id')
                self.commands.append(command)
                if command[:2] == ['af', 'add']:
                    if self.reject_filter:
                        connection.sendall((json.dumps({'request_id': identity, 'error': 'failed'}) + '\n').encode())
                    else:
                        connection.sendall((json.dumps({'request_id': identity, 'error': 'success'}) + '\n').encode())
                elif command[:2] == ['af', 'remove']:
                    connection.sendall((json.dumps({'request_id': identity, 'error': 'success'}) + '\n').encode())
                elif command[:2] == ['get_property', 'af-metadata/living']:
                    connection.sendall((json.dumps({'request_id': identity, 'error': 'success',
                                                    'data': {'lavfi.astats.Overall.RMS_level':
                                                             self.momentary}}) + '\n').encode())
                elif command == ['get_property', 'pause']:
                    connection.sendall((json.dumps({'request_id': identity, 'error': 'success',
                                                    'data': self.pause}) + '\n').encode())
                elif command == ['get_property', 'idle-active']:
                    connection.sendall((json.dumps({'request_id': identity, 'error': 'success',
                                                    'data': self.idle}) + '\n').encode())
                else:
                    connection.sendall((json.dumps({'request_id': identity, 'error': 'success',
                                                    'data': None}) + '\n').encode())

    def close(self):
        """The player exits: its socket and every open connection close."""
        self.running = False
        self.server.close()
        for connection in self.connections:
            try:
                connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class SamplerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.player = FakeMusicPlayer(self.tmp.name)
        self.addCleanup(self.player.close)

    def wait(self, predicate, timeout=2.):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(.01)
        return False

    def test_reads_the_existing_socket_and_removes_its_filter_on_stop(self):
        sampler = living_light.LevelSampler(self.player.path)
        sampler.start()
        self.assertTrue(self.wait(lambda: sampler.latest()['ok'] and sampler.latest()['level'] > 0))
        self.assertTrue(self.wait(lambda: sampler.rate() >= 5.))
        self.assertGreaterEqual(sampler.rate(), 5.)
        sampler.stop()
        self.assertTrue(self.wait(lambda: ['af', 'remove', '@living'] in self.player.commands))
        self.assertIn(['af', 'add', '@living:lavfi=[asetnsamples=n=2048,astats=metadata=1:reset=1]'],
                      self.player.commands)

    def test_a_paused_player_stops_sampling(self):
        self.player.pause = True
        sampler = living_light.LevelSampler(self.player.path)
        sampler.start()
        self.assertTrue(self.wait(lambda: sampler.latest()['at'] and not sampler.latest()['playing']))
        self.assertTrue(self.wait(lambda: not sampler.thread.is_alive()))

    def test_only_visible_level_changes_reach_the_window_and_a_pause_settles_first(self):
        levels, ended = [], []
        sampler = living_light.LevelSampler(self.player.path, on_level=levels.append, on_end=ended.append)
        sampler.start()
        self.assertTrue(self.wait(lambda: levels and levels[-1] >= living_light.LEVELS // 4))
        self.assertTrue(all(a != b for a, b in zip(levels, levels[1:])), 'one call per change of drawn level')
        self.player.pause = True
        self.assertTrue(self.wait(lambda: ended == ['paused']))
        self.assertEqual(levels[-1], 0, 'the light is back at rest before the sampler ends')
        self.assertIn(['af', 'remove', '@living'], self.player.commands)

    def test_a_replaced_music_player_is_followed(self):
        (Path(self.tmp.name) / 'next').mkdir()
        other = FakeMusicPlayer(Path(self.tmp.name) / 'next')
        self.addCleanup(other.close)
        current = {'path': self.player.path}
        sampler = living_light.LevelSampler(lambda: current['path'])
        sampler.start()
        self.assertTrue(self.wait(lambda: sampler.latest()['ok']))
        current['path'] = other.path
        self.player.close()
        Path(self.player.path).unlink()
        self.assertTrue(self.wait(lambda: any(c[:2] == ['get_property', 'af-metadata/living'] for c in other.commands)))
        self.assertTrue(sampler.thread.is_alive())
        sampler.stop()

    def test_a_stopped_sampler_writes_no_further_report(self):
        with mock.patch.object(living_light, 'write_status') as write:
            sampler = living_light.LevelSampler(self.player.path)
            sampler.start()
            sampler.report({'state': 'active', 'zones': 2})
            self.assertTrue(self.wait(lambda: write.call_count >= 1))
            sampler.stop()
            count = write.call_count
            time.sleep(.3)
            self.assertEqual(write.call_count, count)

    def test_no_filter_means_no_level(self):
        self.player.reject_filter = True
        sampler = living_light.LevelSampler(self.player.path)
        sampler.start()
        self.assertTrue(self.wait(lambda: not sampler.thread.is_alive()))
        self.assertFalse(sampler.latest()['ok'])


class RadioCrossoverTests(unittest.TestCase):
    """The room's music crosses over: old fades down, new fades up, then old stops."""

    class Player:
        def __init__(self, harness, path):
            self.harness, self.path = harness, Path(path)
            self.volume, self.muted, self.pause, self.idle = 40., False, False, False
            self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.server.bind(str(self.path))
            self.server.listen(8)
            self.server.settimeout(.2)
            self.thread = threading.Thread(target=self._accept, daemon=True)
            self.thread.start()

        def _accept(self):
            while self.harness.running:
                try:
                    connection, _ = self.server.accept()
                except OSError:
                    continue
                threading.Thread(target=self._serve, args=(connection,), daemon=True).start()

        def _serve(self, connection):
            with connection, connection.makefile('rb') as reader:
                for line in reader:
                    message = json.loads(line)
                    command, identity = message['command'], message.get('request_id')
                    self.harness.timeline.append(('ipc', str(self.path), list(command)))
                    if command[0] == 'loadfile':
                        for event in ({'request_id': identity, 'error': 'success'},
                                      {'event': 'file-loaded'}, {'event': 'playback-restart'}):
                            connection.sendall((json.dumps(event) + '\n').encode())
                        continue
                    data = None
                    if command[:2] == ['get_property', 'volume']:
                        data = self.volume
                    elif command[:2] == ['get_property', 'mute']:
                        data = self.muted
                    elif command[:2] == ['get_property', 'pause']:
                        data = self.pause
                    elif command[:2] == ['get_property', 'idle-active']:
                        data = self.idle
                    elif command[:2] == ['set_property', 'volume']:
                        self.volume = command[2]
                    elif command[:2] == ['set_property', 'mute']:
                        self.muted = bool(command[2])
                    connection.sendall((json.dumps({'request_id': identity, 'error': 'success',
                                                    'data': data}) + '\n').encode())

        def close(self):
            self.server.close()

    class FakeRun:
        def __init__(self, harness):
            self.harness = harness

        def __call__(self, args, check=True, **kwargs):
            from types import SimpleNamespace
            args = list(args)
            self.harness.timeline.append(('run', None, args))
            if args[0] == 'systemd-run':
                path = next(item.split('=', 1)[1] for item in args if item.startswith('--input-ipc-server='))
                self.harness.players.append(RadioCrossoverTests.Player(self.harness, path))
                return SimpleNamespace(returncode=0, stdout='', stderr='')
            return SimpleNamespace(returncode=0, stdout='not-found\n', stderr='')

    def setUp(self):
        import player_core
        self.core = player_core
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        (base / 'runtime').mkdir(mode=0o700)
        env = mock.patch.dict(os.environ, {'XDG_RUNTIME_DIR': str(base / 'runtime'),
                                           'XDG_STATE_HOME': str(base / 'state')})
        env.start()
        self.addCleanup(env.stop)
        for name, value in (('STATE', base / 'state'), ('RUNTIME', base / 'runtime' / 'listening-hub'),
                            ('SOCKET', base / 'runtime' / 'listening-hub' / 'radio.sock')):
            item = mock.patch.object(player_core, name, value)
            item.start()
            self.addCleanup(item.stop)
        self.harness = self
        self.running, self.timeline, self.players = True, [], []
        self.addCleanup(self._close)
        for item in (mock.patch.object(player_core.shutil, 'which', side_effect=lambda name: '/fake/' + name),
                     mock.patch.object(player_core, 'run', self.FakeRun(self)),
                     mock.patch('audio_devices.player_options', return_value=[])):
            item.start()
            self.addCleanup(item.stop)

    def _close(self):
        self.running = False
        for player in self.players:
            player.close()

    def test_old_and_new_fade_together_before_the_old_unit_stops(self):
        event = mock.Mock()
        event.is_set.return_value = False
        event.wait.return_value = None
        self.core.update_state(radio_audio={'volume': 40, 'muted': False})
        self.core.start_radio({'id': 'one', 'name': 'One', 'url': 'https://example.org/one'},
                              cancel_event=event, fade_seconds=living_light.CROSSFADE_SECONDS)
        first = self.core.state()['radio_socket']
        self.timeline.clear()
        event = mock.Mock()
        event.is_set.return_value = False
        event.wait.return_value = None
        self.core.start_radio({'id': 'two', 'name': 'Two', 'url': 'https://example.org/two'},
                              cancel_event=event, fade_seconds=living_light.CROSSFADE_SECONDS)
        second = self.core.state()['radio_socket']
        self.assertNotEqual(first, second)
        old_volumes = [command[2] for kind, path, command in self.timeline
                       if kind == 'ipc' and path.endswith(first) and command[:2] == ['set_property', 'volume']]
        new_volumes = [command[2] for kind, path, command in self.timeline
                       if kind == 'ipc' and path.endswith(second) and command[:2] == ['set_property', 'volume']]
        self.assertGreater(len(old_volumes), 3)
        self.assertGreater(len(new_volumes), 3)
        self.assertEqual(old_volumes, sorted(old_volumes, reverse=True))
        self.assertEqual(new_volumes, sorted(new_volumes))
        self.assertGreater(old_volumes[0], 30)
        self.assertAlmostEqual(new_volumes[-1], 40)
        stop = next(index for index, (kind, _path, command) in enumerate(self.timeline)
                    if kind == 'run' and command[:3] == ['systemctl', '--user', 'stop'])
        last_old = max(index for index, (kind, path, command) in enumerate(self.timeline)
                       if kind == 'ipc' and path.endswith(first)
                       and command[:2] == ['set_property', 'volume'])
        self.assertLess(last_old, stop, 'the old player fades out before it is stopped')
        self.assertAlmostEqual(sum(call.args[0] for call in event.wait.call_args_list), living_light.CROSSFADE_SECONDS)


    def _start(self, name, **kwargs):
        event = mock.Mock()
        event.is_set.return_value = False
        event.wait.return_value = None
        self.core.start_radio({'id': name, 'name': name.title(), 'url': 'https://example.org/' + name},
                              cancel_event=event, **kwargs)
        return sum(call.args[0] for call in event.wait.call_args_list)

    def test_a_crossover_lasts_as_long_as_the_dissolve_and_a_first_start_keeps_its_fade(self):
        self.core.update_state(radio_audio={'volume': 40, 'muted': False})
        lengths = dict(fade_seconds=living_light.START_FADE_SECONDS,
                       crossover_seconds=living_light.CROSSFADE_SECONDS)
        self.assertAlmostEqual(self._start('one', **lengths), living_light.START_FADE_SECONDS)
        self.assertAlmostEqual(self._start('two', **lengths), living_light.DISSOLVE_SECONDS)
        self.assertEqual(living_light.CROSSFADE_SECONDS, living_light.DISSOLVE_SECONDS)

    def test_the_room_session_asks_for_a_crossover_only_while_music_plays(self):
        import room_session
        captured = []

        def start_radio(item, ytdlp=None, cancel_event=None, fade_seconds=0.6, mpv_options=None,
                        trusted_fd=None, trusted_unit=None, crossover_seconds=None):
            captured.append((fade_seconds, crossover_seconds))
        for playing in ({'id': 'radio', 'status': 'Playing'}, None):
            with mock.patch.object(room_session.hub, 'start_radio', start_radio), \
                    mock.patch.object(room_session.hub, 'radio_info', return_value=playing):
                room_session.Backend().start_music({'id': 'piano', 'name': 'Piano', 'kind': 'radio',
                                                    'url': 'https://example.test/piano'}, threading.Event())
        self.assertEqual(captured, [(living_light.START_FADE_SECONDS, living_light.DISSOLVE_SECONDS),
                                    (living_light.START_FADE_SECONDS, None)])

class InspectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {'XDG_STATE_HOME': self.tmp.name})
        env.start()
        self.addCleanup(env.stop)
        living_light.write_status({'state': 'active', 'reason': None, 'rate': 19.6, 'zones': 3})

    def snapshot(self, living=True, reduced=False, playing=True, preset='room-midnight-library',
                 volume=None):
        music = {'status': 'Playing' if playing else 'Stopped', 'muted': False}
        if volume is not None:
            music['volume'] = volume
        return {'settings': {'living_light': living, 'reduced_motion': reduced},
                'active': {'picture': {'preset_id': preset}},
                'layers': {'music': music}}

    def test_active_report_includes_rate_and_zones(self):
        report = living_light.inspect_status(self.snapshot())
        self.assertEqual(report['state'], 'active')
        self.assertEqual(report['zones'], 3)
        self.assertGreaterEqual(report['rate'], 10.)

    def test_off_reasons(self):
        self.assertEqual(living_light.inspect_status(self.snapshot(living=False))['reason'], 'preference')
        self.assertEqual(living_light.inspect_status(self.snapshot(reduced=True))['reason'], 'reduced motion')
        self.assertEqual(living_light.inspect_status(self.snapshot(playing=False))['reason'], 'no level')
        self.assertEqual(living_light.inspect_status(self.snapshot(volume=0))['reason'], 'no level')

    def test_a_room_without_light_zones_is_off(self):
        report = living_light.inspect_status(self.snapshot(preset='room-finnish-discoveries'))
        self.assertEqual(report['state'], 'off')
        self.assertEqual(report['reason'], 'no zones')

    def test_a_stale_window_report_is_not_trusted(self):
        living_light.write_status({'state': 'active', 'rate': 20, 'zones': 3})
        path = living_light.status_path()
        value = json.loads(path.read_text())
        value['updated'] -= 60
        path.write_text(json.dumps(value))
        self.assertEqual(living_light.inspect_status(self.snapshot())['state'], 'idle')


    def test_reports_are_written_off_the_calling_thread_newest_first(self):
        callers = []
        real = living_light.write_status

        def write(value):
            callers.append(threading.current_thread())
            real(value)
        with mock.patch.object(living_light, 'write_status', write):
            for zones in (1, 2, 3):
                living_light.publish_status({'state': 'active', 'rate': 20, 'zones': zones})
            living_light.flush_status()
        self.assertTrue(callers)
        self.assertNotIn(threading.current_thread(), callers)
        self.assertEqual(living_light.read_status()['zones'], 3)
        self.assertIsNone(living_light._status_writer, 'the writer thread ends once nothing is pending')

if __name__ == '__main__':
    unittest.main()
