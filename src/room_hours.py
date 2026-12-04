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
import random

PHASES = ('night', 'dawn', 'golden-morning', 'day', 'golden-evening', 'dusk')
SEASONS = ('winter', 'spring', 'summer', 'autumn')
MAX_PARTICLES = 60
MAX_ALPHA = .45

# Rooms whose painting is outdoors: their weather falls in the upper sky, whatever their tuning
# marks (Finnish discoveries' chimney smoke is not its sky). Elsewhere weather falls only in the
# tuning's cloud regions. Rain regions never get weather: a window that already shows rain gets
# no snow, petals or fireflies on top of it. A room with neither gets no weather.
# Checked by eye against each painting: open sky only, clear of the tree crowns.
OUTDOOR = {'northern-quiet': ((0.15, 0.0, 0.95, 0.36),), 'finnish-discoveries': ((0.6, 0.0, 1.0, 0.45),),
           'scene-long-chant-ritual': ((0.0, 0.06, 1.0, 0.30),)}
SKY_KINDS = ('cloud',)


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


def sky_regions(room_id, effects=None):
    """Normalised image rectangles (x0, y0, x1, y1) where weather may fall."""
    room_id = (room_id or '').removeprefix('room-')
    if room_id in OUTDOOR:
        return list(OUTDOOR[room_id])
    if effects is None:
        try:
            import visual_scenes
            effects = visual_scenes.SCENES.get('room-' + room_id, {}).get('effects') or []
        except Exception:   # noqa: BLE001 - weather is decoration; never fail a room for it
            effects = []
    regions = [tuple(float(v) for v in effect['rect']) for effect in effects
               if effect.get('kind') in SKY_KINDS and len(effect.get('rect') or ()) == 4]
    return [r for r in regions if r[2] > r[0] and r[3] > r[1]]


PARTICLE_STYLE = {
    # count per unit area of sky (capped), size (fraction of the frame height), colour, speed (sky heights per second)
    'snow': {'density': 420, 'size': (0.0018, 0.0046), 'colour': (0.96, 0.97, 1.0), 'alpha': (0.55, 0.9), 'speed': (0.035, 0.07)},
    'leaves': {'density': 140, 'size': (0.004, 0.008), 'colour': (0.86, 0.46, 0.16), 'alpha': (0.6, 0.85), 'speed': (0.05, 0.09)},
    'petals': {'density': 160, 'size': (0.003, 0.006), 'colour': (1.0, 0.80, 0.86), 'alpha': (0.5, 0.8), 'speed': (0.025, 0.05)},
    'fireflies': {'density': 120, 'size': (0.0022, 0.004), 'colour': (1.0, 0.92, 0.48), 'alpha': (0.0, 0.95), 'speed': (0.0, 0.0)},
}
FIREFLY_MAX_HZ = 0.8


def particle_seeds(kind, regions, seed=7):
    """Stable per-particle parameters; at most MAX_PARTICLES in all."""
    if kind not in PARTICLE_STYLE or not regions:
        return []
    style = PARTICLE_STYLE[kind]
    rng = random.Random('%s:%d' % (kind, seed))
    areas = [(r[2] - r[0]) * (r[3] - r[1]) for r in regions]
    wanted = [max(3, round(style['density'] * a)) for a in areas]
    total = sum(wanted)
    if total > MAX_PARTICLES:
        wanted = [max(1, w * MAX_PARTICLES // total) for w in wanted]
        while sum(wanted) > MAX_PARTICLES:
            wanted[wanted.index(max(wanted))] -= 1
    seeds = []
    for index, count in enumerate(wanted):
        for _ in range(count):
            seeds.append({'region': index, 'x': rng.random(), 'y': rng.random(),
                          'size': rng.uniform(*style['size']), 'alpha': rng.uniform(*style['alpha']),
                          'speed': rng.uniform(*style['speed']) if style['speed'][1] else 0.0,
                          'sway': rng.uniform(0.004, 0.02), 'rate': rng.uniform(0.15, FIREFLY_MAX_HZ),
                          'phase': rng.random() * math.tau})
    return seeds


def particles(kind, regions, t, seeds=None):
    """Particle positions at time t (s): (x, y, radius, alpha, region) in normalised image units.

    Every particle stays inside its region; the drawing clips to the region as well."""
    seeds = particle_seeds(kind, regions) if seeds is None else seeds
    style = PARTICLE_STYLE.get(kind)
    out = []
    for p in seeds:
        x0, y0, x1, y1 = regions[p['region']]
        w, h = x1 - x0, y1 - y0
        if kind == 'fireflies':
            u = (p['x'] + 0.04 * math.sin(t * 0.21 + p['phase'])) % 1
            v = (p['y'] + 0.05 * math.sin(t * 0.17 + 2 * p['phase'])) % 1
            # A slow glow: at most FIREFLY_MAX_HZ, never a flash.
            alpha = p['alpha'] * (0.5 - 0.5 * math.cos(math.tau * p['rate'] * t + p['phase'])) ** 2
        else:
            # Constant speed in absolute units, so small windows and wide skies fall alike.
            v = (p['y'] + p['speed'] * t / max(h, 0.05)) % 1
            u = (p['x'] + p['sway'] / max(w, 0.02) * math.sin(t * 0.6 + p['phase'])
                 + (0.25 * v if kind in ('leaves', 'petals') else 0)) % 1
            alpha = p['alpha'] * min(1.0, v * 8, (1 - v) * 8)   # fade in at the top, out at the bottom
        out.append((x0 + u * w, y0 + v * h, p['size'], alpha, p['region']))
    return out


def cover_rect(image_w, image_h, widget_w, widget_h, focal=(.5, .42)):
    """Where a cover-fit image lands in a widget (as FocalPicture draws it): x, y, w, h."""
    ratio = image_w / image_h
    draw_w, draw_h = (widget_w, widget_w / ratio) if widget_w / ratio >= widget_h else (widget_h * ratio, widget_h)
    return -(draw_w - widget_w) * focal[0], -(draw_h - widget_h) * focal[1], draw_w, draw_h


def compose(image, phase, season=None, room_id=None, t=0.0, regions=None):
    """Pillow rendition of what the window draws (tests and evidence). Returns a new RGB image."""
    from PIL import Image, ImageDraw
    base = image.convert('RGBA')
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
        vignette = Image.new('L', base.size, 0)
        px = vignette.load()
        cx, cy = w / 2, h / 2
        for y in range(0, h):
            for x in range(0, w):
                d = math.hypot((x - cx) / cx, (y - cy) / cy) / math.sqrt(2)
                px[x, y] = int(255 * look['vignette'] * max(0.0, (d - 0.45) / 0.55))
        layer = Image.alpha_composite(layer, Image.merge('RGBA', (vignette.point(lambda _v: 0),) * 3 + (vignette,)))
    out = Image.alpha_composite(base, layer)
    kind = weather(season, phase) if season else None
    regions = sky_regions(room_id) if regions is None else regions
    if kind and regions:
        dots = Image.new('RGBA', base.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(dots)
        r, g, b = PARTICLE_STYLE[kind]['colour']
        for x, y, size, alpha, region in particles(kind, regions, t):
            x0, y0, x1, y1 = regions[region]
            radius = size * h
            cx, cy = x * w, y * h
            box = [max(cx - radius, x0 * w), max(cy - radius, y0 * h), min(cx + radius, x1 * w - 1), min(cy + radius, y1 * h - 1)]
            if box[2] > box[0] and box[3] > box[1]:
                draw.ellipse(box, fill=(int(r * 255), int(g * 255), int(b * 255), int(alpha * 255)))
        out = Image.alpha_composite(out, dots)
    return out.convert('RGB')


def inspect(now=None, zone=None):
    value = state(now, zone)
    value['words'] = words(value, now)
    value['weather'] = weather(value['season'], value['phase'])
    return value
