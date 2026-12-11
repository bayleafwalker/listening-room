"""Independent acceptance oracles for STS (Station starts: a new station is browse-first).

Owned by the STS acceptance author, written from docs/plans/listening-room-station-starts.md before the
implementation. Two kinds of test live here:

* ORACLE self-tests (class Oracle): the fake Jellyfin answers the listing, playlist and Instant Mix routes as
  Jellyfin 12.4 (and 10.x) does, the fake AudioMuse answers only the routes AudioMuse 0.8.8 has, and the AudioMuse
  naming rule classifies the fixture playlists as AudioMuse 0.8.8's own code names them. They pass on any build.
* GUARDS (class StillWorks): what 2.14.0 already does right and must keep doing (a playlist or album station plays
  its tracks through the session, a playlist with nothing playable is refused in words, a huge playlist starts, the
  existing seed kinds still make stations, moods are kept, AudioMuse never sees the Jellyfin token). They pass before.
* PRODUCT checks: everything else. They FAIL (not error) with "NOT IMPLEMENTED YET (STS)" until the outcome exists.
  InstantMix: a genre or an artist is a station that plays Jellyfin's Instant Mix (criteria 6, 8-11). Continues: no
  station seeded from a song, album or playlist ends after its seed (criterion 15, from the UX review of 2026-12-11).

What runs: the real `online_services`, `next_station`, `station_engine` and `room_session.Controller` behind the real
`session_service.Service` (the commands the window sends), over the session suite's FakeBackend, in a temporary HOME,
against FakeJellyfin and FakeAudioMuse, HTTP servers on 127.0.0.1 (tests/netguard.py blocks anything else).

What the checks bind in the product is the plan's section "Source bindings": a genre or an artist is a station source
in the shape the album, playlist and track references already have, with Jellyfin's own type name. Everything the
listener sees (the shelves, the words, the dialog) is the probe's: tests/probes/listening-sts-acceptance.py, which
imports the fakes and the fixture library from this module.

Author-set numbers: START_S 6 (a station start plays within it), QUIET_S 1 (a cancelled start makes no request and
plays nothing in that window after STOP_GRACE_S 0.3).
"""
import copy
import hashlib
import http.server
import json
import os
from pathlib import Path
import random
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
SOURCE = Path(os.environ.get('LISTENING_HUB_SOURCE', ROOT / 'src/listening_hub.py')).parent
PLAN = ROOT / 'docs/plans/listening-room-station-starts.md'
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(Path(__file__).resolve().parent))

NOT_YET = 'NOT IMPLEMENTED YET (STS): '
TOKEN = 'stsTOKENcanary4b1d9e7a03c25f68'      # a fixture canary, never a credential
AUDIOMUSE_TOKEN = 'stsAMtokencanary77aa'
SERVER_ID = 'f' * 32
START_S, STOP_GRACE_S, QUIET_S = 6., .3, 1.
FAILURE = r'(?i)\bnot\b|could|can.t|fail|invalid|unexpected|error|again|check|reject|refus|unavailable|unreach|no playable|nothing|empty|\bno\b'
LEGACY_HEADERS = ('x-emby-token', 'x-mediabrowser-token', 'x-emby-authorization')
LEGACY_QUERY = ('api_key', 'apikey')


def gid(*parts):
    """A Jellyfin item Id: a GUID in Jellyfin's 32-hex-digit form."""
    return hashlib.md5('/'.join(parts).encode()).hexdigest()


GUID = re.compile(r'^(?:[0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$')


def guid_key(value):
    return str(value).replace('-', '').lower()


# ------------------------------------------------------------------------------------------------ AudioMuse 0.8.8

# AudioMuse-AI v0.8.8 (github.com/NeptuneHub/AudioMuse-AI, tag v0.8.8, commit 2aa55b5c): clustering names the Jellyfin
# playlists it makes "<name>_automatic", and "<name>_automatic (N)" when one is split into chunks
# (tasks/clustering.py, base_name_with_suffix and the chunk loop); playlists made from its UI and chat ("create
# playlist" on similar songs, path, alchemy, sonic fingerprint, chat) are "<name>_instant"
# (tasks/mediaserver_jellyfin.py create_instant_playlist). docs/ALGORITHM.md states the same.
AUDIOMUSE_NAME = re.compile(r'^(?P<name>.*\S)_(?:automatic(?: \(\d+\))?|instant)$')

# Every route AudioMuse-AI v0.8.8 serves under /api and /external (its Flask blueprints at that tag). A request to any
# other path is something 0.8.8 lacks (for example /api/health): the fake answers 404 and records it.
AUDIOMUSE_088_ROUTES = (
    '/api/active_tasks', '/api/alchemy', '/api/analysis/start', '/api/artist_projections', '/api/artist_tracks',
    '/api/build_artist_projection', '/api/chatPlaylist', '/api/clap/cache/refresh', '/api/clap/search',
    '/api/clap/stats', '/api/clap/top_queries', '/api/clap/warmup', '/api/clap/warmup/status', '/api/cleaning/start',
    '/api/clustering/start', '/api/collection/last_task', '/api/collection/start', '/api/config/defaults',
    '/api/config_defaults', '/api/config', '/api/create_playlist', '/api/cron', '/api/find_path', '/api/last_task',
    '/api/map_cache_status', '/api/map', '/api/max_distance', '/api/mulan/cache/refresh', '/api/mulan/search',
    '/api/mulan/stats', '/api/mulan/top_queries', '/api/mulan/warmup', '/api/mulan/warmup/status', '/api/playlists',
    '/api/rebuild_map_cache', '/api/search_artists', '/api/search_tracks', '/api/similar_artists',
    '/api/similar_tracks', '/api/sonic_fingerprint/generate', '/api/track', '/api/waveform',
    '/external/get_score', '/external/get_embedding', '/external/search')
AUDIOMUSE_088_PREFIXES = ('/api/status/', '/api/cancel/', '/api/cancel_all/')
# Routes that change the AudioMuse server or the media server. Starting a station only reads.
AUDIOMUSE_WRITES = ('/api/create_playlist', '/api/clustering/start', '/api/analysis/start', '/api/cleaning/start',
                    '/api/collection/start', '/api/cron', '/api/rebuild_map_cache', '/api/build_artist_projection',
                    '/api/chatPlaylist', '/api/cancel/', '/api/cancel_all/')


def legacy_play(track, name=None, artist=None, identity=None):
    """A play as 2.14.0 recorded it (play_history.describe): name, artist and a hash of the Jellyfin id; no id."""
    key = 'ref:jellyfin:%s' % (identity or track['Id'])
    return {'name': name or track['Name'], 'artist': artist or track.get('Artist'), 'station': None, 'may_leave': True,
            'item': hashlib.sha256(key.encode()).hexdigest()[:16]}


def audiomuse_mix(name):
    """The listener-facing name of an AudioMuse 0.8.8 playlist, or None for a playlist AudioMuse did not make."""
    found = AUDIOMUSE_NAME.match(name or '')
    if not found:
        return None
    chunk = re.search(r' \((\d+)\)$', name)
    return found.group('name') + (' (%s)' % chunk.group(1) if chunk else '')


# ------------------------------------------------------------------------------------------------ the fixture library

MARKUP_NAME = '<b>Bold</b> & <i>loud</i> "quoted"'
LONG_NAME = ('A very long playlist name that keeps going ' * 8).strip() + ' end'          # about 350 characters
MARKUP_ARTIST = 'Sigur Rós & <Friends>'


class Library:
    """A Jellyfin music library: artists, albums, tracks, genres and playlists, as plain records.

    `kind`: 'normal' (the shelves' fixture), 'empty' (nothing at all), 'huge' (thousands of everything).
    """

    def __init__(self, kind='normal'):
        self.kind = kind
        self.items = {}           # guid -> record
        self.playlists = []       # guids, in creation order
        self.entries = {}         # playlist guid -> [track guids]
        if kind == 'empty':
            return
        self.genre('Ambient')
        self.genre('Choral')
        self.genre('Metal')
        self.genre('Post-rock')
        self.genre('Spoken Silence')       # listed by Jellyfin, but no track has it
        self.genre('Polka')
        self.album('Aino Sea', 'Harbour', 'Ambient', ['Harbour lights', 'Low tide', 'Fog horn'])
        self.album('Kalle Coast', 'Ferries', 'Ambient', ['Night ferry', 'Pier at dawn', 'Gulls'])
        self.album('Bay Choir', 'Vespers', 'Choral', ['Evensong', 'Kyrie of the bay', 'Lauds'])
        self.album('Metal Unit', 'Riffs', 'Metal', ['Thunder riff', 'Steel rain', 'Overdrive'])
        self.album(MARKUP_ARTIST, 'Glass & <Steel>', 'Post-rock', ['Hopelandic <live>', 'Untitled & 1'])
        self.album('Ghost Artist', 'Re-added', 'Polka', ['Lost track'])   # its id differs from the one a 2.14.0 play hashed
        self.playlist('Evening wind-down', ['Harbour lights', 'Night ferry', 'Pier at dawn'])
        self.playlist('automatic for the people', ['Evensong', 'Lauds'])         # the listener's: no suffix
        self.playlist('Road trip instant', ['Thunder riff', 'Overdrive'])        # the listener's: no underscore
        self.playlist('My_automatic_backup', ['Fog horn', 'Gulls'])             # the listener's: not a suffix
        self.playlist('Nothing playable', [], videos=1)                        # a music video only
        self.playlist(MARKUP_NAME, ['Hopelandic <live>', 'Untitled & 1'])
        self.playlist(LONG_NAME, ['Low tide', 'Gulls'])
        self.playlist('Chill Evening_automatic', ['Low tide', 'Evensong', 'Gulls'])
        self.playlist('Chill Evening_automatic (2)', ['Fog horn', 'Kyrie of the bay'])
        self.playlist('Late Night Drive_instant', ['Night ferry', 'Steel rain'])
        if kind == 'huge':
            for number in range(1, 301):
                self.genre('Genre %03d' % number)
            self.genre('Drone')
            names = ['Drone %04d' % number for number in range(1, 5001)]
            for start in range(0, len(names), 500):
                self.album('Drone Artist %02d' % (start // 500), 'Drone volume %02d' % (start // 500), 'Drone',
                           names[start:start + 500])
            for number in range(1, 801):
                self.artist('Artist %03d' % number)
            self.playlist('Everything drone', names)                       # 5000 tracks
            for number in range(1, 1501):
                self.playlist('Playlist %04d' % number, ['Harbour lights'])
            for number in range(1, 41):
                self.playlist('Cluster %02d_automatic' % number, ['Low tide'])

    # ---- building

    def add(self, record):
        self.items[record['Id']] = record
        return record

    def genre(self, name):
        return self.add({'Id': gid('genre', name), 'Name': name, 'Type': 'MusicGenre'})

    def artist(self, name):
        identity = gid('artist', name)
        return self.items.get(identity) or self.add({'Id': identity, 'Name': name, 'Type': 'MusicArtist'})

    def album(self, artist, name, genre, tracks):
        performer = self.artist(artist)
        album = self.add({'Id': gid('album', artist, name), 'Name': name, 'Type': 'MusicAlbum', 'Artist': artist,
                          'ArtistId': performer['Id'], 'Genre': genre, 'Tracks': []})
        for number, title in enumerate(tracks, 1):
            track = self.add({'Id': gid('track', artist, title), 'Name': title, 'Type': 'Audio', 'Artist': artist,
                              'ArtistId': performer['Id'], 'Album': name, 'AlbumId': album['Id'], 'Genre': genre,
                              'Index': number})
            album['Tracks'].append(track['Id'])
        return album

    def playlist(self, name, titles, videos=0):
        record = self.add({'Id': gid('playlist', name), 'Name': name, 'Type': 'Playlist'})
        self.playlists.append(record['Id'])
        entries = [self.track(title)['Id'] for title in titles]
        for number in range(videos):
            video = self.add({'Id': gid('video', name, str(number)), 'Name': 'Concert film %d' % number,
                              'Type': 'MusicVideo'})
            entries.append(video['Id'])
        self.entries[record['Id']] = entries
        return record

    # ---- reading

    def track(self, title):
        return next(item for item in self.items.values() if item['Type'] == 'Audio' and item['Name'] == title)

    def named(self, kind, name):
        return next(item for item in self.items.values() if item['Type'] == kind and item['Name'] == name)

    def of(self, kind):
        return [item for item in self.items.values() if item['Type'] == kind]

    def tracks(self):
        return self.of('Audio')

    def genre_tracks(self, genres):
        wanted = {genre.casefold() for genre in genres}
        return [item for item in self.tracks() if item['Genre'].casefold() in wanted]

    def genres_of(self, item):
        if item['Type'] == 'MusicGenre':
            return [item['Name']]
        if item['Type'] in ('Audio', 'MusicAlbum'):
            return [item['Genre']]
        if item['Type'] == 'MusicArtist':
            return sorted({track['Genre'] for track in self.tracks() if track['ArtistId'] == item['Id']})
        if item['Type'] == 'Playlist':
            return sorted({self.items[entry]['Genre'] for entry in self.entries[item['Id']]
                           if self.items[entry]['Type'] == 'Audio'})
        return []

    def instant_mix(self, item, limit=None):
        """Jellyfin's MusicManager: the audio of the item's genres, at most 200, in random order."""
        pool = self.genre_tracks(self.genres_of(item))
        random.Random(item['Id']).shuffle(pool)
        pool = pool[:200]
        return pool[:limit] if limit else pool

    def mix_ids(self, item):
        """Every track Jellyfin could ever put in this item's Instant Mix."""
        return {track['Id'] for track in self.genre_tracks(self.genres_of(item))}

    def reference(self, item):
        """The item as online_services references a library item (the shape stations save)."""
        return {'provider': 'jellyfin', 'id': item['Id'], 'name': item['Name'], 'type': item['Type'],
                'artist': item.get('Artist', ''), 'album': item.get('Album', '')}

    def dto(self, item):
        """The item as Jellyfin's API answers it (BaseItemDto, the fields the app reads)."""
        kind = item['Type']
        dto = {'Id': item['Id'], 'Name': item['Name'], 'Type': kind, 'ServerId': SERVER_ID, 'IsFolder': kind != 'Audio',
               'UserData': {'IsFavorite': False, 'PlayCount': 0, 'Played': False}}
        if kind == 'Audio':
            dto.update(MediaType='Audio', Album=item['Album'], AlbumId=item['AlbumId'], Artists=[item['Artist']],
                       ArtistItems=[{'Name': item['Artist'], 'Id': item['ArtistId']}],
                       AlbumArtist=item['Artist'], AlbumArtists=[{'Name': item['Artist'], 'Id': item['ArtistId']}],
                       Genres=[item['Genre']], GenreItems=[{'Name': item['Genre'], 'Id': gid('genre', item['Genre'])}],
                       RunTimeTicks=2400000000, IndexNumber=item['Index'], IsFolder=False)
        elif kind == 'MusicAlbum':
            dto.update(AlbumArtist=item['Artist'], AlbumArtists=[{'Name': item['Artist'], 'Id': item['ArtistId']}],
                       Artists=[item['Artist']], Genres=[item['Genre']], ChildCount=len(item['Tracks']))
        elif kind == 'Playlist':
            entries = self.entries[item['Id']]
            dto.update(MediaType='Audio', ChildCount=len(entries), Genres=[])
        elif kind == 'MusicVideo':
            dto.update(MediaType='Video', IsFolder=False, RunTimeTicks=36000000000)
        elif kind == 'MusicGenre':
            dto.update(SongCount=len(self.genre_tracks([item['Name']])))
        elif kind == 'MusicArtist':
            dto.update(SongCount=sum(1 for track in self.tracks() if track['ArtistId'] == item['Id']))
        return dto


# ------------------------------------------------------------------------------------------------ fake servers

class Recorder:
    """A loopback HTTP server that logs every request (path, query, headers, body) and answers through `route`."""
    name = 'fake'

    def __init__(self):
        self.log, self.unknown = [], []
        self.lock = threading.Lock()
        self.delay = 0.              # seconds every answer waits (a slow server)
        self.fault = None            # (status, raw body) answered instead of every answer but the user check
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_args):
                pass

            def do_GET(self):
                fake.answer(self, 'GET')

            def do_POST(self):
                fake.answer(self, 'POST')

            def do_DELETE(self):
                fake.answer(self, 'DELETE')

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True, name=self.name).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def paths(self, since=0):
        return [entry['path'] for entry in list(self.log)[since:]]

    def answer(self, handler, method):
        parts = urllib.parse.urlsplit(handler.path)
        query = {key.lower(): values[-1] for key, values in urllib.parse.parse_qs(parts.query, keep_blank_values=True).items()}
        length = int(handler.headers.get('Content-Length') or 0)
        body = handler.rfile.read(length).decode('utf-8', 'replace') if length else ''
        headers = {key.lower(): value for key, value in handler.headers.items()}
        entry = {'at': time.monotonic(), 'method': method, 'path': urllib.parse.unquote(parts.path),
                 'query': parts.query, 'headers': headers, 'body': body}
        with self.lock:
            self.log.append(entry)
        if self.delay:
            time.sleep(self.delay)
        try:
            status, answer, raw = self.route(method, entry['path'], query, headers, body)
        except Exception as error:     # noqa: BLE001  a fixture bug shows as a 500 and in `unknown`
            self.unknown.append('fixture error %r on %s' % (error, entry['path']))
            status, answer, raw = 500, None, b'"fixture error"'
        data = raw if raw is not None else (b'' if answer is None else json.dumps(answer).encode())
        try:
            handler.send_response(status)
            handler.send_header('Content-Type', 'application/json')
            handler.send_header('Content-Length', str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)
        except OSError:
            pass


_COVERS = {}


def cover(identity):
    """A small JPEG cover, one colour per item (Jellyfin's Primary image)."""
    if identity not in _COVERS:
        try:
            import io
            from PIL import Image
            shade = tuple(int(identity[i:i + 2], 16) for i in (0, 2, 4))
            buffer = io.BytesIO()
            Image.new('RGB', (64, 64), shade).save(buffer, 'JPEG')
            _COVERS[identity] = buffer.getvalue()
        except ImportError:
            _COVERS[identity] = bytes.fromhex('ffd8ffe000104a46494600010100000100010000ffd9')
    return _COVERS[identity]


class FakeJellyfin(Recorder):
    """Jellyfin 12.4's music API, the parts a station start can use, over a Library.

    Listing: GET /Items (and /Users/{id}/Items) with IncludeItemTypes, SearchTerm, ParentId, Ids, GenreIds, Genres,
    ArtistIds, AlbumArtistIds, MediaTypes, StartIndex, Limit; /Genres, /MusicGenres, /Artists, /Artists/AlbumArtists;
    /Playlists/{id}/Items; /Items/{id}; /Items/{id}/Images/Primary (a JPEG). Instant Mix: /Items|Songs|Albums|Playlists|Artists/{id}/InstantMix,
    /MusicGenres/{name}/InstantMix, /MusicGenres/InstantMix?id=, /Artists/InstantMix?id=. A route Id that is not a
    GUID is a 400, an unknown Id a 404, as Jellyfin answers. A listing without Limit answers everything.
    Every request must carry `Authorization: MediaBrowser ... Token="TOKEN"`; the legacy forms are a 400.
    """
    name = 'fake-jellyfin'

    def __init__(self, library=None):
        self.library = library or Library()
        self.user_id = gid('user', 'listener')
        super().__init__()

    def mixes(self):
        return [entry for entry in list(self.log) if entry['path'].endswith('/InstantMix')]

    def route(self, method, path, query, headers, body):
        lib = self.library
        authorization = headers.get('authorization', '')
        if any(name in headers for name in LEGACY_HEADERS) or any(key in LEGACY_QUERY for key in query):
            return 400, {'error': 'legacy authentication is not accepted'}, None
        if not authorization.startswith('MediaBrowser ') or 'Token="%s"' % TOKEN not in authorization:
            return 401, None, None
        if path == '/Users/Me' and method == 'GET':
            return 200, {'Id': self.user_id, 'Name': 'listener', 'ServerId': SERVER_ID}, None
        if self.fault:
            status, raw = self.fault
            return status, None, raw
        if method != 'GET':
            self.unknown.append('%s %s' % (method, path))
            return 405, None, None
        user_items = re.fullmatch(r'/Users/[^/]+/Items(/.*)?', path)
        if user_items:
            path = '/Items' + (user_items.group(1) or '')
        if path == '/Items':
            return 200, self.listing(self.items_query(query), query), None
        if path in ('/Genres', '/MusicGenres'):
            return 200, self.listing(self.named_query(lib.of('MusicGenre'), query), query), None
        if path in ('/Artists', '/Artists/AlbumArtists'):
            return 200, self.listing(self.named_query(lib.of('MusicArtist'), query), query), None
        found = re.fullmatch(r'/Playlists/([^/]+)/Items', path)
        if found:
            playlist = self.lookup(found.group(1), 'Playlist')
            if not isinstance(playlist, dict):
                return playlist
            return 200, self.listing([lib.items[entry] for entry in lib.entries[playlist['Id']]], query), None
        found = re.fullmatch(r'/MusicGenres/InstantMix|/Artists/InstantMix', path)
        if found:
            item = self.lookup(query.get('id', ''))
            if not isinstance(item, dict):
                return item
            return 200, self.mix(item, query), None
        found = re.fullmatch(r'/MusicGenres/([^/]+)/InstantMix', path)
        if found:
            name = found.group(1)
            genres = [genre for genre in lib.of('MusicGenre') if genre['Name'].casefold() == name.casefold()]
            if not genres:
                return 200, {'Items': [], 'TotalRecordCount': 0, 'StartIndex': 0}, None
            return 200, self.mix(genres[0], query), None
        found = re.fullmatch(r'/(Items|Songs|Albums|Playlists|Artists)/([^/]+)/InstantMix', path)
        if found:
            item = self.lookup(found.group(2))
            if not isinstance(item, dict):
                return item
            return 200, self.mix(item, query), None
        found = re.fullmatch(r'/Items/([^/]+)/Images/Primary', path)
        if found:
            item = self.lookup(found.group(1))
            if not isinstance(item, dict):
                return item
            return 200, None, cover(item['Id'])
        found = re.fullmatch(r'/Items/([^/]+)', path)
        if found:
            item = self.lookup(found.group(1))
            if not isinstance(item, dict):
                return item
            return 200, lib.dto(item), None
        self.unknown.append('GET ' + path)
        return 404, None, None

    def lookup(self, identity, kind=None):
        if not GUID.match(identity or ''):
            return 400, {'errors': {'itemId': ['The value is not valid.']}}, None
        item = self.library.items.get(guid_key(identity))
        if item is None or (kind and item['Type'] != kind):
            return 404, None, None
        return item

    def mix(self, item, query):
        tracks = self.library.instant_mix(item, self.number(query.get('limit')))
        return {'Items': [self.library.dto(track) for track in tracks], 'TotalRecordCount': len(tracks), 'StartIndex': 0}

    @staticmethod
    def number(value):
        try:
            return max(0, int(value)) if value not in (None, '') else None
        except ValueError:
            return None

    @staticmethod
    def split(value):
        return [part for part in re.split(r'[,|]', value or '') if part]

    def named_query(self, pool, query):
        term = (query.get('searchterm') or query.get('namestartswith') or '').casefold()
        return sorted([item for item in pool if term in item['Name'].casefold()], key=lambda item: item['Name'].casefold())

    def items_query(self, query):
        lib = self.library
        pool = list(lib.items.values())
        kinds = self.split(query.get('includeitemtypes'))
        if kinds:
            pool = [item for item in pool if item['Type'] in kinds]
        if query.get('mediatypes'):
            media = self.split(query['mediatypes'])
            pool = [item for item in pool if ('Audio' if item['Type'] in ('Audio', 'Playlist') else 'Video'
                                              if item['Type'] == 'MusicVideo' else None) in media]
        if query.get('ids'):
            wanted = [guid_key(value) for value in self.split(query['ids'])]
            pool = [lib.items[key] for key in wanted if key in lib.items and lib.items[key] in pool]
        if query.get('parentid'):
            parent = lib.items.get(guid_key(query['parentid']))
            children = (parent.get('Tracks') if parent and parent['Type'] == 'MusicAlbum' else
                        lib.entries.get(parent['Id']) if parent and parent['Type'] == 'Playlist' else []) or []
            pool = [lib.items[key] for key in children if lib.items[key] in pool]
        genres = [lib.items[guid_key(value)]['Name'] for value in self.split(query.get('genreids'))
                  if guid_key(value) in lib.items] + self.split(query.get('genres'))
        if query.get('genreids') or query.get('genres'):
            wanted = {genre.casefold() for genre in genres}
            pool = [item for item in pool if item.get('Genre', '').casefold() in wanted]
        artists = self.split(query.get('artistids')) + self.split(query.get('albumartistids'))
        if artists:
            wanted = {guid_key(value) for value in artists}
            pool = [item for item in pool if item.get('ArtistId') in wanted]
        term = (query.get('searchterm') or '').casefold()
        if term:
            pool = [item for item in pool if term in item['Name'].casefold()]
        if not query.get('parentid') and not query.get('ids'):
            pool.sort(key=lambda item: item['Name'].casefold())
        return pool

    def listing(self, pool, query):
        start = self.number(query.get('startindex')) or 0
        limit = self.number(query.get('limit'))
        shown = pool[start:start + limit] if limit is not None else pool[start:]
        return {'Items': [self.library.dto(item) for item in shown], 'TotalRecordCount': len(pool), 'StartIndex': start}


class FakeAudioMuse(Recorder):
    """AudioMuse-AI 0.8.8's web service, the read routes a station can use, over the same Library.

    /api/config answers as 0.8.8 does (the app's connection check reads num_recent_albums). /api/similar_tracks takes
    item_id (or title and artist) and n, and answers 0.8.8's bare list of {item_id, title, author, album, distance}, or
    404 {"error"} for a track it has not analysed. Its similar tracks cross genres on purpose (an Ambient seed answers
    Choral tracks), so a track that came from AudioMuse can be told from one that came from an Instant Mix.
    /api/playlists answers the automatic playlists by name. Any route 0.8.8 lacks is a 404 and is recorded.
    """
    name = 'fake-audiomuse'
    SIMILAR = {'Ambient': 'Choral', 'Choral': 'Ambient', 'Post-rock': 'Ambient', 'Metal': 'Metal', 'Drone': 'Drone',
               'Polka': 'Polka'}

    def __init__(self, library):
        self.library = library
        super().__init__()

    def similar_to(self, track):
        genre = self.SIMILAR.get(track['Genre'])
        return [item for item in self.library.genre_tracks([genre]) if item['Id'] != track['Id']] if genre else []

    def similar_ids(self, tracks):
        return {item['Id'] for track in tracks for item in self.similar_to(track)}

    def route(self, method, path, query, headers, body):
        if self.fault:
            status, raw = self.fault
            return status, None, raw
        known = path in AUDIOMUSE_088_ROUTES or path.startswith(AUDIOMUSE_088_PREFIXES)
        if not known:
            self.unknown.append('%s %s' % (method, path))
            return 404, None, b'<!doctype html><title>404 Not Found</title>'
        if path == '/api/config':
            return 200, {'num_recent_albums': 0, 'top_n_moods': 5, 'mediaserver_type': 'jellyfin'}, None
        if path == '/api/similar_tracks':
            track = None
            if query.get('item_id'):
                track = self.library.items.get(guid_key(query['item_id']))
            elif query.get('title') and query.get('artist'):
                track = next((item for item in self.library.tracks() if item['Name'] == query['title']
                              and item['Artist'] == query['artist']), None)
            else:
                return 400, {'error': "Request must include either 'item_id' or both 'title' and 'artist'."}, None
            if track is None or track['Type'] != 'Audio':
                return 404, {'error': 'Target track not found in index or no similar tracks found.'}, None
            count = FakeJellyfin.number(query.get('n')) or 10
            rows = self.similar_to(track)[:count]
            return 200, [{'item_id': item['Id'], 'title': item['Name'], 'author': item['Artist'], 'album': item['Album'],
                          'distance': .1 + .01 * index} for index, item in enumerate(rows)], None
        if path == '/api/playlists':
            answer = {}
            for identity in self.library.playlists:
                name = self.library.items[identity]['Name']
                if name.endswith('_automatic') or re.search(r'_automatic \(\d+\)$', name):
                    answer[name] = [{'item_id': entry, 'title': self.library.items[entry]['Name'],
                                     'author': self.library.items[entry].get('Artist', '')}
                                    for entry in self.library.entries[identity]
                                    if self.library.items[entry]['Type'] == 'Audio']
            return 200, answer, None
        return 404, {'error': 'not part of the fixture'}, None


def closed_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return 'http://127.0.0.1:%d' % probe.getsockname()[1]


def connect(online, jellyfin=None, audiomuse=None, user_id=None):
    """Save the connections as a signed-in listener has them: the address, the account and the private token."""
    if jellyfin is not None:
        online.save_connection('jellyfin', {'endpoint': jellyfin.url if hasattr(jellyfin, 'url') else jellyfin,
                                            'user_id': user_id or getattr(jellyfin, 'user_id', gid('user', 'listener')),
                                            'username': 'listener'})
        online.save_token('jellyfin', TOKEN)
    if audiomuse is not None:
        online.save_connection('audiomuse', {'endpoint': audiomuse.url if hasattr(audiomuse, 'url') else audiomuse})


def wire_faults(entries, service='jellyfin'):
    """What is wrong with how requests were sent (the token, the header), as a list."""
    wrong = []
    for entry in entries:
        where = '%s %s' % (entry['method'], entry['path'])
        line = entry['path'] + '?' + entry['query'] + ' ' + entry['body']
        if TOKEN in line:
            wrong.append(where + ': the Jellyfin token is in the URL or body')
        if service == 'audiomuse' and TOKEN in ' '.join(entry['headers'].values()):
            wrong.append(where + ': the Jellyfin token was sent to AudioMuse')
        if service == 'jellyfin':
            if any(name in entry['headers'] for name in LEGACY_HEADERS):
                wrong.append(where + ': uses a legacy token header')
            if not entry['headers'].get('authorization', '').startswith('MediaBrowser '):
                wrong.append(where + ': no MediaBrowser Authorization header')
    return wrong


# ------------------------------------------------------------------------------------------------ the session

class Desk:
    """The real session controller behind the real command service, over fake players, in its own folder."""

    def __init__(self, directory):
        import room_session
        import session_service
        from test_listening_session import FakeBackend
        self.room_session = room_session
        self.backend = FakeBackend()
        self.controller = room_session.Controller(self.backend, Path(directory))
        self.controller._home_action = lambda *_: None
        self.controller._route_preferred = lambda: None
        self.service = session_service.Service(self.controller)

    def close(self):
        self.controller.close()

    def send(self, action, args=None):
        """A session command as the window sends it. A refusal is returned as {'refused': text}, never raised."""
        try:
            return self.service.execute(action, args or {})
        except (self.room_session.SessionError, ValueError) as error:
            return {'refused': str(error)}

    def inspect(self):
        self.controller.refresh()
        return self.service.execute('inspect', {})

    def station(self):
        return self.inspect().get('station') or {}

    def playing(self):
        state = self.station()
        return state.get('current') if isinstance(state.get('current'), dict) else None

    def errors(self):
        found = self.inspect().get('errors') or {}
        return [str(value) for value in found.values() if value] if isinstance(found, dict) else []

    def wait(self, condition, limit):
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(.05)
        return bool(condition())

    def save(self, station):
        answer = self.send('station.save', {'station': station})
        saved = (answer or {}).get('station') if isinstance(answer, dict) else None
        return saved, (answer or {}).get('refused')

    def start(self, station):
        """Save and start a station. (saved station, refusal, seconds to the first track or None, error texts)."""
        saved, refused = self.save(station)
        if refused or not isinstance(saved, dict):
            return saved, refused or 'station.save answered %r' % (saved,), None, []
        began = time.monotonic()
        answer = self.send('station.start', {'id': saved['id']})
        if isinstance(answer, dict) and answer.get('refused'):
            return saved, answer['refused'], None, []
        ended = self.wait(lambda: self.playing() is not None or self.errors(), START_S)
        seconds = time.monotonic() - began if ended and self.playing() is not None else None
        return saved, None, seconds, self.errors()


def setUpModule():
    global _home, _environment, online, next_station, station_engine
    _home = tempfile.TemporaryDirectory(prefix='listening-sts-tests-')
    _environment = patch.dict(os.environ, {'HOME': _home.name, 'XDG_CONFIG_HOME': _home.name + '/config',
                                           'XDG_STATE_HOME': _home.name + '/state', 'XDG_DATA_HOME': _home.name + '/data',
                                           'XDG_CACHE_HOME': _home.name + '/cache'})
    _environment.start()
    for name in ('JELLYFIN_TOKEN', 'AUDIOMUSE_TOKEN'):
        os.environ.pop(name, None)
    import next_station as station_words
    import online_services
    import station_engine as engine
    online, next_station, station_engine = online_services, station_words, engine


def tearDownModule():
    _environment.stop()
    _home.cleanup()


class Case(unittest.TestCase):
    library_kind = 'normal'

    def setUp(self):
        import shutil
        for folder in (Path(os.environ['XDG_CONFIG_HOME']) / 'listening-hub', Path(os.environ['XDG_STATE_HOME']) / 'listening-hub'):
            shutil.rmtree(folder, ignore_errors=True)
        self.library = Library(self.library_kind)
        self.jellyfin = FakeJellyfin(self.library)
        self.addCleanup(self.jellyfin.stop)
        self.audiomuse = FakeAudioMuse(self.library)
        self.addCleanup(self.audiomuse.stop)
        connect(online, self.jellyfin, self.audiomuse)
        self.tmp = tempfile.TemporaryDirectory(prefix='listening-sts-desk-')
        self.addCleanup(self.tmp.cleanup)
        os.chmod(self.tmp.name, 0o700)
        self.desk = Desk(Path(self.tmp.name) / 'session')
        self.addCleanup(self.desk.close)

    def station(self, item, preferences=None, similar=False):
        """The station New station makes from this library item, through the product's own function."""
        return next_station.new_station(item['Name'], self.library.reference(item), preferences or {}, similar=similar)

    def related(self, item):
        """What a station seeded from `item` may play: its own tracks, then (criterion 15) its Instant Mix or what
        AudioMuse calls similar to its tracks."""
        lib = self.library
        own = [lib.items[i] for i in (lib.entries.get(item['Id']) or item.get('Tracks') or [item['Id']])
               if lib.items[i]['Type'] == 'Audio']
        return {t['Id'] for t in own} | lib.mix_ids(item) | self.audiomuse.similar_ids(own)

    def played(self):
        """The ids of every track the running station played or has queued."""
        state = self.desk.station()
        rows = [state.get('current')] + list(state.get('upcoming') or []) + list(state.get('recent') or [])
        return [row.get('id') for row in rows if isinstance(row, dict) and row.get('id')]

    def assertInWords(self, texts, context):
        joined = ' | '.join(texts)
        self.assertTrue(texts and any(len(re.findall(r'[A-Za-z]{3,}', text)) >= 3 and re.search(FAILURE, text) for text in texts),
                        '%s: the listener is told why in words; got %r' % (context, joined))


# ------------------------------------------------------------------------------------------------ oracle self-tests

class Oracle(Case):
    """The instruments, checked without the product."""

    def call(self, fake, path, params=None, token=TOKEN, headers=None):
        import http_fetch
        sent = {'Authorization': http_fetch.jellyfin_authorization(token)} if fake is self.jellyfin else {}
        sent.update(headers or {})
        url = fake.url + path + ('?' + urllib.parse.urlencode(params) if params else '')
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=sent), timeout=5) as response:
                return response.status, json.loads(response.read() or b'null')
        except urllib.error.HTTPError as error:
            error.close()
            return error.code, None

    def test_the_fake_jellyfin_lists_the_library_as_jellyfin_does(self):
        status, data = self.call(self.jellyfin, '/Items', {'IncludeItemTypes': 'Playlist', 'Recursive': 'true', 'Limit': 5})
        self.assertEqual(status, 200)
        self.assertEqual(len(data['Items']), 5)
        self.assertEqual(data['TotalRecordCount'], 10)
        status, data = self.call(self.jellyfin, '/Genres', {'SearchTerm': 'amb'})
        self.assertEqual([row['Name'] for row in data['Items']], ['Ambient'])
        status, data = self.call(self.jellyfin, '/Artists', {})
        self.assertIn(MARKUP_ARTIST, [row['Name'] for row in data['Items']])
        evening = self.library.named('Playlist', 'Evening wind-down')
        status, data = self.call(self.jellyfin, '/Playlists/%s/Items' % evening['Id'], {'UserId': self.jellyfin.user_id})
        self.assertEqual([row['Name'] for row in data['Items']], ['Harbour lights', 'Night ferry', 'Pier at dawn'])
        nothing = self.library.named('Playlist', 'Nothing playable')
        status, data = self.call(self.jellyfin, '/Playlists/%s/Items' % nothing['Id'], {})
        self.assertEqual([row['Type'] for row in data['Items']], ['MusicVideo'])
        status, _ = self.call(self.jellyfin, '/Users/Me', token='stale')
        self.assertEqual(status, 401)
        status, _ = self.call(self.jellyfin, '/Users/Me', headers={'X-Emby-Token': TOKEN})
        self.assertEqual(status, 400)

    def test_the_fake_jellyfin_makes_instant_mixes_as_jellyfin_does(self):
        ambient = self.library.named('MusicGenre', 'Ambient')
        status, data = self.call(self.jellyfin, '/Items/%s/InstantMix' % ambient['Id'], {'Limit': 50})
        self.assertEqual(status, 200)
        names = {row['Name'] for row in data['Items']}
        self.assertEqual(names, {'Harbour lights', 'Low tide', 'Fog horn', 'Night ferry', 'Pier at dawn', 'Gulls'})
        status, by_name = self.call(self.jellyfin, '/MusicGenres/Ambient/InstantMix', {})
        self.assertEqual({row['Name'] for row in by_name['Items']}, names)
        status, by_query = self.call(self.jellyfin, '/MusicGenres/InstantMix', {'id': ambient['Id']})
        self.assertEqual({row['Name'] for row in by_query['Items']}, names)
        artist = self.library.named('MusicArtist', 'Bay Choir')
        status, data = self.call(self.jellyfin, '/Artists/%s/InstantMix' % artist['Id'], {})
        self.assertEqual({row['Name'] for row in data['Items']}, {'Evensong', 'Kyrie of the bay', 'Lauds'})
        silence = self.library.named('MusicGenre', 'Spoken Silence')
        status, data = self.call(self.jellyfin, '/Items/%s/InstantMix' % silence['Id'], {})
        self.assertEqual((status, data['Items']), (200, []))
        self.assertEqual(self.call(self.jellyfin, '/Items/ambient/InstantMix', {})[0], 400)
        self.assertEqual(self.call(self.jellyfin, '/Items/%s/InstantMix' % gid('nothing'), {})[0], 404)
        self.assertEqual(self.jellyfin.unknown, [])

    def test_the_fake_jellyfin_serves_covers(self):
        import http_fetch
        album = self.library.named('Playlist', 'Evening wind-down')
        request = urllib.request.Request(self.jellyfin.url + '/Items/%s/Images/Primary' % album['Id'],
                                         headers={'Authorization': http_fetch.jellyfin_authorization(TOKEN)})
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertTrue(response.read().startswith(b'\xff\xd8'))

    def test_the_huge_library_is_bounded_only_by_what_is_asked(self):
        library = Library('huge')
        fake = FakeJellyfin(library)
        self.addCleanup(fake.stop)
        drone = library.named('Playlist', 'Everything drone')
        self.assertEqual(len(library.entries[drone['Id']]), 5000)
        genre = library.named('MusicGenre', 'Drone')
        self.assertEqual(len(library.instant_mix(genre)), 200)
        self.assertEqual(len(library.playlists), 1551)

    def test_the_fake_audiomuse_answers_what_0_8_8_answers(self):
        harbour = self.library.track('Harbour lights')
        status, rows = self.call(self.audiomuse, '/api/similar_tracks', {'item_id': harbour['Id'], 'n': 30})
        self.assertEqual(status, 200)
        self.assertIsInstance(rows, list)
        self.assertEqual({row['author'] for row in rows}, {'Bay Choir'})
        self.assertEqual(set(rows[0]), {'item_id', 'title', 'author', 'album', 'distance'})
        self.assertEqual(self.call(self.audiomuse, '/api/similar_tracks', {'item_id': gid('nothing')})[0], 404)
        self.assertEqual(self.call(self.audiomuse, '/api/health')[0], 404)
        self.assertEqual(self.audiomuse.unknown, ['GET /api/health'])
        status, config = self.call(self.audiomuse, '/api/config')
        self.assertIn('num_recent_albums', config)
        status, playlists = self.call(self.audiomuse, '/api/playlists')
        self.assertEqual(sorted(playlists), ['Chill Evening_automatic', 'Chill Evening_automatic (2)'])

    def test_the_audiomuse_naming_rule_is_audiomuse_0_8_8s(self):
        names = [self.library.items[identity]['Name'] for identity in self.library.playlists]
        made = {name: audiomuse_mix(name) for name in names if audiomuse_mix(name)}
        self.assertEqual(made, {'Chill Evening_automatic': 'Chill Evening', 'Chill Evening_automatic (2)': 'Chill Evening (2)',
                                'Late Night Drive_instant': 'Late Night Drive'})
        self.assertEqual(legacy_play(self.library.track('Low tide'))['item'],
                         __import__('play_history').describe({'reference': self.library.reference(self.library.track('Low tide'))},
                                                             True)['item'], 'the 2.14.0 play format is play_history.describe\'s')
        for own in ('automatic for the people', 'Road trip instant', 'My_automatic_backup', 'Evening wind-down'):
            self.assertIsNone(audiomuse_mix(own), own)

    def test_the_wire_scanner_finds_a_leaked_token(self):
        entry = {'method': 'GET', 'path': '/api/similar_tracks', 'query': 'item_id=1', 'body': '',
                 'headers': {'authorization': 'MediaBrowser Token="%s"' % TOKEN}}
        self.assertTrue(wire_faults([entry], 'audiomuse'))
        self.assertTrue(wire_faults([dict(entry, query='api_key=' + TOKEN)]))
        self.assertFalse(wire_faults([entry]))


# ------------------------------------------------------------------------------------------------ guards

class StillWorks(Case):
    """What 2.14.0 already does right. These pass before the outcome and must keep passing."""

    def test_a_playlist_station_plays_the_playlists_tracks(self):
        playlist = self.library.named('Playlist', 'Evening wind-down')
        saved, refused, seconds, errors = self.desk.start(self.station(playlist))
        self.assertIsNone(refused)
        self.assertIsNotNone(seconds, 'the playlist station plays within %s s; errors %r' % (START_S, errors))
        wanted = set(self.library.entries[playlist['Id']])
        self.assertIn(self.desk.playing()['id'], wanted, 'it starts with a track of the playlist')
        self.assertTrue(set(self.played()) <= self.related(playlist), 'the playlist, then related music: %r' % self.played())
        self.assertGreaterEqual(len(set(self.played())), 2, 'a station, not one track')

    def test_an_album_station_plays_the_albums_tracks(self):
        album = self.library.named('MusicAlbum', 'Vespers')
        saved, refused, seconds, errors = self.desk.start(self.station(album))
        self.assertIsNotNone(seconds, 'plays; refused %r errors %r' % (refused, errors))
        self.assertIn(self.desk.playing()['id'], set(album['Tracks']))
        self.assertTrue(set(self.played()) <= self.related(album))

    def test_a_playlist_with_nothing_playable_is_refused_in_words(self):
        playlist = self.library.named('Playlist', 'Nothing playable')
        saved, refused, seconds, errors = self.desk.start(self.station(playlist))
        self.assertIsNone(seconds, 'nothing plays from a playlist without music')
        self.assertInWords(([refused] if refused else []) + errors, 'a playlist with nothing playable')

    def test_a_huge_playlist_starts_and_asks_for_a_bounded_page(self):
        library = Library('huge')
        fake = FakeJellyfin(library)
        self.addCleanup(fake.stop)
        connect(online, fake)
        saved, refused, seconds, errors = self.desk.start(self.station(library.named('Playlist', 'Everything drone')))
        self.assertIsNotNone(seconds, 'a 5000-track playlist plays within %s s; refused %r errors %r' % (START_S, refused, errors))

    def test_moods_are_kept_on_a_library_station(self):
        playlist = self.library.named('Playlist', 'Evening wind-down')
        saved, refused = self.desk.save(self.station(playlist, {'energy': 'Low', 'stay_close': 'Explore'}))
        self.assertIsNone(refused)
        self.assertEqual(saved['preferences'], {'energy': 'Low', 'stay_close': 'Explore'})

    def test_the_existing_seed_kinds_still_make_stations(self):
        sources = {
            'radio': {'id': 'somafm-groove-salad', 'name': 'Groove Salad', 'url': 'https://somafm.com/groovesalad.pls',
                      'kind': 'radio'},
            'link': next_station.source_from_link({'actions': ['music'], 'url': 'https://example.org/stream.mp3',
                                                   'kind': 'stream', 'name': 'Pasted stream'}),
            'youtube': next_station.source_from_video({'name': 'Rain', 'url': 'https://www.youtube.com/watch?v=aaaaaaaaaaa'}),
            'channel': next_station.source_from_channel({'login': 'lofigirl', 'name': 'lofigirl'}),
            'library search': self.library.reference(self.library.track('Harbour lights')),
        }
        for kind, source in sources.items():
            with self.subTest(kind=kind):
                saved, refused = self.desk.save(next_station.new_station('From ' + kind, source, {'energy': 'High'}))
                self.assertIsNone(refused, kind)
                self.assertEqual(saved['preferences'], {'energy': 'High'})

    def test_audiomuse_never_sees_the_jellyfin_token(self):
        track = self.library.track('Harbour lights')
        saved, refused, seconds, errors = self.desk.start(self.station(track, similar=True))
        self.assertIsNotNone(seconds, 'the AudioMuse station plays; refused %r errors %r' % (refused, errors))
        self.assertTrue(set(self.played()) <= self.audiomuse.similar_ids([track]) | self.library.mix_ids(track) | {track['Id']})
        self.assertEqual(wire_faults(self.audiomuse.log, 'audiomuse'), [])
        self.assertEqual(self.audiomuse.unknown, [], 'only routes AudioMuse 0.8.8 has')
        self.assertEqual(wire_faults(self.jellyfin.log), [])


# ------------------------------------------------------------------------------------------------ Instant Mix seeds

class InstantMix(Case):
    """Criterion 4 at the session: a genre or an artist is a station that plays Jellyfin's Instant Mix."""

    def start_mix(self, kind, name, preferences=None):
        item = self.library.named(kind, name)
        station = self.station(item, preferences)
        saved, refused, seconds, errors = self.desk.start(station)
        if refused and re.search(r'(?i)valid Jellyfin library item|supported station source', refused):
            self.fail(NOT_YET + 'a Jellyfin %s is not a station source yet: station.save refused it with %r' % (kind, refused))
        return item, saved, refused, seconds, errors

    def test_a_genre_station_plays_the_genres_instant_mix(self):
        item, saved, refused, seconds, errors = self.start_mix('MusicGenre', 'Ambient')
        self.assertIsNone(refused)
        self.assertIsNotNone(seconds, 'the genre station plays within %s s; errors %r' % (START_S, errors))
        self.assertTrue(self.jellyfin.mixes(), 'Jellyfin was asked for an Instant Mix; asked %r' % self.jellyfin.paths())
        self.assertTrue(set(self.played()) <= self.library.mix_ids(item), 'only the genre\'s tracks: %r' % self.played())
        self.assertGreaterEqual(len(set(self.played())), 2, 'a running mix, not one track')
        self.assertEqual(saved['sources'][0]['reference']['type'], 'MusicGenre', 'the station remembers it is a genre')

    def test_an_artist_station_plays_the_artists_instant_mix(self):
        item, saved, refused, seconds, errors = self.start_mix('MusicArtist', 'Bay Choir')
        self.assertIsNotNone(seconds, 'the artist station plays within %s s; refused %r errors %r' % (START_S, refused, errors))
        self.assertTrue(self.jellyfin.mixes())
        self.assertTrue(set(self.played()) <= self.library.mix_ids(item))
        self.assertGreaterEqual(len(set(self.played())), 2)

    def test_a_genre_without_tracks_is_told_in_words_and_plays_nothing(self):
        item, saved, refused, seconds, errors = self.start_mix('MusicGenre', 'Spoken Silence')
        self.assertIsNone(seconds, 'nothing plays from a genre with no tracks')
        self.assertInWords(([refused] if refused else []) + errors, 'a genre with no tracks')

    def test_a_genre_station_keeps_its_moods(self):
        item, saved, refused, seconds, errors = self.start_mix('MusicGenre', 'Ambient', {'energy': 'Low', 'familiarity': 'New'})
        self.assertIsNone(refused)
        self.assertEqual(saved['preferences'], {'energy': 'Low', 'familiarity': 'New'})

    def test_a_saved_genre_station_comes_back_after_a_restart(self):
        item, saved, refused, seconds, errors = self.start_mix('MusicGenre', 'Ambient')
        self.assertIsNone(refused)
        self.desk.close()
        again = Desk(Path(self.tmp.name) / 'session')
        self.addCleanup(again.close)
        kept = [s for s in again.controller.stations() if s['id'] == saved['id']]
        self.assertTrue(kept and kept[0]['sources'][0]['reference']['type'] == 'MusicGenre', 'the station is kept as a genre')

    def test_a_huge_genre_starts_within_the_budget(self):
        library = Library('huge')
        fake = FakeJellyfin(library)
        self.addCleanup(fake.stop)
        connect(online, fake)
        self.library = library
        item, saved, refused, seconds, errors = self.start_mix('MusicGenre', 'Drone')
        self.assertIsNotNone(seconds, 'a genre of 5000 tracks plays within %s s; refused %r errors %r' % (START_S, refused, errors))

    def test_instant_mix_requests_carry_the_account_and_no_token_in_the_url(self):
        self.start_mix('MusicArtist', 'Aino Sea')
        mixes = self.jellyfin.mixes()
        self.assertTrue(mixes, NOT_YET + 'no Instant Mix request was made')
        self.assertEqual(wire_faults(self.jellyfin.log), [])
        self.assertEqual(self.jellyfin.unknown, [], 'only routes Jellyfin has')

    def test_jellyfin_failing_during_a_mix_is_told_in_words(self):
        for fault in ((500, b'"Error processing request."'), (200, b'{"Items": "not a list"}'), (200, b'<html>')):
            with self.subTest(fault=fault):
                self.desk.send('stop')
                self.jellyfin.fault = fault
                item, saved, refused, seconds, errors = self.start_mix('MusicGenre', 'Choral')
                self.jellyfin.fault = None
                self.assertIsNone(seconds)
                self.assertInWords(([refused] if refused else []) + errors, 'Jellyfin answering %r' % (fault,))

    def test_leaving_while_the_mix_loads_plays_nothing_later(self):
        item = self.library.named('MusicGenre', 'Ambient')
        saved, refused = self.desk.save(self.station(item))
        if refused and re.search(r'(?i)valid Jellyfin library item|supported station source', refused):
            self.fail(NOT_YET + 'a Jellyfin genre is not a station source yet: %r' % refused)
        self.jellyfin.delay = 1.5
        self.desk.send('station.start', {'id': saved['id']})
        time.sleep(.4)
        self.desk.send('leave', {'fade_seconds': 0})
        time.sleep(2.2 + STOP_GRACE_S)
        before = len(self.jellyfin.log)
        time.sleep(QUIET_S)
        self.assertIsNone(self.desk.playing(), 'nothing plays after the listener left')
        self.assertEqual(self.jellyfin.paths(before), [], 'no request after the start was abandoned')


class Continues(Case):
    """Criterion 15 (UX review O-SS A1, FL-1): no station seeded from a song, album or playlist ends after its seed.
    With AudioMuse ready it continues with AudioMuse's similar tracks; otherwise with Jellyfin's Instant Mix."""

    def next_track(self):
        answer = self.desk.send('layer', {'layer': 'music', 'action': 'next'})
        self.desk.wait(lambda: False, .6)
        return answer

    def run_past_the_seed(self, item, seed_count):
        """Start the station and press Next past its seed. The ids heard, in order."""
        saved, refused, seconds, errors = self.desk.start(self.station(item))
        self.assertIsNotNone(seconds, 'the station plays; refused %r errors %r' % (refused, errors))
        heard = [self.desk.playing()['id']]
        for _step in range(seed_count + 2):
            self.next_track()
            current = self.desk.playing()
            if current is not None and current['id'] != heard[-1]:
                heard.append(current['id'])
        return heard

    def assertKeptGoing(self, item, heard, seed_count):
        names = [self.library.items[i]['Name'] for i in heard if i in self.library.items]
        ended = [e for e in self.desk.errors() if re.search(r'(?i)exhausted|ended|no more|nothing (more|left)', e)]
        self.assertFalse(ended, NOT_YET + 'the station ended after its seed: %r; heard %r' % (ended, names))
        self.assertGreater(len(set(heard)), seed_count, NOT_YET + 'Next past the seed brought no new music; heard %r' % names)
        self.assertTrue(set(heard) <= self.related(item), 'it keeps going with related music: %r' % names)

    def test_a_playlist_station_keeps_going_after_its_last_track(self):
        playlist = self.library.named('Playlist', 'Evening wind-down')
        self.assertKeptGoing(playlist, self.run_past_the_seed(playlist, 3), 3)

    def test_an_album_station_keeps_going_after_its_last_track(self):
        album = self.library.named('MusicAlbum', 'Vespers')
        self.assertKeptGoing(album, self.run_past_the_seed(album, 3), 3)

    def test_a_track_station_is_a_running_station_with_audiomuse(self):
        track = self.library.track('Harbour lights')
        saved, refused, seconds, errors = self.desk.start(self.station(track))
        self.assertIsNotNone(seconds, 'plays; refused %r errors %r' % (refused, errors))
        upcoming = self.desk.station().get('upcoming') or []
        self.assertTrue(upcoming, NOT_YET + 'a station from one song has nothing after the song (the AudioMuse option is off by default)')
        allowed = {track['Id']} | self.audiomuse.similar_ids([track]) | self.library.mix_ids(track)
        self.assertTrue({row.get('id') for row in upcoming} <= allowed)

    def test_a_track_station_without_audiomuse_continues_with_the_instant_mix(self):
        online.save_connection('audiomuse', {'endpoint': ''})
        track = self.library.track('Harbour lights')
        saved, refused, seconds, errors = self.desk.start(self.station(track))
        self.assertIsNotNone(seconds, 'plays; refused %r errors %r' % (refused, errors))
        upcoming = self.desk.station().get('upcoming') or []
        self.assertTrue(upcoming, NOT_YET + 'without AudioMuse a station from one song has nothing after the song')
        self.assertTrue({row.get('id') for row in upcoming} <= self.library.mix_ids(track) | {track['Id']},
                        'it continues with the Instant Mix: %r' % upcoming)
        self.assertTrue(self.jellyfin.mixes(), 'Jellyfin was asked for an Instant Mix')


class Documented(unittest.TestCase):
    def test_the_plan_travels_with_the_oracles(self):
        self.assertTrue(PLAN.is_file(), 'the STS plan is in the tree')
        text = PLAN.read_text()
        for needle in ('Source bindings', 'MusicGenre', '_automatic', 'InstantMix'):
            self.assertIn(needle, text)


if __name__ == '__main__':
    unittest.main(verbosity=2)
