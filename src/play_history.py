"""Play history with a mark for who started each play, and the preferences inferred from it.

Every play carries one mark:

* ``chosen``  the desktop listener started it (a room, an album, a track, a station they tuned in);
* ``station`` a station or the presenter started it (the next track of a running station);
* ``other``   someone else started it: an MCP client, or another person.

A track that simply follows in an album or queue keeps the mark of the play before it and is flagged
``continued``, so one chosen album counts once as evidence, not once per track.

Preferences are inferred from **chosen plays only** ("from what I chose"): what a station played, and what somebody
else started, never teach the app the listener's taste. The listener can inspect them (each lists its evidence) and
correct them: ``keep`` pins one, ``remove`` switches it off, and clearing the verdict returns it to what the history
says. A play's mark can be corrected too, and a play can be forgotten. Corrections are stored beside the plays and
survive every later derivation.

The file is ``play-history.json`` in the session's state directory. The first load builds it from the station history
that earlier versions kept in ``session.json`` (which stays where it is, untouched).
"""
import hashlib
import re

MARKS = ('chosen', 'station', 'other')
MARK_WORDS = {'chosen': 'Chosen', 'station': 'Played by a station', 'other': 'Chosen by someone else'}
VERDICTS = ('keep', 'remove')
VERSION = 1
MAX_PLAYS = 5000
INFER_AT = 2          # chosen plays of an artist or genre before it is inferred as a preference
_LINK = re.compile(r'[a-z][a-z0-9+.-]*://|www\.|youtu|twitch', re.I)


class HistoryError(ValueError):
    pass


def _text(value, limit=160):
    return ' '.join(value.split())[:limit] if isinstance(value, str) and value.strip() else None


def _labels(value):
    return [text for text in (_text(x, 60) for x in (value if isinstance(value, list) else [])) if text][:8]


def describe(recipe, may_leave=False):
    """What a session recipe plays, as the fields of a play (no mark yet)."""
    music = recipe.get('music') if isinstance(recipe.get('music'), dict) else {}
    reference = music.get('reference') if isinstance(music.get('reference'), dict) else {}
    station = music.get('station') if isinstance(music.get('station'), dict) else {}
    kind = {'Audio': 'track', 'MusicAlbum': 'album', 'Playlist': 'playlist'}.get(reference.get('type'))
    if not kind:
        kind = 'music' if (reference or music.get('url') or music.get('source_id') not in (None, 'none', 'silence')) else 'room'
    item = None
    if reference.get('id') is not None:
        item = '%s:%s' % (reference.get('provider') or 'library', reference['id'])
    title = _text(reference.get('name')) or (_text(music.get('name')) if kind != 'room' else None)
    return {'kind': kind, 'title': title, 'artist': _text(reference.get('artist')), 'album': _text(reference.get('album')),
            'genres': _labels(reference.get('genres')), 'station': _text(station.get('name')),
            'room': _text(recipe.get('name')), 'room_id': _text(recipe.get('room_id'), 100),
            'source_id': _text(music.get('source_id') or music.get('id'), 100), 'item': item,
            'may_leave': bool(may_leave)}


def _legacy(track, entry, index):
    """A play for one track of the station history that versions before 2.12 kept."""
    station = entry.get('station') if isinstance(entry.get('station'), dict) else {}
    moment = entry.get('time') if isinstance(entry.get('time'), (int, float)) and not isinstance(entry.get('time'), bool) else 0
    fields = describe({'music': {'reference': track, 'station': station, 'source_id': 'library'}},
                      may_leave=track.get('provider') in (None, 'jellyfin', 'library'))
    return dict(fields, id=_identity('legacy', entry.get('id'), index, fields['item']), at=moment, mark='station',
                by=None, continued=False, corrected=False, migrated=True)


def _identity(*parts):
    return hashlib.sha256(repr(parts).encode()).hexdigest()[:12]


def _valid(play):
    return (isinstance(play, dict) and isinstance(play.get('id'), str) and play.get('mark') in MARKS
            and isinstance(play.get('at'), (int, float)) and not isinstance(play.get('at'), bool))


class History:
    """The plays (oldest first) and the listener's corrections. Not thread-safe: the session holds its lock."""

    def __init__(self, stored=None, legacy_station_history=None):
        stored = stored if isinstance(stored, dict) else None
        self.plays, self.verdicts, self.migrated = [], {}, False
        if stored is not None:
            self.plays = [play for play in stored.get('plays') or [] if _valid(play)]
            verdicts = stored.get('verdicts') if isinstance(stored.get('verdicts'), dict) else {}
            self.verdicts = {key: value for key, value in verdicts.items() if isinstance(key, str) and value in VERDICTS}
            self.migrated = True
        else:
            self.migrate(legacy_station_history)

    def migrate(self, station_history):
        """Once: every track the old station history holds becomes a play marked `station`, oldest first. The mark
        is what is known: a station picked each of those tracks. Nothing is removed from the old history."""
        entries = [entry for entry in (station_history if isinstance(station_history, list) else []) if isinstance(entry, dict)]
        for entry in reversed(entries):      # the old list is newest first
            tracks = [track for track in entry.get('tracks') or [] if isinstance(track, dict)]
            self.plays.extend(_legacy(track, entry, index) for index, track in enumerate(tracks))
        self.migrated = True

    def stored(self):
        return {'version': VERSION, 'plays': self.plays, 'verdicts': self.verdicts}

    # ------------------------------------------------------------------------------------------ plays

    def record(self, fields, mark, at, by=None, continued=False):
        if mark not in MARKS:
            raise HistoryError('A play is marked chosen, station or other')
        play = dict(fields, id=_identity(at, len(self.plays), fields.get('item'), fields.get('title'), mark), at=at,
                    mark=mark, by=_text(by, 80) if mark == 'other' else None, continued=bool(continued), corrected=False)
        self.plays.append(play)
        del self.plays[:-MAX_PLAYS]
        return play

    def last(self):
        return self.plays[-1] if self.plays else None

    def find(self, identity):
        play = next((play for play in self.plays if play['id'] == identity), None)
        if play is None:
            raise HistoryError('That play is not in the history')
        return play

    def mark(self, identity, mark):
        """Correct who started a play."""
        if mark not in MARKS:
            raise HistoryError('A play is marked chosen, station or other')
        play = self.find(identity)
        if play['mark'] != mark:
            play.update(mark=mark, corrected=True)
            if mark != 'other':
                play['by'] = None
        return play

    def forget(self, identity):
        play = self.find(identity)
        self.plays.remove(play)
        return play

    def listing(self, limit=100, mark=None):
        """Newest first."""
        if mark is not None and mark not in MARKS:
            raise HistoryError('A play is marked chosen, station or other')
        plays = [play for play in reversed(self.plays) if mark is None or play['mark'] == mark]
        return [dict(play, mark_label=MARK_WORDS[play['mark']]) for play in plays[:max(1, min(int(limit), MAX_PLAYS))]]

    def counts(self):
        return {mark: sum(play['mark'] == mark for play in self.plays) for mark in MARKS}

    # ------------------------------------------------------------------------------------------ preferences

    def preferences(self):
        """Every preference the history supports or the listener ruled on, strongest first. `active` says whether
        the app uses it: inferred from at least INFER_AT chosen plays or kept, and not removed."""
        found = {}
        for play in self.plays:
            if play['mark'] != 'chosen' or play.get('continued'):
                continue
            names = [('artist', play.get('artist'))] + [('genre', genre) for genre in play.get('genres') or []]
            for kind, name in names:
                if not name:
                    continue
                key = '%s:%s' % (kind, name.casefold())
                row = found.setdefault(key, {'key': key, 'kind': kind, 'name': name, 'plays': 0, 'last': 0, 'evidence': []})
                row['plays'] += 1
                row['last'] = max(row['last'], play['at'])
                row['evidence'] = ([{'id': play['id'], 'title': play.get('title'), 'at': play['at']}] + row['evidence'])[:5]
        for key, verdict in self.verdicts.items():
            kind, _, name = key.partition(':')
            found.setdefault(key, {'key': key, 'kind': kind, 'name': name, 'plays': 0, 'last': 0, 'evidence': []})
        rows = []
        for key, row in found.items():
            verdict = self.verdicts.get(key)
            inferred = row['plays'] >= INFER_AT
            if not inferred and verdict is None:
                continue
            rows.append(dict(row, verdict=verdict, inferred=inferred, basis='chosen',
                             active=verdict == 'keep' or (inferred and verdict != 'remove')))
        rows.sort(key=lambda row: (not row['active'], -row['plays'], row['name'].casefold()))
        return rows

    def correct(self, key, verdict):
        """`keep` pins a preference, `remove` switches it off, None returns it to what the history says."""
        if verdict is not None and verdict not in VERDICTS:
            raise HistoryError('A preference is kept, removed or cleared')
        if not isinstance(key, str) or not re.fullmatch(r'(artist|genre):\S.{0,159}', key):
            raise HistoryError('Name a preference as artist:<name> or genre:<name>')
        kind, _, name = key.partition(':')
        key = '%s:%s' % (kind, ' '.join(name.split()).casefold())
        known = {row['key'] for row in self.preferences()}
        if verdict is None:
            self.verdicts.pop(key, None)
        elif verdict == 'remove' and key not in known:
            raise HistoryError('That preference is not in the list')
        else:
            self.verdicts[key] = verdict
        return next((row for row in self.preferences() if row['key'] == key), {'key': key, 'active': False, 'verdict': None})

    def chosen_artists(self):
        """Casefolded artists the app treats as the listener's own taste."""
        return {row['key'].partition(':')[2] for row in self.preferences() if row['active'] and row['kind'] == 'artist'}


def outward(play):
    """A play as it may leave the machine (Decision 4): one from a local-only source keeps its mark and time and
    loses what names the source; nothing that looks like a link leaves."""
    def name(value):
        return value if isinstance(value, str) and not _LINK.search(value) else None
    shared = {key: play.get(key) for key in ('id', 'at', 'mark', 'by', 'kind', 'continued', 'corrected')}
    shared['room'] = name(play.get('room'))
    local = not play.get('may_leave') and play.get('kind') != 'room'
    shared['local_only'] = local
    for key in ('title', 'artist', 'album', 'station'):
        shared[key] = None if local else name(play.get(key))
    shared['genres'] = [] if local else [genre for genre in play.get('genres') or [] if name(genre)]
    return shared
