"""What a screen reader and a deaf or hard-of-hearing listener get from a room (O16A).

Scene descriptions: each built-in room has a written description of its painting. A scene imported from a WorldWindow
release uses the release's own optional `description`; without one it gets short fallback text that names the room.
Captions: whether the presenter's words show on Now. The listener's own choice (`captions` setting: True, False or None)
wins; until it is made, captions follow the system's screen reader (GSettings, read live).
"""
import logging
import re
import threading
import unicodedata

LOG = logging.getLogger(__name__)

AUTHORED = {
    'midnight-library': (
        'A study in a dark old library on a rainy night. Tall shelves of leather-bound books rise behind a green '
        'armchair with a plaid blanket, a fire burns low in a stone fireplace, and a brass desk lamp glows amber over '
        'an open book. Rain streaks the arched windows, where a castle shows dimly in the dark.'),
    'night-drive': (
        'A covered rest stop at blue hour, seen from a wet stone terrace with wooden benches. Warm light spills from a '
        'glass-walled cafe behind a pillar. Beyond the empty car park a motorway curves between dark hills under a '
        'cloudy blue sky with a pink glow at the horizon, lit by a line of street lamps. A lorry waits at the edge.'),
    'northern-quiet': (
        'A still forest lake at dawn under a pale grey and pink sky. Mist hangs over the water and over the dark '
        'spruce shore across the lake. In the foreground a lichen-covered pine leans over mossy rocks, reeds and '
        'a small pine sapling, and the calm surface holds a soft reflection of the trees.'),
    'velvet-circuit': (
        'An Art Deco lounge in gold, jade and burgundy. Plush wine-red armchairs and a curved sofa surround small '
        'round tables with glowing glass lamps. At the right a large brass gramophone horn stands on a polished '
        'cabinet, and a golden fan pattern spreads across the green wall. A shelf of records stands at the left.'),
    'after-hours': (
        'A rooftop terrace at night under a violet sky with a bright full moon. A metal railing looks out over a '
        'wide city of glowing blue, pink and purple towers, with a tall spire in the middle. The wet concrete floor '
        'reflects the neon light, and an air-conditioning unit and a lit window sit at the left.'),
    'atomic-lounge': (
        'The inside of a round retro diner at sunset. A curved counter with chrome trim and teal stools leads to '
        'booths in green and cream. On the counter stands a wooden valve radio with glowing dials. Through the wide '
        'curved windows a desert with cacti and distant mountains lies under an orange, pink and purple sky, with a '
        'radio tower in the distance.'),
    'finnish-discoveries': (
        'A lakeside at midsummer sunset. A small red timber sauna cabin with a glowing window and smoking chimney '
        'stands among white birch trees, a bunch of birch twigs hanging on its wall. A wooden pier runs out over the '
        'calm lake towards a forested shore, under a pink and gold sky. Purple lupins grow in the grass.'),
    'wizard-valley': (
        'A wide fantasy valley seen from a warm, lantern-lit study under a stone arch. Open books, maps, potted '
        'herbs and glass jars fill the desk in front. Beyond lie a river, floating islands with small towers, '
        'waterfalls and snowy mountains under a stormy but brightening sky. A figure sits at a table, and two more '
        'bathe in a round stone pool.'),
    'long-chant': (
        'A dramatic fantasy scene under a dark stormy sky. Robed scholars stand on a round stone terrace covered '
        'with candles, books and scrolls, casting blue, green and violet lightning across the valley. Tall stone '
        'towers with glowing sigils and floating islands with waterfalls surround a river, and the arcs of light '
        'join the towers.'),
    'advent-window': (
        'A window seat in a log-walled room on a winter evening. Through a small-paned window lies a snowy garden '
        'under a blue dusk sky, with an apple tree, a fence and one lit window far off. Four beeswax candles stand '
        'on the sill beside a bowl of lingonberries. To the right a stone stove glows behind its door glass and a '
        'paper star lamp hangs on the wall. A knitted blanket, a steaming mug and an open book lie in front.'),
    'jouluaatto': (
        'A farmhouse room on Christmas Eve night. A straw himmeli hangs from the log ceiling at the left. On the table '
        'in front a white candle burns in a brass holder beside a plate of star-shaped pastries and a bowl of '
        'lingonberries. A seven-light candle arch glows on the sill of a tall small-paned window. Beyond lie a snowy '
        'yard with a sheaf of oats on a pole, a red log sauna with a lit window and smoking chimney by a frozen lake, '
        'and a far hillside of tiny candle lights.'),
    'blue-hour-snow': (
        'A snowy village lane at blue hour, seen from the top of a gentle slope. Footprints and a sled track lead down '
        'between red and ochre wooden houses with lit windows towards a white wooden church tower. Ice lanterns glow in '
        'the snowbanks, the nearest at the left. Snow-laden spruces and a fence with a wooden kick-sled stand at the '
        'right. Above a dark forested ridge the deep blue sky fades to a thin apricot band, and two chimneys smoke.'),
}

DESCRIPTION_MAX = 600
_BREAK = {'Cc', 'Zl', 'Zp'}


def clean(value):
    """A description as text a screen reader may read: control characters and line breaks as single spaces,
    runs of space collapsed, at most DESCRIPTION_MAX characters, a long one cut after a whole word with an ellipsis.
    None for anything that is not text or is blank."""
    if not isinstance(value, str):
        return None
    text = ''.join(' ' if unicodedata.category(ch) in _BREAK else ch for ch in value[:20000])
    text = re.sub(r'\s+', ' ', text).strip()
    if not text:
        return None
    if len(text) <= DESCRIPTION_MAX:
        return text
    limit = DESCRIPTION_MAX - 1
    body = text[:limit]
    if text[limit] != ' ' and ' ' in body:
        body = body.rsplit(' ', 1)[0]
    return body.rstrip() + '…'


def fallback(name):
    name = clean(name if isinstance(name, str) else '') or 'This room'
    if len(name) > 100:
        name = name[:99].rstrip() + '…'
    return 'Scene of %s. No written description is available for this picture.' % name


def describe(room):
    """{room_id, name, description, source} for a catalogue room item (see room_catalogue)."""
    room = room if isinstance(room, dict) else {}
    room_id, name = room.get('id'), room.get('name')
    if room.get('view_imported'):
        text = clean(room.get('release_description'))
        if text:
            return {'room_id': room_id, 'name': name, 'description': text, 'source': 'release'}
    elif room_id in AUTHORED:
        return {'room_id': room_id, 'name': name, 'description': AUTHORED[room_id], 'source': 'authored'}
    return {'room_id': room_id, 'name': name, 'description': fallback(name), 'source': 'fallback'}


_SCHEMA, _KEY = 'org.gnome.desktop.a11y.applications', 'screen-reader-enabled'
_system = {'settings': None, 'done': False}
_lookup = threading.Lock()


def _settings():
    if not _system['done']:
        with _lookup:
            if not _system['done']:
                found = None
                try:
                    from gi.repository import Gio
                    source = Gio.SettingsSchemaSource.get_default()
                    schema = source.lookup(_SCHEMA, True) if source else None
                    if schema is not None and schema.has_key(_KEY):
                        found = Gio.Settings.new(_SCHEMA)
                    else:
                        LOG.debug('schema %s is not installed: captions will not follow the screen reader', _SCHEMA)
                except (ImportError, ValueError, AttributeError) as error:
                    LOG.debug('GSettings unavailable (%s): captions will not follow the screen reader', error)
                _system['settings'] = found
                _system['done'] = True      # after the result, so another thread never sees "looked up, nothing"
    return _system['settings']


def screen_reader_enabled():
    """Whether the system's screen reader is on, read live; False when the schema or Gio is unavailable."""
    settings = _settings()
    try:
        return bool(settings is not None and settings.get_boolean(_KEY))
    except Exception:
        return False


def captions_state(choice, text=None, room_id=None):
    """The `captions` object of inspect: whether captions show, the system rule alone, the listener's choice."""
    default = screen_reader_enabled()
    choice = choice if isinstance(choice, bool) else None
    enabled = default if choice is None else bool(choice)
    return {'enabled': enabled, 'default': default, 'choice': 'default' if choice is None else 'on' if choice else 'off',
            'text': text if enabled else None, 'room_id': room_id if enabled and text is not None else None}
