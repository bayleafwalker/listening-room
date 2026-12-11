"""Arrival: the doorway's proposal and its once-only record.

The first launch proposes a room for the hour and the season, worked out from `room_hours` (the clock and the
system time zone: no network, no location). The listener may enter it, skip it, or ask for a proposal again from
Rooms ("Find me a room"). Whether the doorway was ever shown is kept in a small record beside the other state, so
a later launch stays quiet; a state that was in use before this version never shows it.

Pure data except for the record. The chimes themselves are in `room_chime`.
"""
import datetime as dt
import json
import os
from pathlib import Path
import sys

import room_hours

STATES = ('pending', 'shown', 'entered', 'dismissed')

# One built-in room for each hour of the day and season. Every row keeps a different room for each of the four
# seasons so winter and summer evenings are not the same; across a day the rooms follow the light.
CHOICES = {
    'night': {'winter': 'midnight-library', 'spring': 'night-drive', 'summer': 'northern-quiet', 'autumn': 'long-chant'},
    'dawn': {'winter': 'northern-quiet', 'spring': 'wizard-valley', 'summer': 'finnish-discoveries', 'autumn': 'long-chant'},
    'golden-morning': {'winter': 'wizard-valley', 'spring': 'finnish-discoveries', 'summer': 'finnish-discoveries',
                       'autumn': 'northern-quiet'},
    'day': {'winter': 'midnight-library', 'spring': 'atomic-lounge', 'summer': 'finnish-discoveries',
            'autumn': 'velvet-circuit'},
    'golden-evening': {'winter': 'velvet-circuit', 'spring': 'atomic-lounge', 'summer': 'velvet-circuit',
                       'autumn': 'wizard-valley'},
    'dusk': {'winter': 'night-drive', 'spring': 'after-hours', 'summer': 'night-drive', 'autumn': 'after-hours'},
}
HOUR = {'night': 'late at night', 'dawn': 'at dawn', 'golden-morning': 'in the golden morning', 'day': 'in the daytime',
        'golden-evening': 'in the golden evening', 'dusk': 'at dusk'}
# Plain words for the season; "winter" reads as a season in every row of the table above.
LINE = {'midnight-library': 'a quiet library keeps its lamps low', 'night-drive': 'the road is empty and the lights are long',
        'northern-quiet': 'the north is open and still', 'velvet-circuit': 'the evening wants something warm and swung',
        'after-hours': 'the city is bright and awake', 'atomic-lounge': 'a lounge with a vibraphone fits the light',
        'finnish-discoveries': 'a gentle morning among the trees', 'wizard-valley': 'a slow valley with harps and voices',
        'long-chant': 'a low chant fits the long dark',
        'advent-window': 'the candles are lit in the window and the fire is low',
        'jouluaatto': 'the house is quiet for Christmas and the sauna is lit',
        'blue-hour-snow': 'the lanterns are lit along the snowy lane'}
# Seasonal rooms (outcome XMAS) take the winter evening and night while they are offered: Jouluaatto on its featured
# days (23-26 December), else Blue hour at dusk in December and Advent window otherwise. Never Blue hour after
# Epiphany, though it stays offered into February as a winter room.
SEASONAL_PHASES = ('golden-evening', 'dusk', 'night')


def _fallback(now):
    now = now or dt.datetime.now().astimezone()
    hour = now.hour + now.minute / 60
    return {'phase': 'night' if hour >= 22 or hour < 6 else 'day', 'season': room_hours.season_for(now)}


def hour_state(now=None, zone=None):
    """{'phase', 'season'} for the moment; the clock alone when the time zone data cannot be used."""
    try:
        value = room_hours.state(now, zone)
        return {'phase': value['phase'], 'season': value['season']}
    except Exception:
        return _fallback(now)


def _seasonal(phase, now=None, zone=None):
    """A seasonal room for a winter evening or night while it is offered, or None (also when anything fails)."""
    if phase not in SEASONAL_PHASES:
        return None
    try:
        import room_catalogue
        day = room_hours.local_date(now, zone)
        offered = room_catalogue.seasonal_offered(day)
        featured = [room for room in offered
                    if room_catalogue.on_days(room_catalogue.known(room).get('featured') or {}, day)]
        if featured:
            return featured[0]
        if phase != 'night' and day.month == 12 and 'blue-hour-snow' in offered:
            return 'blue-hour-snow'
        return 'advent-window' if 'advent-window' in offered else None
    except Exception:   # noqa: BLE001 - the year-round table is always there
        return None


def propose(now=None, zone=None):
    """The room for this hour and season, with the plain words that say why."""
    value = hour_state(now, zone)
    phase, season = value['phase'], value['season']
    room = _seasonal(phase, now, zone) or CHOICES.get(phase, CHOICES['day']).get(season, 'midnight-library')
    line = LINE.get(room, 'a quiet room for the hour')
    reason = '%s in %s: %s.' % (HOUR.get(phase, 'now').capitalize(), season, line[0].upper() + line[1:])
    return {'room': room, 'phase': phase, 'season': season, 'reason': reason}


def default_path():
    return Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'listening-hub' / 'arrival.json'


class Record:
    """What outlasts a launch: whether the doorway was shown, and the "Arrival chimes" switch.

    The file is read again whenever it changed on disk, so a state restored or edited after the service
    started is seen by the next question."""

    def __init__(self, path=None):
        import listening_hub as hub
        self.path = Path(path or default_path())
        self.hub = hub
        self._stamp, self._doorway, self._chimes, self._loaded = None, None, True, False
        self._load()

    def _load(self):
        """Take the file's values when it changed. A file that cannot be read keeps what was known (on the first
        load: the doorway counts as dismissed, so a damaged record never brings it back, and chimes stay on)."""
        try:
            info = self.path.stat()
            stamp = (info.st_mtime_ns, info.st_size)
        except OSError:
            stamp = None
        if stamp == self._stamp and self._loaded:
            return
        stored = {}
        if stamp is not None:
            try:
                with open(self.path, encoding='utf-8') as handle:
                    stored = json.load(handle)
                if not isinstance(stored, dict):
                    raise ValueError('not an object')
            except (OSError, ValueError) as error:
                print('listening-room: arrival record %s is unreadable (%s); keeping what was known' % (self.path, error),
                      file=sys.stderr)
                self._stamp = stamp
                if not self._loaded:
                    self._doorway = 'dismissed'
                self._loaded = True
                return
        self._stamp, self._loaded = stamp, True
        self._doorway = stored.get('doorway') if stored.get('doorway') in STATES else None
        self._chimes = stored.get('chimes') if isinstance(stored.get('chimes'), bool) else True

    @property
    def doorway(self):
        self._load()
        return self._doorway

    @property
    def chimes(self):
        self._load()
        return self._chimes

    @chimes.setter
    def chimes(self, value):
        self._load()
        self._chimes = bool(value)

    def save(self):
        document = {'version': 1, 'chimes': self._chimes}
        if self._doorway:
            document['doorway'] = self._doorway
        self.hub.save_json(self.path, document)
        self._stamp, self._loaded = None, False
        self._load()

    def mark(self, state):
        """Move forward only: pending -> shown -> entered or dismissed; a final state is never reopened."""
        order = {None: 0, 'pending': 0, 'shown': 1, 'entered': 2, 'dismissed': 2}
        if state in STATES and order[state] > order[self.doorway]:
            self._doorway = state
            self.save()
        return self._doorway
