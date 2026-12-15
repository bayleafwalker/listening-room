"""View state for the next Listening Room window, derived from controller snapshots.

Everything here is plain data in, plain data out, so the vocabulary, launch
rules, capability rules and failure wording can be tested without GTK.
"""
import math
import re

MUSIC, AMBIENCE, SCENE = 'Music', 'Ambience', 'Scene'
# Controller layer names are an implementation detail; people see these words.
LAYER_WORDS = {'music': MUSIC, 'atmosphere': AMBIENCE, 'picture': SCENE}
PLACEMENTS = (('9', 'Workspace 9'), ('here', 'Here'), ('pin', 'On top'), ('pip', 'Small'))
NO_HYPRLAND = 'Placement needs Hyprland. In this session the scene shows in this window.'
DEFAULT_ACCENT = '#c79b68'
LAYER_ORDER = ('music', 'atmosphere', 'picture')
TIMER_WORDS = {'break': 'Break', 'wind_down': 'Wind down', 'dim': 'Dim the scene'}


def accent(value):
    return value if isinstance(value, str) and re.fullmatch(r'#[0-9a-fA-F]{6}', value) else DEFAULT_ACCENT


# ---- what changed between two snapshots (partial rebuilds) -----------------------------------

# Keys the playing-room surfaces (Now, the Mix, the mini player, Listen's bar) never read.
NOW_IGNORES = frozenset({'stations', 'station_recent', 'station_learned', 'recent', 'config_generation',
                         'minute', 'last_entered_at', 'living_light', 'arrival'})


def snapshot_changes(old, new):
    """The top-level keys whose values differ, or None when there is nothing to compare with (draw everything).

    The controller clock ('now') moves on every snapshot, so it is left out; a 'minute' key stands in for
    it when the minute turns, for the few places that say "5 min ago" or "Just now"."""
    if old is None or new is None or old is new:
        return None
    changed = {key for key in set(old) | set(new) if key != 'now' and old.get(key) != new.get(key)}
    if _minute(old) != _minute(new):
        changed.add('minute')
    return changed


def now_changes(changed, old, new):
    """``changed`` as the playing-room surfaces see it: they read only the active room's own saved variant,
    so a change to another saved room (a rename, a save) is not theirs."""
    if changed and 'variants' in changed and active_variant(old) == active_variant(new):
        return changed - {'variants'}
    return changed


def active_variant(snapshot):
    active = (snapshot or {}).get('active') or {}
    return next((item for item in (snapshot or {}).get('variants') or []
                 if isinstance(item, dict) and item.get('id') == active.get('id')), None)


def _minute(snapshot):
    now = snapshot.get('now')
    return int(now // 60) if isinstance(now, (int, float)) else None


def touches(changed, reads=None, ignores=frozenset()):
    """Whether a section must draw: everything changed (None), or a key it reads changed. ``reads`` None means
    every key except ``ignores``."""
    if changed is None:
        return True
    keys = changed - ignores
    return bool(keys if reads is None else keys & reads)


def launch_view(snapshot):
    """Rooms unless a room is already active. Launching never starts playback."""
    return 'now' if (snapshot or {}).get('active') else 'rooms'


def hero(snapshot, catalogue=()):
    """What the Rooms page offers first: return to the last room, or pick one."""
    snapshot = snapshot or {}
    active, last = snapshot.get('active'), snapshot.get('last_session')
    room = active or last
    if not room:
        return {'kind': 'first-run', 'title': 'Pick a room to begin', 'detail': ''}
    entry = next((item for item in catalogue if item.get('id') == room.get('room_id')), {})
    ambience = room.get('atmosphere') or {}
    detail = entry.get('subtitle') or ''
    if ambience.get('kind', 'none') != 'none' and ambience.get('name'):
        detail = (detail + ', with ' if detail else 'With ') + ambience['name']
    name = real_name(room, catalogue)
    return {'kind': 'now' if active else 'return', 'title': name,
            'detail': detail, 'poster': room.get('poster_path') or entry.get('poster_path'),
            'accent': accent(room.get('accent') or entry.get('accent')),
            'when': None if active else snapshot.get('last_entered_at'),
            'button': ('Open ' if active else 'Return to ') + name}


def when_words(stamp, now):
    if not isinstance(stamp, (int, float)) or not isinstance(now, (int, float)):
        return 'Last time'
    days = int((now - stamp) // 86400)
    if days <= 0 and now - stamp < 4 * 3600:
        return 'Just now'
    return {0: 'Earlier today', 1: 'Yesterday'}.get(days, 'Last week' if days < 14 else 'A while ago')


def source_chip(active):
    music = (active or {}).get('music') or {}
    reference = music.get('reference') or {}
    if reference.get('provider') in ('jellyfin', 'music_assistant'):
        return 'Library'
    if music.get('source_id') in ('twitch-channel', 'youtube-video') or music.get('resolver'):
        return 'Live channel'
    if music.get('kind') == 'local':
        return 'Local sound'
    return 'Live radio'


def can_skip(snapshot):
    """Whether Next track exists: the same rule MPRIS uses (never live radio)."""
    import session_service
    return bool(session_service.mpris_values(snapshot)['CanGoNext'])


def can_feedback(snapshot):
    """More / Less like this exists only while a generated library station has played a track."""
    station = snapshot.get('station') or {}
    return bool(station.get('explanation') is not None and station.get('recent'))


def _layer(snapshot, name):
    return (snapshot.get('layers') or {}).get(name) or {}


def _playing(layer):
    return layer.get('status') == 'Playing'


def now_line(snapshot):
    active = snapshot.get('active') or {}
    music = _layer(snapshot, 'music')
    current = (snapshot.get('station') or {}).get('current') or {}
    title = current.get('name') or music.get('title') or ''
    other = current.get('artist') or music.get('artist') or ''
    source = music.get('station') or music.get('name') or (active.get('music') or {}).get('name') or ''
    primary = title or source or active.get('name') or ''
    secondary = other or (source if source and source != primary else '')
    return primary, secondary


def same_text(a, b):
    return bool(a and b) and a.strip().casefold() == b.strip().casefold()


def layer_summary(snapshot, room=''):
    """Names of what is sounding, for the Mix button: Piano · Rain on glass · Scene (or Music paused · Rain on
    glass while only the music is paused). A layer named like the
    ``room`` title above it is called by its kind (Music) rather than repeating the name."""
    parts = []
    music, ambience, picture = (_layer(snapshot, name) for name in LAYER_ORDER)
    active = snapshot.get('active') or {}
    # With one layer paused while another plays, the paused one says so: "Music paused · Rain on glass".
    partial = _playing(music) or _playing(ambience)
    if music.get('status') in ('Playing', 'Paused'):
        named = music.get('station') or music.get('name') or (active.get('music') or {}).get('name')
        parts.append(MUSIC + ' paused' if partial and not _playing(music) else
                     MUSIC if not named or same_text(named, room) else named)
    if ambience.get('status') in ('Playing', 'Paused') and ambience.get('kind', 'local') != 'none':
        named = ambience.get('name') or ambience.get('title')
        parts.append(AMBIENCE + ' paused' if partial and not _playing(ambience) else
                     AMBIENCE if not named or same_text(named, room) else named)
    if picture.get('status') in ('Playing', 'Paused'):
        parts.append(SCENE)
    return ' · '.join(parts) if parts else 'Nothing playing'


def room_state(snapshot):
    """'playing' | 'paused' | 'idle' for the single play/pause control: the same rule as MPRIS PlaybackStatus.

    While anything is audible the room shows Pause (Pause quiets everything audible), even with one layer
    paused on its own; with nothing audible, a paused layer or a resume offer shows Play."""
    layers = [_layer(snapshot, name) for name in ('music', 'atmosphere')]
    video = snapshot.get('video') if isinstance(snapshot.get('video'), dict) else {}
    if any(_playing(layer) for layer in layers) or video.get('status') == 'Playing':
        return 'playing'     # a watched video is part of the room: Pause pauses it too
    if snapshot.get('resume_offer') or any(layer.get('status') == 'Paused' for layer in layers) \
            or video.get('status') == 'Paused':
        return 'paused'
    return 'idle'


def failed_elsewhere(snapshot):
    """Whether the music error belongs to a start of another room that failed while this one kept playing.
    That failure is told on the start card, named after the room tried; it is not this room's music failing."""
    entry = snapshot.get('entry') or {}
    active = snapshot.get('active') or {}
    error = (snapshot.get('errors') or {}).get('music')
    return bool(entry.get('state') == 'failed' and error and entry.get('error') == error and active
                and entry.get('kept') == active.get('name') and entry.get('name') != active.get('name')
                and _playing(_layer(snapshot, 'music')))


def start_outcome(snapshot, pending):
    """How a start the window sent ended, from the controller's ``entry``: ('started', None), ('failed', error)
    or None while it cannot tell yet. ``pending`` holds the start's ``id`` (from the reply), or the entry id and
    music error seen before it was sent when the reply carried no id."""
    entry = snapshot.get('entry') or {}
    if snapshot.get('transition'):
        return None
    if pending.get('id') is not None:
        if entry.get('id') != pending['id']:
            return ('started', None) if isinstance(entry.get('id'), int) and entry['id'] > pending['id'] else None
    elif entry.get('id') == pending.get('entry_before') or not entry:
        return ('started', None) if pending.get('seen_transition') else None
    if entry.get('state') == 'failed':
        return 'failed', entry.get('error') or 'The music could not start'
    # 'started', or still 'connecting' with no transition: Quiet, Stop or another start interrupted it.
    return 'started', None


def room_badge(snapshot):
    """One word or two for the active room on Rooms (its card and the hero): what it is doing, not only
    that it is the room you are in. A room whose music failed, or that is paused, never reads "Playing"."""
    state = room_state(snapshot)
    if state == 'playing':
        return 'Playing'
    if state == 'paused':
        return 'Paused'
    if station_end(snapshot):
        return 'Ended'
    if (snapshot.get('errors') or {}).get('music') and not failed_elsewhere(snapshot):
        return 'Couldn’t start'
    return 'Not playing'


def presenter_station(snapshot):
    """Whether the presenter's controls can act: it speaks only between the tracks of a saved station."""
    station = snapshot.get('station') if isinstance(snapshot.get('station'), dict) else {}
    definition = station.get('definition') if isinstance(station.get('definition'), dict) else {}
    saved = {item.get('id') for item in snapshot.get('stations') or [] if isinstance(item, dict)}
    return bool(definition.get('id') and definition['id'] in saved)


def station_end(snapshot):
    """The banner for a station that played its last track and stopped there, or None. It is not a failure: Now says
    that it ended and why, and Continue on phone stays (PHC criterion 19)."""
    import desktop_link
    if not desktop_link.station_ended(snapshot):
        return None
    definition = (snapshot.get('station') or {}).get('definition') or {}
    name = str(definition.get('name') or 'The station')
    generated = (definition.get('generation') or {}).get('kind') == 'audiomuse'
    if generated:
        detail = ('It played its last track and nothing similar was left to add here. Continue on phone keeps '
                  'finding similar music there.')
    elif definition.get('end_policy') == 'repeat':
        detail = 'It played its last track and could not start again.'
    else:
        detail = 'It played its last track and stops there, as it is set to. Play the station again to hear it from the start.'
    return {'layer': 'music', 'title': name + ' has ended', 'detail': detail, 'error': '', 'ended': True}


def finite_music(snapshot):
    """Where music that ends by itself is (a library track, album or playlist played without a station): 'last'
    while its last item plays, 'ended' once that reached its end, None for anything else. Now offers "Keep it
    going" in both (AMB criteria 8 and 9)."""
    snapshot = snapshot or {}
    music = (snapshot.get('active') or {}).get('music') or {}
    reference = music.get('reference') if isinstance(music.get('reference'), dict) else {}
    if snapshot.get('station') or music.get('station') or reference.get('provider') != 'jellyfin':
        return None
    queue = music.get('queue') if isinstance(music.get('queue'), list) else []
    index = music.get('queue_index', 0)
    if isinstance(index, int) and not isinstance(index, bool) and index + 1 < len(queue):
        return None
    layer = _layer(snapshot, 'music')
    if (snapshot.get('media') or {}).get('eof_reached') is True and not _playing(layer):
        return 'ended'
    return 'last' if layer.get('status') in ('Playing', 'Paused') else None


def music_end(snapshot):
    """The banner for finite music that reached its end with nothing pressed, or None. It is not a failure: Now
    says that the music ended, the room stays, and Keep it going is one press away."""
    if finite_music(snapshot) != 'ended':
        return None
    music = (snapshot.get('active') or {}).get('music') or {}
    whole = music.get('collection_reference') if isinstance(music.get('collection_reference'), dict) else music.get('reference') or {}
    name = str(whole.get('name') or music.get('name') or 'The music')
    return {'layer': 'music', 'title': 'The music has ended', 'error': '', 'ended': True, 'keep_going': True,
            'detail': '%s played to its end. The room stays as it is; Keep it going plays more like it.' % name}


def failure(snapshot):
    """One banner for the highest-priority failing layer, or None. A station that ended, or music that reached
    its own end, is told as such."""
    errors = dict(snapshot.get('errors') or {})
    if failed_elsewhere(snapshot):
        errors.pop('music', None)
    ended = station_end(snapshot) or music_end(snapshot)
    if ended and not any(errors.get(name) for name in LAYER_ORDER if name != 'music'):
        return ended
    if ended:
        errors.pop('music', None)
    for name in LAYER_ORDER:
        if errors.get(name):
            break
    else:
        return None
    others = [LAYER_WORDS[other] for other in LAYER_ORDER
              if other != name and _playing(_layer(snapshot, other))]
    if not others:
        keeps = 'Nothing else is playing.'
    elif len(others) == 1:
        keeps = others[0] + ' keeps playing.'
    else:
        keeps = ' and '.join(others) + ' keep playing.'
    return {'layer': name, 'title': LAYER_WORDS[name] + ' couldn’t start', 'detail': keeps,
            'error': str(errors[name])}


def timers(snapshot):
    """Running timers, soonest first, with whole minutes remaining (rounded up)."""
    now = snapshot.get('now')
    result = []
    for kind, ends in (snapshot.get('timers') or {}).items():
        if not isinstance(ends, (int, float)) or not isinstance(now, (int, float)) or ends <= now:
            continue
        minutes = max(1, math.ceil((ends - now) / 60))
        result.append({'kind': kind, 'minutes': minutes, 'ends_at': ends,
                       'label': '%s · %d min' % (TIMER_WORDS.get(kind, kind), minutes)})
    return sorted(result, key=lambda item: item['ends_at'])


def now_model(snapshot):
    """Everything Now shows at rest. None when no room is active."""
    active = snapshot.get('active')
    if not active:
        return None
    primary, secondary = now_line(snapshot)
    return {'name': real_name(active), 'accent': accent(active.get('accent')),
            'chip': source_chip(active), 'line': primary, 'detail': secondary,
            'summary': layer_summary(snapshot), 'state': room_state(snapshot),
            'can_next': can_skip(snapshot), 'can_feedback': can_feedback(snapshot), 'room_volume': snapshot.get('room_volume', 100),
            'failure': failure(snapshot), 'timers': timers(snapshot)}


def mix_rows(snapshot):
    """The three Mix rows with the capabilities each layer actually has."""
    active = snapshot.get('active') or {}
    layers, levels, errors = (snapshot.get(key) or {} for key in ('layers', 'levels', 'errors'))
    attempts = snapshot.get('attempts') or {}
    rows = []
    for name in LAYER_ORDER:
        layer, selection = layers.get(name) or {}, active.get(name) or {}
        status = layer.get('status', 'Stopped')
        closed = status == 'Stopped' or selection.get('kind') == 'none' or selection.get('enabled') is False
        failed = bool(errors.get(name)) and not (name == 'music' and station_end(snapshot))
        if name == 'music':
            source = layer.get('station') or layer.get('name') or selection.get('name') or 'Nothing chosen'
            detail = source_chip(active)
        elif name == 'atmosphere':
            source = layer.get('name') or layer.get('title') or selection.get('name') or 'None'
            kind = layer.get('kind') or selection.get('kind')
            tried = attempts.get(name) if failed and isinstance(attempts.get(name), dict) else None
            if tried:
                # A new choice that did not start is not the room's ambience yet: the row names what was
                # tried (and Try again retries that), not the ambience before it or "None".
                source, kind = tried.get('name') or 'The ambience you chose', tried.get('kind')
            detail = 'Offline sound' if kind == 'local' else 'Stream'
        else:
            source = layer.get('name') or 'Scene'
            detail = ''
        state = 'couldn’t start' if failed else 'ended' if name == 'music' and station_end(snapshot) else 'closed' if closed and name == 'picture' else (
            'stopped' if closed else status.lower())
        row = {'layer': name, 'title': LAYER_WORDS[name], 'source': source, 'detail': detail,
               'state': state, 'failed': failed, 'closed': closed, 'error': errors.get(name) if failed else None}
        if name in ('music', 'atmosphere'):
            level = levels.get(name)
            row.update(level=level if isinstance(level, (int, float)) else selection.get('volume', 50),
                       muted=bool(layer.get('muted', selection.get('muted'))),
                       can_next=(can_skip(snapshot) if name == 'music' else bool(layer.get('can_next'))))
        if name == 'atmosphere':
            row.update(outdoor=bool(layer.get('outdoor') or selection.get('outdoor')),
                       window=layer.get('window_open', selection.get('window_open', 35)))
        if name == 'picture':
            row.update(placement=layer.get('placement') or selection.get('placement') or '9',
                       moving=not (selection.get('still') or layer.get('still')))
        rows.append(row)
    return rows


def scene_assets(active, presets):
    """Still art and reviewed loop for the active room's scene, if it has them."""
    preset_id = ((active or {}).get('picture') or {}).get('preset_id')
    preset = next((item for item in presets if item.get('id') == preset_id), {})
    return {'id': preset.get('id') or preset_id,
            'still': preset.get('still_url') or (active or {}).get('poster_path') or preset.get('poster_path'),
            'poster': (active or {}).get('poster_path') or preset.get('poster_path'),
            'loop': preset.get('url') if preset.get('kind') == 'local' else None}


GENERIC_NAMES = frozenset({'', 'your listening room', 'listening room', 'untitled'})
UNNAMED_ROOM = 'The quiet room'


def generic_name(name):
    """True for a name that says nothing about the room (empty, or the placeholder earlier versions saved)."""
    return (name if isinstance(name, str) else '').strip().lower() in GENERIC_NAMES


def real_name(room, catalogue=()):
    """A room's name, which is its own (AMB criteria 3 and 5): never the track, the station or the radio that
    plays in it. A room that carries no name of its own (saved by an earlier version) is named after the
    catalogue room it was made from or whose scene it shows, else "The quiet room"."""
    room = room or {}
    if not generic_name(room.get('name')):
        return room['name']
    scene = (room.get('picture') or {}).get('preset_id') if isinstance(room.get('picture'), dict) else None
    for entry in catalogue or ():
        if entry.get('id') and entry.get('id') == room.get('room_id') and not generic_name(entry.get('name')):
            return entry['name']
    for entry in catalogue or ():
        if scene and entry.get('view_id') == scene and not generic_name(entry.get('name')):
            return entry['name']
    return UNNAMED_ROOM


def shown_name(snapshot, catalogue=()):
    """The active room's title: its own name."""
    return real_name((snapshot or {}).get('active'), catalogue)


def now_text(snapshot, catalogue=()):
    """(name, line, detail) for Now: the room's own name, and what plays as the line under it (never the same
    words twice)."""
    name = shown_name(snapshot, catalogue) or ''
    return (name,) + without_name(name, *now_line(snapshot))


def without_name(name, line, detail):
    """(line, detail) under a title ``name``, dropping whichever just repeats it."""
    if same_text(detail, name):
        detail = ''
    if same_text(line, name):
        line, detail = detail, ''
    return line, detail


def suggested_name(snapshot, catalogue=()):
    """What Save as my room offers: the room's own name."""
    return real_name((snapshot or {}).get('active'), catalogue)


def fallback_scene(snapshot, presets, catalogue=()):
    """Art for a room with no scene of its own: the last room's scene, else the first room that has art."""
    last = (snapshot or {}).get('last_session') or {}
    assets = scene_assets(last, presets) if last else {}
    if assets.get('still') or assets.get('loop'):
        return dict(assets, loop=None)
    for room in catalogue or ():
        preset = next((item for item in presets if item.get('id') == room.get('view_id')), {})
        still = preset.get('still_url') or room.get('poster_path')
        if still:
            return {'still': still, 'poster': room.get('poster_path') or still, 'loop': None}
    return {'still': None, 'poster': None, 'loop': None}


def motion_allowed(snapshot, animations_enabled=True):
    settings = snapshot.get('settings') or {}
    picture = (snapshot.get('active') or {}).get('picture') or {}
    return bool(animations_enabled and not settings.get('reduced_motion')
                and not settings.get('still') and not picture.get('still'))


_TECHNICAL = re.compile(r'\[Errno|Errno \d|Traceback|Exception|[A-Z][a-z]+Error\b|\bErr\w*:|0x[0-9a-f]{4,}|'
                        r'(^|\s)/\S+|\b(?:file|line) \d+|[{}<>]')


def plain_error(error):
    """A controller or socket error in words a listener can act on; never the raw cause."""
    text = str(error or '').strip()
    low = text.lower()
    if not text:
        return 'Something went wrong. Try again.'
    if 'errno' in low or 'refused' in low or 'no such file' in low or 'broken pipe' in low or 'unreachable' in low:
        return 'The room service did not answer. Try again in a moment.'
    if 'timed out' in low or 'timeout' in low or 'took too long' in low:
        return 'It took too long to connect.'
    if _TECHNICAL.search(text) or len(text) > 160:
        return 'Something went wrong. Try again, or open Details to see why.'
    return text


def start_error(error):
    """Why a room's music did not start. The controller answered, so a refused connection is the stream's."""
    plain = plain_error(error)
    return 'Its music couldn’t start: it could not connect.' if plain.startswith('The room service') else plain


def error_details(error):
    """The raw cause, for a Details expander, or '' when the plain sentence already says it all."""
    text = str(error or '').strip()
    return text if text and text != plain_error(text) else ''


def hyprland(environ=None):
    """True inside a Hyprland session: scene placement (workspace, on top, small) needs its hyprctl."""
    import os
    return bool((os.environ if environ is None else environ).get('HYPRLAND_INSTANCE_SIGNATURE'))


def _music_identity(music):
    music = music or {}
    station = music.get('station') if isinstance(music.get('station'), dict) else None
    if station:
        return ('station', station.get('id'))
    reference = music.get('reference') if isinstance(music.get('reference'), dict) else None
    if reference:
        return ('reference', reference.get('provider'), reference.get('id'))
    return ('source', music.get('source_id') or music.get('url'))


def room_base(snapshot, catalogue=()):
    """The saved room or catalogue room the active room was entered from, or None for an ad-hoc room."""
    active = (snapshot or {}).get('active') or {}
    variant = active_variant(snapshot)
    if variant is not None:
        return {'name': variant.get('name'), 'music': variant.get('music') or {}}
    room = next((item for item in catalogue or () if item.get('id') == active.get('room_id')), None)
    if room is not None and room.get('source_id'):
        return {'name': room.get('name'), 'music': {'source_id': room['source_id']}}
    return None


def room_changed(snapshot, catalogue=()):
    """True when Tune in (or Change…) replaced the music of a saved or catalogue room, or Show as
    scene replaced its picture with a link."""
    active = (snapshot or {}).get('active')
    base = room_base(snapshot, catalogue) if active else None
    return bool(base and (_music_identity(active.get('music')) != _music_identity(base['music'])
                          or scene_changed(snapshot, catalogue)))


def scene_changed(snapshot, catalogue=()):
    """Show as scene put a linked video in the picture layer of a saved or catalogue room."""
    active = (snapshot or {}).get('active') or {}
    picture = active.get('picture') if isinstance(active.get('picture'), dict) else {}
    if picture.get('preset_id') != 'pasted-link':
        return False
    variant = active_variant(snapshot)
    if variant is not None:
        saved = variant.get('picture') if isinstance(variant.get('picture'), dict) else {}
        return (saved.get('preset_id'), saved.get('url')) != ('pasted-link', picture.get('url'))
    return room_base(snapshot, catalogue) is not None


def ad_hoc(snapshot, catalogue=()):
    """An active room started from Listen with no room behind it (no saved room, no catalogue room)."""
    active = (snapshot or {}).get('active')
    return bool(active) and room_base(snapshot, catalogue) is None and not active.get('room_id')
