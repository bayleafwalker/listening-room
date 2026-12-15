"""Room recipes compose existing sources and views; browsing has no effects.

Known and offered (outcome XMAS): `RECIPES` holds every built-in room all year ("known"); `rooms()` offers a recipe
with a `season` only on the local days of its window (room_hours.in_season), asking the clock at each call. While
offered, the seasonal rooms lead the built-in rooms, and a room on its `featured` days leads them all. `dated`
entries change what a seasonal room plays (and says) on some of its days; `timed` entries change its subtitle for
some hours of some days (`subtitle_at`). Saved rooms, scene import, lighting and scores read the known rooms, so
nothing made from a seasonal room is lost out of season.
"""
import logging
from pathlib import Path

import ambience
import player_core as hub
import room_hours

LOG = logging.getLogger(__name__)


RECIPES = (
    {'id': 'midnight-library', 'name': 'Midnight library',
     'subtitle': 'Piano by lamplight', 'source_id': 'dark-academia-piano',
     'view_ids': ('room-midnight-library', 'moonlit-lake'),
     'description': 'A book-lined study after midnight. Piano, amber lamplight and rain beyond the tall windows.',
     'tags': ['reading', 'dark academia', 'piano']},
    {'id': 'night-drive', 'name': 'Night drive',
     'subtitle': 'Radio for the road', 'source_id': 'truckersfm',
     'view_ids': ('room-night-drive', 'norway', 'northern-lake'),
     'description': 'A sheltered stop on a blue-hour motorway. TruckersFM, wet asphalt and distant road lights. Norway films are also in Views.',
     'tags': ['driving', 'presenters', 'landscapes']},
    {'id': 'northern-quiet', 'name': 'Northern quiet',
     'subtitle': 'Space to concentrate', 'source_id': 'somafm-drone-zone',
     'view_ids': ('room-northern-quiet', 'northern-lake'),
     'description': 'Slow ambient textures and a lake with moving mist. A steady background for a long stretch of work.',
     'tags': ['focus', 'ambient', 'quiet']},
    {'id': 'velvet-circuit', 'name': 'Velvet circuit',
     'subtitle': 'Swing with a pulse', 'source_id': 'lautfm-electro-swing',
     'view_ids': ('room-velvet-circuit', 'moonlit-lake'),
     'description': 'An intimate Art Deco listening lounge: brass, jade and burgundy. Electro swing brings the momentum.',
     'tags': ['electro swing', 'energy']},
    {'id': 'after-hours', 'name': 'After hours',
     'subtitle': 'Nightcore after dark', 'source_id': 'lautfm-nightcore',
     'view_ids': ('room-after-hours', 'moonlit-lake'),
     'description': 'A quiet rooftop above a violet city. Soft neon and rain outside; a brighter, faster nightcore soundtrack.',
     'tags': ['nightcore', 'energy', 'late']},
    {'id': 'atomic-lounge', 'name': 'Atomic lounge',
     'subtitle': 'A little retro escapism', 'source_id': 'somafm-secret-agent',
     'view_ids': ('room-atomic-lounge', 'moonlit-lake'),
     'description': 'A retrofuturist desert diner with a valve radio and a view of tomorrow. Cinematic lounge and a little retro-spy atmosphere.',
     'tags': ['atompunk', 'retro', 'lounge']},
    {'id': 'finnish-discoveries', 'name': 'Finnish discoveries',
     'subtitle': 'Follow a new sound', 'source_id': 'ylex',
     'view_ids': ('room-finnish-discoveries', 'northern-lake'),
     'description': 'A lakeside sauna at midsummer: birches, red timber and a quiet pier. YleX brings Finnish music and culture to the lakeside.',
     'tags': ['Finnish', 'discovery', 'YleX']},
    {'id': 'wizard-valley', 'name': 'Wizarding Valley',
     'subtitle': 'Fantasy radio', 'source_id': 'radio-rivendell',
     'view_ids': ('room-wizard-valley', 'wizard-artwork', 'moonlit-lake'),
     'description': 'Your original valley artwork, with a warm lantern in the sheltered study. Radio Rivendell supplies a fantasy soundtrack that can range from gentle to dramatic.',
     'tags': ['fantasy', 'wizarding', 'instrumental', 'reading']},
    {'id': 'long-chant', 'name': 'Long chant',
     'subtitle': 'Dramatic fantasy radio', 'source_id': 'radio-rivendell',
     'view_ids': ('scene-long-chant-ritual', 'moonlit-lake'),
     'description': 'A ritual circle of scholars under a stormy sky, arcs of light between the towers and glowing sigils in the dark. Radio Rivendell leans to its dramatic side.',
     'tags': ['fantasy', 'dramatic', 'instrumental']},
    # Seasonal rooms (outcome XMAS): known all year, offered in their season (docs/plans/listening-room-christmas-rooms.md).
    {'id': 'advent-window', 'name': 'Advent window',
     'subtitle': 'Firelight and lounge carols', 'source_id': 'somafm-christmas-lounge',
     'view_ids': ('room-advent-window', 'moonlit-lake'),
     'description': 'A window seat in a timber house on an Advent evening. Snow beyond the glass, a low fire and the '
                    'candles of the week on the sill. SomaFM Christmas Lounge keeps the carols soft and unhurried.',
     'tags': ['Christmas', 'Advent', 'fireside', 'lounge'],
     'bed': 'fireplace', 'season': {'from': 'advent', 'to': '01-06'}},
    {'id': 'jouluaatto', 'name': 'Jouluaatto',
     'subtitle': 'Christmas Eve in a Finnish farmhouse', 'source_id': 'yle-klassinen',
     'view_ids': ('room-jouluaatto', 'northern-lake'),
     'description': 'Christmas Eve from a farmhouse window: the sauna lit by the frozen lake, candles in the snow and '
                    'a sheaf of oats for the birds. Yle Klassinen keeps the house quiet until Christmas comes.',
     'tags': ['Christmas', 'Finnish', 'joulu', 'Christmas Eve', 'sauna', 'Yle'],
     'bed': 'fireplace', 'season': {'from': 'advent', 'to': '01-06'}, 'featured': {'from': '12-23', 'to': '12-26'},
     'dated': ({'from': '12-24', 'to': '12-26', 'source_id': 'yle-radio-suomi',
                'description': 'Christmas Eve from a farmhouse window: the sauna lit by the frozen lake, candles in the '
                               'snow and a sheaf of oats for the birds. Yle Radio Suomi carries the Christmas days.'},),
     # Christmas Eve's subtitle (XMAS criterion 37). The Declaration of Christmas Peace is read in Turku at noon; its
     # line shows only while Radio Suomi plays and only once Yle's schedule for the year confirms that Radio Suomi
     # carries it: `confirmed` names the years checked (2026 has not been checked, so the line stays off).
     'timed': ({'from': '12-24', 'to': '12-24', 'before': '12:00', 'subtitle': 'Joulurauha at noon'},
               {'from': '12-24', 'to': '12-24', 'after': '12:00', 'before': '12:30',
                'subtitle': 'Joulurauhan julistus · Turku', 'playing': 'yle-radio-suomi', 'confirmed': ()})},
    {'id': 'blue-hour-snow', 'name': 'Blue hour',
     'subtitle': 'A snowed-in lane at kaamos', 'source_id': '181fm-christmas-soundtracks',
     'view_ids': ('room-blue-hour-snow', 'northern-lake'),
     'description': 'A lane through a small wooden village in the short northern afternoon. Ice lanterns in the '
                    'snowbanks and windows lit early. Christmas Soundtracks from 181.FM brings orchestral carols and '
                    'winter scores.',
     'tags': ['Christmas', 'winter', 'blue hour', 'walk', 'orchestral', 'landscape'],
     'bed': 'forest-wind', 'season': {'from': '12-01', 'to': '02-29'},
     # After Epiphany it stays as a winter room (operator decision D2) with winter classical music.
     'dated': ({'from': '01-07', 'to': '02-29', 'source_id': 'yle-klassinen', 'tags': ['winter', 'blue hour', 'walk',
                                                                                        'classical', 'landscape'],
                'description': 'A lane through a small wooden village in the short northern afternoon. Ice lanterns '
                               'in the snowbanks and windows lit early. Yle Klassinen keeps the winter music slow.'},)},
)
# Recipe fields that say when, not what: they never reach a room item.
CALENDAR = ('season', 'featured', 'dated', 'timed')


def known(room_id):
    """A built-in recipe by id, in season or not (saved rooms, scene import, lighting and scores use these)."""
    return next((recipe for recipe in RECIPES if recipe.get('id') == room_id), None)


def _window(window, day, recipe=None, log=None):
    """Whether a calendar window holds on a local date; a malformed one never does (one line into `log`)."""
    try:
        return room_hours.in_season(window, day)
    except (ValueError, TypeError) as error:
        if log is not None:
            log.append('room %s is not offered: its season %r is malformed (%s)'
                       % ((recipe or {}).get('id'), window, error))
        return False


def offered_now(recipe, day=None, log=None):
    """Whether a recipe is offered on a local date (today by default). A malformed season is never offered; `log`
    (a list) collects one line for it."""
    return 'season' not in recipe or _window(recipe['season'], day, recipe, log)


def on_days(window, day):
    return _window(window, day)


def featured(recipe, day):
    return bool(recipe.get('featured')) and on_days(recipe['featured'], day)


def for_day(recipe, day):
    """The recipe as it is on a local date: its `dated` changes applied, its calendar fields dropped."""
    result = {key: value for key, value in recipe.items() if key not in CALENDAR}
    for change in recipe.get('dated') or ():
        if isinstance(change, dict) and on_days(change, day):
            result.update({key: value for key, value in change.items() if key not in ('from', 'to')})
            break
    return result


def _clock(text):
    hour, minute = text.split(':')
    return int(hour), int(minute)


def subtitle_at(recipe, moment, playing=None):
    """The recipe's subtitle at a local date and time: a `timed` entry's on its days from `after` (inclusive) until
    `before` (exclusive), else the recipe's own. An entry with `playing` holds only while that source plays
    (`playing` is the id of the source that plays now), and one with `confirmed` only in the years it lists. A
    malformed entry never holds."""
    for change in recipe.get('timed') or ():
        try:
            if (isinstance(change.get('subtitle'), str) and on_days(change, moment.date())
                    and _clock(change.get('after', '00:00')) <= (moment.hour, moment.minute) < _clock(change.get('before', '24:00'))
                    and ('playing' not in change or change['playing'] == playing)
                    and ('confirmed' not in change or moment.year in change['confirmed'])):
                return change['subtitle']
        except (AttributeError, ValueError, TypeError):
            continue
    return recipe.get('subtitle')


def playing_source(snapshot):
    """The id of the source whose music plays now in a session snapshot, or None."""
    try:
        if ((snapshot.get('layers') or {}).get('music') or {}).get('status') == 'Playing':
            return ((snapshot.get('active') or {}).get('music') or {}).get('source_id')
    except AttributeError:
        pass
    return None


def seasonal_offered(day=None):
    """The ids of the seasonal rooms offered on a local date, in recipe order."""
    day = day or room_hours.local_date()
    return tuple(recipe['id'] for recipe in RECIPES if 'season' in recipe and offered_now(recipe, day))


def seasonal_state(day=None, playing=None):
    """What the clock decides about the seasonal rooms offered now: each id, its source that day, whether it is
    featured, and its subtitle when the hour changes it (`playing` as in `subtitle_at`). Cheap (no sources, no
    views), so a poll notices every change of day or hour that changes Rooms (room_session's config generation).
    With a `day` only the date is told."""
    moment = None if day else room_hours.local_now()
    day = day or moment.date()
    state = []
    for recipe in RECIPES:
        if 'season' in recipe and offered_now(recipe, day):
            timed = subtitle_at(recipe, moment, playing) if moment and recipe.get('timed') else recipe.get('subtitle')
            state.append('%s=%s%s%s' % (recipe['id'], for_day(recipe, day).get('source_id'),
                                        '*' if featured(recipe, day) else '',
                                        '' if timed == recipe.get('subtitle') else '|' + timed))
    return tuple(state)


def returns_on(room_id, day=None):
    """The first day a known seasonal room is offered again after a local date, or None."""
    recipe = known(room_id)
    try:
        return room_hours.season_returns(recipe['season'], day) if recipe and 'season' in recipe else None
    except (ValueError, TypeError):
        return None


def out_of_season(room_id, day=None):
    """One plain line for a known seasonal room asked for out of its season, naming the day it returns; else None."""
    recipe = known(room_id)
    returns = returns_on(room_id, day) if recipe else None
    if not returns:
        return None
    month = ('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October',
             'November', 'December')[returns.month - 1]
    return '%s is here from %d %s' % (recipe['name'], returns.day, month)


def _offered_recipes(day):
    """Offered recipes in browsing order: a room on its featured days, the other seasonal rooms in season, then
    the year-round rooms in their own order. Malformed seasons are logged in one line per call."""
    problems = []
    offered = [recipe for recipe in RECIPES if offered_now(recipe, day, problems)]
    if problems:
        LOG.warning('listening-room: %s', '; '.join(problems))
    first = [r for r in offered if 'season' in r and featured(r, day)]
    seasonal = [r for r in offered if 'season' in r and r not in first]
    return first + seasonal + [r for r in offered if 'season' not in r]


def _poster(view):
    if view:
        poster = view.get('poster_path')
        if poster and Path(poster).is_file():
            return str(poster)
        path = Path(view.get('url', ''))
        if path.suffix.lower() in ('.png', '.jpg', '.jpeg', '.webp') and path.is_file():
            return str(path)
        if path.is_absolute() and path.with_suffix('.png').is_file():
            return str(path.with_suffix('.png'))
    fallback = ambience.ASSETS / 'northern-lake.png'
    return str(fallback) if fallback.is_file() else None


def _room_item(recipe, view_ids, sources, views, last):
    source = sources.get(recipe['source_id'])
    view = next((views[key] for key in view_ids
                 if key in views and views[key].get('available', True)), None)
    item = {key: value for key, value in recipe.items() if key != 'view_ids'}     # rooms() passes for_day's
    item.update(source_name=source['name'] if source else 'Source unavailable',
                source_kind=source.get('kind') if source else None,
                view_id=view['id'] if view else None,
                view_name=view['name'] if view else 'View unavailable',
                still_available=bool(view and view.get('still_url') and Path(view['still_url']).is_file()),
                motion=view.get('motion', '') if view else '',
                audio_tone=view.get('audio_tone', '') if view else '',
                accent=view.get('accent', '') if view else '',
                view_imported=bool(view and view.get('imported')),
                release_description=view.get('release_description') if view and view.get('imported') else None,
                poster_path=_poster(view), available=source is not None,
                last_entered=last == recipe['id'])
    return item


def _scene_rooms():
    """Room choices and extra local rooms from imported scenes; never breaks the catalogue."""
    try:
        import scene_import
        return scene_import.room_overrides(), scene_import.local_rooms()
    except Exception:
        return {}, []


def rooms(playing=None):
    """The rooms offered now. `playing` is the id of the source that plays now (`playing_source`), for the
    subtitles that depend on it."""
    sources = {item['id']: item for item in hub.sources()}
    views = {item['id']: item for item in ambience.presets()}
    last = hub.state().get('last_room')
    overrides, extra = _scene_rooms()
    moment = room_hours.local_now()
    day = moment.date()
    result = []
    for recipe in _offered_recipes(day):
        timed = recipe.get('timed')
        recipe = for_day(recipe, day)
        if timed:
            recipe['subtitle'] = subtitle_at(dict(recipe, timed=timed), moment, playing)
        view_ids = recipe['view_ids']
        if overrides.get(recipe['id']):
            view_ids = (overrides[recipe['id']],) + tuple(view_ids)
        result.append(_room_item(recipe, view_ids, sources, views, last))
    for recipe in extra:
        result.append(_room_item(recipe, recipe.get('view_ids', ()), sources, views, last))
    return result
