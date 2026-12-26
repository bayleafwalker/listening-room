"""Station streams (programme P2): a station run headless on the service and published as one programme in two
variants, `full` (music and presenter) and `music` (music only), to authenticated listeners.

One `Stream` is one programme clock. A single thread paces 44.1 kHz stereo PCM in real time into two MP3 encoders
(ffmpeg), one per variant, and hands both the same number of samples on every step, so the variants cannot drift:

  * a track is decoded once and the same samples go to both variants;
  * a presenter slot is rendered before it airs as two buffers of exactly one length: the speech over an ambience
    bed for `full`, the bed alone for `music`. A slot that is not ready when its track change comes is dropped from
    both, so the presenter never delays the music.

The next track is fetched and its decoder started while the current one plays, so a track change adds no gap.
Listeners attach to a variant's encoded output and receive whole MP3 frames from the moment they join; nothing is
replayed from the past. A listener that stops reading (a paused player) loses its own oldest frames first and
slows nobody else down.

Decision 4: only sources that may leave the machine (the owner's Jellyfin library) are expanded into tracks. Every
other source is skipped and listed with its reason. Library audio is fetched with the service's own Jellyfin
credentials (JELLYFIN_URL, JELLYFIN_TOKEN, JELLYFIN_USER_ID) into a private temporary file, so the token never
reaches a command line, and nothing but Jellyfin's API is ever requested, for well-formed item ids only.

A station whose generation is `audiomuse` does not end when its listed tracks run out (PHC): while its last
track plays, the service asks AudioMuse (AUDIOMUSE_URL, optional bearer AUDIOMUSE_TOKEN) for tracks similar to it,
airs only those the library confirms as Audio items, and falls back to Jellyfin's Instant Mix of that track; what
aired in the last REPEAT_WINDOW tracks never comes again. When neither finds anything new, the station ends with
the reason in words. A stop always wins over a continuation in flight: a late answer airs nothing.

The presenter speaks only when the station enables it and the service has its two endpoints, both OpenAI-compatible
like the desktop's: PRESENTER_LLM_URL and PRESENTER_VOICE_URL (optional bearers in PRESENTER_LLM_TOKEN and
PRESENTER_VOICE_TOKEN). Without them the programme is music in both variants, and the status says why.
"""
import collections
import http.client
import json
import logging
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import http_fetch
import presenter
import station_engine

RATE, CHANNELS, WIDTH = 44100, 2, 2
FRAME = CHANNELS * WIDTH                     # bytes per PCM sample frame
BYTES_PER_SECOND = RATE * FRAME
TICK_BYTES = BYTES_PER_SECOND // 10          # the programme advances in 100 ms steps
VARIANTS = ('full', 'music')
BITRATE = 160                                # kbit/s, constant: MPEG-1 Layer III at 44.1 kHz
MP3_SAMPLES = 1152                           # PCM samples per MP3 frame
BACKLOG_SECONDS = 2                          # a listener that stops reading keeps at most this much, newest last
MAX_LISTENERS = 16                           # per stream, both variants together
MAX_STREAMS = 4
MAX_TRACK_BYTES = 1024 * 1024 * 1024
IDLE_SECONDS = 900                           # a stream nobody listens to stops after this (--idle-stop)
SLOT_PAD = .5                                # bed alone before and after the speech of a presenter slot
PRESENTER_TIMEOUT = 20                       # each presenter request; the slot is prepared during the track before it
START_ATTEMPTS = 3                           # tracks tried before a station that cannot fetch any is unavailable
START_SECONDS = 12                           # a start (listing and first track) gives up after this: the desktop's
                                             # handoff request waits 20 s, and must get an answer, not a timeout
RETRY_SECONDS = 2                            # after a track that cannot be fetched
ITEM_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')      # a Jellyfin item id; never a path
STATION_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}')
SIMILAR_N = 100                              # the most suggestions one AudioMuse request asks for
MIX_LIMIT = 200                              # the most items one Instant Mix (or any library listing) asks for
SIMILAR_SECONDS = 8                          # AudioMuse is given up after this; Instant Mix then carries on
LOOKUP_SECONDS = 8                           # each library lookup of a continuation
MAX_SIMILAR_BYTES = 4 * 1024 * 1024
REPEAT_WINDOW = station_engine.MAX_RECENT     # no track airs twice within this many aired tracks
LIBRARY_REASON = 'it may not leave this machine: only the owner\'s library reaches a station stream (Decision 4)'
# The bed of a presenter slot: quiet low-passed noise that breathes slowly, the same in both variants (fixed seed).
# It reaches 500 Hz so that a phone's speaker carries it, and stays below the range that makes speech clear.
BED = ('anoisesrc=color=brown:seed=7:amplitude=.5:sample_rate=%d,highpass=f=70,lowpass=f=500,'
       'tremolo=f=.12:d=.4,aformat=sample_fmts=s16:channel_layouts=stereo' % RATE)

log = logging.getLogger('listening-mcp.station')


# The running service's version, for the name it gives Jellyfin; mcp_service sets it (this module cannot import it).
SERVICE_VERSION = ''


class StreamError(Exception):
    """A station stream cannot start or be reached; the text is safe to show."""


def ffmpeg(program='ffmpeg'):
    path = os.environ.get('LISTENING_' + program.upper()) or shutil.which(program)
    if not path and program == 'ffmpeg':
        raise StreamError('station streams need ffmpeg on the service')
    return path


def item_id(value):
    if not isinstance(value, str) or not ITEM_ID.fullmatch(value):
        raise StreamError('not a library item id')
    return value


# ================================================================================================ the library

def jellyfin_headers(token):
    """What the service sends Jellyfin: its key in the Authorization header (never in a URL), under its own name."""
    return {'Authorization': http_fetch.jellyfin_authorization(token, 'listening-mcp', 'listening-mcp service',
                                                               'listening-mcp', SERVICE_VERSION or '0'),
            'User-Agent': 'listening-mcp' + ('/' + SERVICE_VERSION if SERVICE_VERSION else '')}


class Library:
    """The owner's Jellyfin, read with the service's own credentials."""

    def __init__(self, environ=None):
        environ = os.environ if environ is None else environ
        self.base, self.token, self.user = (environ.get(key, '').strip()
                                            for key in ('JELLYFIN_URL', 'JELLYFIN_TOKEN', 'JELLYFIN_USER_ID'))

    def configured(self):
        return bool(self.base.startswith(('http://', 'https://')) and self.token and self.user)

    def _request(self, path, params=None):
        url = self.base.rstrip('/') + path + ('?' + urllib.parse.urlencode(params) if params else '')
        return urllib.request.Request(url, headers=jellyfin_headers(self.token))

    def tracks(self, reference, timeout=8):
        """The Audio items a library reference stands for: itself, an album's tracks or a playlist's, or a genre's or
        an artist's Instant Mix (as the desktop plays it)."""
        identity, kind = item_id(reference.get('id')), reference.get('type')
        fields = {'UserId': self.user, 'Limit': 200, 'Fields': 'Genres,Tags,RunTimeTicks', 'EnableUserData': 'true',
                  'EnableTotalRecordCount': 'false'}
        if kind in station_engine.MIX_TYPES:
            return self.instant_mix(identity, timeout)
        if kind == 'Audio':
            request = self._request('/Items', dict(fields, Ids=identity))
        elif kind == 'Playlist':
            request = self._request('/Playlists/' + identity + '/Items', fields)
        else:
            request = self._request('/Items', dict(fields, ParentId=identity, Recursive='true', IncludeItemTypes='Audio',
                                                   SortBy='ParentIndexNumber,IndexNumber,SortName'))
        return self._audio(request, timeout, {identity} if kind == 'Audio' else None)

    def _audio(self, request, timeout, wanted=None):
        """The Audio items of a library answer (`{Items: [...]}`), those in `wanted` alone when it is given."""
        import online_services
        try:
            rows = http_fetch.fetch_json(request, timeout, 8 * 1024 * 1024, direct=True)['Items']
            if not isinstance(rows, list):
                raise ValueError
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as error:
            if hasattr(error, 'close'):
                error.close()
            raise StreamError('the library cannot be reached; try again later') from None
        result = []
        for row in rows[:MIX_LIMIT]:
            if not isinstance(row, dict) or row.get('Type') != 'Audio' or not ITEM_ID.fullmatch(str(row.get('Id'))):
                continue
            if wanted is not None and row['Id'] not in wanted:
                continue
            try:
                item = online_services._jf_item(row)
            except online_services.ConnectionError:
                item = None
            if item:
                result.append(item)
        return result

    def verify(self, identities, timeout=8):
        """The Audio items of the library among `identities` (well-formed item ids only), in their order. What the
        library does not confirm as audio is left out: a suggestion from elsewhere airs only through here."""
        wanted = [identity for identity in dict.fromkeys(identities) if isinstance(identity, str)
                  and ITEM_ID.fullmatch(identity)][:SIMILAR_N]
        if not wanted:
            return []
        request = self._request('/Items', {'UserId': self.user, 'Ids': ','.join(wanted), 'IncludeItemTypes': 'Audio',
                                           'Recursive': 'true', 'Fields': 'Genres,Tags,RunTimeTicks',
                                           'EnableUserData': 'true', 'EnableTotalRecordCount': 'false'})
        found = {item['id']: item for item in self._audio(request, timeout, set(wanted))}
        return [found[identity] for identity in wanted if identity in found]

    def instant_mix(self, identity, timeout=8):
        """Jellyfin's Instant Mix of one aired track: the track itself first, then audio of its genres."""
        request = self._request('/Items/' + item_id(identity) + '/InstantMix',
                                {'UserId': self.user, 'Limit': MIX_LIMIT, 'Fields': 'Genres,Tags,RunTimeTicks',
                                 'EnableUserData': 'true'})
        return self._audio(request, timeout)

    def fetch(self, identity, path, cancelled=lambda: False, timeout=30):
        """Download one track to `path`. False when it cannot be had (never raises for the network; a response cut
        short is http.client.IncompleteRead, which is no OSError)."""
        try:
            request = self._request('/Audio/' + item_id(identity) + '/stream', {'static': 'true'})
            with http_fetch.open_url(request, timeout, direct=True) as response, open(path, 'wb') as output:
                total, length = 0, response.headers.get('Content-Length')
                # read1 returns what one receive brought, so a library that drips bytes cannot hold the fetch
                # past `cancelled` (a whole-buffer read would wait for all of it, each receive inside `timeout`).
                read = getattr(response, 'read1', response.read)
                while chunk := read(256 * 1024):
                    total += len(chunk)
                    if total > MAX_TRACK_BYTES or cancelled():
                        return False
                    output.write(chunk)
                # A response cut short is no track: half a file would air as a track that ends early.
                return total > 0 and (length is None or not length.isdigit() or int(length) == total)
        except (OSError, ValueError, StreamError, http.client.HTTPException) as error:
            if hasattr(error, 'close'):
                error.close()
            return False


# ================================================================================================ similar music

class Similar:
    """AudioMuse-AI (v0.8.8's `GET /api/similar_tracks`): item ids of tracks similar to one the library holds. Read
    from AUDIOMUSE_URL, with AUDIOMUSE_TOKEN as a bearer when a proxy in front of it wants one. A hint only: what it
    names airs after the library confirmed it (`Library.verify`)."""

    def __init__(self, environ=None):
        environ = os.environ if environ is None else environ
        self.base = environ.get('AUDIOMUSE_URL', '').strip().rstrip('/')
        self.token = environ.get('AUDIOMUSE_TOKEN', '').strip()

    def configured(self):
        return self.base.startswith(('http://', 'https://'))

    def similar(self, identity, timeout=SIMILAR_SECONDS):
        """Ids AudioMuse calls similar to `identity`, most similar first. Raises StreamError, in words that name
        AudioMuse and never carry its address or token."""
        url = self.base + '/api/similar_tracks?' + urllib.parse.urlencode({'item_id': item_id(identity), 'n': SIMILAR_N})
        headers = {'Accept': 'application/json', 'User-Agent': 'listening-mcp'}
        if self.token:
            headers['Authorization'] = 'Bearer ' + self.token
        try:
            answer = http_fetch.fetch_json(urllib.request.Request(url, headers=headers), timeout, MAX_SIMILAR_BYTES,
                                           direct=True)
        except urllib.error.HTTPError as error:
            error.close()
            if error.code == 404:
                raise StreamError('AudioMuse found no similar tracks (it does not know the track or has nothing '
                                  'similar)') from None
            raise StreamError('AudioMuse could not suggest similar tracks (it answered HTTP %d)' % error.code) from None
        except http_fetch.TooLarge:
            raise StreamError('AudioMuse answered with more than %d MiB' % (MAX_SIMILAR_BYTES // 1048576)) from None
        except ValueError:
            raise StreamError('AudioMuse answered something that is not a list of tracks') from None
        except (OSError, http.client.HTTPException) as error:
            if hasattr(error, 'close'):
                error.close()
            reason = getattr(error, 'reason', error)
            if isinstance(reason, TimeoutError) or isinstance(error, TimeoutError):
                raise StreamError('AudioMuse did not answer within %d s' % timeout) from None
            raise StreamError('AudioMuse could not be reached') from None
        if isinstance(answer, dict):
            answer = answer.get('results')
        if not isinstance(answer, list):
            raise StreamError('AudioMuse answered something that is not a list of tracks')
        return [row['item_id'] for row in answer if isinstance(row, dict) and isinstance(row.get('item_id'), str)
                and ITEM_ID.fullmatch(row['item_id'])]


# ================================================================================================ the presenter

class Voice(presenter.Presenter):
    """The desktop's presenter rules (budget, repeat window, drops) with the service's endpoints and files."""

    def __init__(self, directory, environ=None):
        super().__init__()
        environ = os.environ if environ is None else environ
        self.directory = Path(directory)
        self.endpoints = {name: (environ.get(prefix + '_URL', '').strip(), environ.get(prefix + '_TOKEN', '').strip())
                          for name, prefix in (('presenter_llm', 'PRESENTER_LLM'), ('presenter_voice', 'PRESENTER_VOICE'))}

    def configured(self):
        return all(url.startswith(('http://', 'https://')) for url, _ in self.endpoints.values())

    def _request(self, service, path, payload, timeout):
        url, bearer = self.endpoints[service]
        headers = {'Content-Type': 'application/json'}
        if bearer:
            headers['Authorization'] = 'Bearer ' + bearer
        request = urllib.request.Request(url.rstrip('/') + path, data=json.dumps(payload).encode(), headers=headers,
                                         method='POST')
        try:
            with http_fetch.open_url(request, timeout, direct=True) as response:
                return http_fetch.read(response, presenter.MAX_AUDIO_BYTES)
        except (OSError, ValueError) as error:
            if hasattr(error, 'close'):
                error.close()
            raise ValueError('Presenter unavailable; music only') from None

    def _runtime_audio(self, audio):
        if not isinstance(audio, bytes) or not audio:
            raise ValueError('Presenter voice unavailable; music only')
        handle, name = tempfile.mkstemp(prefix='voice-', suffix='.wav', dir=self.directory)
        with os.fdopen(handle, 'wb') as output:
            output.write(audio)
        return Path(name)


def _pcm(arguments, seconds):
    """Exactly `seconds` of PCM from an ffmpeg run, cut or padded with silence. Raises OSError when it fails."""
    wanted = int(seconds * RATE) * FRAME
    result = subprocess.run([ffmpeg(), '-nostdin', '-loglevel', 'error', '-protocol_whitelist', 'file',
                             *arguments, '-t', '%.3f' % seconds,
                             '-f', 's16le', '-ar', str(RATE), '-ac', str(CHANNELS), 'pipe:1'],
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=60)
    if result.returncode or not result.stdout:
        raise OSError('ffmpeg could not render the slot')
    return result.stdout[:wanted].ljust(wanted, b'\0')


def render_slot(speech_path, duration):
    """(full, music): two PCM buffers of one length for a presenter slot whose speech lasts `duration` seconds.
    `music` is the ambience bed alone; `full` is the same bed, lower, with the speech over it."""
    seconds = duration + 2 * SLOT_PAD
    fades = 'afade=t=in:d=0.15,afade=t=out:st=%.3f:d=0.15' % (seconds - .15)
    music = _pcm(['-f', 'lavfi', '-i', BED + ',volume=.9,' + fades], seconds)
    full = _pcm(['-f', 'wav', '-i', str(speech_path), '-f', 'lavfi', '-i', BED + ',volume=.4,' + fades, '-filter_complex',
                 '[0:a]aresample=%d,aformat=sample_fmts=s16:channel_layouts=stereo,adelay=%d:all=1,apad[s];'
                 '[s][1:a]amix=inputs=2:duration=shortest:normalize=0' % (RATE, int(SLOT_PAD * 1000))], seconds)
    return full, music


# ================================================================================================ MP3 framing

_BITRATES = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_RATES = (44100, 48000, 32000, 0)


def frame_length(header):
    """The length in bytes of the MPEG-1 Layer III frame that starts with these 4 bytes, or 0 if it is not one."""
    if len(header) < 4 or header[0] != 0xFF or header[1] & 0xFE != 0xFA:
        return 0
    bitrate, rate = _BITRATES[header[2] >> 4], _RATES[(header[2] >> 2) & 3]
    if not bitrate or not rate:
        return 0
    return 144000 * bitrate // rate + ((header[2] >> 1) & 1)


class Framer:
    """Cuts an encoder's byte stream into whole MP3 frames, so every listener starts and resumes on a frame."""

    def __init__(self):
        self.pending = bytearray()

    def feed(self, data):
        """(bytes of whole frames, how many frames). Bytes that are not part of a frame are dropped."""
        self.pending += data
        frames, count, position, size = bytearray(), 0, 0, len(self.pending)
        while position + 4 <= size:
            length = frame_length(self.pending[position:position + 4])
            if not length:
                position += 1          # not at a frame (a tag, or noise): look for the next sync
                continue
            if position + length > size:
                break
            frames += self.pending[position:position + length]
            position, count = position + length, count + 1
        del self.pending[:position]
        return bytes(frames), count


# ================================================================================================ listeners

class Listener:
    """One connected device on one variant. `read` blocks for the next frames; a reader that falls behind loses
    the oldest first."""

    def __init__(self, variant, name):
        self.variant, self.name = variant, name
        self.joined = time.time()
        self.chunks, self.size, self.dropped = collections.deque(), 0, 0
        self.condition = threading.Condition()
        self.closed = self.started = False

    def push(self, chunk, limit):
        with self.condition:
            self.chunks.append(chunk)
            self.size += len(chunk)
            while self.size > limit and len(self.chunks) > 1:
                self.size -= len(self.chunks.popleft())
                self.dropped += 1
            self.condition.notify()

    def read(self, timeout):
        """Frames, b'' when nothing came within `timeout`, or None once the stream has ended."""
        with self.condition:
            if not self.chunks and not self.closed:
                self.condition.wait(timeout)
            if self.chunks:
                if not self.started and len(self.chunks) > 1:
                    # The first delivery is the newest frames only: a listener whose connection was slow to set
                    # up still joins at the current position, not at the moment it asked.
                    newest = self.chunks.pop()
                    self.dropped += len(self.chunks)
                    self.chunks.clear()
                    self.chunks.append(newest)
                self.started = True
                data = b''.join(self.chunks)
                self.chunks.clear()
                self.size = 0
                return data
            return None if self.closed else b''

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()


class Variant:
    def __init__(self, name):
        self.name = name
        self.process = None
        self.frames = 0
        self.marks = collections.deque(maxlen=400)      # (frames so far, monotonic time) per broadcast
        self.listeners = []


# ================================================================================================ one stream

WAITING = object()


class Stream:
    def __init__(self, key, station, tracks, skipped, library, idle_seconds=IDLE_SECONDS, on_stop=None, seed=None,
                 similar=None):
        self.key, self.library, self.idle_seconds, self.on_stop = key, library, idle_seconds, on_stop
        self.similar = similar or Similar({})
        self.station = station_engine.normalize(station)
        self.name = self.station['name']
        self.skipped = skipped
        # A generated station goes on with similar music when its listed tracks run out, whatever its end policy
        # (PHC decision D1); its programme therefore never repeats the listed tracks on its own.
        self.generated = self.station['generation']['kind'] == 'audiomuse'
        self.program = station_engine.Program(dict(self.station, end_policy='stop') if self.generated else self.station,
                                              tracks, seed=seed)
        self.end_reason = None
        # Picks that never aired (not fetched, or decoded to nothing): id -> the programme's pick count then. A
        # continuation leaves each out for the next REPEAT_WINDOW picks, as if it had aired, and may offer it again
        # after that. `undecoded` hands the play loop's failures to the thread that picks (`_take_back`).
        self.unplayable = {}
        self.undecoded = []
        self.directory = Path(tempfile.mkdtemp(prefix='listening-station-'))
        self.voice = Voice(self.directory)
        self.variants = {name: Variant(name) for name in VARIANTS}
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.skip_track = threading.Event()
        self.ready = queue.Queue(maxsize=1)
        self.started, self.clock = time.time(), 0.
        self.now = {'kind': 'starting'}
        self.track_bytes = 0
        self.reason = None
        self.problems = collections.deque(maxlen=5)
        self.attempts = self.fetched = 0
        self.on_air, self.first = False, None
        self.last_listener = time.monotonic()
        setting = self.station['presenter']
        self.speaks = setting['enabled'] and self.voice.configured()
        self.presenter_note = ('the service has no presenter endpoints (PRESENTER_LLM_URL, PRESENTER_VOICE_URL); '
                               'both variants carry music only' if setting['enabled'] and not self.speaks else '')

    # ------------------------------------------------------------------------------------------- life cycle

    def start(self, item=None, position=0., requested=None, deadline=None):
        """Fetch the first track, then go on air. With `item` (a handoff) the station starts at that track,
        `position` seconds in plus the time since `requested`; an item that is not in the station, or a position
        past its end, starts the next track from its beginning. Gives up at `deadline` (monotonic). Returns
        {'item', 'position'}: where it started. Whatever goes wrong, nothing is left running or on disk."""
        try:
            return self._start(item, position, time.monotonic() if requested is None else requested,
                               time.monotonic() + START_SECONDS if deadline is None else deadline)
        except BaseException:
            self._abort()
            raise

    def _start(self, item, position, requested, deadline):
        program = ffmpeg()
        handed = None
        if item is not None:
            handed = next((track for track in self.program.candidates if track.get('id') == item), None)
            try:
                if handed is not None:
                    if station_engine.in_order(self.station):
                        self.program.start_at(handed)     # what came before it was heard on the desktop
                    self.program.play_next(handed)
            except ValueError:
                handed = None
        first, continued = None, False
        for _ in range(START_ATTEMPTS):
            left = deadline - time.monotonic()
            if left <= 0:
                raise StreamError('the library answered too slowly to start the station within %d s' % START_SECONDS)
            track = self.program.next()
            if track is None and self.generated and not continued:
                # A handoff of a station that already ended (its last track at or past its end) resumes after it.
                continued = True
                track = self.program.next() if self._go_on(deadline) else None
            if track is None:
                break
            entry = self._fetched(track, lambda: time.monotonic() > deadline, max(1., left))
            if entry is None:
                self._not_aired(track)
                continue
            if handed is not None and track.get('id') == handed['id']:
                handed = None
                entry['seek'] = max(0., position) + time.monotonic() - requested
                duration = self._duration(entry['path'], track, max(1., deadline - time.monotonic()))
                if duration is not None and entry['seek'] >= duration:
                    entry['path'].unlink(missing_ok=True)
                    continue
            first = self.first = entry
            break
        if first is None:
            if time.monotonic() > deadline:
                raise StreamError('the library answered too slowly to start the station within %d s' % START_SECONDS)
            raise StreamError(self.end_reason or 'no track of this station could be fetched from the library')
        try:
            for variant in self.variants.values():
                variant.process = subprocess.Popen(
                    [program, '-nostdin', '-loglevel', 'error', '-f', 's16le', '-ar', str(RATE), '-ac', str(CHANNELS),
                     '-i', 'pipe:0', '-c:a', 'libmp3lame', '-b:a', '%dk' % BITRATE, '-write_xing', '0',
                     '-id3v2_version', '0', '-flush_packets', '1', '-f', 'mp3', 'pipe:1'],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
            self._decoder(first)
        except OSError:
            raise StreamError('station streams need a working ffmpeg on the service') from None
        self.on_air = True
        for variant in self.variants.values():
            self._thread(self._encoded, 'station-' + variant.name, variant)
        self._thread(self._programme, 'station-programme', first)
        self._thread(self._prepare, 'station-prepare')
        log.info('station:%s on air (%d tracks, %d sources skipped)', self.key, len(self.program.candidates),
                 len(self.skipped))
        return {'item': first['item'].get('id'), 'position': round(first['seek'], 1)}

    def _thread(self, target, name, *args):
        """A stream thread never dies quietly: whatever it raises is logged and takes the station off air, so no
        station is left airing silence with its encoders running."""
        def run():
            try:
                target(*args)
            except Exception as error:
                log.exception('station:%s %s failed', self.key, name)
                self.stop('%s failed on the service (%s)' % (name, error.__class__.__name__))
        threading.Thread(target=run, name=name, daemon=True).start()

    def _abort(self):
        """A start that failed: no hook, no threads; end the encoders and remove the directory."""
        self.stopped.set()
        self._reap()
        self._discard(self.first)
        shutil.rmtree(self.directory, ignore_errors=True)

    def _reap(self):
        for variant in self.variants.values():
            process = variant.process
            if process is None:
                continue
            try:
                process.kill()
            except OSError:
                pass
            for pipe in (process.stdin, process.stdout):
                try:
                    pipe.close()
                except (OSError, ValueError):
                    pass
            try:
                process.wait(5)
            except subprocess.TimeoutExpired:
                pass

    def stop(self, reason='stopped'):
        with self.lock:
            if self.stopped.is_set():
                return
            self.reason = reason
            self.stopped.set()
            listeners = [listener for variant in self.variants.values() for listener in variant.listeners]
            for variant in self.variants.values():
                variant.listeners = []
        for listener in listeners:
            listener.close()
        for variant in self.variants.values():
            if variant.process:
                try:
                    variant.process.terminate()
                except OSError:
                    pass
        threading.Thread(target=self._cleanup, daemon=True).start()
        log.info('station:%s off air: %s', self.key, reason)
        if self.on_stop:
            try:
                self.on_stop(self)
            except Exception:
                log.exception('station:%s stop hook failed', self.key)

    def _cleanup(self):
        time.sleep(.5)                  # the encoders were asked to end; the programme thread sees its pipe close
        self._reap()
        while True:
            try:
                self._discard(self.ready.get_nowait())
            except queue.Empty:
                break
        time.sleep(1)
        shutil.rmtree(self.directory, ignore_errors=True)

    def skip(self):
        self.skip_track.set()

    # ------------------------------------------------------------------------------------------- listeners

    def join(self, variant, name):
        listener = Listener(variant, name)
        with self.lock:
            if self.stopped.is_set() or variant not in self.variants:
                raise StreamError('station:%s is not on air' % self.key)
            if sum(len(v.listeners) for v in self.variants.values()) >= MAX_LISTENERS:
                raise StreamError('station:%s has all its listeners' % self.key)
            self.variants[variant].listeners.append(listener)
        return listener

    def leave(self, listener):
        listener.close()
        with self.lock:
            listeners = self.variants[listener.variant].listeners
            if listener in listeners:
                listeners.remove(listener)
            self.last_listener = time.monotonic()

    def listeners(self):
        with self.lock:
            return sum(len(variant.listeners) for variant in self.variants.values())

    def _encoded(self, variant):
        """Read one encoder's MP3 and hand whole frames to that variant's listeners."""
        framer, limit = Framer(), BACKLOG_SECONDS * BITRATE * 125
        output = variant.process.stdout
        while True:
            try:
                data = output.read(4096)
            except (OSError, ValueError):
                data = b''
            if not data:
                break
            frames, count = framer.feed(data)
            if not count:
                continue
            with self.lock:
                variant.frames += count
                variant.marks.append((variant.frames, time.monotonic()))
                listeners = list(variant.listeners)
            for listener in listeners:
                listener.push(frames, limit)
        self.stop('the %s encoder ended' % variant.name)

    # ------------------------------------------------------------------------------------------- continuation

    def _bounded(self, work, seconds):
        """`work()` in a thread, given up after `seconds` or as soon as the station stops: (done, value or error).
        A late answer is dropped where it lands, so a stop always wins over a continuation in flight."""
        box = {}
        done = threading.Event()

        def run():
            try:
                box['value'] = work()
            except Exception as error:             # noqa: BLE001  (handed to the caller, which says why)
                box['error'] = error
            done.set()
        threading.Thread(target=run, name='station-continuation', daemon=True).start()
        until = time.monotonic() + seconds
        while not done.is_set() and not self.stopped.is_set() and time.monotonic() < until:
            done.wait(.1)
        if not done.is_set():
            return False, None
        return True, box.get('error', box.get('value'))

    def _note(self, problem):
        if problem not in self.problems:
            self.problems.append(problem)

    def _not_aired(self, track):
        """A pick that could not be fetched or decoded never aired: the programme takes it back, so the continuation
        starts from the latest track that did play and the repeat window counts aired tracks only. Only the thread
        that picks calls this (the start, then `_prepare`); the play loop hands its failures over in `undecoded`."""
        self.program.not_aired(track)
        self.unplayable[track.get('id')] = self.program.picked

    def _take_back(self):
        """Take back the tracks the play loop found it could not decode. True when there were any."""
        with self.lock:
            failed, self.undecoded = self.undecoded, []
        for track in failed:
            self._not_aired(track)
        return bool(failed)

    def _go_on(self, deadline=None):
        """`_continue`, from the tracks that aired: what the play loop could not decode is taken back first, and
        asked again when the track that was starting as the request went out turns out not to decode either."""
        self._take_back()
        found = self._continue(deadline)
        while not self.stopped.is_set() and self._take_back():
            found = self._continue(deadline)
        return found

    def _continue(self, deadline=None):
        """Add similar music after the station's last track: AudioMuse's suggestions of the latest track, confirmed
        by the library, or else Jellyfin's Instant Mix of it, leaving out what aired in the last REPEAT_WINDOW
        tracks. True when something new was added; otherwise `end_reason` says why in words."""
        def left(bound):
            return bound if deadline is None else max(.5, min(bound, deadline - time.monotonic()))
        recent = [track.get('id') for track in self.program.recent]
        if not recent:
            self.end_reason = 'similar music could not be found: no track has aired yet to start from'
            return False
        # `aired` is what the continuation leaves out: the window of tracks that played, and the picks that failed
        # within the last REPEAT_WINDOW picks (they are not aired and never the seed).
        self.unplayable = {identity: at for identity, at in self.unplayable.items()
                           if self.program.picked - at < REPEAT_WINDOW}
        seed, aired, why, found = recent[-1], set(recent) | set(self.unplayable), [], []
        if self.similar.configured():
            done, answer = self._bounded(lambda: self.similar.similar(seed, left(SIMILAR_SECONDS)), left(SIMILAR_SECONDS))
            if self.stopped.is_set():
                return False
            if not done:
                answer = StreamError('AudioMuse did not answer within %d s' % SIMILAR_SECONDS)
            if isinstance(answer, Exception):
                said = str(answer) if isinstance(answer, StreamError) else 'AudioMuse failed (%s)' % type(answer).__name__
                why.append(said)
                self._note('%s; Instant Mix carries on' % said)
            else:
                fresh = [identity for identity in answer if identity not in aired]
                said = 'AudioMuse suggested nothing new that the library holds as audio'
                if fresh:
                    done, answer = self._bounded(lambda: self.library.verify(fresh, left(LOOKUP_SECONDS)),
                                                 left(LOOKUP_SECONDS))
                    if self.stopped.is_set():
                        return False
                    found = answer if done and isinstance(answer, list) else []
                    if not (done and isinstance(answer, list)):
                        said = ('the library could not confirm AudioMuse\'s suggestions (%s)'
                                % ('it did not answer within %d s' % LOOKUP_SECONDS if not done else
                                   str(answer) if isinstance(answer, StreamError) else type(answer).__name__))
                if not found:
                    why.append(said)
                    self._note(said + '; Instant Mix carries on')
        if not found:
            done, answer = self._bounded(lambda: self.library.instant_mix(seed, left(LOOKUP_SECONDS)), left(LOOKUP_SECONDS))
            if self.stopped.is_set():
                return False
            if done and isinstance(answer, list):
                found = [track for track in answer if track['id'] not in aired]
                if not found:
                    why.append('Instant Mix offered nothing that has not just played')
            else:
                why.append('Instant Mix could not be had from the library')
        if not found:
            self.end_reason = 'similar music could not be found: ' + '; '.join(why)
            return False
        # Tracks older than the repeat window may come back; the window itself never repeats.
        self.program.consumed = {station_engine.identity(track) for track in self.program.recent}
        self.program.candidates = [dict(track) for track in {track['id']: track for track in found}.values()]
        self.program.queue = []
        self.program.refill()
        log.info('station:%s continues with %d similar tracks', self.key, len(self.program.candidates))
        return bool(self.program.queue)

    # ------------------------------------------------------------------------------------------- preparation

    def _fetched(self, track, cancelled=None, timeout=30):
        """The track on disk as a programme entry, or None when the library did not give it."""
        self.attempts += 1
        path = self.directory / ('track-%d' % self.attempts)
        if not self.library.fetch(track.get('id'), path, cancelled or self.stopped.is_set, timeout):
            path.unlink(missing_ok=True)
            self.problems.append('could not fetch %s from the library' % self._title(track))
            return None
        self.fetched += 1
        return {'item': track, 'path': path, 'seek': 0., 'decoder': None, 'slot': None, 'closed': False,
                'number': self.fetched, 'cancel': threading.Event()}

    def _duration(self, path, track, timeout=20):
        probe = ffmpeg('ffprobe')
        if probe:
            try:
                result = subprocess.run([probe, '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0',
                                         str(path)], capture_output=True, text=True, timeout=min(20, timeout),
                                        stdin=subprocess.DEVNULL)
                return float(result.stdout.strip())
            except (OSError, ValueError, subprocess.SubprocessError):
                pass
        duration = track.get('duration')
        return float(duration) if isinstance(duration, (int, float)) and duration > 0 else None

    def _decoder(self, entry):
        seek = ['-ss', '%.3f' % entry['seek']] if entry['seek'] > 0 else []
        entry['decoder'] = subprocess.Popen(
            [ffmpeg(), '-nostdin', '-loglevel', 'error', '-protocol_whitelist', 'file', *seek, '-i', str(entry['path']),
             '-vn', '-f', 's16le',
             '-ar', str(RATE), '-ac', str(CHANNELS), 'pipe:1'],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def _discard(self, entry):
        if not isinstance(entry, dict):
            return
        with self.lock:
            entry['closed'] = True
        decoder = entry.get('decoder')
        if decoder:
            decoder.kill()
            decoder.stdout.close()
            decoder.wait()
        entry['path'].unlink(missing_ok=True)

    def _prepare(self):
        """Keep the next track on disk with its decoder started, and its presenter slot in the making, while the
        current one plays. The queue holds one entry: the look-ahead is one track."""
        while not self.stopped.is_set():
            self._take_back()
            if self.ready.full():
                self.stopped.wait(.1)
                continue
            track = self.program.next()
            if track is None and self.generated and self._go_on():
                continue
            if track is None:
                self.ready.put(None)                    # the station's last track is already queued or playing
                return
            entry = self._fetched(track)
            if entry is None:
                self._not_aired(track)
                self.stopped.wait(RETRY_SECONDS)
                continue
            try:
                self._decoder(entry)
            except (OSError, StreamError):
                self._not_aired(track)
                self._discard(entry)
                continue
            every = self.station['presenter']['budget']['every_tracks']
            # As on the desktop: the first track end is a slot, then every `every_tracks` ends.
            if self.speaks and (entry['number'] - 2) % every == 0:
                threading.Thread(target=self._slot, args=(entry,), name='station-presenter', daemon=True).start()
            self.ready.put(entry)
            if self.stopped.is_set():
                self._discard(entry)

    def _slot(self, entry):
        """Prepare the slot before `entry`. It airs only if it is whole when the track change comes."""
        item = entry['item']
        cancel = entry['cancel']
        record = {'origin': 'jellyfin', 'item_id': item.get('id')}
        try:
            segment, drop = self.voice.prepare_slot(self.station, item, record, timeout=PRESENTER_TIMEOUT, cancel=cancel)
        except Exception:
            segment, drop = None, ('presenter failed', ())
        if drop:
            self.voice.record_drop(*drop)
        if not segment:
            return
        try:
            full, music = render_slot(segment['_audio_path'], segment['duration'])
        except (OSError, subprocess.SubprocessError, StreamError):
            self.voice.record_drop('voice could not be mixed', segment.get('sources', ()))
            return
        finally:
            self.voice.discard(segment)
        with self.lock:
            if entry['closed']:
                self.voice.record_drop('not ready before the track change', segment.get('sources', ()))
            else:
                entry['slot'] = {'full': full, 'music': music, 'segment': segment}

    # ------------------------------------------------------------------------------------------- the programme clock

    def _programme(self, entry):
        self._origin, self._written = time.monotonic(), 0
        silence = bytes(TICK_BYTES)
        try:
            while not self.stopped.is_set():
                if entry is WAITING:
                    try:
                        entry = self.ready.get_nowait()
                    except queue.Empty:
                        self.now = {'kind': 'waiting'}
                        self.skip_track.clear()         # Next with nothing on air: the track that arrives plays
                        self._emit(silence, silence)    # the next track is not here yet: the clock runs on silence
                        continue
                if entry is None:
                    self.stop(self.end_reason or 'the station played its last track')
                    return
                try:
                    self._air(entry)
                finally:
                    self._discard(entry)
                entry = WAITING
        except (OSError, ValueError):
            self.stop('an encoder stopped taking audio')

    def _emit(self, full, music):
        """One step of the clock: the same number of samples to both encoders, then wait for real time."""
        with self.lock:
            now = time.monotonic()
            if any(variant.listeners for variant in self.variants.values()):
                self.last_listener = now
            idle = now - self.last_listener > self.idle_seconds
        if idle:
            self.stop('nobody listened for %d s' % self.idle_seconds)
        self.variants['full'].process.stdin.write(full)
        self.variants['music'].process.stdin.write(music)
        self._written += len(full)
        self.clock = self._written / BYTES_PER_SECOND
        wait = self._origin + self.clock - time.monotonic()
        if wait > 0:
            self.stopped.wait(wait)
        elif wait < -1:
            self._origin -= wait                         # stalled for over a second: do not catch up in a burst

    def _air(self, entry):
        item = entry['item']
        with self.lock:
            slot, entry['closed'] = entry['slot'], True  # a slot still in the making is dropped: music goes first
        entry['cancel'].set()
        if slot:
            self.now = {'kind': 'presenter', 'next': item.get('id')}
            self.voice.record_played(slot['segment'])
            full, music = slot['full'], slot['music']
            for start in range(0, len(full), TICK_BYTES):
                if self.stopped.is_set():
                    return
                if self.skip_track.is_set():            # next during a slot ends the slot and plays its track
                    self.skip_track.clear()
                    break
                self._emit(full[start:start + TICK_BYTES], music[start:start + TICK_BYTES])
        self.track_bytes = 0
        self.now = {'kind': 'track', 'item': item.get('id'), 'title': str(item.get('name') or ''),
                    'artist': str(item.get('artist') or ''), 'album': str(item.get('album') or ''),
                    'seek': entry['seek']}
        output = entry['decoder'].stdout
        skipped = False
        while not self.stopped.is_set():
            if self.skip_track.is_set():                # cleared only here, where the skip is carried out
                self.skip_track.clear()
                skipped = True
                break
            chunk = output.read(TICK_BYTES)
            chunk = chunk[:len(chunk) - len(chunk) % FRAME]
            if not chunk:
                break
            self._emit(chunk, chunk)
            self.track_bytes += len(chunk)
        if not self.track_bytes and not skipped and not self.stopped.is_set():
            self.problems.append('could not decode %s' % self._title(item))
            with self.lock:
                self.undecoded.append(item)             # it did not air: the picking thread takes it back

    @staticmethod
    def _title(item):
        return ' — '.join(part for part in (str(item.get('artist') or ''), str(item.get('name') or '')) if part) or 'a track'

    # ------------------------------------------------------------------------------------------- status

    def offset_ms(self):
        """How far apart the two variants' encoded outputs are, measured on the service: the time between the
        moments each variant reached the same MP3 frame. None until both have produced audio."""
        with self.lock:
            full, music = list(self.variants['full'].marks), list(self.variants['music'].marks)
        if not full or not music:
            return None
        behind, ahead = (full, music) if full[-1][0] <= music[-1][0] else (music, full)
        frames, moment = behind[-1]
        reached = next((at for count, at in ahead if count >= frames), None)
        if reached is None:
            return None
        return round(abs(moment - reached) * 1000, 1)

    def status(self):
        """What a listener hears now: `item` and `position` (seconds into it) are those of the audio going out."""
        now = dict(self.now)
        track = now['kind'] == 'track'
        value = {'playing': not self.stopped.is_set(), 'station': self.name, 'title': now.get('title', ''),
                 'artist': now.get('artist', ''), 'album': now.get('album', ''),
                 'item': now.get('item') if track else None,
                 'position': round(now['seek'] + self.track_bytes / BYTES_PER_SECOND, 1) if track else 0.,
                 'listeners': self.listeners(), 'now': now['kind'], 'on_air_seconds': round(self.clock, 1),
                 'end_policy': self.station['end_policy'], 'generation': self.station['generation']['kind'],
                 'same_programme': True, 'variant_offset_ms': self.offset_ms(),
                 'presenter': {'enabled': self.station['presenter']['enabled'], 'note': self.presenter_note,
                               'segments': [{k: v for k, v in segment.items() if not k.startswith('_') and k != 'sources'}
                                            for segment in self.voice.segments[-5:]]},
                 'problems': list(self.problems)}
        if self.stopped.is_set():
            value['reason'] = self.reason
        return value

    def streams(self):
        return {variant: stream_path(self.key, variant) for variant in VARIANTS}


def stream_path(key, variant):
    return '/stream/%s/%s.mp3' % (key, variant)


# ================================================================================================ all streams

def split_sources(station):
    """(sources that may leave, [{'source_id', 'name', 'reason'}] for the rest). No URL of a skipped source."""
    leaving, skipped = [], []
    for source in station.get('sources', []):
        reference = source.get('reference') if isinstance(source.get('reference'), dict) else {}
        label = str(source.get('source_id') or source.get('id') or 'source')
        name = str(source.get('name') or reference.get('name') or label)
        if not station_engine.may_leave(source):
            skipped.append({'source_id': label, 'name': name, 'reason': LIBRARY_REASON})
        elif not ITEM_ID.fullmatch(str(reference.get('id'))):
            skipped.append({'source_id': label, 'name': name, 'reason': 'its library reference is not an item id'})
        else:
            leaving.append(source)
    return leaving, skipped


class Stations:
    """The streams on air, by station id (a saved station's id, or handoff-<session>)."""

    def __init__(self, library=None, idle_seconds=IDLE_SECONDS, on_stop=None, similar=None):
        self.library = library or Library()
        self.similar = similar or Similar()
        self.idle_seconds, self.on_stop = idle_seconds, on_stop
        self.lock = threading.Lock()
        self.streams = {}
        self.starting = {}              # key -> Event set when that start has finished, either way
        self.cancelled = {}             # key -> why a stop asked the start in progress not to go on air
        self.ended = {}                 # key -> why the last stream of that key ended

    def get(self, key):
        with self.lock:
            return self._get(key)

    def _get(self, key):
        stream = self.streams.get(key)
        if stream is not None and stream.stopped.is_set():
            self.ended[key] = stream.reason
            del self.streams[key]
            stream = None
        return stream

    def start(self, key, station, item=None, position=0., requested=None, reuse=False):
        """Put `station` on air under `key`: (stream, where it started). With `reuse` a stream of that key already
        on air, or one another request is starting, is returned as it is (where it started: None); without it the
        new stream replaces the old. Raises StreamError, whose `skipped` lists the sources left out, with a reason
        that can be shown.

        The key is reserved under the lock for the seconds a start takes, so two requests never build one station
        twice and a start in progress counts toward MAX_STREAMS. A stop that arrives during the start is carried
        out when the start ends: the station does not go on air, and the start raises StreamError."""
        requested = time.monotonic() if requested is None else requested
        while True:
            with self.lock:
                current, pending = self._get(key), self.starting.get(key)
                if pending is None:
                    if current is not None and reuse:
                        return current, None
                    others = {k for k in list(self.streams) if self._get(k) is not None} | set(self.starting)
                    if len(others - {key}) >= MAX_STREAMS:
                        error = StreamError('the service already runs %d station streams; stop one first' % MAX_STREAMS)
                        error.skipped = split_sources(station)[1]
                        raise error
                    done = self.starting[key] = threading.Event()
                    break
            pending.wait(START_SECONDS + 5)       # that start ends first; then reuse its stream or replace it
        deadline = time.monotonic() + START_SECONDS     # counted from here: a wait behind another start is not its own
        stream = None
        leaving, skipped = split_sources(station)
        try:
            stream = self._build(key, station, leaving, skipped, deadline)
            starts = stream.start(item, position, requested, deadline)
            with self.lock:
                stopped = self.cancelled.pop(key, None)
                if stopped is None:
                    older, self.streams[key] = self.streams.get(key), stream
                    self.ended.pop(key, None)
            if stopped is not None:
                stream.on_stop = None           # it never went on air for anyone: there is nothing to tell
                stream.stop(stopped)
                raise StreamError('it was stopped while it started (%s)' % stopped)
        except StreamError as error:
            error.skipped = skipped
            raise
        except Exception as error:
            log.exception('station:%s could not start', key)
            if stream is not None:
                stream._abort()
            failure = StreamError('the station could not start on the service (%s)' % error.__class__.__name__)
            failure.skipped = skipped
            raise failure from None
        finally:
            with self.lock:
                del self.starting[key]
                self.cancelled.pop(key, None)
            done.set()
        if older is not None:
            older.stop('replaced by a new start')
        return stream, starts

    def _build(self, key, station, leaving, skipped, deadline):
        if not leaving:
            raise StreamError('no source of this station may leave the machine: only the owner\'s library '
                              'reaches a station stream')
        if not self.library.configured():
            raise StreamError('the library is not configured on the service (JELLYFIN_URL, JELLYFIN_TOKEN, '
                              'JELLYFIN_USER_ID)')
        ffmpeg()
        tracks, seen = [], set()
        for source in leaving:
            left = deadline - time.monotonic()
            if left <= 0:
                raise StreamError('the library answered too slowly to start the station within %d s' % START_SECONDS)
            for track in self.library.tracks(source['reference'], min(8., max(1., left))):
                if track['id'] not in seen:
                    seen.add(track['id'])
                    tracks.append(track)
        if not tracks:
            raise StreamError('its library sources hold no playable track')
        return Stream(key, dict(station, sources=leaving, fallbacks=[]), tracks, skipped, self.library,
                      self.idle_seconds, self.on_stop, similar=self.similar)

    def stop(self, key, reason='stopped'):
        """Stop the stream of `key`, and keep a start in progress from going on air. True when there was either."""
        with self.lock:
            stream = self._get(key)
            pending = key in self.starting
            if pending:
                self.cancelled[key] = reason
        if stream is not None:
            stream.stop(reason)
            self.get(key)
        return stream is not None or pending

    def close(self):
        with self.lock:
            streams = list(self.streams.values())
        for stream in streams:
            stream.stop('the service is shutting down')
