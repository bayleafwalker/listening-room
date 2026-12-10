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
import json
import logging
import os
import secrets
import shutil
import tempfile
import time

MARKS = ('chosen', 'station', 'someone_else')
VERSION = 1
MAX_PLAYS = 5000          # the contract's floor is 1000
PLAY_FIELDS = ('id', 'time', 'mark', 'attributed', 'corrected', 'corrected_by', 'by', 'name', 'artist', 'station',
               'may_leave', 'migrated')


LINK_PLAYS = 1000         # the most plays one link answer carries
LINK_BYTES = 768 * 1024   # and the most bytes, as the link encodes them: a link frame holds 1 MiB
TEXT = 200                # the most characters of a name, an artist or a station
FILE = 'play-history.json'
log = logging.getLogger('listening-history')


class HistoryError(ValueError):
    pass


def _text(value, limit=TEXT):
    return ' '.join(value.split())[:limit] if isinstance(value, str) and value.strip() and _encodes(value) else None


def _encodes(value):
    """Whether text can be written and sent: a lone surrogate cannot be encoded as UTF-8."""
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return True


def encoded(value):
    """The bytes a value takes in a link frame (link_protocol.text encodes the same way)."""
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8'))


def fit(rows, budget):
    """(the leading rows whose encoding fits `budget` bytes, whether any were left out)."""
    used, kept = 2, []
    for row in rows:
        used += encoded(row) + 2
        if used > budget:
            return kept, True
        kept.append(row)
    return kept, False


def bounded(answer, keys):
    """An answer whose lists (`keys`) together fit LINK_BYTES, each cut to its leading rows that fit an equal share,
    with `truncated` saying whether any row was left out. Totals and counts are not touched."""
    answer, cut = dict(answer), False
    for key in keys:
        answer[key], left = fit(answer[key], LINK_BYTES // len(keys))
        cut = cut or left
    return dict(answer, truncated=cut)


def client_name(value):
    """A client's name as a play may carry it: printable text of 1 to 64 characters, or None."""
    return value if (isinstance(value, str) and 1 <= len(value) <= 64 and value.isprintable() and value.strip()
                     and _encodes(value)) else None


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




def public(play, leaving=False):
    """A play as an action answers it. `leaving` applies Decision 5: a play whose source may not leave the machine
    keeps its id, time and mark and loses its name, artist and station."""
    shown = {key: play.get(key) for key in PLAY_FIELDS}
    if leaving and not play.get('may_leave'):
        shown.update(name=None, artist=None, station=None)
    return shown


STORED = PLAY_FIELDS + ('item',)


def _valid(play):
    """Whether a stored play has every field with the type and the length a recorded play has: one odd value would
    otherwise break every answer, or make one too large to send."""
    def text(key, limit, required=False):
        value = play.get(key)
        return (value is None and not required) or (isinstance(value, str) and 0 < len(value) <= limit and _encodes(value))
    def name(key):
        return play.get(key) is None or client_name(play.get(key)) is not None
    return (isinstance(play, dict) and text('id', 100, True)
            and play.get('mark') in MARKS and play.get('attributed') in MARKS
            and isinstance(play.get('time'), (int, float)) and not isinstance(play.get('time'), bool)
            and play['time'] == play['time'] and abs(play['time']) < 1e12
            and all(text(key, TEXT) for key in ('name', 'artist', 'station', 'item')) and name('by') and name('corrected_by')
            and all(isinstance(play.get(key), bool) for key in ('corrected', 'may_leave', 'migrated'))
            and play['corrected'] == (play['mark'] != play['attributed']))


def _document(stored):
    """Whether a parsed file is a history document this version reads."""
    return (isinstance(stored, dict) and stored.get('version') == VERSION and isinstance(stored.get('plays'), list)
            and isinstance(stored.get('removed', {}), dict))


def _set_aside(path, copy=False):
    """Keep a file this version cannot read (or reads only in part) beside the state, under a new name. Returns
    whether it is safe to write `path` afterwards: the original is kept somewhere."""
    kept = path.with_name('%s.bad-%d-%s' % (path.name, int(time.time()), secrets.token_hex(3)))
    try:
        if copy:
            shutil.copy2(path, kept)
        else:
            os.replace(path, kept)
    except OSError as error:
        log.error('%s cannot be read and could not be set aside (%s); the play history will not be saved this run',
                  path, error.strerror or error.__class__.__name__)
        return False
    log.warning('%s could not be read%s; it is kept as %s', path, ' in full' if copy else '', kept.name)
    return True


def load(directory, legacy_station_history=None, may_leave=lambda track: False):
    """The history of a state directory. Only a directory without the file is migrated from the old station history.
    A file that cannot be read or is not a history document is set aside, never overwritten, and the history starts
    empty; a document with some unreadable plays keeps the readable ones, with a copy of the original beside it."""
    path = directory / FILE
    try:
        with open(path, encoding='utf-8') as handle:
            stored = json.load(handle)
    except FileNotFoundError:
        history = History(None, legacy_station_history, may_leave)
        history.path = path
        try:
            history.save()
        except OSError as error:      # a state directory that cannot be written must not stop the app starting
            log.error('%s cannot be written (%s); the play history will not be saved this run',
                      path, error.strerror or error.__class__.__name__)
            history.writable = False
        return history
    except (OSError, ValueError, RecursionError):
        stored = None
    if not _document(stored):
        history = History({})
        history.path, history.writable = path, _set_aside(path)
        return history
    history = History(stored)
    history.path = path
    if history.dropped:
        history.writable = _set_aside(path, copy=True)
    return history


class History:
    """The plays (oldest first) and the removed artists. Not thread-safe: the session holds its lock."""

    def __init__(self, stored=None, legacy_station_history=None, may_leave=lambda track: False):
        self.plays, self.removed = [], {}
        self.path, self.writable, self.dropped = None, True, 0
        self.salt = secrets.token_hex(8)      # artist ids are not guessable from a name
        self.fresh = not isinstance(stored, dict)      # True: built now from the older station history
        if self.fresh:
            self._migrate(legacy_station_history, may_leave)
        else:
            plays = stored.get('plays') if isinstance(stored.get('plays'), list) else []
            # `dropped` counts everything read that a save would not write back as it was: the caller keeps a copy.
            for play in plays:
                if _valid(play):
                    self.plays.append({key: play.get(key) for key in STORED})
                self.dropped += not _valid(play) or bool(set(play) - set(STORED))
            removed = stored.get('removed') if isinstance(stored.get('removed'), dict) else {}
            for key, value in removed.items():
                value = {'name': value} if isinstance(value, str) else value
                name = value.get('name') if isinstance(value, dict) else None
                by = value.get('by') if isinstance(value, dict) else None
                if not (isinstance(name, str) and name == _text(name)):
                    self.dropped += 1
                    continue
                self.dropped += key != name.casefold() or bool(set(value) - {'name', 'by'}) or by != client_name(by)
                self.removed[name.casefold()] = {'name': name, 'by': client_name(by)}   # keyed as a correction keys it
            if 'salt' in stored:
                salt = stored['salt']
                if isinstance(salt, str) and 0 < len(salt) <= 64 and _encodes(salt):
                    self.salt = salt
                else:
                    self.dropped += 1

    def artist_id(self, name):
        return 'artist-' + hashlib.sha256((self.salt + name.casefold()).encode()).hexdigest()[:16]

    def save(self):
        """On disk before the caller answers: written beside the file, flushed, then moved over it."""
        if self.path is None or not self.writable:
            return
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(dir=self.path.parent, prefix='.tmp-')
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
                json.dump(self.stored(), handle, ensure_ascii=False)
                handle.write('\n')
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(name, self.path)
        finally:
            if os.path.exists(name):
                os.unlink(name)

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
        return {'version': VERSION, 'salt': self.salt, 'plays': self.plays, 'removed': self.removed}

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
                row = artists.setdefault(artist.casefold(), {'id': self.artist_id(artist), 'name': artist, 'plays': 0})
                row['plays'] += 1
            if not (artist and artist.casefold() in self.removed):
                items.setdefault(play.get('item') or play['id'], {
                    'name': play.get('name'), 'artist': artist, 'play': play['id'], 'may_leave': bool(play.get('may_leave'))})
        if not leaving:
            for key, entry in self.removed.items():
                artists.setdefault(key, {'id': self.artist_id(entry['name']), 'name': entry['name'], 'plays': 0})
        rows = [dict(row, removed=key in self.removed, removed_by=(self.removed.get(key) or {}).get('by'))
                for key, row in artists.items()]
        rows.sort(key=lambda row: (row['removed'], -row['plays'], row['name'].casefold()))
        return {'artists': rows, 'from_chosen': list(items.values()), 'counts': self.counts()}

    def correct_taste(self, identity, removed, client=None, leaving=False):
        """Remove an artist from the taste or restore it. With `leaving` (a correction over the link) only an artist
        the link may name can be corrected: an unknown id and a local-only artist get the same refusal, and the
        answer counts only what may leave."""
        if not isinstance(identity, str) or not isinstance(removed, bool):
            raise HistoryError('A taste correction names an artist and says removed true or false')
        artist = next((row for row in self.taste(leaving)['artists'] if row['id'] == identity), None)
        if artist is None:
            raise HistoryError('That artist is not in your taste')
        if removed:
            self.removed[artist['name'].casefold()] = {'name': artist['name'], 'by': client_name(client)}
        else:
            self.removed.pop(artist['name'].casefold(), None)
        return {'artist': dict(artist, removed=removed, removed_by=client_name(client) if removed else None)}
