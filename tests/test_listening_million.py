"""Rooms keep the hour (room_hours) and every room has its own score (room_score).

Criteria are numbered as in docs/plans/listening-room-million.md.
"""
import datetime as dt
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zoneinfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import numpy as np  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

import atmosphere_catalogue  # noqa: E402
import room_hours  # noqa: E402
import room_score  # noqa: E402


def seam_ratio(x, order=32, span=4000, probe=32):
    """How unexpected the loop's wrap is: a linear predictor fitted on the last `span` samples predicts the
    first `probe` samples across the wrap; the worst residual there over the 99th percentile of its residuals
    inside the signal. A seamless loop stays near 1; a phase jump in any steady partial (a click) does not."""
    worst = 0.0
    for channel in range(x.shape[1]):
        y = np.concatenate([x[-span - order:, channel], x[:probe, channel]]).astype(float)
        rows = np.lib.stride_tricks.sliding_window_view(y[:-1], order)
        target = y[order:]
        coef, *_ = np.linalg.lstsq(rows[:span], target[:span], rcond=None)
        residual = np.abs(rows @ coef - target)
        worst = max(worst, residual[span:].max() / np.percentile(residual[:span], 99))
    return worst


def minutes(text):
    hours, mins = text.split(':')
    return int(hours) * 60 + int(mins)


def scene(size=(320, 180)):
    """A fixed test painting: a mid-grey room with a lighter window and a warm lamp."""
    image = Image.new('RGB', size, (96, 92, 88))
    draw = ImageDraw.Draw(image)
    draw.rectangle([150, 20, 220, 100], fill=(150, 160, 180))
    draw.ellipse([40, 90, 80, 130], fill=(230, 190, 120))
    return image


def luminance(image):
    pixels = np.asarray(image, dtype=float) / 255
    return float((pixels @ [0.2126, 0.7152, 0.0722]).mean())


class SunTests(unittest.TestCase):
    """1. The sun, locally."""

    def times(self, zone, day):
        where = room_hours.zone_coordinates(zone)
        self.assertIsNotNone(where, zone)
        rise, set_ = room_hours.sun_times(*where, day, zoneinfo.ZoneInfo(zone))
        return rise.strftime('%H:%M'), set_.strftime('%H:%M')

    def test_published_sunrise_and_sunset_within_ten_minutes(self):
        # Published almanac values (timeanddate.com / national almanacs), local clock time.
        cases = [('America/New_York', dt.date(2026, 6, 21), '05:25', '20:31'),
                 ('Australia/Sydney', dt.date(2026, 12, 4), '05:37', '19:53'),
                 ('Europe/Helsinki', dt.date(2026, 6, 21), '03:54', '22:50'),
                 ('Europe/London', dt.date(2026, 12, 21), '08:04', '15:54')]
        for zone, day, rise, set_ in cases:
            got = self.times(zone, day)
            self.assertLessEqual(abs(minutes(got[0]) - minutes(rise)), 10, (zone, got))
            self.assertLessEqual(abs(minutes(got[1]) - minutes(set_)), 10, (zone, got))

    def test_polar_day_and_night_have_no_sunrise_and_no_error(self):
        where = room_hours.zone_coordinates('Arctic/Longyearbyen')
        tz = zoneinfo.ZoneInfo('Arctic/Longyearbyen')
        for day, phase in ((dt.date(2026, 12, 21), 'night'), (dt.date(2026, 6, 21), 'day')):
            self.assertEqual(room_hours.sun_times(*where, day, tz), (None, None))
            noon = dt.datetime(day.year, day.month, day.day, 12, tzinfo=tz)
            value = room_hours.state(noon, 'Arctic/Longyearbyen')
            self.assertEqual(value['phase'], phase)
            self.assertIn('the sun stays', room_hours.words(value, noon))

    def test_no_usable_timezone_falls_back_to_the_clock(self):
        tz = dt.timezone(dt.timedelta(hours=2))
        late = room_hours.state(dt.datetime(2026, 12, 4, 23, 30, tzinfo=tz), 'Nowhere/Unknown')
        noon = room_hours.state(dt.datetime(2026, 12, 4, 12, 0, tzinfo=tz), '')
        self.assertEqual((late['source'], late['phase']), ('clock', 'night'))
        self.assertEqual((noon['source'], noon['phase']), ('clock', 'day'))
        self.assertIsNone(late['sun_elevation'])

    def test_coordinates_parse_both_iso_6709_precisions(self):
        lat, lon = room_hours.parse_coordinates('+404251-0740023')
        self.assertAlmostEqual(lat, 40.714, places=2)
        self.assertAlmostEqual(lon, -74.006, places=2)
        lat, lon = room_hours.parse_coordinates('-3352+15113')
        self.assertAlmostEqual(lat, -33.867, places=2)

    def test_zone_name_reads_tz_or_localtime_and_never_the_network(self):
        with patch.dict(os.environ, {'TZ': 'Europe/Helsinki'}):
            self.assertEqual(room_hours.zone_name(), 'Europe/Helsinki')
        with patch.dict(os.environ, {'TZ': ':America/New_York'}):
            self.assertEqual(room_hours.zone_name(), 'America/New_York')

    def test_tz_is_used_as_given_so_utc_and_posix_rules_name_no_place(self):
        # The clock follows TZ; the place must too, never /etc/localtime behind TZ's back.
        afternoon = dt.datetime(2026, 12, 4, 13, 0, tzinfo=dt.timezone.utc)
        for value in ('UTC', '', 'CET', 'EST5EDT', 'EST+5', '<+03>-3'):
            with patch.dict(os.environ, {'TZ': value}):
                zone = room_hours.zone_name()
                self.assertEqual(zone, value or None, value)
                state = room_hours.state(afternoon)
                self.assertEqual((state['source'], state['place']), ('clock', ''), value)
                self.assertNotIn(' in ', room_hours.words(state, afternoon), value)

    def test_probes_can_pin_the_hour(self):
        with patch.dict(os.environ, {'LISTENING_HOURS_AT': '2026-06-21T13:00:00+03:00 Europe/Helsinki'}):
            state = room_hours.state()
            self.assertEqual((state['phase'], state['season'], state['place']), ('day', 'summer', 'Helsinki'))
            self.assertIsNone(room_hours.weather(state['season'], state['phase']))     # nothing drawn: day, no weather
            self.assertTrue(room_hours.words(state).startswith('Afternoon in Helsinki'))
        for bad in ('', 'yesterday', '2026-06-21T13:00:00'):
            with patch.dict(os.environ, {'LISTENING_HOURS_AT': bad}):
                self.assertEqual(room_hours.pinned(), (None, None), bad)

    def test_utc_and_etc_zones_have_no_place(self):
        for zone in ('UTC', 'Etc/GMT+3', 'Etc/UTC', 'GMT'):
            self.assertEqual(room_hours.place_name(zone), '', zone)
        self.assertEqual(room_hours.place_name('America/New_York'), 'New York')

    def test_a_missing_zone_table_lets_the_clock_decide(self):
        room_hours.zone_coordinates.cache_clear()
        try:
            with tempfile.TemporaryDirectory() as empty, patch.object(room_hours, '_tab_dirs', return_value=[Path(empty)]):
                state = room_hours.state(dt.datetime(2026, 12, 4, 23, 0, tzinfo=zoneinfo.ZoneInfo('Europe/Helsinki')),
                                         'Europe/Helsinki')
                self.assertEqual((state['source'], state['phase'], state['place']), ('clock', 'night', ''))
        finally:
            room_hours.zone_coordinates.cache_clear()

    def test_sunrise_on_a_dst_day_uses_the_zone_not_a_fixed_offset(self):
        # Helsinki moves to summer time at 03:00 on 2027-03-28; at 01:30 the offset is still +02:00.
        helsinki = zoneinfo.ZoneInfo('Europe/Helsinki')
        early = dt.datetime(2027, 3, 28, 1, 30, tzinfo=helsinki).astimezone()     # a fixed-offset clock
        state = room_hours.state(early.astimezone(dt.timezone(dt.timedelta(hours=2))), 'Europe/Helsinki')
        rise, set_ = room_hours.sun_times(*room_hours.zone_coordinates('Europe/Helsinki'), dt.date(2027, 3, 28), helsinki)
        self.assertEqual(state['sunrise'], rise.strftime('%H:%M'))
        self.assertEqual(state['sunset'], set_.strftime('%H:%M'))
        self.assertTrue(state['sunrise'].startswith('07:'), state['sunrise'])     # published: 07:04 EEST


class PhaseTests(unittest.TestCase):
    """2. Phases and seasons."""

    def test_a_helsinki_december_day_runs_night_golden_dusk_night(self):
        tz = zoneinfo.ZoneInfo('Europe/Helsinki')
        seen = [room_hours.state(dt.datetime(2026, 12, 4, hour, tzinfo=tz), 'Europe/Helsinki')['phase']
                for hour in (3, 10, 14, 16, 20)]
        self.assertEqual(seen, ['night', 'golden-morning', 'golden-evening', 'dusk', 'night'])

    def test_phase_boundaries(self):
        self.assertEqual(room_hours.phase_for(-10, True), 'night')
        self.assertEqual(room_hours.phase_for(-3, True), 'dawn')
        self.assertEqual(room_hours.phase_for(-3, False), 'dusk')
        self.assertEqual(room_hours.phase_for(4, True), 'golden-morning')
        self.assertEqual(room_hours.phase_for(4, False), 'golden-evening')
        self.assertEqual(room_hours.phase_for(30, False), 'day')

    def test_seasons_swap_in_the_southern_hemisphere(self):
        self.assertEqual(room_hours.season_for(dt.date(2026, 12, 4)), 'winter')
        self.assertEqual(room_hours.season_for(dt.date(2026, 12, 4), southern=True), 'summer')
        self.assertEqual(room_hours.season_for(dt.date(2026, 4, 1)), 'spring')
        self.assertEqual(room_hours.season_for(dt.date(2026, 4, 1), southern=True), 'autumn')
        sydney = room_hours.state(dt.datetime(2026, 12, 4, 21, tzinfo=zoneinfo.ZoneInfo('Australia/Sydney')),
                                  'Australia/Sydney')
        self.assertEqual(sydney['season'], 'summer')
        self.assertEqual(room_hours.weather(sydney['season'], sydney['phase']), 'fireflies')

    def test_words_name_the_hour_place_sun_and_season(self):
        tz = zoneinfo.ZoneInfo('Europe/Helsinki')
        evening = dt.datetime(2026, 12, 4, 17, 30, tzinfo=tz)
        text = room_hours.words(room_hours.state(evening, 'Europe/Helsinki'), evening)
        self.assertTrue(text.startswith('Evening in Helsinki · sunset 15:'), text)
        self.assertTrue(text.endswith('· winter'), text)
        early = dt.datetime(2026, 12, 4, 6, 0, tzinfo=tz)
        self.assertTrue(room_hours.words(room_hours.state(early, 'Europe/Helsinki'), early)
                        .startswith('Morning in Helsinki · sunrise 09:'))


class GradeTests(unittest.TestCase):
    """3. Visible grade, bounded."""

    def test_no_layer_exceeds_the_alpha_bound(self):
        for phase in room_hours.PHASES:
            look = room_hours.grade(phase)
            alphas = [look['tint'][3] if look['tint'] else 0, look['top'][0][3] if look['top'] else 0, look['vignette']]
            self.assertLessEqual(max(alphas), room_hours.MAX_ALPHA, phase)

    def test_night_deepens_day_leaves_alone_golden_warms(self):
        image = scene()
        base = luminance(image)
        night = luminance(room_hours.compose(image, 'night'))
        day = luminance(room_hours.compose(image, 'day'))
        self.assertTrue(0.10 <= (base - night) / base <= 0.35, (base, night))
        self.assertLess(abs(day - base) / base, 0.03)

        def warmth(picture):
            pixels = np.asarray(picture, dtype=float)
            return pixels[..., 0].mean() - pixels[..., 2].mean()
        for phase in ('golden-morning', 'golden-evening'):
            self.assertGreater(warmth(room_hours.compose(image, phase)), warmth(image) + 4, phase)


class WeatherTests(unittest.TestCase):
    """4. Weather in the right places."""

    def test_regions_come_from_the_paintings_own_skies(self):
        lounge = room_hours.sky_regions('room-after-hours')
        self.assertEqual(lounge, [(0.23, 0.02, 0.76, 0.34)])              # its tuned cloud sky
        self.assertEqual(room_hours.sky_regions('room-velvet-circuit'), [])   # a windowless lounge
        self.assertEqual(room_hours.sky_regions('room-northern-quiet'), list(room_hours.OUTDOOR['northern-quiet']))
        self.assertTrue(room_hours.sky_regions('scene-long-chant-ritual'))

    def test_outdoor_sky_overrides_tuning_smoke(self):
        # Finnish discoveries tunes chimney smoke; its weather belongs in the open sky, not above the chimney.
        import visual_scenes
        effects = visual_scenes.SCENES['room-finnish-discoveries']['effects']
        self.assertIn('smoke', [effect['kind'] for effect in effects])
        self.assertEqual(room_hours.sky_regions('room-finnish-discoveries'),
                         list(room_hours.OUTDOOR['finnish-discoveries']))

    def test_no_weather_where_the_scene_already_shows_rain(self):
        for room in ('room-midnight-library', 'room-night-drive'):
            import visual_scenes
            self.assertIn('rain', [effect['kind'] for effect in visual_scenes.SCENES[room]['effects']])
            self.assertEqual(room_hours.sky_regions(room), [], room)
        rainy = [{'kind': 'rain', 'rect': (0.1, 0.1, 0.4, 0.5)}, {'kind': 'cloud', 'rect': (0.5, 0.0, 0.9, 0.3)}]
        self.assertEqual(room_hours.sky_regions('room-somewhere', rainy), [(0.5, 0.0, 0.9, 0.3)])
        self.assertEqual(room_hours.sky_regions('scene-somebody-elses'), [])
        self.assertEqual(room_hours.sky_regions(None), [])

    def test_particles_never_leave_their_regions(self):
        image = scene()
        regions = [(0.45, 0.1, 0.7, 0.55), (0.0, 0.0, 0.2, 0.2)]
        w, h = image.size
        mask = np.zeros((h, w), bool)
        for x0, y0, x1, y1 in regions:
            mask[int(y0 * h):math.ceil(y1 * h), int(x0 * w):math.ceil(x1 * w)] = True
        for season in ('winter', 'autumn', 'spring', 'summer'):
            phase = 'night' if season == 'summer' else 'day'
            plain = np.asarray(room_hours.compose(image, phase), dtype=int)
            for t in (0.0, 3.7, 41.2):
                weathered = np.asarray(room_hours.compose(image, phase, season, t=t, regions=regions), dtype=int)
                changed = np.abs(weathered - plain).sum(axis=2) > 0
                self.assertFalse((changed & ~mask).any(), (season, t))
                if season == 'winter':
                    self.assertTrue(changed.any())

    def test_the_window_draw_path_never_leaves_its_regions(self):
        """Zero tolerance on the real HoursLayer._weather: every rectangle it draws lies in its region's
        place in the widget, for a cropped (cover-fit) painting, every weather kind and many instants."""
        from types import SimpleNamespace
        import next_hours

        class Recorder:
            def __init__(self):
                self.rects = []
            def push_rounded_clip(self, rounded):
                self.rects.append(('clip', rounded.bounds))
            def append_color(self, _color, rect):
                self.rects.append(('fill', rect))
            def pop(self):
                pass

        regions = [(0.45, 0.1, 0.7, 0.55), (0.0, 0.0, 0.2, 0.2), (0.9, 0.85, 1.0, 1.0)]
        paintable = SimpleNamespace(get_intrinsic_aspect_ratio=lambda: 16 / 9)
        for kind in room_hours.PARTICLE_STYLE:
            for width, height in ((1200, 800), (700, 900)):
                ox, oy, dw, dh = room_hours.cover_rect(16 / 9, 1, width, height, (.5, .42))
                boxes = [(ox + x0 * dw, oy + y0 * dh, ox + x1 * dw, oy + y1 * dh) for x0, y0, x1, y1 in regions]
                for t in np.linspace(0, 90, 23):
                    layer = SimpleNamespace(scene=SimpleNamespace(picture=SimpleNamespace(paintable=paintable, focal=(.5, .42))),
                                            kind=kind, regions=regions, seeds=room_hours.particle_seeds(kind, regions),
                                            started=time.monotonic() - t, frames=0)
                    recorder = Recorder()
                    next_hours.HoursLayer._weather(layer, recorder, width, height)
                    for _what, rect in recorder.rects:
                        x0, y0 = rect.get_x(), rect.get_y()
                        x1, y1 = x0 + rect.get_width(), y0 + rect.get_height()
                        # 1e-3 px: Graphene stores float32; no pixel can spill.
                        self.assertTrue(any(a - 1e-3 <= x0 and x1 <= c + 1e-3 and b - 1e-3 <= y0 and y1 <= d + 1e-3
                                            for a, b, c, d in boxes), (kind, width, t, (x0, y0, x1, y1)))
                    self.assertEqual(layer.frames, 1)

    def test_particle_counts_are_bounded_and_fireflies_glow_slowly(self):
        huge = [(0, 0, 1, 1)] * 6
        for kind in room_hours.PARTICLE_STYLE:
            seeds = room_hours.particle_seeds(kind, huge)
            self.assertLessEqual(len(seeds), room_hours.MAX_PARTICLES, kind)
            for x, y, _size, alpha, region in room_hours.particles(kind, huge, 12.3, seeds):
                x0, y0, x1, y1 = huge[region]
                self.assertTrue(x0 <= x <= x1 and y0 <= y <= y1)
                self.assertTrue(0 <= alpha <= 1)
        seeds = room_hours.particle_seeds('fireflies', [(0, 0, 1, 1)])
        self.assertTrue(all(p['rate'] <= 1.0 for p in seeds))
        # Rises per second of any firefly's glow, sampled at 50 Hz over 20 s: never above 1 (WCAG allows 3).
        times = np.arange(0, 20, .02)
        traces = np.array([[p[3] for p in room_hours.particles('fireflies', [(0, 0, 1, 1)], t, seeds)] for t in times])
        for trace in traces.T:
            rises = np.sum((trace[1:] > trace[:-1]) & (np.diff(np.sign(np.diff(trace)), prepend=0) > 0))
            self.assertLessEqual(rises / 20, 1.0)

    def test_weather_by_season_and_hour(self):
        self.assertEqual(room_hours.weather('winter', 'day'), 'snow')
        self.assertEqual(room_hours.weather('autumn', 'night'), 'leaves')
        self.assertEqual(room_hours.weather('spring', 'day'), 'petals')
        self.assertIsNone(room_hours.weather('summer', 'day'))
        self.assertEqual(room_hours.weather('summer', 'dusk'), 'fireflies')

    def test_cover_rect_matches_the_scene_picture(self):
        # FocalPicture: a 16:9 painting in a 4:3 widget is cropped at the sides around the focal point.
        x, y, w, h = room_hours.cover_rect(16, 9, 800, 600)
        self.assertEqual(h, 600)
        self.assertAlmostEqual(w, 600 * 16 / 9)
        self.assertAlmostEqual(x, -(w - 800) * .5)
        self.assertEqual(y, 0)


class SettingTests(unittest.TestCase):
    """6. A switch; 8. Inspect."""

    def test_follow_hours_is_a_known_setting_and_defaults_on(self):
        import room_session
        from test_listening_session import FakeBackend
        with tempfile.TemporaryDirectory() as folder:
            controller = room_session.Controller(FakeBackend(), Path(folder))
            try:
                self.assertIs(controller.settings['follow_hours'], True)
                controller.apply_settings({'follow_hours': False})
                self.assertIs(controller.snapshot()['settings']['follow_hours'], False)
            finally:
                controller.close()

    def test_inspect_reports_the_hour(self):
        tz = zoneinfo.ZoneInfo('Europe/Helsinki')
        value = room_hours.inspect(dt.datetime(2026, 12, 4, 20, tzinfo=tz), 'Europe/Helsinki')
        for key in ('phase', 'season', 'sun_elevation', 'sunrise', 'sunset', 'place', 'source', 'weather', 'words'):
            self.assertIn(key, value)
        self.assertEqual((value['phase'], value['season'], value['source'], value['weather']),
                         ('night', 'winter', 'timezone', 'snow'))
        json.dumps(value)


class ScoreTests(unittest.TestCase):
    """9-11. Every room has its own score."""

    ROOMS = ('midnight-library', 'night-drive', 'northern-quiet', 'velvet-circuit', 'after-hours',
             'atomic-lounge', 'finnish-discoveries', 'wizard-valley', 'long-chant')

    def test_every_built_in_room_has_a_hand_chosen_profile(self):
        import room_catalogue
        self.assertEqual({recipe['id'] for recipe in room_catalogue.RECIPES}, set(self.ROOMS))
        self.assertEqual(set(room_score.PROFILES), set(self.ROOMS))
        keys = {room_score.describe(room)['key'] for room in self.ROOMS}
        self.assertGreaterEqual(len(keys), 8)
        other = room_score.profile('scene-winter-lake')
        self.assertEqual(other, room_score.profile('scene-winter-lake'))
        self.assertIn(other['mode'], room_score.MODES)

    def test_render_is_deterministic(self):
        first = room_score.render('northern-quiet', seconds=8, rate=16000)
        second = room_score.render('northern-quiet', seconds=8, rate=16000)
        self.assertEqual(first.shape, (8 * 16000, 2))
        self.assertTrue(np.array_equal(first, second))

    def test_scores_differ_in_key_and_timbre(self):
        def character(room):
            x = room_score.render(room, seconds=24, rate=16000).mean(axis=1)
            spectrum = np.abs(np.fft.rfft(x))
            freqs = np.fft.rfftfreq(x.size, 1 / 16000)
            centroid = (spectrum * freqs).sum() / spectrum.sum()
            chosen = (freqs > 60) & (freqs < 2000)
            classes = np.round(12 * np.log2(freqs[chosen] / 440) + 69).astype(int) % 12
            profile = np.zeros(12)
            np.add.at(profile, classes, spectrum[chosen] ** 2)
            return centroid, profile / profile.sum()
        library, chant, lounge = character('midnight-library'), character('long-chant'), character('atomic-lounge')
        for a, b in ((library, chant), (library, lounge), (chant, lounge)):
            self.assertGreater(np.abs(a[1] - b[1]).sum(), .2)                 # pitch classes differ
            self.assertGreater(abs(a[0] - b[0]) / max(a[0], b[0]), .03)        # and so does the brightness

    def test_a_full_score_is_listenable(self):
        x = room_score.render('wizard-valley')
        self.assertEqual(x.ndim, 2)
        self.assertEqual(x.shape[1], 2)
        self.assertGreaterEqual(x.shape[0] / room_score.RATE, 120)
        rms = 20 * np.log10(np.sqrt(np.mean(x.astype(float) ** 2)))
        peak = 20 * np.log10(np.abs(x).max())
        self.assertLessEqual(abs(rms - room_score.TARGET_DBFS), 3)
        self.assertLessEqual(peak, -3)
        self.assertLess(np.abs(x.mean(axis=0)).max(), 1e-3)
        # Level rises (6 dB within 100 ms windows) at most 3 a second, never a pumping or flashing level.
        window = room_score.RATE // 10
        level = 20 * np.log10(np.sqrt(np.mean(x[:x.shape[0] // window * window].reshape(-1, window, 2) ** 2, axis=(1, 2))) + 1e-9)
        rises = np.sum(np.diff(level) > 6)
        self.assertLessEqual(rises / (x.shape[0] / room_score.RATE), 3)

    def test_every_score_loops_without_a_click(self):
        # R1 of criterion 10's seam oracle (R0 compared one step with the 99.9th percentile of all steps and
        # missed a drone phase jump). The fitted predictor's residual across the wrap: the unrounded drone gave
        # 3.2-34 on eight of the nine full-length scores; seamless ones stay below 1.5. Full length, because a
        # partial's phase error at the wrap depends on the loop's length.
        for room in self.ROOMS:
            self.assertLess(seam_ratio(room_score.render(room)), 2.5, room)

    def test_the_seam_oracle_hears_a_click(self):
        x = room_score.render('velvet-circuit', seconds=30, rate=16000)
        t = np.arange(x.shape[0]) / 16000
        clicked = x + (0.02 * np.sin(2 * np.pi * 55.37 * t))[:, None]       # 55.37 Hz: not whole cycles in 30 s
        self.assertGreater(seam_ratio(clicked), 2.5)

    def test_ensure_renders_once_atomically_and_reuses_the_cache(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'XDG_CACHE_HOME': folder}):
            stale = room_score.cache_directory() / 'long-chant-v0.ogg'
            stale.parent.mkdir(parents=True)
            stale.write_bytes(b'old')
            import time
            started = time.monotonic()
            path = room_score.ensure('long-chant')
            took = time.monotonic() - started
            self.assertLess(took, 15)
            self.assertTrue(path.is_file() and path.stat().st_size > 100000)
            self.assertFalse(stale.exists())
            self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])    # no half-written file left
            stamp = path.stat().st_mtime_ns
            with patch('subprocess.run') as run:
                self.assertEqual(room_score.ensure('room-long-chant'), path)
                run.assert_not_called()
            self.assertEqual(path.stat().st_mtime_ns, stamp)
            for bad in ('../escape', '*', 'Upper', '', '-x', 'a/b'):
                with self.assertRaises(ValueError, msg=bad):
                    room_score.ensure(bad)

    def test_cleanup_touches_only_this_rooms_versions_and_old_orphans(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'XDG_CACHE_HOME': folder}):
            directory = room_score.cache_directory()
            directory.mkdir(parents=True)
            names = ['night-v0.ogg', 'night-v7.wav', 'night-drive-v0.ogg', 'night-v0.ogg.bak', 'nightly-v1.ogg',
                     '.night-v1abc.ogg', '.night-drive-v1xyz.ogg', '.other-v1new.ogg']
            for name in names:
                (directory / name).write_bytes(b'x')
            old = time.time() - 3600
            for name in ('.night-v1abc.ogg', '.night-drive-v1xyz.ogg'):
                os.utime(directory / name, (old, old))
            keep = room_score.path_for('night')
            room_score._tidy('night', keep)
            left = sorted(p.name for p in directory.iterdir())
            self.assertEqual(left, sorted(['night-drive-v0.ogg', 'night-v0.ogg.bak', 'nightly-v1.ogg', '.other-v1new.ogg']))

    def test_a_render_stops_promptly_when_cancelled(self):
        import threading
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'XDG_CACHE_HOME': folder}):
            cancel = threading.Event()
            threading.Timer(.3, cancel.set).start()
            started = time.monotonic()
            with self.assertRaisesRegex(ValueError, 'cancelled'):
                room_score.ensure('long-chant', cancel_event=cancel)
            self.assertLess(time.monotonic() - started, 1.5)
            self.assertFalse(room_score.path_for('long-chant').exists())

    def test_the_output_format_is_looked_up_once(self):
        room_score._extension.cache_clear()
        import soundfile
        with patch.object(soundfile, 'available_formats', wraps=soundfile.available_formats) as formats:
            for _ in range(5):
                room_score.path_for('night-drive')
            self.assertLessEqual(formats.call_count, 1)

    def test_scores_reach_the_catalogue_without_changing_the_offline_sounds(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'XDG_CACHE_HOME': folder}):
            self.assertEqual(len(atmosphere_catalogue.presets()), len(atmosphere_catalogue.SOUNDS))
            scores = atmosphere_catalogue.scores()
            self.assertEqual({item['id'] for item in scores}, {'score-' + room for room in self.ROOMS})
            self.assertTrue(all(item['kind'] == 'local' and item['license'] == 'CC0-1.0' for item in scores))
            self.assertFalse(any(Path(item['url']).exists() for item in scores))     # listing renders nothing
            self.assertEqual(atmosphere_catalogue.find('score-night-drive')['name'], 'Room score · Night drive')
            other = atmosphere_catalogue.find('score-local-winter-lake')       # an imported room's score
            self.assertEqual((other['name'], other['kind'], other['source_id']),
                             ('Room score · Winter lake', 'local', 'score-local-winter-lake'))
            self.assertTrue(other['url'].endswith('local-winter-lake-v%d.%s' % (room_score.VERSION, room_score._extension())))
            self.assertIsNone(atmosphere_catalogue.find('score-../x'))
            with patch.object(room_score, 'ensure', return_value=Path(folder) / 'x.ogg') as ensure:
                item = atmosphere_catalogue.source('score-night-drive')
                ensure.assert_called_once()     # the presentation follows the Headphones preference (speakers here)
                self.assertEqual((ensure.call_args.args[0], ensure.call_args.kwargs), ('night-drive', {'spatial': 'speakers'}))
                self.assertEqual(item['url'], str(Path(folder) / 'x.ogg'))


class ScoreSessionTests(unittest.TestCase):
    """12. Choosing a score uses the existing local paths; a room entry never renders on the request."""

    def test_room_entry_with_a_score_does_not_render_on_the_request_thread(self):
        import room_session
        from test_listening_session import FakeBackend
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'XDG_CACHE_HOME': folder}):
            controller = room_session.Controller(FakeBackend(), Path(folder) / 'controller')
            try:
                with patch.object(room_score, 'ensure', side_effect=AssertionError('rendered on the request')):
                    recipe = controller.recipe({'room_id': 'midnight-library',
                                                'music': {'kind': 'local', 'source_id': 'score-midnight-library'}})
                    source = controller._source(recipe)
                self.assertEqual(source['id'], 'score-midnight-library')
            finally:
                controller.close()

    def test_a_saved_score_ambience_is_found_again(self):
        import audio_layers
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                'XDG_CACHE_HOME': folder, 'XDG_STATE_HOME': folder, 'XDG_RUNTIME_DIR': folder}):
            audio_layers._save_source({'kind': 'local', 'source_id': 'score-after-hours'})
            found = audio_layers._source()
            self.assertEqual(found.get('name'), 'Room score · After hours')
            audio_layers._save_source({'kind': 'local', 'source_id': 'score-local-winter-lake', 'window_open': 40})
            found = audio_layers._source()
            self.assertEqual((found.get('kind'), found.get('name'), found.get('window_open')),
                             ('local', 'Room score · Winter lake', 40))


if __name__ == '__main__':
    unittest.main()
