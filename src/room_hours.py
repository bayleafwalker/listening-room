"""Rooms keep the hour: the real sun and season where you are, without asking where that is.

The tz database already knows a reference place for every timezone (zone1970.tab), so the
sun's elevation, sunrise and sunset come from the date, the clock and the system timezone:
no network and no location request. With no usable timezone the clock alone decides.

Everything here is pure data. The window draws `grade()` and `particles()` over the scene
(next_hours.py); the same functions render evidence with Pillow (`compose`).
"""
import datetime as dt
import functools
import math
import os
from pathlib import Path
import threading

import room_weather

PHASES = ('night', 'dawn', 'golden-morning', 'day', 'golden-evening', 'dusk')
SEASONS = ('winter', 'spring', 'summer', 'autumn')
MAX_ALPHA = .45
# Weather falls in each painting's own open air (room_weather.py); its ceiling comes from a frame budget.
MAX_PARTICLES = room_weather.MAX_PARTICLES          # the ceiling at 3440x1440, set by FRAME_BUDGET_MS
FRAME_BUDGET_MS = room_weather.FRAME_BUDGET_MS      # the weather's draw budget per frame at 3440x1440
FIREFLY_MAX_HZ = room_weather.FIREFLY_MAX_HZ


# -- where: the timezone's reference place ------------------------------------------------

def zone_name():
    """The system time zone's name, or None. TZ, when set, is used as given (as the C library does):
    TZ=UTC or a POSIX rule such as EST5EDT names no place, so the clock decides."""
    if 'TZ' in os.environ:
        value = os.environ['TZ'].lstrip(':')
        if not value.startswith('/'):
            return value or None
        candidates = (value,)
    else:
        candidates = ('/etc/localtime',)
    for candidate in candidates:
        if candidate and candidate.startswith('/'):
            try:
                target = os.path.realpath(candidate)
            except OSError:
                continue
            if 'zoneinfo/' in target:
                return target.split('zoneinfo/', 1)[1]
    if 'TZ' in os.environ:
        return None
    try:
        return Path('/etc/timezone').read_text().strip() or None
    except OSError:
        return None


def _tab_dirs():
    roots = [os.environ.get('TZDIR')]
    try:
        import zoneinfo
        roots += list(zoneinfo.TZPATH)
    except ImportError:
        pass
    roots += ['/etc/zoneinfo', '/usr/share/zoneinfo', '/usr/lib/zoneinfo']
    return [Path(root) for root in roots if root]


def _coordinate(text, degrees):
    sign = -1 if text[0] == '-' else 1
    digits = text[1:]
    whole = int(digits[:degrees])
    minutes = int(digits[degrees:degrees + 2])
    seconds = int(digits[degrees + 2:degrees + 4] or 0)
    return sign * (whole + minutes / 60 + seconds / 3600)


def parse_coordinates(text):
    """'+6010+02458' or '+404251-0740023' (ISO 6709) as (latitude, longitude)."""
    split = max(text.rfind('+'), text.rfind('-'))
    latitude, longitude = text[:split], text[split:]
    return _coordinate(latitude, 2), _coordinate(longitude, 3)


@functools.lru_cache(maxsize=8)
def zone_coordinates(name):
    if not name:
        return None
    for directory in _tab_dirs():
        for table in ('zone1970.tab', 'zone.tab'):
            try:
                lines = (directory / table).read_text().splitlines()
            except OSError:
                continue
            for line in lines:
                if line.startswith('#'):
                    continue
                fields = line.split('\t')
                if len(fields) >= 3 and fields[2] == name:
                    try:
                        return parse_coordinates(fields[1])
                    except (ValueError, IndexError):
                        return None
    return None


NO_PLACE = ('UTC', 'UCT', 'GMT', 'Universal', 'Zulu', 'Greenwich', 'GMT0', 'GMT+0', 'GMT-0')


def place_name(zone):
    """The city a zone is named after; blank for UTC and Etc/* ("Afternoon in GMT+3" reads backwards)."""
    if not zone or zone in NO_PLACE or zone.startswith('Etc/'):
        return ''
    return zone.rsplit('/', 1)[-1].replace('_', ' ')


def _zoneinfo(zone):
    try:
        import zoneinfo
        return zoneinfo.ZoneInfo(zone) if zone else None
    except (ImportError, ValueError, OSError, KeyError):
        return None


# -- when: the sun (NOAA's simplified equations, good to a minute or two) -----------------

def _solar(when_utc):
    """Declination (rad) and equation of time (minutes) for an aware UTC datetime."""
    start = dt.datetime(when_utc.year, 1, 1, tzinfo=dt.timezone.utc)
    days = 366 if when_utc.year % 4 == 0 and (when_utc.year % 100 or when_utc.year % 400 == 0) else 365
    hours = when_utc.hour + when_utc.minute / 60 + when_utc.second / 3600
    gamma = 2 * math.pi / days * ((when_utc - start).days + (hours - 12) / 24)
    equation = 229.18 * (0.000075 + 0.001868 * math.cos(gamma) - 0.032077 * math.sin(gamma)
                         - 0.014615 * math.cos(2 * gamma) - 0.040849 * math.sin(2 * gamma))
    declination = (0.006918 - 0.399912 * math.cos(gamma) + 0.070257 * math.sin(gamma)
                   - 0.006758 * math.cos(2 * gamma) + 0.000907 * math.sin(2 * gamma)
                   - 0.002697 * math.cos(3 * gamma) + 0.00148 * math.sin(3 * gamma))
    return declination, equation


def sun_elevation(latitude, longitude, when):
    """Degrees above the horizon, and whether it is before solar noon."""
    when_utc = when.astimezone(dt.timezone.utc)
    declination, equation = _solar(when_utc)
    minutes = when_utc.hour * 60 + when_utc.minute + when_utc.second / 60
    solar_minutes = minutes + equation + 4 * longitude
    hour_angle = math.radians(solar_minutes / 4 - 180)
    lat = math.radians(latitude)
    cosine = math.sin(lat) * math.sin(declination) + math.cos(lat) * math.cos(declination) * math.cos(hour_angle)
    elevation = math.degrees(math.asin(max(-1.0, min(1.0, cosine))))
    morning = ((solar_minutes / 4 - 180 + 540) % 360 - 180) < 0
    return elevation, morning


def sun_times(latitude, longitude, day, tz):
    """Sunrise and sunset (aware, in tz) for a date, or None for each in polar day/night."""
    noon = dt.datetime(day.year, day.month, day.day, 12, tzinfo=tz).astimezone(dt.timezone.utc)
    declination, equation = _solar(noon)
    lat = math.radians(latitude)
    zenith = math.radians(90.833)
    cosine = (math.cos(zenith) / (math.cos(lat) * math.cos(declination)) - math.tan(lat) * math.tan(declination))
    if not -1 <= cosine <= 1:
        return None, None
    hour_angle = math.degrees(math.acos(cosine))
    midnight = dt.datetime(day.year, day.month, day.day, tzinfo=dt.timezone.utc)

    def at(angle):
        minutes = 720 - 4 * (longitude + angle) - equation
        return (midnight + dt.timedelta(minutes=minutes)).astimezone(tz)
    return at(hour_angle), at(-hour_angle)


def phase_for(elevation, morning):
    if elevation < -6:
        return 'night'
    if elevation < 0:
        return 'dawn' if morning else 'dusk'
    if elevation < 8:
        return 'golden-morning' if morning else 'golden-evening'
    return 'day'


def season_for(day, southern=False):
    index = {12: 0, 1: 0, 2: 0, 3: 1, 4: 1, 5: 1, 6: 2, 7: 2, 8: 2, 9: 3, 10: 3, 11: 3}[day.month]
    return SEASONS[(index + 2) % 4 if southern else index]


def pinned():
    """(now, zone) from LISTENING_HOURS_AT ("2026-06-21T13:00:00+03:00 Europe/Helsinki"), or (None, None).

    For screenshots and probes that must not depend on the wall clock; unset in normal use."""
    value = os.environ.get('LISTENING_HOURS_AT', '').split()
    if not value:
        return None, None
    try:
        when = dt.datetime.fromisoformat(value[0])
    except ValueError:
        return None, None
    if when.tzinfo is None:
        return None, None
    return when, (value[1] if len(value) > 1 else '')


def state(now=None, zone=None):
    """The hour and season where this machine says it is."""
    if now is None:
        fixed, fixed_zone = pinned()
        if fixed is not None:
            now, zone = fixed, fixed_zone if zone is None else zone
    now = now or dt.datetime.now().astimezone()
    if now.tzinfo is None:
        now = now.astimezone()
    zone = zone_name() if zone is None else zone
    where = zone_coordinates(zone)
    if where is None:
        hour = now.hour + now.minute / 60
        phase = 'night' if hour >= 22 or hour < 6 else 'day'
        return {'phase': phase, 'season': season_for(now), 'source': 'clock', 'place': '',
                'sun_elevation': None, 'sunrise': None, 'sunset': None, 'zone': zone or None}
    latitude, longitude = where
    elevation, morning = sun_elevation(latitude, longitude, now)
    # The named zone, not now's fixed offset: on a DST day sunrise and sunset fall either side of the change.
    tz = _zoneinfo(zone) or now.tzinfo
    rise, set_ = sun_times(latitude, longitude, now.astimezone(tz).date(), tz)
    return {'phase': phase_for(elevation, morning), 'season': season_for(now, latitude < 0),
            'source': 'timezone', 'place': place_name(zone), 'zone': zone,
            'latitude': round(latitude, 2), 'longitude': round(longitude, 2),
            'sun_elevation': round(elevation, 1),
            'sunrise': rise.strftime('%H:%M') if rise else None,
            'sunset': set_.strftime('%H:%M') if set_ else None}


# -- which days: seasonal rooms (outcome XMAS) ----------------------------------------------
#
# A season window is {'from': ANCHOR, 'to': ANCHOR}, an ANCHOR being 'MM-DD' or 'advent' (the first Sunday of Advent:
# the Sunday on or before 3 December). Both ends are whole local days and inclusive; a window may wrap the new year.
# '02-29' is the last day of February in every year.

ANCHORS = ('advent',)


def local_now(now=None, zone=None):
    """The date and time where the listener is: in the pinned zone when LISTENING_HOURS_AT names a known zone, at
    the pinned instant's own offset when it names none (or an unknown one), else by the system clock."""
    if now is None:
        fixed, fixed_zone = pinned()
        if fixed is not None:
            now, zone = fixed, fixed_zone if zone is None else zone
            tz = _zoneinfo(zone) if zone else None
            return now.astimezone(tz) if tz else now
    now = now or dt.datetime.now().astimezone()
    if now.tzinfo is None:
        return now
    tz = _zoneinfo(zone_name() if zone is None else zone)
    return now.astimezone(tz) if tz else now


def local_date(now=None, zone=None):
    """Today where the listener is (the date of `local_now`)."""
    return local_now(now, zone).date()


def advent_sunday(year):
    """The first Sunday of Advent in a year: the Sunday on or before 3 December."""
    third = dt.date(year, 12, 3)
    return third - dt.timedelta(days=(third.weekday() + 1) % 7)


def _anchor(value):
    """A validated anchor: 'advent' or (month, day). Raises ValueError for anything else."""
    if not isinstance(value, str):
        raise ValueError('%r is not an anchor' % (value,))
    if value in ANCHORS:
        return value
    if len(value) != 5 or value[2] != '-' or not (value[:2] + value[3:]).isdigit():
        raise ValueError('%r is neither MM-DD nor one of %s' % (value, ', '.join(ANCHORS)))
    month, day = int(value[:2]), int(value[3:])
    dt.date(2000, month, day)                       # a leap year: 02-29 is a day, 02-30 and 13-40 are not
    return month, day


def season_window(season):
    """(from, to) anchors of a recipe's season. Raises ValueError when it is malformed."""
    if not isinstance(season, dict):
        raise ValueError('season is %s, not a mapping' % type(season).__name__)
    if 'from' not in season or 'to' not in season:
        raise ValueError('season needs both from and to')
    return _anchor(season['from']), _anchor(season['to'])


def _on(anchor, year):
    if anchor == 'advent':
        return advent_sunday(year)
    month, day = anchor
    if (month, day) == (2, 29) and not (year % 4 == 0 and (year % 100 or year % 400 == 0)):
        day = 28
    return dt.date(year, month, day)


def _spans(season, around):
    """The windows (first day, last day) that begin in the years around a date."""
    start, end = season_window(season)
    for year in (around.year - 1, around.year, around.year + 1):
        first = _on(start, year)
        last = _on(end, year)
        if last < first:
            last = _on(end, year + 1)
        yield first, last


def in_season(season, day=None):
    """Whether a local date (today by default) lies in a season window. Raises ValueError when it is malformed."""
    day = day or local_date()
    return any(first <= day <= last for first, last in _spans(season, day))


def season_returns(season, day=None):
    """The first day of the next window that begins after a local date."""
    day = day or local_date()
    return min(first for first, _ in _spans(season, day) if first > day)


def words(value, now=None):
    """'Evening in Helsinki · sunset 15:12 · winter'."""
    now = now or pinned()[0] or dt.datetime.now().astimezone()
    phase = value['phase']
    # The noun follows the clock (a December evening is still "evening" after dark); the light follows the sun.
    noun = 'Morning' if 5 <= now.hour < 12 else 'Afternoon' if now.hour < 17 else 'Evening' if now.hour < 22 else 'Night'
    if now.hour < 5:
        noun = 'Night'
    head = noun + (' in ' + value['place'] if value.get('place') else '')
    parts = [head]
    rise, set_ = value.get('sunrise'), value.get('sunset')
    if value.get('source') == 'timezone':
        if rise is None and set_ is None:
            parts.append('the sun stays up' if (value.get('sun_elevation') or 0) > 0 else 'the sun stays down')
        elif phase in ('golden-evening', 'dusk', 'night') and now.hour >= 12:
            parts.append('sunset ' + set_)
        else:
            parts.append(('sunrise ' + rise) if now.strftime('%H:%M') < (rise or '') else ('sunset ' + (set_ or '')))
    parts.append(value['season'])
    return ' · '.join(parts)


# -- how it looks ---------------------------------------------------------------------------

def grade(phase):
    """Layers drawn over the scene, all plain alpha composites.

    tint: a full-frame colour (r, g, b, a); top: a gradient from the top edge (colour, reach as a
    fraction of the height); vignette: corner darkening alpha."""
    table = {
        'night': {'tint': (0.03, 0.06, 0.16, 0.26), 'top': None, 'vignette': 0.42},
        'dawn': {'tint': (0.30, 0.34, 0.62, 0.14), 'top': ((0.98, 0.62, 0.66, 0.16), 0.55), 'vignette': 0.22},
        'golden-morning': {'tint': (1.0, 0.78, 0.48, 0.07), 'top': ((1.0, 0.70, 0.38, 0.20), 0.65), 'vignette': 0.08},
        'day': {'tint': None, 'top': None, 'vignette': 0.0},
        'golden-evening': {'tint': (1.0, 0.62, 0.30, 0.10), 'top': ((1.0, 0.55, 0.22, 0.24), 0.7), 'vignette': 0.14},
        'dusk': {'tint': (0.22, 0.22, 0.52, 0.18), 'top': ((0.86, 0.42, 0.48, 0.16), 0.5), 'vignette': 0.30},
    }
    return table.get(phase, table['day'])


def weather(season, phase):
    """The particle kind for a season and hour, or None."""
    if season == 'winter':
        return 'snow'
    if season == 'autumn':
        return 'leaves'
    if season == 'spring':
        return 'petals' if phase != 'night' else None
    return 'fireflies' if phase in ('night', 'dusk', 'golden-evening') else None


def sky_regions(room_id):
    """Bounding boxes (x0, y0, x1, y1, painting units) of the view's open air; [] when it has no weather."""
    maps = room_weather.maps_for(_view_id(room_id))
    return maps.regions() if maps is not None else []


def _view_id(room_id):
    room_id = room_id or ''
    return room_id if room_id.startswith(('room-', 'scene-')) else ('room-' + room_id if room_id else '')


_WEATHER = {}
_WEATHER_LOCK = threading.Lock()   # built on the window's worker thread, read on its own


def weather_for(view_id, kind):
    """The particles of a kind in a view's open air, or None. Kept per view and kind once its maps exist
    (a view without maps yet, such as a scene still being imported, is asked again next time)."""
    maps = room_weather.maps_for(view_id) if kind else None
    if maps is None:
        return None
    key = (view_id, kind, id(maps))
    with _WEATHER_LOCK:
        if key in _WEATHER:
            return _WEATHER[key]
    weather = room_weather.Weather(maps, kind)
    weather = weather if weather.count else None
    with _WEATHER_LOCK:
        while len(_WEATHER) >= 4 * room_weather.MAPS_KEPT:
            del _WEATHER[next(iter(_WEATHER))]
        return _WEATHER.setdefault(key, weather)


def cover_rect(image_w, image_h, widget_w, widget_h, focal=(.5, .42)):
    """Where a cover-fit image lands in a widget (as FocalPicture draws it): x, y, w, h."""
    ratio = image_w / image_h
    draw_w, draw_h = (widget_w, widget_w / ratio) if widget_w / ratio >= widget_h else (widget_h * ratio, widget_h)
    return -(draw_w - widget_w) * focal[0], -(draw_h - widget_h) * focal[1], draw_w, draw_h


def compose(image, phase, season=None, room_id=None, t=0.0, particles=None):
    """Pillow rendition of what the window draws (tests, evidence, the contact sheet). Returns a new RGB image.

    The weather is drawn first and the hour's grade over it, so particles take the grade as the painting does.
    particles: a room_weather.Weather to draw instead of the room's own season's."""
    from PIL import Image, ImageDraw
    if particles is None and season:
        particles = weather_for(_view_id(room_id), weather(season, phase))
    base = image.convert('RGB')
    if particles is not None:
        box = room_weather.painting_box(base.width, base.height, particles.maps.aspect)
        # The local light comes from the image given, blurred: the painting as it is drawn here.
        x, y, w, h = box
        light = room_weather.light_from_image(base.crop((round(x), round(y), round(x + w), round(y + h))))
        base = room_weather.composite(base, room_weather.render_layer(particles, t, base.size, box, light))
    base = base.convert('RGBA')
    w, h = base.size
    layer = Image.new('RGBA', base.size, (0, 0, 0, 0))
    look = grade(phase)
    if look['tint']:
        r, g, b, a = look['tint']
        layer = Image.alpha_composite(layer, Image.new('RGBA', base.size, (int(r * 255), int(g * 255), int(b * 255), int(a * 255))))
    if look['top']:
        (r, g, b, a), reach = look['top']
        top = Image.new('RGBA', base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(top)
        stop = max(1, int(h * reach))
        for y in range(stop):
            draw.line([(0, y), (w, y)], fill=(int(r * 255), int(g * 255), int(b * 255), int(a * 255 * (1 - y / stop))))
        layer = Image.alpha_composite(layer, top)
    if look['vignette']:
        import numpy as np
        # The 2.9.2 per-pixel formula in float64 with int() truncation, so the grade stays byte-identical.
        cx, cy = w / 2, h / 2
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float64)
        d = np.hypot((xx - cx) / cx, (yy - cy) / cy) / math.sqrt(2)
        alpha = (255 * look['vignette'] * np.maximum(0.0, (d - 0.45) / 0.55)).astype(np.uint8)
        vignette = Image.fromarray(alpha)
        layer = Image.alpha_composite(layer, Image.merge('RGBA', (vignette.point(lambda _v: 0),) * 3 + (vignette,)))
    return Image.alpha_composite(base, layer).convert('RGB')


def inspect(now=None, zone=None):
    value = state(now, zone)
    value['words'] = words(value, now)
    value['weather'] = weather(value['season'], value['phase'])
    return value
