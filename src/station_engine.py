"""Saved station intent and bounded, provider-neutral programming state.

Only user-approved sources are used. Provider resolution is supplied by the
caller; prepared URLs and credentials never belong in this durable model.
"""
import copy
import hashlib
import math
import random
import re
import secrets
import urllib.parse

import listening_hub as hub
import presenter

MAX_QUEUE = 8
MAX_RECENT = 40
MAX_SOURCES = 20
MAX_SEQUENCE = 200          # tracks a station that plays in order can name
MAX_CONTINUATION = 400      # related music a station keeps in hand; the oldest unplayed goes first
PREFERENCES = ('energy', 'familiarity', 'speech', 'stay_close')
# Library items a station can start from: a track, an album or a playlist plays its own tracks (then related music);
# a genre or an artist plays Jellyfin's Instant Mix of it. `type` is Jellyfin's BaseItemKind.
LIBRARY_TYPES = ('Audio', 'Playlist', 'MusicAlbum', 'MusicGenre', 'MusicArtist')
MIX_TYPES = ('MusicGenre', 'MusicArtist')
# A song, an album or a playlist goes on with related music after its own tracks (STS criterion 15); a genre's or an
# artist's Instant Mix is related music already.
CONTINUING_TYPES = ('Audio', 'MusicAlbum', 'Playlist')


def goes_on(station, reference):
    """Whether a station playing from `reference` goes on with related music after the reference's own tracks:
    a collection station of a song, an album or a playlist (STS criterion 15)."""
    return ((station.get('generation') or {}).get('kind', 'collection') == 'collection'
            and isinstance(reference, dict) and reference.get('type') in CONTINUING_TYPES)
# What a station that plays in order can hold: a track, or an album or a playlist, whose tracks keep their own order.
SEQUENCE_TYPES = ('Audio', 'MusicAlbum', 'Playlist')
VIDEO_ID = re.compile(r'[A-Za-z0-9_-]{11}')


def in_order(station):
    """Whether a station plays its sources one after another, in the order given."""
    return ((station or {}).get('generation') or {}).get('kind') == 'sequence'


def video_url(identity):
    return 'https://www.youtube.com/watch?v=' + identity


def track(source):
    """The item a source of a station that plays in order stands for: its library reference, or a YouTube video as
    a reference of its own ('provider': 'youtube'). None when it is neither (a stream or a channel has no end)."""
    source = source if isinstance(source, dict) else {}
    reference = source.get('reference')
    if isinstance(reference, dict):
        return copy.deepcopy(reference) if reference.get('type') in SEQUENCE_TYPES else None
    try:
        identity = hub.youtube_video_url(source.get('url'))[-11:]
    except (hub.HubError, ValueError, TypeError, AttributeError):
        return None
    item = {'provider': 'youtube', 'id': identity, 'type': 'Audio',
            'name': hub.clean(source.get('name'))[:300] or 'YouTube video'}
    if source.get('artist'):
        item['artist'] = hub.clean(source['artist'])[:300]
    return item


PREFERENCE_VALUES = {'energy': ('Any', 'Low', 'High'), 'familiarity': ('Any', 'Familiar', 'New'),
                     'speech': ('Any', 'Less speech', 'Speech welcome', 'Likely instrumental', 'Strict instrumental'),
                     'stay_close': ('Any', 'Stay close', 'Explore')}


def _source(value):
    if not isinstance(value, dict):
        raise ValueError('Choose a supported station source')
    result = {k: copy.deepcopy(value[k]) for k in ('source_id', 'id', 'name', 'url', 'resolver', 'reference', 'kind') if k in value}
    if isinstance(value.get('artist'), str) and value.get('url'):
        result['artist'] = hub.clean(value['artist'])[:300]
    reference = result.get('reference')
    if reference:
        if not isinstance(reference, dict) or reference.get('provider') != 'jellyfin' or not reference.get('id'):
            raise ValueError('Choose a Jellyfin library item or direct source')
        if (not isinstance(reference.get('id'), str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,160}', reference['id'])
                or reference.get('type') not in LIBRARY_TYPES):
            raise ValueError('Choose a valid Jellyfin library item')
        result['reference'] = {'provider': 'jellyfin', 'id': reference['id'], 'type': reference['type']}
        for key in ('name', 'artist', 'album'):
            if isinstance(reference.get(key), str):
                result['reference'][key] = hub.clean(reference[key])[:300]
        result.pop('url', None)
    elif result.get('url'):
        if not hub.valid_url(result['url']):
            raise ValueError('Choose a valid public stream URL')
        query = urllib.parse.urlsplit(result['url']).query
        if (hub.private_favorite(result)
                or any(term in key.casefold() for key, _ in urllib.parse.parse_qsl(query) for term in ('token', 'auth', 'key', 'secret', 'signature', 'password', 'credential'))):
            raise ValueError('Save private streams as a favorite before adding them to a station')
    elif not (result.get('source_id') or result.get('id')):
        raise ValueError('Choose a supported station source')
    return result


def may_leave(source):
    """Decision 4: whether a station source may reach a stream that another device or person hears.

    Only the owner's library leaves the machine. YouTube, Twitch and any other stream or resolver
    source stay local layers. Whether a source can be played is a separate check.
    """
    reference = (source or {}).get('reference')
    return bool(isinstance(reference, dict) and reference.get('provider') == 'jellyfin' and reference.get('id')
                and not (source or {}).get('url') and not (source or {}).get('resolver'))


def normalize(value):
    if not isinstance(value, dict):
        raise ValueError('Station must be an object')
    name = hub.clean(value.get('name'))
    if not name:
        raise ValueError('Name your station')
    sources = value.get('sources')
    fallbacks = value.get('fallbacks', [])
    ordered = isinstance(value.get('generation'), dict) and in_order(value)
    limit = MAX_SEQUENCE if ordered else MAX_SOURCES
    if not isinstance(sources, list) or not 1 <= len(sources) <= limit or not isinstance(fallbacks, list) or len(fallbacks) > 20:
        raise ValueError('Choose one or more station sources')
    prefs = value.get('preferences') or {}
    if not isinstance(prefs, dict):
        raise ValueError('Station preferences must be an object')
    clean_prefs = {}
    for key in PREFERENCES:
        if key in prefs:
            val = prefs[key]
            if not isinstance(val, str) or val not in PREFERENCE_VALUES[key]:
                raise ValueError('Invalid station preference')
            clean_prefs[key] = val
    # Presenter preferences stay with the station's intent, never with prepared audio.
    presenter_settings = presenter.preferences(value.get('presenter'))
    clips = prefs.get('presenter_clips', value.get('presenter_clips')) or []
    if not isinstance(clips, list) or len(clips) > 20:
        raise ValueError('Presenter clips must be a list')
    clean_clips = []
    for clip in clips:
        if (not isinstance(clip, dict) or not isinstance(clip.get('source'), str)
                or not clip['source'].strip() or not isinstance(clip.get('audio'), str)
                or not clip['audio'] or clip.get('allowed_placement') != 'between_tracks'
                or (clip.get('expires_at') is not None and (isinstance(clip['expires_at'], bool)
                    or not isinstance(clip['expires_at'], (int, float))))):
            raise ValueError('Choose a valid presenter clip')
        clean_clips.append({key: copy.deepcopy(clip[key]) for key in
                            ('source', 'audio', 'allowed_placement', 'expires_at', 'text') if key in clip})
    if clean_clips:
        clean_prefs['presenter_clips'] = clean_clips
    primary_speech = value.get('speech', False)
    if not isinstance(primary_speech, bool):
        raise ValueError('Station speech marker must be on or off')
    policy = value.get('end_policy', 'stop')
    if policy not in ('stop', 'repeat'):
        raise ValueError('Choose stop or repeat for the station end')
    arc = value.get('arc', 'none')
    if arc not in ('none', 'wind_down', 'rise'):
        raise ValueError('Choose a supported program arc')
    identity = value.get('id') or name_identity(name)
    if not isinstance(identity, str) or len(identity) > 100 or not identity:
        raise ValueError('Invalid station identity')
    generation = value.get('generation') or {'kind': 'collection'}
    if not isinstance(generation, dict) or generation.get('kind') not in ('collection', 'audiomuse', 'sequence'):
        raise ValueError('Choose a supported station generator')
    if ordered and not all(track(source) for source in sources):
        raise ValueError('A station that plays in order takes library tracks, albums, playlists and YouTube videos')
    return {'id': identity, 'name': name, 'sources': [_source(s) for s in sources],
            'fallbacks': [_source(s) for s in fallbacks], 'preferences': clean_prefs,
            'end_policy': policy, 'arc': arc, 'generation': {'kind': generation['kind']},
            'presenter': presenter_settings, 'speech': primary_speech}


def name_identity(name):
    """The identity a station gets from its name when it carries none: two stations saved under one name are one
    station, so a save under a name already taken replaces it (callers ask or rename first)."""
    return 'station-' + hashlib.sha256(name.encode()).hexdigest()[:16]




RUN_PREFIX = 'run-'


def run_identity():
    """The identity of an unsaved run (STS decision 4): its own, so nothing a saved station keeps (what it learned,
    its history) is shared with a run or a later station of the same name."""
    return RUN_PREFIX + secrets.token_hex(8)


def is_run(station):
    return isinstance(station, dict) and str(station.get('id') or '').startswith(RUN_PREFIX)


def same_station(station, stations):
    """The saved station a save of ``station`` would replace or duplicate: the one with its identity (its own, or
    the one its name gives), else one with the same name. None when it would be new."""
    name = hub.clean((station or {}).get('name')) or ''
    identity = (station or {}).get('id')
    saved = [item for item in stations or [] if isinstance(item, dict)]
    found = next((item for item in saved if item.get('id') == identity), None) if identity else None
    return found or next((item for item in saved if str(item.get('name') or '').casefold() == name.casefold()), None)


def beside(station, stations):
    """``station`` as it is saved to stand beside ``stations``, replacing none of them: a name already taken gets
    a number ("Evening 2"), and the identity is one no saved station has. A station that carries an identity
    (an edit of a saved one) is returned as it is."""
    if not isinstance(station, dict) or station.get('id'):
        return station
    saved = [item for item in stations or [] if isinstance(item, dict)]
    names = {str(item.get('name') or '').casefold() for item in saved}
    taken = {item.get('id') for item in saved}
    base = hub.clean(station.get('name')) or 'Station'
    name, number = base, 1
    while name.casefold() in names:
        number += 1
        name = '%s %d' % (base, number)
    identity, salt = name_identity(name), 0
    while identity in taken:      # a renamed station still holds the identity of its first name
        salt += 1
        identity = name_identity('%s\n%d' % (name, salt))
    return dict(station, name=name, id=identity)


def identity(item):
    return (item.get('provider'), item.get('id'), item.get('type'))


def instrumental_score(metadata):
    if not metadata or not metadata.get('audio_sha256'):
        return None
    for feature in reversed(metadata.get('features', [])):
        value = feature.get('value')
        if (feature.get('name') == 'instrumental score'
                and feature.get('provider') == 'Essentia MTG'
                and isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value) and 0 <= value <= 1):
            return value
    return None


class Program:
    """In-memory queue; refills select from the chosen collection, then from its continuation.

    `continuation` is related music (AudioMuse's similar tracks or Jellyfin's Instant Mix of the seed) that the
    station goes on with once its own tracks are used, so no station ends after its seed. It never repeats the seed.
    `continue_from` names what to ask for it next; the session asks while the last known track plays
    (`wants_more`) and again from the latest aired track whenever what it found runs out (`go_on_with`).
    `run` tells one start of a station from another; copies of a program share it.
    """
    def __init__(self, station, candidates, seed=None, trusted_resolver=None, continuation=None):
        self.station = normalize(station)
        self.trusted_resolver = trusted_resolver
        self.candidates = [copy.deepcopy(x) for x in candidates if isinstance(x, dict)]
        own = {identity(x) for x in self.candidates}
        self.continuation = [copy.deepcopy(x) for x in continuation or [] if isinstance(x, dict) and identity(x) not in own]
        self.random = random.Random(seed)
        self.queue = []
        self.override = None
        self.recent = []
        self.played = []
        self.older = {'recent': [], 'played': []}   # what left those two windows last, for `not_aired` to bring back
        self.picked = 0                             # how many picks `next` has given, taken back or not
        self.origins = {}         # identity -> index of its source, for a station that plays in order
        self.consumed = set()
        self.liked_artists = set()
        self.disliked = set()
        self.hold = False
        self.replay = None
        self.continue_from = None
        self.run = secrets.token_hex(8)
        self.refill()

    def go_on_from(self, reference, seeds):
        """Go on with related music after the seed: `reference` is asked for its Instant Mix, `seeds` (tracks) for
        AudioMuse's similar music."""
        self.continue_from = {'reference': copy.deepcopy(reference), 'seeds': copy.deepcopy(list(seeds)[:3])}

    def wants_more(self):
        """Whether nothing known is left after what plays and the continuation is still to be asked for (it is
        asked before any repeat)."""
        return self.continue_from is not None and self.override is None and not self.queue and self.replay is None

    def go_on_with(self, items):
        """Take the related music that was asked for. What is new joins the continuation, and the next request starts
        from the latest aired track; True when something new came. Nothing new ends the continuation."""
        known = {identity(x) for x in self.candidates + self.continuation} | self.consumed
        new = []
        for item in items or []:
            if isinstance(item, dict) and identity(item) not in known:
                known.add(identity(item))
                new.append(copy.deepcopy(item))
        if not new:
            self.continue_from = None
            return False
        self.continuation = (self.continuation + new)[-MAX_CONTINUATION:]
        self.continue_from['latest'] = True
        self.refill()
        return True

    def asking(self):
        """What to ask for the continuation now: the seed first, then the latest aired tracks."""
        aired = [x for x in self.played if isinstance(x, dict) and x.get('type') == 'Audio']
        if self.continue_from.get('latest') and aired:
            return {'reference': copy.deepcopy(aired[-1]), 'seeds': copy.deepcopy(aired[-3:][::-1])}
        return copy.deepcopy({key: self.continue_from[key] for key in ('reference', 'seeds')})

    def follow_sources(self, origins, start=None):
        """For a station that plays in order: `origins` is the source each candidate comes from. With `start`, a source
        index, it begins with that source's first track; what comes before it counts as played."""
        keys = [identity(x) for x in self.candidates]
        self.origins = {}
        for key, origin in zip(keys, origins):
            self.origins.setdefault(key, origin)
        first = next((n for n, origin in enumerate(origins) if origin >= start), None) if start else None
        if first is not None:
            self.consumed |= set(keys[:first]) - set(keys[first:])
            self.retune()

    def source_of(self, item):
        """The index of the source `item` comes from in a station that plays in order, or None."""
        return self.origins.get(identity(item)) if isinstance(item, dict) else None

    def start_at(self, item):
        """Go on from `item` of a station that plays in order: what comes before it counts as played."""
        keys = [identity(x) for x in self.candidates]
        if isinstance(item, dict) and identity(item) in keys:
            self.consumed |= set(keys[:keys.index(identity(item))])
            self.retune()

    def _metadata(self, item):
        if self.trusted_resolver is None:
            return None
        try:
            return self.trusted_resolver(item)
        except (ValueError, OSError, RuntimeError):
            return None

    def _eligible(self, item):
        if self.station['preferences'].get('speech') != 'Strict instrumental':
            return True
        metadata = self._metadata(item) or {}
        return (metadata.get('review') or {}).get('classification') == 'instrumental'

    def __deepcopy__(self, memo):
        result = object.__new__(type(self))
        memo[id(self)] = result
        for key, value in self.__dict__.items():
            setattr(result, key, value if key == 'trusted_resolver' else copy.deepcopy(value, memo))
        return result

    def refill(self):
        if self.replay is not None:
            count = MAX_QUEUE - len(self.queue)
            while self.replay and count:
                item = self.replay.pop(0)
                if self._eligible(item):
                    self.queue.append(item)
                    count -= 1
            return
        self.queue.extend(self._ranked(self.candidates)[:MAX_QUEUE - len(self.queue)])
        if len(self.queue) < MAX_QUEUE and self.continuation:
            self.queue.extend(self._ranked(self.continuation)[:MAX_QUEUE - len(self.queue)])

    def seed_left(self):
        """Whether a track of the station's own seed is queued (not only its continuation)."""
        own = {identity(x) for x in self.candidates}
        return any(identity(x) in own for x in self.queue)

    def _ranked(self, pool):
        """Copies of the unused, allowed items of `pool`, best first for the station's preferences; a station that
        plays in order keeps the order of `pool`."""
        used = self.consumed | {identity(x) for x in self.queue}
        strict = self.station['preferences'].get('speech') == 'Strict instrumental'
        choices = [x for x in pool if identity(x) not in used and identity(x) not in self.disliked
                   and (not strict or self._eligible(x))]
        if in_order(self.station):
            return copy.deepcopy(choices[:MAX_QUEUE])
        self.random.shuffle(choices)
        prefs = self.station['preferences']
        def labels(item):
            return {x.casefold() for field in ('genres', 'tags')
                    for x in (item.get(field) if isinstance(item.get(field), list) else []) if isinstance(x, str)}
        def score(item):
            artist = str(item.get('artist') or '').casefold()
            genres = labels(item)
            current_genres = labels(self.recent[-1]) if self.recent else set()
            played_before = bool(item.get('favorite') is True or (isinstance(item.get('play_count'), int) and item['play_count'] > 0)
                                 or (artist and any(str(x.get('artist') or '').casefold() == artist for x in self.played)))
            value = 0
            if artist and artist in self.liked_artists:
                value += 2
            if prefs.get('familiarity') == 'Familiar' or prefs.get('stay_close') == 'Stay close':
                value += int(played_before)
            elif prefs.get('familiarity') == 'New' or prefs.get('stay_close') == 'Explore':
                value -= int(played_before)
            if prefs.get('stay_close') == 'Stay close':
                value += int(bool(genres & current_genres))
            elif prefs.get('stay_close') == 'Explore':
                value -= int(bool(genres & current_genres))
            metadata = self._metadata(item) or {}
            estimates = [f for f in metadata.get('features', []) if f.get('name') == 'energy'
                         and (f.get('confidence') is None or (isinstance(f.get('confidence'), (int, float)) and f['confidence'] >= 0.8))]
            energy = estimates[-1].get('value') if estimates else None
            if isinstance(energy, (int, float)) and not isinstance(energy, bool):
                value += energy if prefs.get('energy') == 'High' else -energy if prefs.get('energy') == 'Low' else 0
            if prefs.get('speech') == 'Likely instrumental':
                estimate = instrumental_score(metadata)
                if estimate is not None:
                    value += 2 * estimate - 1
            if isinstance(item.get('speech'), bool) and prefs.get('speech') == 'Less speech':
                value -= int(item['speech'])
            elif prefs.get('speech') == 'Less speech' and genres & {'spoken word', 'podcast', 'audiobook'}:
                value -= 1
            return value
        choices.sort(key=score, reverse=True)
        return copy.deepcopy(choices[:MAX_QUEUE])

    def explain(self, item):
        metadata = self._metadata(item) or {}
        preferences = self.station['preferences']
        reasons = []
        if (metadata.get('review') or {}).get('classification') == 'instrumental':
            reasons.append('Human-reviewed instrumental recording; playback checks the audio again')
        if preferences.get('speech') == 'Likely instrumental' and instrumental_score(metadata) is not None:
            reasons.append('Ranking uses a whole-recording instrumental model score; it is an uncalibrated estimate, not a review')
        energy = [f for f in metadata.get('features', []) if f.get('name') == 'energy']
        if preferences.get('energy') in ('Low', 'High') and energy:
            reasons.append('Energy preference uses a raw audio measurement; subjective energy and confidence are unknown')
        if preferences.get('familiarity') in ('Familiar', 'New'):
            reasons.append('Familiarity uses favorites and listening history')
        if not reasons:
            reasons.append('Selected from the chosen library collection')
        return reasons

    def retune(self):
        """Reconsider future items, without interrupting the current track."""
        if self.replay is None:
            self.queue = []
            self.refill()

    def feedback(self, rating):
        if not self.recent or rating not in ('more', 'less'):
            raise ValueError('Choose more or less for the current track')
        current = self.recent[-1]
        if rating == 'less':
            self.disliked.add(identity(current))
        elif current.get('artist'):
            self.liked_artists.add(str(current['artist']).casefold())
        self.retune()

    def next(self):
        if self.override is not None:
            item, self.override = self.override, None
            if not self._eligible(item):
                return self.next()
            self.consumed.add(identity(item))
            self._pick(item)
            return item
        if not self.queue and self.station['end_policy'] == 'repeat':
            self.recent = []
            self.older['recent'] = []
            self.consumed = set()
            self.refill()
        if not self.queue:
            return None
        item = self.queue.pop(0)
        if not self._eligible(item):
            self.consumed.add(identity(item))
            return self.next()
        self.consumed.add(identity(item))
        self._pick(item)
        if not self.hold and len(self.played) % 3 == 0:
            arc = self.station.get('arc')
            if arc in ('wind_down', 'rise'):
                self.station['preferences']['energy'] = 'Low' if arc == 'wind_down' else 'High'
                self.retune()
        self.refill()
        return item

    def _pick(self, item):
        """`item` joins the last MAX_RECENT picks; what that pushes out is kept aside for `not_aired`."""
        self.picked += 1
        for name in ('recent', 'played'):
            kept = getattr(self, name) + [copy.deepcopy(item)]
            self.older[name] = (self.older[name] + kept[:-MAX_RECENT])[-MAX_RECENT:]
            setattr(self, name, kept[-MAX_RECENT:])

    def not_aired(self, item):
        """Take back a pick that never played (it could not be fetched or decoded): it leaves `recent` and `played`,
        so it is neither the track a continuation starts from nor part of the no-repeat window, and the track it
        pushed out of each comes back, so the window still holds MAX_RECENT aired tracks. It stays consumed, so this
        pass of the queue does not offer it again. Call it from the thread that calls `next`."""
        key = identity(item)
        for name in ('recent', 'played'):
            kept = getattr(self, name)
            for index in range(len(kept) - 1, -1, -1):
                if identity(kept[index]) == key:
                    del kept[index]
                    if self.older[name]:
                        kept.insert(0, self.older[name].pop())
                    break

    def play_next(self, item):
        source = _source({'reference': item})
        ref = source['reference']
        if not self._eligible(ref):
            raise ValueError('Strict instrumental requires reviewed instrumental tracks')
        self.queue = [x for x in self.queue if identity(x) != identity(ref)]
        self.override = ref

    def can_next(self):
        if self.continue_from is not None and self.replay is None:
            return True
        if any(self._eligible(x) for x in ([self.override] if self.override is not None else []) + self.queue + (self.replay or [])):
            return True
        if self.replay is not None or self.station['end_policy'] != 'repeat':
            return False
        strict = self.station['preferences'].get('speech') == 'Strict instrumental'
        return any(identity(x) not in self.disliked and
                   (not strict or self._eligible(x))
                   for x in self.candidates + self.continuation)
