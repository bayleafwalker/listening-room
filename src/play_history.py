"""Play history with a mark for who picked each play, and the taste taken from the chosen ones.

The contract is docs/plans/listening-room-history.md. Every item that starts sounding as the session's music is one
play, with one mark:

* ``chosen``        the listener named the item (a library item, a stream, an item queued into a station);
* ``station``       a programme picked it in a run the listener started (every station track, a room's own music);
* ``someone_else``  it arrived over the desktop link, or follows such a play in the same run.

``attributed`` is the mark the session gave and never changes; ``mark`` is what counts now, and the listener (or an
MCP client with the configure grant, recorded as ``corrected_by``) can correct it. Taste is small and exact: the
artists of chosen plays, counted by chosen plays, and the distinct chosen items ("From what I chose"). Removing an
artist is the listener's standing word: later chosen plays do not bring it back.

The file is ``play-history.json`` beside ``session.json``. The first load builds it from the station history that
earlier versions kept in ``session.json`` (which stays as it is): every old track becomes a ``station`` play flagged
``migrated``.
"""
import hashlib
import secrets

MARKS = ('chosen', 'station', 'someone_else')
VERSION = 1
MAX_PLAYS = 5000          # the contract's floor is 1000
PLAY_FIELDS = ('id', 'time', 'mark', 'attributed', 'corrected', 'corrected_by', 'by', 'name', 'artist', 'station',
               'may_leave', 'migrated')


class HistoryError(ValueError):
    pass


def _text(value, limit=200):
    return ' '.join(value.split())[:limit] if isinstance(value, str) and value.strip() else None


def client_name(value):
    """A client's name as a play may carry it: printable text of 1 to 64 characters, or None."""
    return value if isinstance(value, str) and 1 <= len(value) <= 64 and value.isprintable() and value.strip() else None


def describe(music, may_leave):
    """The item a session music selection plays: its name, artist, station and a private key for the item."""
    reference = music.get('reference') if isinstance(music.get('reference'), dict) else {}
    station = music.get('station') if isinstance(music.get('station'), dict) else {}
    name = _text(reference.get('name')) or _text(music.get('name'))
    if reference.get('id') is not None:
        key = 'ref:%s:%s' % (reference.get('provider'), reference['id'])
    else:
        key = 'src:%s:%s' % (music.get('source_id') or music.get('id'), music.get('url') or name)
    return {'name': name, 'artist': _text(reference.get('artist')), 'station': _text(station.get('name')),
            'may_leave': bool(may_leave), 'item': hashlib.sha256(key.encode()).hexdigest()[:16]}


def artist_id(name):
    return 'artist-' + hashlib.sha256(name.casefold().encode()).hexdigest()[:16]


def public(play, leaving=False):
    """A play as an action answers it. `leaving` applies Decision 5: a play whose source may not leave the machine
    keeps its id, time and mark and loses its name, artist and station."""
    shown = {key: play.get(key) for key in PLAY_FIELDS}
    if leaving and not play.get('may_leave'):
        shown.update(name=None, artist=None, station=None)
    return shown


def _valid(play):
    return (isinstance(play, dict) and isinstance(play.get('id'), str) and play.get('mark') in MARKS
            and play.get('attributed') in MARKS
            and isinstance(play.get('time'), (int, float)) and not isinstance(play.get('time'), bool))


class History:
    """The plays (oldest first) and the removed artists. Not thread-safe: the session holds its lock."""

    def __init__(self, stored=None, legacy_station_history=None, may_leave=lambda track: False):
        self.plays, self.removed = [], {}
        self.fresh = not isinstance(stored, dict)      # True: built now, to be written
        if self.fresh:
            self._migrate(legacy_station_history, may_leave)
        else:
            self.plays = [play for play in stored.get('plays') or [] if _valid(play)]
            removed = stored.get('removed') if isinstance(stored.get('removed'), dict) else {}
            self.removed = {key: name for key, name in removed.items() if isinstance(key, str) and isinstance(name, str)}

    def _migrate(self, station_history, may_leave):
        """Every track of every old run becomes one `station` play at its run's time, oldest run first."""
        runs = [run for run in (station_history if isinstance(station_history, list) else []) if isinstance(run, dict)]
        def moment(run):
            value = run.get('time')
            return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0
        for run in sorted(runs, key=moment):      # stable: runs of one instant keep their order
            station = run.get('station') if isinstance(run.get('station'), dict) else {}
            for track in run.get('tracks') if isinstance(run.get('tracks'), list) else []:
                if isinstance(track, dict):
                    fields = describe({'reference': track, 'station': station}, may_leave(track))
                    self.plays.append(dict(fields, id=secrets.token_hex(8), time=moment(run), mark='station',
                                           attributed='station', corrected=False, corrected_by=None, by=None,
                                           migrated=True))

    def stored(self):
        return {'version': VERSION, 'plays': self.plays, 'removed': self.removed}

    # ------------------------------------------------------------------------------------------ plays

    def record(self, fields, mark, time, by=None):
        if mark not in MARKS:
            raise HistoryError('A mark is chosen, station or someone_else')
        play = dict(fields, id=secrets.token_hex(8), time=time, mark=mark, attributed=mark, corrected=False,
                    corrected_by=None, by=client_name(by) if mark == 'someone_else' else None, migrated=False)
        self.plays.append(play)
        del self.plays[:-MAX_PLAYS]
        return play

    def _newest_first(self):
        # Of plays recorded in the same instant (the tracks of a migrated run), the later one is the newer.
        return sorted(reversed(self.plays), key=lambda play: -play['time'])

    def listing(self, limit=None, leaving=False):
        plays = self._newest_first()
        if limit is not None:
            plays = plays[:max(0, int(limit))]
        return {'plays': [public(play, leaving) for play in plays], 'total': len(self.plays)}

    def correct(self, identity, mark, client=None, leaving=False):
        if not isinstance(identity, str) or not isinstance(mark, str) or mark not in MARKS:
            raise HistoryError('A correction names a play and one of the marks chosen, station or someone_else')
        play = next((play for play in self.plays if play['id'] == identity), None)
        if play is None:
            raise HistoryError('That play is not in the history')
        play['mark'] = mark
        play['corrected'] = mark != play['attributed']
        play['corrected_by'] = client_name(client) if play['corrected'] else None
        return {'play': public(play, leaving)}

    def counts(self):
        return {mark: sum(play['mark'] == mark for play in self.plays) for mark in MARKS}

    # ------------------------------------------------------------------------------------------ taste

    def taste(self, leaving=False):
        """{artists, from_chosen, counts}. With `leaving`, only what may leave the machine is named."""
        artists, items = {}, {}
        for play in self._newest_first():
            if play['mark'] != 'chosen' or (leaving and not play.get('may_leave')):
                continue
            artist = play.get('artist')
            if artist:
                row = artists.setdefault(artist.casefold(), {'id': artist_id(artist), 'name': artist, 'plays': 0})
                row['plays'] += 1
            if not (artist and artist.casefold() in self.removed):
                items.setdefault(play.get('item') or play['id'], {
                    'name': play.get('name'), 'artist': artist, 'play': play['id'], 'may_leave': bool(play.get('may_leave'))})
        if not leaving:
            for key, name in self.removed.items():
                artists.setdefault(key, {'id': artist_id(name), 'name': name, 'plays': 0})
        rows = [dict(row, removed=key in self.removed) for key, row in artists.items()]
        rows.sort(key=lambda row: (row['removed'], -row['plays'], row['name'].casefold()))
        return {'artists': rows, 'from_chosen': list(items.values()), 'counts': self.counts()}

    def correct_taste(self, identity, removed):
        if not isinstance(identity, str) or not isinstance(removed, bool):
            raise HistoryError('A taste correction names an artist and says removed true or false')
        artist = next((row for row in self.taste()['artists'] if row['id'] == identity), None)
        if artist is None:
            raise HistoryError('That artist is not in your taste')
        if removed:
            self.removed[artist['name'].casefold()] = artist['name']
        else:
            self.removed.pop(artist['name'].casefold(), None)
        return {'artist': dict(artist, removed=removed)}
