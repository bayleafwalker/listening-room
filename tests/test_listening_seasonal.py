"""Implementation tests for the seasonal rooms (XMAS review repairs): what an open window notices from day to day,
the Advent candles across a Sunday, the candle patches during a loop's preroll, the phone service's templates,
malformed seasons in one log line and the room's sound bed."""
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(os.environ.get('LISTENING_HUB_SOURCE', Path(__file__).resolve().parents[1] / 'src/listening_hub.py')).parent))
import room_catalogue

HELSINKI = '%sT18:00:00+02:00 Europe/Helsinki'


def at(day):
    return mock.patch.dict(os.environ, {'LISTENING_HOURS_AT': HELSINKI % day})


class WindowNoticesTheDay(unittest.TestCase):
    """Review should-fix 1: the config generation changes whenever the date changes Rooms (criteria 34 and 36)."""

    def generation(self, day):
        import room_session
        with at(day), tempfile.TemporaryDirectory() as folder, \
                mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': folder}), \
                mock.patch.object(room_session.hub, 'STATE', Path(folder)):
            return room_session._config_generation()

    def test_featured_and_dated_days_change_the_generation(self):
        days = ('2026-12-22', '2026-12-23', '2026-12-24', '2026-12-26', '2026-12-27')
        generations = [self.generation(day) for day in days]
        for (before, after), (one, two) in zip(zip(days, days[1:]), zip(generations, generations[1:])):
            if (before, after) == ('2026-12-24', '2026-12-26'):
                self.assertEqual(one, two, 'nothing changes between the Christmas days')
            else:
                self.assertNotEqual(one, two, '%s -> %s changes Rooms' % (before, after))

    def test_a_quiet_day_keeps_the_generation(self):
        self.assertEqual(self.generation('2026-12-10'), self.generation('2026-12-11'))


class CandlesAcrossSunday(unittest.TestCase):
    """Review should-fix 2: the scene recounts the candles itself, so a new week shows without Now redrawing."""

    def scene(self):
        import next_widgets
        scene = next_widgets.Scene.__new__(next_widgets.Scene)
        scene.picture = types.SimpleNamespace(patches=[], calls=[])
        scene.picture.set_patches = lambda patches: (scene.picture.calls.append(len(patches)),
                                                     setattr(scene.picture, 'patches', list(patches)))
        scene.closed = False
        scene._living_assets = {'still': '/assets/room-advent-window-still.jpg'}
        return scene

    def test_sunday_midnight_lights_the_next_candle(self):
        import next_widgets
        scene = self.scene()
        with at('2026-12-12'):          # Saturday of the second week: two lit, two patches
            self.assertTrue(next_widgets.Scene._recount_candles(scene))
        with at('2026-12-13'):          # the third Sunday: one patch left
            self.assertTrue(next_widgets.Scene._recount_candles(scene))
        self.assertEqual(scene.picture.calls, [2, 1])
        with at('2026-12-13'):
            next_widgets.Scene._recount_candles(scene)
        self.assertEqual(scene.picture.calls, [2, 1], 'no redraw while the count stands')

    def test_the_watch_ends_with_the_scene(self):
        import next_widgets
        scene = self.scene()
        scene.closed = True
        self.assertFalse(next_widgets.Scene._recount_candles(scene))
        scene = self.scene()
        scene._living_assets = {'still': '/assets/room-night-drive-still.jpg'}
        self.assertFalse(next_widgets.Scene._recount_candles(scene))


class PatchesDuringPreroll(unittest.TestCase):
    """Review minor 3: before a loop's first frame the patches still cover the candles, fitted by the still."""

    def test_the_still_sizes_the_patches(self):
        import next_widgets
        sized = lambda ratio: types.SimpleNamespace(get_intrinsic_aspect_ratio=lambda: ratio)
        drawn = []
        picture = types.SimpleNamespace(paintable=sized(0), fallback=sized(16 / 9), focal=(.5, .5),
                                        patches=[('texture', (.4, .4, .5, .5))])
        snapshot = types.SimpleNamespace(append_texture=lambda texture, rect: drawn.append(
            (texture, round(rect.get_width()), round(rect.get_height()))))
        next_widgets.ScenePicture._draw_patches(picture, snapshot, 1600, 900)
        self.assertEqual(drawn, [('texture', 160, 90)])


class PhoneServiceTemplates(unittest.TestCase):
    """Review minor 4: the service offers and creates a seasonal room only in its season."""

    def context(self):
        store = types.SimpleNamespace(rooms=lambda: [], describe_room=lambda room: room,
                                      create_room=mock.Mock(return_value={'id': 'svc-room-1'}))
        return types.SimpleNamespace(store=store)

    def test_june_lists_and_creates_none_of_them(self):
        import mcp_service
        context = self.context()
        with at('2026-06-21'):
            listed = [room['room_id'] for room in mcp_service.list_rooms(context, {})['built_in']]
            with self.assertRaisesRegex(mcp_service.ToolError, 'Advent window is here from 29 November'):
                mcp_service.create_room(context, {'name': 'Mine', 'room_id': 'advent-window'})
        self.assertNotIn('advent-window', listed)
        self.assertIn('night-drive', listed)
        context.store.create_room.assert_not_called()

    def test_in_season_they_are_there(self):
        import mcp_service
        context = self.context()
        with at('2026-12-20'):
            listed = [room['room_id'] for room in mcp_service.list_rooms(context, {})['built_in']]
            mcp_service.create_room(context, {'name': 'Mine', 'room_id': 'advent-window'})
        self.assertIn('advent-window', listed)
        context.store.create_room.assert_called_once()


class ChristmasEveSubtitle(unittest.TestCase):
    """XMAS criterion 37: on 24 December "Joulurauha at noon" before 12:00; the Declaration line only from 12:00 to
    12:30, only while Radio Suomi plays and only when Yle's schedule for the year confirms the channel; the default
    subtitle otherwise and on every other day."""
    DEFAULT = 'Christmas Eve in a Finnish farmhouse'
    DECLARATION = 'Joulurauhan julistus · Turku'

    def subtitle(self, moment, playing=None, confirmed=None):
        recipe = room_catalogue.known('jouluaatto')
        if confirmed is not None:
            recipe = dict(recipe, timed=tuple(dict(change, confirmed=confirmed) if 'confirmed' in change else change
                                              for change in recipe['timed']))
        with mock.patch.dict(os.environ, {'LISTENING_HOURS_AT': moment + '+02:00 Europe/Helsinki'}):
            return room_catalogue.subtitle_at(recipe, room_catalogue.room_hours.local_now(), playing)

    def test_before_noon_on_christmas_eve(self):
        for moment in ('2026-12-24T00:00:00', '2026-12-24T09:30:00', '2026-12-24T11:59:59'):
            self.assertEqual(self.subtitle(moment), 'Joulurauha at noon', moment)
            self.assertEqual(self.subtitle(moment, 'yle-radio-suomi', (2026,)), 'Joulurauha at noon', moment)

    def test_the_default_otherwise_and_on_every_other_day(self):
        for moment in ('2026-12-24T12:00:00', '2026-12-24T12:15:00', '2026-12-24T12:30:00', '2026-12-24T18:00:00',
                       '2026-12-23T09:00:00', '2026-12-25T09:00:00', '2026-12-25T12:10:00', '2027-01-06T09:00:00'):
            self.assertEqual(self.subtitle(moment), self.DEFAULT, moment)

    def test_the_declaration_line_needs_the_half_hour_radio_suomi_and_the_confirmed_schedule(self):
        for moment in ('2026-12-24T12:00:00', '2026-12-24T12:29:59'):
            self.assertEqual(self.subtitle(moment, 'yle-radio-suomi', (2026,)), self.DECLARATION, moment)
            self.assertEqual(self.subtitle(moment, 'yle-klassinen', (2026,)), self.DEFAULT, 'another source plays')
            self.assertEqual(self.subtitle(moment, None, (2026,)), self.DEFAULT, 'nothing plays')
            self.assertEqual(self.subtitle(moment, 'yle-radio-suomi', (2027,)), self.DEFAULT, 'another year confirmed')
        for moment in ('2026-12-24T12:30:00', '2026-12-25T12:10:00'):
            self.assertEqual(self.subtitle(moment, 'yle-radio-suomi', (2026,)), self.DEFAULT, moment)

    def test_the_2026_schedule_is_not_confirmed_so_the_line_stays_off(self):
        self.assertEqual(self.subtitle('2026-12-24T12:10:00', 'yle-radio-suomi'), self.DEFAULT)

    def test_rooms_and_the_generation_follow_the_clock(self):
        import room_session

        def seen(moment):
            with mock.patch.dict(os.environ, {'LISTENING_HOURS_AT': moment + '+02:00 Europe/Helsinki'}), \
                    tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {'XDG_CONFIG_HOME': folder}), \
                    mock.patch.object(room_session.hub, 'STATE', Path(folder)):
                room = next(r for r in room_catalogue.rooms() if r['id'] == 'jouluaatto')
                return room['subtitle'], room_session._config_generation()
        morning, noon, christmas = seen('2026-12-24T11:59:00'), seen('2026-12-24T12:00:00'), seen('2026-12-25T09:00:00')
        self.assertEqual((morning[0], noon[0], christmas[0]), ('Joulurauha at noon', self.DEFAULT, self.DEFAULT))
        self.assertNotEqual(morning[1], noon[1], 'an open window reloads Rooms at noon')
        self.assertEqual(noon[1], christmas[1])
        self.assertNotIn('timed', next(r for r in room_catalogue.rooms() if r['id'] == 'jouluaatto'))

    def test_what_plays_is_read_from_a_snapshot(self):
        playing = {'active': {'music': {'source_id': 'yle-radio-suomi'}}, 'layers': {'music': {'status': 'Playing'}}}
        self.assertEqual(room_catalogue.playing_source(playing), 'yle-radio-suomi')
        self.assertIsNone(room_catalogue.playing_source(dict(playing, layers={'music': {'status': 'Paused'}})))
        self.assertIsNone(room_catalogue.playing_source({}))


class MalformedSeasons(unittest.TestCase):
    """Review minor 5: criterion 5's one line per call, however many rooms are malformed."""

    def test_one_line_names_them_all(self):
        broken = [dict(room_catalogue.RECIPES[0], id='broken-a', season={'from': '13-01', 'to': '01-01'}),
                  dict(room_catalogue.RECIPES[0], id='broken-b', season='December')]
        with mock.patch.object(room_catalogue, 'RECIPES', room_catalogue.RECIPES + tuple(broken)), \
                self.assertLogs(room_catalogue.LOG, 'WARNING') as logs:
            offered = room_catalogue._offered_recipes(room_catalogue.room_hours.local_date())
        self.assertEqual(len(logs.records), 1)
        self.assertIn('broken-a', logs.output[0])
        self.assertIn('broken-b', logs.output[0])
        self.assertFalse({'broken-a', 'broken-b'} & {r['id'] for r in offered})


class SoundBed(unittest.TestCase):
    """Review minor 6: a room's suggested bed is its `bed`, never a string under the session's `atmosphere`."""

    def test_the_bed_reaches_the_session_recipe_only(self):
        import room_session
        self.assertFalse([r['id'] for r in room_catalogue.RECIPES if 'atmosphere' in r])
        with at('2026-12-20'):
            item = room_catalogue.for_day(room_catalogue.known('advent-window'), room_catalogue.room_hours.local_date())
        self.assertNotIn('atmosphere', item)
        self.assertEqual(room_session._suggested_atmosphere(item['bed'])['source_id'], 'fireplace')


if __name__ == '__main__':
    unittest.main()
