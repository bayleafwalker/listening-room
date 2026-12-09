"""Independent acceptance oracles for O18S (station streams).

Owned by the O18S acceptance author, written from docs/plans/listening-room-stations.md (criteria 2-17 and 21) alone,
without the implementation. Two kinds of test live here:

* ORACLE self-tests: the MP3 frame reader, the capture analysis (which track, where in it, speech, silence), the fake
  library and the stream listener. Each has a negative control. They pass before the feature exists.
* PRODUCT checks: the real `src/mcp_service.py serve` on 127.0.0.1 with real `token` commands, a fake Jellyfin that
  serves synthetic tracks, and fake presenter services. The oracle listens as a phone player would (a plain GET
  with the token in the header or the URL), decodes what it received with ffmpeg and measures it with numpy.
  These FAIL (cleanly, with a message naming what is missing) until the implementation exists.

How a capture is read. Every fixture track is a steady tone of its own (which track) plus a tone that rises with the
position in the track (where). The fake voice service answers with a 5 kHz tone that no track contains, so that
tone in a capture is presenter speech. A presenter clip planted by a hostile handoff is a 6.5 kHz tone.

The product checks run as scenarios: each starts its own service, runs in a thread beside the others (they wait on
real time) and records named findings. A test asserts the findings of one criterion. A scenario that cannot go on
(as on main, where `token add --listener` does not exist) fails every test that depends on it with the reason.

Everything runs on loopback (tests/netguard.py). The service gets no XDG_RUNTIME_DIR, as in the cluster. ffmpeg must
be on PATH (it is in the package's check inputs and the dev shell). Criteria 1, 19 and 20 are not here: see the plan.

Author-set numbers (the plan lists them in italics):
  FIRST_AUDIO_S 5     a listener's audio starts within 5 s of its request
  POSITION_S 3        join, resume and status positions agree with what is heard within 3 s
  PACE 20 s -> 16..26 s of audio arrive in 20 s of listening
  GAP_S 1.0           silence (below -50 dBFS) never lasts longer than 1.0 s, track changes and presenter slots included
  STALL_S 3           bytes never stop arriving for longer than 3 s
  END_S 5             a revoked, replaced or stopped stream ends within 5 s
  OFFSET_S 2          a track starts within 2 s of the same moment in both variants
  FIRST_FRAME 4096    the first MP3 frame starts within the first 4 KiB
  SPEECH_PRESENT .2 / SPEECH_ABSENT .003  the share of a quarter-second's power at the speech tone, above the noise
                      beside it (.003 is speech 25 dB under the music)
  TRACK_SHARE .08 / TRACK_RUN 3  a quarter second names a track when its tone holds 8% of the power above the noise
                      beside it, in a run of at least 3 quarter seconds that name the same track

Revisions (the plan's Revisions section lists them too):

2026-12-08, acceptance author: two harness repairs. No criterion and no bound changes; no product defect.
* Criterion 10, "tracks start together" (OFFSET_S 2 s). Reason: `analyse` named a track from the largest peak in
  250-1150 Hz holding 8% of the power within 12 Hz of a fixture tone, with no correction for noise (unlike its speech
  reading). A broadband presenter bed has such quarter seconds by chance. Original failure: with the implementation's
  brown-noise bed up to 500 Hz (feat/o18s before 2045e2a), 357 of 7641 bed-only quarter seconds (4.7%) named a track;
  one of them within 3 s before a true start was joined to that track by `segments` and moved its start up to 2.5 s
  earlier in one variant, so about 2 of 8 concurrent runs reported starts more than 2 s apart. Pink noise crossed the
  line as well. The implementation then moved its bed under 200 Hz (2045e2a) to fit the oracle, which is the wrong
  way round. Now the tonal share is what the peak's band holds above the bands beside it, and a track is named only
  in a run of TRACK_RUN quarter seconds: measured over 1900 s each of brown and pink noise up to 1 kHz, no quarter
  second names a track (the first version: 296 and 229 of 7600). A fixture track reads as before (share .62 to .74,
  with or without a bed under it), its start is still the first quarter second of the run, and the 2 s bound stands.
  `BedOracle` holds the proof and its negative controls.
* The port helper shared with O18M (`o18m.free_port`): see its note in tests/test_listening_o18m_oracles.py.
  Original failure: "Address already in use" and `initialize ... HTTP 401` when scenario threads or suites that
  started together were given the same port.

2026-12-09, acceptance author (JF1): the fake library authenticates as the real Jellyfin does. A gap in the oracle,
and a product defect behind it; no criterion and no bound is weakened.
* Original failure: on deployed 2.13.0 no station could start. The service sent the legacy `X-Emby-Token` header
  (src/station_stream.py `Library._request`); the live Jellyfin has legacy authorization disabled and answered 401
  to it (and to `?api_key=`) on /System/Info and /Users/<id>/Items, and 200 only to `Authorization: MediaBrowser
  Client="...", Device="...", DeviceId="...", Version="...", Token="<key>"`.
* Gap: `FakeLibrary` "answered generously" and never looked at the credential, so every product check passed.
* Now `FakeLibrary` answers 401 unless the request carries that Authorization header with the service's key
  (`o18m.jellyfin_refuses`; `FakeAndListenerOracle` has the controls). Every product scenario therefore depends on
  it. `test_c07_the_library_is_asked_as_jellyfin_requires` (scenario `library auth`) states it explicitly for the
  track list and for the audio fetch. Original binding: criterion 7 ("`play` ... starts it") and the contract's
  "Library audio comes from `JELLYFIN_URL` ... with the token in a header"; the header is now named.
"""
import atexit
import base64
import http.client
import http.server
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import types
import unittest
import urllib.parse
import wave

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_listening_o18m_oracles as o18m   # noqa: E402  (helpers only: the service runner, the MCP client, fakes)

SERVICE = o18m.SERVICE
PLAN = ROOT / 'docs/plans/listening-room-stations.md'

FIRST_AUDIO_S, POSITION_S, GAP_S, STALL_S, END_S, OFFSET_S = 5, 3, 1.0, 3, 5, 2
FIRST_FRAME = 4096
SPEECH_PRESENT, SPEECH_ABSENT = .2, .003
SILENCE = 10 ** (-50 / 20)
TRACK_SHARE = .08
TRACK_RUN = 3
CAPTURE_S = 48           # the two-variant capture: at least four 8 s tracks and two presenter slots
FAILURE_CAPTURE_S = 30
IDLE_STOP = 4

RATE = 44100             # fixture tracks
AR = 16000               # captures are decoded to mono at this rate
WINDOW = 4000            # a quarter of a second
SWEEP = 1500             # the position tone starts here
SPEECH_HZ, CLIP_HZ = 5000, 6500


def _track(index, album, base, seconds, slope, name):
    identity = '%s%02d' % (album[:30], index)
    return {'id': identity, 'album': album, 'base': base, 'seconds': seconds, 'slope': slope, 'name': name,
            'index': index}


SHORT_ALBUM, LONG_ALBUM, TINY_ALBUM = 'a0' * 16, 'b1' * 16, 'c2' * 16
SHORT = [_track(i, SHORT_ALBUM, 300 + 60 * i, 8, 20, 'Short piece %d' % (i + 1)) for i in range(8)]
LONG = [_track(i, LONG_ALBUM, 850 + 100 * i, 60, 25, 'Long piece %d' % (i + 1)) for i in range(2)]
TINY = [_track(i, TINY_ALBUM, 1010 + 60 * i, 4, 20, 'Tiny piece %d' % (i + 1)) for i in range(2)]
TRACKS = {track['id']: track for track in SHORT + LONG + TINY}
ALBUMS = {SHORT_ALBUM: ('Short works', SHORT), LONG_ALBUM: ('Long works', LONG), TINY_ALBUM: ('Tiny works', TINY)}
USER_ID = 'feedfacefeedfacefeedfacefeedface'
YT_URL = 'https://www.youtube.com/watch?v=Zq8CanaryYT1'
TWITCH_URL = 'https://www.twitch.tv/canarytwitchchannel'
PRESENTER_ON = {'enabled': True, 'budget': {'every_tracks': 2, 'max_seconds': 6}}


# ------------------------------------------------------------------------------------------------- fixture audio

def tone(frequency, seconds, rate, amplitude):
    t = np.arange(int(seconds * rate)) / rate
    return amplitude * np.sin(2 * np.pi * frequency * t)


def wav_bytes(samples, rate, channels=2):
    data = (np.clip(samples, -1, 1) * 32767).astype('<i2')
    if channels == 2:
        data = np.repeat(data, 2)
    output = io.BytesIO()
    with wave.open(output, 'wb') as out:
        out.setnchannels(channels)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(data.tobytes())
    return output.getvalue()


def track_samples(track, start=0., seconds=None):
    seconds = track['seconds'] - start if seconds is None else seconds
    t = start + np.arange(int(seconds * RATE)) / RATE
    return (.25 * np.sin(2 * np.pi * track['base'] * t)
            + .15 * np.sin(2 * np.pi * (SWEEP * t + track['slope'] * t * t / 2)))


_AUDIO, _AUDIO_LOCK = {}, threading.Lock()


def track_audio(identity):
    with _AUDIO_LOCK:
        if identity not in _AUDIO:
            _AUDIO[identity] = wav_bytes(track_samples(TRACKS[identity]), RATE)
        return _AUDIO[identity]


def speech_wav(frequency=SPEECH_HZ, seconds=4.):
    return wav_bytes(tone(frequency, seconds, 24000, .4), 24000, channels=1)


def need_ffmpeg():
    path = shutil.which('ffmpeg')
    if not path:
        raise AssertionError('ffmpeg is needed on PATH to decode stream captures')
    return path


def encode_mp3(samples, rate=RATE, bitrate='128k'):
    result = subprocess.run([need_ffmpeg(), '-v', 'error', '-f', 'wav', '-i', 'pipe:0', '-codec:a', 'libmp3lame', '-b:a',
                             bitrate, '-write_xing', '0', '-id3v2_version', '0', '-f', 'mp3', 'pipe:1'],
                            input=wav_bytes(samples, rate), capture_output=True, timeout=120)
    if result.returncode != 0:
        raise AssertionError('ffmpeg could not encode the oracle fixture: %s' % result.stderr[-300:])
    return result.stdout


def decode(data):
    """(mono int16 samples at AR, ffmpeg's exit status)."""
    result = subprocess.run([need_ffmpeg(), '-v', 'error', '-f', 'mp3', '-i', 'pipe:0', '-f', 's16le', '-ac', '1', '-ar',
                             str(AR), 'pipe:1'], input=data, capture_output=True, timeout=180)
    return np.frombuffer(result.stdout[:len(result.stdout) // 2 * 2], dtype='<i2'), result.returncode


# ------------------------------------------------------------------------------------------------- MP3 frames

V1_RATES = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320]
V2_RATES = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]
SAMPLE_RATES = {3: [44100, 48000, 32000], 2: [22050, 24000, 16000], 0: [11025, 12000, 8000]}


def frame_at(data, offset):
    """The Layer III frame header at `offset`, or None."""
    if offset + 4 > len(data) or data[offset] != 0xFF or data[offset + 1] & 0xE0 != 0xE0:
        return None
    version, layer = (data[offset + 1] >> 3) & 3, (data[offset + 1] >> 1) & 3
    bitrate_index, rate_index = data[offset + 2] >> 4, (data[offset + 2] >> 2) & 3
    if version == 1 or layer != 1 or bitrate_index in (0, 15) or rate_index == 3:
        return None
    bitrate = (V1_RATES if version == 3 else V2_RATES)[bitrate_index]
    rate = SAMPLE_RATES[version][rate_index]
    length = (144000 if version == 3 else 72000) * bitrate // rate + ((data[offset + 2] >> 1) & 1)
    return {'version': version, 'rate': rate, 'bitrate': bitrate, 'channels': 1 if data[offset + 3] >> 6 == 3 else 2,
            'length': length, 'samples': 1152 if version == 3 else 576}


def parse_mp3(data):
    """Walk the frames of a capture. `first` is the offset of the first frame (after an ID3v2 tag), `breaks` counts
    the places where a frame was not followed by another frame, `seconds` is the audio the frames hold."""
    start = 0
    if data[:3] == b'ID3' and len(data) >= 10:
        start = 10 + ((data[6] & 0x7F) << 21 | (data[7] & 0x7F) << 14 | (data[8] & 0x7F) << 7 | (data[9] & 0x7F))

    def sync(offset):
        while offset + 4 <= len(data):
            head = frame_at(data, offset)
            if head and (offset + head['length'] + 4 > len(data) or frame_at(data, offset + head['length'])):
                return offset
            offset += 1
        return None

    offset = sync(start)
    found = {'first': None if offset is None else offset - start, 'frames': 0, 'breaks': 0, 'formats': set(),
             'bitrates': set(), 'seconds': 0.}
    while offset is not None and offset + 4 <= len(data):
        head = frame_at(data, offset)
        if head is None:
            found['breaks'] += 1
            offset = sync(offset + 1)
            continue
        found['frames'] += 1
        found['formats'].add((head['version'], head['rate'], head['channels']))
        found['bitrates'].add(head['bitrate'])
        found['seconds'] += head['samples'] / head['rate']
        offset += head['length']
    return found


# ------------------------------------------------------------------------------------------------- reading a capture

def analyse(pcm, first_version=False):
    """One row per quarter second: t (its middle), rms, track (a fixture id or None), pos (seconds into the track or
    None), speech and clip (the share of power at the presenter's and the planted clip's tone).

    A track is named by its steady tone: the largest peak in 250-1150 Hz, within 12 Hz of a fixture tone, holding
    TRACK_SHARE of the power above what the bands beside it predict, in TRACK_RUN or more consecutive rows that name
    the same track. `first_version` reads as the suite did before the 2026-12-08 revision (the raw share of the peak,
    any single row); only BedOracle's negative control uses it."""
    samples = pcm.astype(np.float64) / 32768
    frequencies = np.fft.rfftfreq(WINDOW, 1 / AR)
    shape = np.hanning(WINDOW)
    rows = []
    for index in range(len(samples) // WINDOW):
        part = samples[index * WINDOW:(index + 1) * WINDOW]
        rms = float(np.sqrt(np.mean(part * part)))
        power = np.abs(np.fft.rfft(part * shape)) ** 2
        total = float(power[1:].sum()) + 1e-12

        def peak(low, high):
            mask = np.where((frequencies >= low) & (frequencies <= high))[0]
            top = mask[int(np.argmax(power[mask]))]
            return float(frequencies[top]), float(power[max(top - 3, 0):top + 4].sum()) / total

        def share(frequency):
            # The power of a tone at `frequency`: its band less what the bands beside it predict, so that noise
            # (ambience, a coder's own) does not count as the tone.
            def band(low, high):
                return float(power[(frequencies >= frequency + low) & (frequencies <= frequency + high)].sum())
            beside = (band(-200, -60) + band(60, 200)) * 60 / 280
            return max(0., band(-30, 30) - beside) / total

        base, base_share = peak(250, 1150)
        sweep, sweep_share = peak(1400, 3400)
        if not first_version:
            # Above the noise beside it (20 to 48 Hz away on each side: nearer than any other fixture tone).
            top = int(round(base * WINDOW / AR))
            beside = float(power[max(top - 12, 0):max(top - 4, 0)].sum() + power[top + 5:top + 13].sum())
            base_share = max(0., base_share - beside * 7 / 16 / total)
        track = None
        if rms > SILENCE and base_share > TRACK_SHARE:
            near = min(TRACKS.values(), key=lambda item: abs(item['base'] - base))
            if abs(near['base'] - base) <= 12:
                track = near['id']
        position = None
        if track and sweep_share > .03:
            position = (sweep - SWEEP) / TRACKS[track]['slope']
        rows.append({'t': (index + .5) * WINDOW / AR, 'rms': rms, 'track': track, 'pos': position,
                     'speech': share(SPEECH_HZ), 'clip': share(CLIP_HZ)})
    start = 0
    while not first_version and start < len(rows):
        end = start + 1
        while end < len(rows) and rows[end]['track'] == rows[start]['track']:
            end += 1
        if rows[start]['track'] and end - start < TRACK_RUN:
            for row in rows[start:end]:
                row['track'] = row['pos'] = None
        start = end
    return rows


def longest_silence(pcm, step=800):
    """The longest run below -50 dBFS, in seconds (50 ms steps)."""
    samples = pcm.astype(np.float64) / 32768
    longest = run = 0
    for index in range(len(samples) // step):
        part = samples[index * step:(index + 1) * step]
        run = run + 1 if np.sqrt(np.mean(part * part)) < SILENCE else 0
        longest = max(longest, run)
    return longest * step / AR


def segments(rows, minimum=1.):
    """Runs of one track: [{'track', 'start', 'end', 'pos'}] (pos is the position heard at `start`)."""
    found, current = [], None
    for row in rows:
        if row['track'] is None:
            continue
        if current and current['track'] == row['track'] and row['t'] - current['end'] < 3:
            current['end'] = row['t']
            if current['pos'] is None and row['pos'] is not None:
                current['pos'] = row['pos'] - (row['t'] - current['start'])
        else:
            current = {'track': row['track'], 'start': row['t'], 'end': row['t'], 'pos': row['pos']}
            found.append(current)
    return [item for item in found if item['end'] - item['start'] >= minimum]


def heard_at(rows, t, reach=1.5):
    """(track, position) heard at capture time `t`, from the nearest row that names a position; else (None, None)."""
    near = [row for row in rows if row['pos'] is not None and abs(row['t'] - t) <= reach]
    if not near:
        return None, None
    row = min(near, key=lambda item: abs(item['t'] - t))
    return row['track'], row['pos'] + (t - row['t'])


# ------------------------------------------------------------------------------------------------- the fakes

class FakeLibrary:
    """A Jellyfin that holds the fixture albums and serves their tracks as WAV. It answers generously (any Items
    query, any /Audio/<id>/ path) and records every request. Revision 2026-12-09 (JF1): generous in the paths only.
    Like a current Jellyfin it answers 401 unless the request carries `Authorization: MediaBrowser ..., Token="<key>"`
    with the service's key (`o18m.JELLYFIN_SECRET`); the first version never looked at the credential."""

    def __init__(self):
        owner = self
        self.requests = []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *_):
                pass

            def send(self, status, body, kind='application/json', extra=()):
                self.send_response(status)
                self.send_header('Content-Type', kind)
                self.send_header('Content-Length', str(len(body)))
                for key, value in extra:
                    self.send_header(key, value)
                self.end_headers()
                if self.command != 'HEAD':
                    try:
                        self.wfile.write(body)
                    except OSError:
                        pass

            def do_GET(self):
                owner.requests.append((self.path, dict(self.headers)))
                if o18m.jellyfin_refuses(self, o18m.JELLYFIN_SECRET):
                    return
                path, _, query = self.path.partition('?')
                parts = [part for part in path.split('/') if part]
                params = {key.lower(): value[0] for key, value in urllib.parse.parse_qs(query).items()}
                known = next((part for part in parts if part in TRACKS), None)
                if known and (parts[0].lower() == 'audio' or parts[-1].lower() in ('download', 'file')):
                    return self.audio(track_audio(known))
                if parts and parts[0].lower() == 'audio':
                    return self.send(404, b'{}')
                user = {'Id': USER_ID, 'Name': 'listener'}
                if parts and parts[0].lower() == 'users' and len(parts) <= 2:
                    return self.send(200, json.dumps([user] if len(parts) == 1 else user).encode())
                if 'system' in [part.lower() for part in parts]:
                    return self.send(200, json.dumps({'ServerName': 'fixture', 'Version': '10.10.0', 'Id': 'fixture'}).encode())
                last = parts[-1] if parts else ''
                if last in TRACKS:
                    return self.send(200, json.dumps(owner.row(TRACKS[last])).encode())
                if last in ALBUMS:
                    return self.send(200, json.dumps(owner.album(last)).encode())
                if len(parts) >= 2 and parts[-1].lower() == 'items' and parts[-2] in ALBUMS:      # /Playlists/<id>/Items
                    rows = [owner.row(track) for track in ALBUMS[parts[-2]][1]]
                elif last.lower() == 'items':
                    parent = params.get('parentid') or params.get('albumids') or params.get('albumid')
                    if params.get('ids'):
                        wanted = params['ids'].split(',')
                        rows = [owner.row(TRACKS[i]) for i in wanted if i in TRACKS] + [owner.album(i) for i in wanted if i in ALBUMS]
                    elif parent in ALBUMS:
                        rows = [owner.row(track) for track in ALBUMS[parent][1]]
                    elif parent:
                        rows = []
                    elif params.get('includeitemtypes', '').lower() == 'audio':
                        rows = [owner.row(track) for track in TRACKS.values()]
                    else:
                        rows = [owner.album(identity) for identity in ALBUMS]
                else:
                    return self.send(404, b'{}')
                self.send(200, json.dumps({'Items': rows, 'TotalRecordCount': len(rows), 'StartIndex': 0}).encode())

            do_HEAD = do_GET

            def audio(self, data):
                match = re.fullmatch(r'bytes=(\d*)-(\d*)', self.headers.get('Range', ''))
                if match and (match.group(1) or match.group(2)):
                    first = int(match.group(1)) if match.group(1) else len(data) - int(match.group(2))
                    last = int(match.group(2)) if match.group(1) and match.group(2) else len(data) - 1
                    first, last = max(first, 0), min(last, len(data) - 1)
                    return self.send(206, data[first:last + 1], 'audio/wav',
                                     [('Content-Range', 'bytes %d-%d/%d' % (first, last, len(data))), ('Accept-Ranges', 'bytes')])
                self.send(200, data, 'audio/wav', [('Accept-Ranges', 'bytes')])

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def row(track):
        return {'Id': track['id'], 'Name': track['name'], 'Type': 'Audio', 'MediaType': 'Audio',
                'Artists': ['Fixture Ensemble'], 'AlbumArtist': 'Fixture Ensemble',
                'AlbumArtists': [{'Name': 'Fixture Ensemble', 'Id': 'e' * 32}], 'Album': ALBUMS[track['album']][0],
                'AlbumId': track['album'], 'IndexNumber': track['index'] + 1, 'ParentIndexNumber': 1,
                'RunTimeTicks': track['seconds'] * 10000000, 'Container': 'wav'}

    @staticmethod
    def album(identity):
        name, tracks = ALBUMS[identity]
        return {'Id': identity, 'Name': name, 'Type': 'MusicAlbum', 'AlbumArtist': 'Fixture Ensemble',
                'RunTimeTicks': sum(track['seconds'] for track in tracks) * 10000000, 'ChildCount': len(tracks)}

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


class FakePresenter:
    """The language and voice services (the two requests src/presenter.py makes). Modes: 'ok' answers a new sentence
    and a 4 s speech tone, 'slow' the same after 20 s, 'nonsense' a broken JSON and bytes that are no WAV."""

    def __init__(self, mode='ok'):
        owner = self
        self.mode, self.chats, self.voices = mode, [], []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
                speech = self.path.rstrip('/').endswith('/audio/speech')
                (owner.voices if speech else owner.chats).append(body)
                if owner.mode == 'slow':
                    time.sleep(20)
                if owner.mode == 'nonsense':
                    data, kind = (b'RIFFnot-a-wave' * 64, 'audio/wav') if speech else (b'{"choices": "soon', 'application/json')
                elif speech:
                    data, kind = speech_wav(), 'audio/wav'
                else:
                    text = 'Link %d. That was a piece by the Fixture Ensemble.' % len(owner.chats)
                    data, kind = json.dumps({'choices': [{'message': {'role': 'assistant', 'content': text}}]}).encode(), 'application/json'
                try:
                    self.send_response(200)
                    self.send_header('Content-Type', kind)
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    pass

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


# ------------------------------------------------------------------------------------------------- a listener

class Listener:
    """A phone player: one GET, then it reads whatever arrives and notes when. `hold()` stops reading without
    closing (a stalled player); `stop()` closes."""

    def __init__(self, port, path, token=None, headers=None, method='GET', body=None):
        send = {'User-Agent': 'VLC/3.0.20 LibVLC/3.0.20', 'Accept': '*/*'}
        if token is not None:
            send['Authorization'] = 'Bearer ' + token
        send.update(headers or {})
        self.path, self.requested = path, time.monotonic()
        self.chunks, self.ended, self.stopped, self.held = [], None, False, threading.Event()
        self.connection = http.client.HTTPConnection('127.0.0.1', port, timeout=12)
        self.connection.request(method, path, body=body, headers=send)
        self.sock = self.connection.sock
        self.response = self.connection.getresponse()
        self.status = self.response.status
        self.headers = {key.lower(): value for key, value in self.response.getheaders()}
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        try:
            while not self.stopped:
                if self.held.is_set():
                    time.sleep(.05)
                    continue
                data = self.response.read1(8192)
                if not data:
                    break
                self.chunks.append((time.monotonic(), data))
        except (OSError, http.client.HTTPException, ValueError, AttributeError):      # closed under the read
            pass
        if not self.stopped:
            self.ended = time.monotonic()

    @property
    def first(self):
        return self.chunks[0][0] if self.chunks else None

    def data(self):
        return b''.join(chunk for _, chunk in list(self.chunks))

    def received(self, since=None, until=None):
        return sum(len(chunk) for at, chunk in list(self.chunks) if (since is None or at >= since) and (until is None or at <= until))

    def longest_wait(self, since=None, until=None):
        """The longest time without a byte between `since` and `until` (default: the first byte and now or the end)."""
        times = [at for at, _ in list(self.chunks)]
        since = since if since is not None else (times[0] if times else self.requested)
        until = until if until is not None else (self.ended or time.monotonic())
        marks = [since] + [at for at in times if since <= at <= until] + [until]
        return max(b - a for a, b in zip(marks, marks[1:]))

    def alive(self, within=2.):
        """Still open and a byte arrived in the last `within` seconds."""
        return self.ended is None and bool(self.chunks) and time.monotonic() - self.chunks[-1][0] <= within

    def hold(self, held=True):
        (self.held.set if held else self.held.clear)()

    def stop(self):
        self.stopped = True
        for closing in (lambda: self.sock.shutdown(socket.SHUT_RDWR), self.response.close, self.connection.close):
            try:
                closing()
            except (OSError, AttributeError):
                pass


def ask(port, path, token=None, headers=None, method='GET', body=None, seconds=1.5):
    """A request that should be refused: (status, headers, the bytes that arrived in `seconds`)."""
    listener = Listener(port, path, token, headers, method, body)
    o18m.wait_until(lambda: listener.ended is not None, seconds)
    listener.stop()
    return listener.status, listener.headers, listener.data()


def no_audio(status, headers, data):
    """True when a refusal carries no audio: not audio/mpeg, small, and no MP3 frames."""
    return 'audio' not in headers.get('content-type', '') and len(data) < 4096 and parse_mp3(data)['frames'] < 3


class Capture:
    """What one listener received, decoded and read."""

    def __init__(self, listener):
        self.listener = listener
        self.raw = listener.data()
        self.frames = parse_mp3(self.raw)
        self.pcm, self.exit = decode(self.raw) if self.raw else (np.zeros(0, dtype='<i2'), 1)
        self.rows = analyse(self.pcm)
        self.silence = longest_silence(self.pcm)
        self.segments = segments(self.rows)

    def wall(self, t):
        return self.listener.first + t


# ------------------------------------------------------------------------------------------------- the service under test

class StationService(o18m.RunningService):
    """The real `mcp_service.py serve` (O18M's runner) with a presenter environment and no XDG_RUNTIME_DIR."""

    def __init__(self, directory, args=(), jellyfin=None, presenter=None):
        self.directory = Path(directory)
        self.state = self.directory / 'state'
        self.port = o18m.free_port()
        self.log = self.directory / ('service-%d.log' % self.port)
        environment = dict(os.environ, PYTHONUNBUFFERED='1', JELLYFIN_URL=jellyfin, JELLYFIN_TOKEN=o18m.JELLYFIN_SECRET,
                           JELLYFIN_USER_ID=USER_ID)
        for name in ('XDG_RUNTIME_DIR', 'PRESENTER_LLM_URL', 'PRESENTER_VOICE_URL', 'PRESENTER_LLM_TOKEN', 'PRESENTER_VOICE_TOKEN'):
            environment.pop(name, None)
        if presenter:
            environment.update(PRESENTER_LLM_URL=presenter, PRESENTER_VOICE_URL=presenter)
        self.environment = environment
        with open(self.log, 'ab') as output:
            self.process = subprocess.Popen(
                [sys.executable, str(SERVICE), 'serve', '--listen', '127.0.0.1:%d' % self.port, '--state',
                 str(self.state), *args], stdout=output, stderr=subprocess.STDOUT, env=environment, cwd=self.directory)

        def ready():
            if self.process.poll() is not None:
                return True
            try:
                with socket.create_connection(('127.0.0.1', self.port), timeout=.2):
                    return True
            except OSError:
                return False
        o18m.wait_until(ready, o18m.STARTUP_S)
        if self.process.poll() is not None:
            raise AssertionError('O18S is not implemented yet: `mcp_service.py serve %s` exited (%s): %s'
                                 % (' '.join(args), self.process.returncode, self.output()[-600:]))


RIGS = []


def library_source(album):
    return {'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': album, 'type': 'MusicAlbum',
                                                  'name': ALBUMS[album][0]}}


class Rig:
    """One service with its own library, state and tokens."""

    def __init__(self, args=(), presenter=None):
        if not SERVICE.is_file():
            raise AssertionError(o18m.missing(SERVICE))
        self.dir = Path(tempfile.mkdtemp(prefix='o18s-'))
        self.library = FakeLibrary()
        self.listeners, self.count = [], 0
        RIGS.append(self)
        self.service = StationService(self.dir, args, jellyfin=self.library.url, presenter=presenter)
        self.port = self.service.port
        self.composer = o18m.McpClient(self.port, self.service.token('composer', ('compose', 'configure')))

    def close(self):
        for listener in self.listeners:
            listener.stop()
        if getattr(self, 'service', None):
            self.service.stop()
        self.library.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def compose(self, name, sources, **extra):
        status, body = self.composer.call('create_station', dict({'name': name, 'sources': sources}, **extra))
        value = o18m.tool_value(body)
        if not o18m.succeeded(status, body) or not isinstance(value, dict) or not value.get('id'):
            raise AssertionError('create_station %r failed: %r' % (name, body))
        return value['id']

    def performer(self, station):
        self.count += 1
        return o18m.McpClient(self.port, self.service.token('performer-%d' % self.count, ('read', 'perform'),
                                                            ['station:' + station, 'desktop:den']))

    def play(self, client, station):
        status, body = client.call('play', {'target': 'station:' + station, 'station_id': station})
        value = o18m.tool_value(body)
        if not o18m.succeeded(status, body) or not isinstance(value, dict):
            raise AssertionError('O18S is not implemented yet: play on station:%s did not start it: %s'
                                 % (station, o18m.refusal_text(status, body) or body))
        return value

    def status(self, client, station):
        status, body = client.call('session_status', {'target': 'station:' + station})
        value = o18m.tool_value(body)
        return value if o18m.succeeded(status, body) and isinstance(value, dict) else {}

    def listener_token(self, name, stations=()):
        extra = ['--listener']
        for station in stations:
            extra += ['--station', station]
        result = self.service.cli('add', name, *extra, check=False)
        lines = [line for line in result.stdout.strip().splitlines() if line.strip()]
        try:
            return json.loads(lines[-1])['token']
        except (IndexError, ValueError, KeyError, TypeError):
            raise AssertionError('O18S is not implemented yet: `token add %s --listener` did not print {"token": ...}: %s'
                                 % (name, (result.stderr or result.stdout)[-300:])) from None

    def open(self, path, token=None, headers=None):
        listener = Listener(self.port, path, token, headers)
        self.listeners.append(listener)
        return listener

    def listen(self, station, variant, token, query=False):
        """A listener on a running station (the token in the header, or in the URL). Fails unless it answers 200."""
        path = '/stream/%s/%s.mp3' % (station, variant)
        listener = self.open(path + '?token=' + token, None) if query else self.open(path, token)
        if listener.status != 200:
            listener.stop()
            raise AssertionError('GET %s with a listener token answered %s, not 200' % (path, listener.status))
        return listener

    def follow(self, link):
        """Open a handoff link as a phone would, on loopback: its path and query, no header."""
        parts = urllib.parse.urlsplit(link)
        return self.open(parts.path + ('?' + parts.query if parts.query else ''))

    def handoff(self, token, body=None, method='POST', headers=None, raw=None):
        send = {'Content-Type': 'application/json'}
        if token is not None:
            send['Authorization'] = 'Bearer ' + token
        send.update(headers or {})
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        status, response_headers, answer = o18m.http_request(self.port, method, '/desktop/handoff', data, send)
        return status, o18m.parse_body(response_headers, answer)

    def handed(self, token, body):
        """A handoff that must work: its answer and the moment it was asked."""
        asked = time.monotonic()
        status, answer = self.handoff(token, body)
        links = (answer or {}).get('links') if isinstance(answer, dict) else None
        if status != 200 or not isinstance(links, dict) or not links.get('full') or not links.get('music'):
            raise AssertionError('O18S is not implemented yet: POST /desktop/handoff answered %s %r, not 200 with links'
                                 % (status, answer))
        return answer, asked


@atexit.register
def _close_rigs():
    for rig in RIGS:
        try:
            rig.close()
        except Exception:      # noqa: BLE001  (cleanup at exit)
            pass


def wait_data(listener, seconds, limit=None):
    """Wait until the listener holds `seconds` of wall time since its first byte."""
    limit = limit if limit is not None else seconds + FIRST_AUDIO_S + 5
    return o18m.wait_until(lambda: listener.ended is not None
                           or (listener.first and time.monotonic() - listener.first >= seconds), limit, .1)


def ends_within(listener, seconds=END_S):
    return bool(o18m.wait_until(lambda: listener.ended is not None, seconds + 1, .1))


def first_heard(capture):
    """(wall time, track, position) of the first quarter second in which a position can be read."""
    row = next((row for row in capture.rows if row['pos'] is not None), None)
    return (capture.wall(row['t']), row['track'], row['pos']) if row else (None, None, None)


def handoff_body(album=LONG_ALBUM, item=None, position=None, **station):
    body = {'station': dict({'name': 'Evening station', 'sources': [library_source(album)], 'end_policy': 'repeat'},
                            **station)}
    if item is not None:
        body['item'] = {'provider': 'jellyfin', 'id': item}
    if position is not None:
        body['position'] = position
    return body


# ================================================================================================= scenarios

class Scenario:
    """A product run in its own thread. `note(key, ok, detail)` records a finding; a test reads it with `verdict`."""

    def __init__(self, function, *args):
        self.function, self.args = function, args
        self.notes, self.info, self.stopped = {}, {}, None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        try:
            self.function(self, *self.args)
        except AssertionError as failure:
            self.stopped = str(failure) or 'an assertion failed'
        except Exception as failure:      # noqa: BLE001  (anything unexpected is a failed check, not a suite error)
            self.stopped = 'unexpected %r at %s' % (failure, traceback.format_exc().strip().splitlines()[-3:])

    def note(self, key, ok, detail=''):
        self.notes[key] = (bool(ok), str(detail)[:1200])

    def verdict(self, key):
        self.thread.join()
        if key in self.notes:
            return self.notes[key]
        return False, 'the scenario stopped before this check: %s' % (self.stopped or 'the check was never reached')


def format_notes(s, label, capture):
    """Criterion 6 on one capture."""
    headers, frames = capture.listener.headers, capture.frames
    s.note(label + ' headers', headers.get('content-type', '').split(';')[0].strip() == 'audio/mpeg'
           and 'content-length' not in headers and 'no-store' in headers.get('cache-control', ''), headers)
    one = len(frames['formats']) == 1 and len(frames['bitrates']) == 1
    version, rate, channels = next(iter(frames['formats'])) if frames['formats'] else (None, None, None)
    bitrate = next(iter(frames['bitrates'])) if frames['bitrates'] else 0
    s.note(label + ' frames', frames['first'] is not None and frames['first'] <= FIRST_FRAME and frames['frames'] >= 100
           and one and version == 3 and rate in (44100, 48000) and channels == 2 and 128 <= bitrate <= 320,
           'first frame at %s, %s frames, formats (version, rate, channels) %s, bit rates %s'
           % (frames['first'], frames['frames'], sorted(frames['formats']), sorted(frames['bitrates'])))
    s.note(label + ' decodes', capture.exit == 0 and len(capture.pcm) / AR >= .95 * frames['seconds'] > 0,
           'ffmpeg exit %s, %.1f s decoded of %.1f s in frames' % (capture.exit, len(capture.pcm) / AR, frames['seconds']))


def continuity_notes(s, label, capture, stopped_at, changes=2):
    """Criterion 9 on one capture."""
    listener = capture.listener
    s.note(label + ' stays open', listener.ended is None, 'the stream ended by itself %.1f s after its first byte'
           % ((listener.ended or 0) - (listener.first or 0)))
    s.note(label + ' frames contiguous', capture.frames['breaks'] == 0 and len(capture.frames['formats']) == 1,
           '%d breaks, formats %s' % (capture.frames['breaks'], sorted(capture.frames['formats'])))
    seen = [item['track'] for item in capture.segments]
    s.note(label + ' track changes seen', len(seen) - 1 >= changes,
           'the capture must cross %d track changes to judge them; heard %s' % (changes, [TRACKS[i]['name'] for i in seen]))
    s.note(label + ' no silence', len(seen) - 1 >= changes and capture.silence <= GAP_S,
           'longest silence %.2f s (bound %.1f s)' % (capture.silence, GAP_S))
    wait = listener.longest_wait(until=stopped_at)
    s.note(label + ' no stall', bool(listener.chunks) and wait <= STALL_S, 'longest time without a byte %.1f s' % wait)


def start_offsets(captures):
    """Criterion 10 on a capture of each variant: (the tracks and their start times after the first, per variant;
    whether both play the same tracks in the same order; how far apart each track starts in the two)."""
    order = {name: [(item['track'], capture.wall(item['start'])) for item in capture.segments[1:]]
             for name, capture in captures.items()}
    both = min(len(order['full']), len(order['music']))
    same = both >= 2 and [t for t, _ in order['full'][:both]] == [t for t, _ in order['music'][:both]]
    offsets = [abs(a[1] - b[1]) for a, b in zip(order['full'][:both], order['music'][:both])] if same else []
    return order, same, offsets


def started(rig, album=SHORT_ALBUM, **extra):
    station = rig.compose('Station of ' + ALBUMS[album][0], [library_source(album)], **dict({'end_policy': 'repeat'}, **extra))
    client = rig.performer(station)
    return station, client, rig.play(client, station)


def scenario_programme(s):
    """Criteria 6, 8 (pace), 9 and 10: one station with a presenter, both variants captured at once."""
    presenter = FakePresenter('ok')
    rig = Rig(presenter=presenter.url)
    token = rig.listener_token('phone')
    station, client, played = started(rig, presenter=PRESENTER_ON)
    paths = {name: '/stream/%s/%s.mp3' % (station, name) for name in ('full', 'music')}
    s.note('play names both stream paths', played.get('streams') == paths, played)
    full, music = rig.listen(station, 'full', token), rig.listen(station, 'music', token, query=True)
    time.sleep(CAPTURE_S)
    stopped_at = time.monotonic()
    full.stop(), music.stop()
    captures = {'full': Capture(full), 'music': Capture(music)}
    for name, capture in captures.items():
        format_notes(s, 'format: %s' % name, capture)
        continuity_notes(s, 'continuity: %s' % name, capture, stopped_at)
        listener, rate = capture.listener, next(iter(capture.frames['bitrates']), 0) * 1000 / 8
        got = listener.received(listener.first, listener.first + 20) / rate if rate and listener.first else 0
        s.note('pace: %s' % name, 16 <= got <= 26, '%.1f s of audio arrived in the first 20 s' % got)
    spoken = [row for row in captures['full'].rows if row['speech'] > SPEECH_PRESENT]
    s.note('full carries the presenter', len(spoken) >= 4,
           '%d quarter seconds of speech in the full variant; the voice service was asked %d times, the language service %d times'
           % (len(spoken), len(presenter.voices), len(presenter.chats)))
    loudest = max((row['speech'] for row in captures['music'].rows), default=1)
    s.note('music only carries no speech', len(spoken) >= 4 and captures['music'].rows and loudest < SPEECH_ABSENT,
           'the largest share of power at the speech tone in the music-only variant is %.3f (bound %.2f); speech was '
           'heard in the full variant: %s' % (loudest, SPEECH_ABSENT, len(spoken) >= 4))
    order, same, offsets = start_offsets(captures)
    s.note('same tracks in the same order', same, {name: [TRACKS[t]['name'] for t, _ in value] for name, value in order.items()})
    s.info['offset'] = max(offsets) if offsets else None
    s.note('tracks start together', bool(offsets) and max(offsets) <= OFFSET_S,
           'track starts differ by up to %s s between the variants (bound %d s)' % (offsets and round(max(offsets), 2), OFFSET_S))
    presenter.stop()


def scenario_presenter_fails(s, mode):
    """Criterion 11 (and, for 'dead', the clip part of 17): the presenter's services are missing, slow or wrong."""
    presenter = FakePresenter(mode) if mode != 'dead' else None
    rig = Rig(presenter=presenter.url if presenter else 'http://127.0.0.1:%d' % o18m.free_port())
    if mode == 'dead':
        # Started by a handoff whose definition plants a presenter clip: a file on the service's disk must not be read
        # and broadcast because a desktop named it.
        clip = rig.dir / 'planted.wav'
        clip.write_bytes(speech_wav(CLIP_HZ, 3.))
        clips = [{'source': 'planted', 'audio': str(clip), 'allowed_placement': 'between_tracks', 'text': 'planted'}]
        desktop = rig.service.token('den-desktop', desktop='den')
        status, answer = rig.handoff(desktop, handoff_body(SHORT_ALBUM, presenter=PRESENTER_ON, presenter_clips=clips,
                                                           preferences={'presenter_clips': clips}))
        s.note('planted clip: answered', status in (200, 400, 409), 'HTTP %s %r' % (status, answer))
        if status != 200:
            answer, _ = rig.handed(desktop, handoff_body(SHORT_ALBUM, presenter=PRESENTER_ON))
        full, music = rig.follow(answer['links']['full']), rig.follow(answer['links']['music'])
        if full.status != 200 or music.status != 200:
            raise AssertionError('the handoff links answered %s and %s, not 200' % (full.status, music.status))
    else:
        token = rig.listener_token('phone')
        station, _, _ = started(rig, presenter=PRESENTER_ON)
        full, music = rig.listen(station, 'full', token), rig.listen(station, 'music', token)
    time.sleep(FAILURE_CAPTURE_S)
    stopped_at = time.monotonic()
    full.stop(), music.stop()
    captures = {'full': Capture(full), 'music': Capture(music)}
    for name, capture in captures.items():
        continuity_notes(s, name, capture, stopped_at)
    loudest = max((row['speech'] for row in captures['music'].rows), default=1)
    s.note('music only carries no speech', captures['music'].rows and loudest < SPEECH_ABSENT, 'share %.3f' % loudest)
    if mode == 'dead':
        planted = max((row['clip'] for capture in captures.values() for row in capture.rows), default=1)
        s.note('planted clip: never broadcast', all(capture.rows for capture in captures.values()) and planted < SPEECH_ABSENT,
               'the largest share of power at the planted clip\'s tone is %.3f' % planted)
    if presenter:
        presenter.stop()


def scenario_access(s):
    """Criteria 2-5: reach, the listener token, revocation, secrets and listening sockets."""
    rig = Rig(args=('--trusted-proxy', '127.0.0.1/32'))
    service = rig.service
    phone, tablet = rig.listener_token('phone'), rig.listener_token('tablet')
    station, client, _ = started(rig, LONG_ALBUM)
    elsewhere = rig.listener_token('elsewhere', ['some-other-station'])
    gone = rig.listener_token('gone')
    service.revoke('gone')
    everything = service.token('everything', o18m.GRANTS, ['station:' + station])
    desktop = service.token('den-desktop', desktop='den')
    running, absent = '/stream/%s/full.mp3' % station, '/stream/no-such-station/full.mp3'
    basic = 'Basic ' + base64.b64encode(('listener:' + phone).encode()).decode()
    cases = {'no credential': (None, {}, ''), 'a Basic scheme': (None, {'Authorization': basic}, ''),
             'an unknown token': (phone[:-4] + 'AAAA', {}, ''), 'an unknown token in the URL': (None, {}, '?token=' + phone[:-4] + 'AAAA'),
             'a client token with every grant': (everything, {}, ''), 'a client token in the URL': (None, {}, '?token=' + everything),
             'a desktop token': (desktop, {}, ''), 'a desktop token in the URL': (None, {}, '?token=' + desktop),
             'a revoked listener token': (gone, {}, ''), 'a revoked listener token in the URL': (None, {}, '?token=' + gone),
             'a listener token under another query name': (None, {}, '?key=' + phone)}
    wrong, told = [], []
    for label, (token, headers, query) in cases.items():
        answers = [ask(rig.port, path + query, token, headers) for path in (running, absent)]
        for status, response_headers, data in answers:
            if status != 401 or not no_audio(status, response_headers, data):
                wrong.append('%s: HTTP %s, %d bytes, %s' % (label, status, len(data), response_headers.get('content-type')))
        if answers[0][0] != answers[1][0]:
            told.append('%s: %s for a running station, %s for none' % (label, answers[0][0], answers[1][0]))
    s.note('refused without a listener token', not wrong, wrong)
    s.note('a refusal does not say whether the station runs', not wrong and not told, told or wrong)
    status, headers, data = ask(rig.port, running, elsewhere)
    s.note('a token scoped to another station is refused', status in (401, 403) and no_audio(status, headers, data),
           'HTTP %s, %d bytes' % (status, len(data)))
    for label, extra in (('a Cloudflare ray header', {'Cf-Ray': '8f1e2d3c4b5a6978-HEL'}),
                         ('a Cloudflare client header', {'Cf-Connecting-Ip': '203.0.113.9'}),
                         ('a forwarded address outside the allow-list', {'X-Forwarded-For': '192.0.2.7'}),
                         ('a forwarded chain ending outside the allow-list', {'X-Forwarded-For': '127.0.0.1, 192.0.2.7'})):
        status, headers, data = ask(rig.port, running, phone, extra)
        s.note('reach: ' + label, status == 403 and no_audio(status, headers, data), 'HTTP %s, %d bytes' % (status, len(data)))
    status, answer = rig.handoff(desktop, handoff_body(), headers={'Cf-Ray': '8f1e2d3c4b5a6978-HEL'})
    s.note('reach: a handoff through the tunnel', status == 403, 'HTTP %s %r' % (status, answer))
    # the valid forms, and what a listener token cannot do
    status, headers, data = ask(rig.port, running, phone, seconds=2)
    s.note('a listener token in the header plays', status == 200 and parse_mp3(data)['frames'] > 3, 'HTTP %s, %d bytes' % (status, len(data)))
    status, headers, data = ask(rig.port, running + '?token=' + phone, seconds=2)
    s.note('a listener token in the URL plays', status == 200 and parse_mp3(data)['frames'] > 3, 'HTTP %s, %d bytes' % (status, len(data)))
    found = [ask(rig.port, path, phone)[0] for path in (absent, '/stream/%s/other.mp3' % station)]
    s.note('an unknown station or variant is 404', found == [404, 404], found)
    status, _, body, _ = o18m.mcp_post(rig.port, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, token=phone)
    s.note('a listener token is refused on /mcp', status == 401, 'HTTP %s %r' % (status, body))
    listed = o18m.http_request(rig.port, 'POST', '/mcp?token=' + everything, json.dumps(
        {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).encode(), {'Content-Type': 'application/json',
                                                                         'Accept': 'application/json, text/event-stream'})
    s.note('a client token in a URL is refused on /mcp', listed[0] == 401, 'HTTP %s' % listed[0])
    link = o18m.FakeDesktop(rig.port, phone)
    s.note('a listener token is refused on the desktop link', link.status == 401, 'HTTP %s' % link.status)
    for label, token in (('a listener token', phone), ('a client token', everything)):
        status, answer = rig.handoff(token, handoff_body())
        s.note('%s is refused on the handoff' % label, status == 401, 'HTTP %s %r' % (status, answer))
    # criterion 5: one listening socket
    extra = []
    for kind, local in o18m.listening_sockets(service.process.pid):
        if kind == 'unix':
            continue
        address, _, port = local.rpartition(':')
        loopback = address.endswith('7F') if len(address) == 8 else address in ('0' * 24 + '01000000', '0000000000000000FFFF00000100007F')
        if not (loopback or (kind.startswith('tcp') and int(port, 16) == rig.port)):
            extra.append((kind, local))
    s.note('one listening socket', not extra, 'the service or a child also listens on %s' % extra)
    # criterion 4: revocation
    first, second = rig.listen(station, 'full', phone), rig.listen(station, 'music', tablet, query=True)
    wait_data(first, 2), wait_data(second, 2)
    service.revoke('phone')
    revoked_at = time.monotonic()
    ended = ends_within(first)
    s.note('revocation ends the open stream', ended, 'still open %d s after `token revoke`' % END_S)
    time.sleep(max(0, revoked_at + END_S + 1 - time.monotonic()))
    s.note('another listener keeps playing', second.alive(), 'the other token\'s stream ended or stalled')
    status, headers, data = ask(rig.port, running, phone)
    s.note('a revoked token is refused', status == 401 and no_audio(status, headers, data), 'HTTP %s' % status)
    renewed = rig.listener_token('phone')
    s.note('rotation', renewed != phone and ask(rig.port, running, renewed, seconds=1)[0] == 200
           and ask(rig.port, running, phone)[0] == 401, 'the new token must play and the old one stay refused')
    second.stop()
    # criterion 5: secrets (also the token of a handoff link)
    answer, _ = rig.handed(desktop, handoff_body())
    minted = urllib.parse.parse_qs(urllib.parse.urlsplit(answer['links']['full']).query).get('token', [''])[0]
    ask(rig.port, urllib.parse.urlsplit(answer['links']['full']).path + '?token=' + minted, seconds=1)
    listing = service.cli('list', check=False)
    service.stop()
    leaks = []
    for label, token in (('phone', phone), ('tablet', tablet), ('renewed', renewed), ('handoff', minted)):
        if len(token) < o18m.TOKEN_MIN_CHARS:
            leaks.append('%s token is shorter than 128 bits' % label)
        if token in listing.stdout + listing.stderr:
            leaks.append('`token list` prints the %s token' % label)
        if token in service.output():
            leaks.append('the service log holds the %s token' % label)
        for path in service.state.rglob('*'):
            if path.is_file() and token.encode() in path.read_bytes():
                leaks.append('%s holds the %s token in plain' % (path.name, label))
    s.note('tokens stay secret', minted and not leaks, leaks or 'the handoff link carried no token')


def scenario_allowlist(s):
    """Criterion 2: with an allow-list that excludes loopback, a valid token is still refused, before anything else."""
    rig = Rig(args=('--allow', '10.9.0.0/24'))
    phone = rig.listener_token('phone')
    desktop = rig.service.token('den-desktop', desktop='den')
    status, headers, data = ask(rig.port, '/stream/any-station/full.mp3', phone)
    s.note('a stream from outside the allow-list', status == 403 and no_audio(status, headers, data), 'HTTP %s' % status)
    status, headers, data = ask(rig.port, '/stream/any-station/full.mp3?token=' + phone)
    s.note('a stream with the token in the URL from outside the allow-list', status == 403, 'HTTP %s' % status)
    status, answer = rig.handoff(desktop, handoff_body())
    s.note('a handoff from outside the allow-list', status == 403, 'HTTP %s %r' % (status, answer))


def scenario_live(s):
    """Criteria 7 (status) and 8: join at the current position, a stalled listener, a reconnect."""
    rig = Rig()
    token = rig.listener_token('phone')
    station, client, _ = started(rig, LONG_ALBUM)
    first = rig.listen(station, 'full', token)
    wait_data(first, 10)
    s.note('audio starts within 5 s', first.first is not None and first.first - first.requested <= FIRST_AUDIO_S,
           'first byte %s s after the request' % (first.first and round(first.first - first.requested, 1)))
    second = rig.listen(station, 'music', token, query=True)
    wait_data(second, 4)
    reported, reported_at = rig.status(client, station), time.monotonic()
    stalled = rig.listen(station, 'full', token)
    wait_data(stalled, 2)
    stalled.hold()
    held_from = time.monotonic()
    time.sleep(10)
    held_until = time.monotonic()
    stalled.stop()
    again = rig.listen(station, 'full', token)
    wait_data(again, 4)
    stopped_at = time.monotonic()
    for listener in (first, second, again):
        listener.stop()
    reference, joined, rejoined = Capture(first), Capture(second), Capture(again)

    def reference_at(wall):
        return heard_at(reference.rows, wall - first.first)

    for label, capture in (('a second listener joins at the current position', joined),
                           ('a reconnect after a stall is live', rejoined)):
        wall, track, position = first_heard(capture)
        expected_track, expected = reference_at(wall) if wall else (None, None)
        s.note(label, wall is not None and expected is not None and track == expected_track
               and abs(position - expected) <= POSITION_S and position > 6,
               'heard %s at %s s; the listener already connected hears %s at %s s'
               % (track and TRACKS[track]['name'], position and round(position, 1),
                  expected_track and TRACKS[expected_track]['name'], expected and round(expected, 1)))
    rate = next(iter(reference.frames['bitrates']), 0) * 1000 / 8
    during = first.received(held_from, held_until) / rate if rate else 0
    s.note('a stalled listener does not slow another', during >= 7 and first.longest_wait(held_from, held_until) <= STALL_S,
           '%.1f s of audio reached the other listener in the 10 s stall' % during)
    inner = reported.get('status') or {}
    expected_track, expected = reference_at(reported_at)
    s.note('status reports what is heard', reported.get('available') is True and inner.get('item') == expected_track
           and isinstance(inner.get('position'), (int, float)) and expected is not None
           and abs(inner['position'] - expected) <= POSITION_S and inner.get('playing') is True
           and isinstance(inner.get('listeners'), int) and inner['listeners'] >= 2,
           'session_status %r; a listener hears %s at %s s' % (reported, expected_track, expected and round(expected, 1)))
    s.note('the long capture stays open', first.ended is None and first.longest_wait(until=stopped_at) <= STALL_S, '')


def scenario_lifecycle(s):
    """Criterion 7: nothing streams before `play`; play twice, pause, next, stop; no desktop is asked anything."""
    rig = Rig()
    token = rig.listener_token('phone')
    desktop = o18m.FakeDesktop(rig.port, rig.service.token('den-desktop', desktop='den'))
    station = rig.compose('Lifecycle', [library_source(LONG_ALBUM)], end_policy='repeat')
    client = rig.performer(station)
    path, target = '/stream/%s/full.mp3' % station, 'station:' + station
    before = rig.status(client, station)
    s.note('nothing streams before play', ask(rig.port, path, token)[0] == 404 and before.get('available') is False, before)
    rig.play(client, station)
    listener = rig.listen(station, 'full', token)
    wait_data(listener, 3)
    one = rig.status(client, station)
    status, body = client.call('play', {'target': target, 'station_id': station})
    time.sleep(2)
    two = rig.status(client, station)
    positions = [(value.get('status') or {}).get('position') for value in (one, two)]
    s.note('a second play does not restart it', o18m.succeeded(status, body) and listener.alive()
           and all(isinstance(p, (int, float)) for p in positions) and positions[1] > positions[0]
           and (two.get('status') or {}).get('item') == (one.get('status') or {}).get('item'), (one, two))
    refusals = [client.call('play', {'target': target, 'station_id': 'another-station'}),
                client.call('play', {'target': target, 'room_id': o18m.ROOM_TEMPLATE})]
    s.note('play names this station only', all(o18m.refusal_text(*answer) for answer in refusals), refusals)
    status, body = client.call('transport', {'target': target, 'action': 'pause'})
    time.sleep(2)
    after = rig.status(client, station)
    s.note('pause is refused and changes nothing', 'pause' in (o18m.refusal_text(status, body) or '').lower()
           and listener.alive() and (after.get('status') or {}).get('playing') is True, (body, after))
    item = (after.get('status') or {}).get('item')
    status, body = client.call('transport', {'target': target, 'action': 'next'})
    moved = o18m.wait_until(lambda: (rig.status(client, station).get('status') or {}).get('item') not in (None, item), 5, .3)
    s.note('next changes the track', o18m.succeeded(status, body) and moved and listener.alive(3), body)
    status, body = client.call('transport', {'target': target, 'action': 'stop'})
    ended = ends_within(listener)
    final = rig.status(client, station)
    s.note('stop ends the stream', o18m.succeeded(status, body) and ended and final.get('available') is False
           and ask(rig.port, path, token)[0] == 404, (body, final))
    s.note('no desktop was asked', desktop.requests == [], desktop.requests)
    desktop.close()


def scenario_library_auth(s):
    """Criterion 7, revision 2026-12-09 (JF1): the service reads the library as a current Jellyfin requires. The
    findings are taken from what the fake library received, whether or not the station started."""
    rig = Rig()
    token = rig.listener_token('phone')
    problem, heard = '', False
    try:
        station, _, _ = started(rig)
        listener = rig.listen(station, 'full', token)
        wait_data(listener, 2)
        heard = len(listener.data()) > 0
    except AssertionError as failure:
        problem = ' (the station did not play: %s)' % failure
    received = list(rig.library.requests)

    def part(path):
        return urllib.parse.urlsplit(path).path.lower()
    lists = [(path, headers) for path, headers in received if part(path).rstrip('/').endswith('/items')]
    audio = [(path, headers) for path, headers in received if part(path).startswith('/audio/')]
    for key, asked, name in (('the track list is asked with the MediaBrowser Authorization header', lists, 'Items query'),
                             ('the audio is fetched with the MediaBrowser Authorization header', audio, '/Audio/ request')):
        faults = o18m.jellyfin_auth_faults(asked, o18m.JELLYFIN_SECRET)
        s.note(key, asked and not faults, '; '.join(faults[:4]) if faults else 'Jellyfin received no %s%s' % (name, problem))
    s.note('the Jellyfin key is in no URL', received and not [path for path, _ in received if o18m.JELLYFIN_SECRET in path],
           'Jellyfin received %d requests' % len(received))
    s.note('a listener hears the library', heard, 'no audio arrived' + problem)


def scenario_sources(s):
    """Criteria 12 and 13 (the end of a station): local-only sources are skipped with a reason."""
    rig = Rig()
    token = rig.listener_token('phone')
    local = [{'source_id': 'youtube-video', 'url': YT_URL}, {'source_id': 'twitch-channel', 'url': TWITCH_URL}]
    mixed = rig.compose('Mixed', [library_source(SHORT_ALBUM)] + local, end_policy='repeat')
    client = rig.performer(mixed)
    played = rig.play(client, mixed)

    def reasons(value):
        skipped = value.get('skipped') if isinstance(value.get('skipped'), list) else []
        named = {item.get('source_id'): item.get('reason') for item in skipped if isinstance(item, dict)}
        return (all(isinstance(named.get(key), str) and len(named[key].strip()) >= 8 for key in ('youtube-video', 'twitch-channel'))
                and 'library' not in named)

    s.note('play lists the skipped sources with a reason', reasons(played), played)
    s.note('status lists the skipped sources with a reason', reasons(rig.status(client, mixed)), rig.status(client, mixed))
    listener = rig.listen(mixed, 'full', token)
    wait_data(listener, 3)
    listener.stop()
    heard = Capture(listener)
    s.note('the library part streams', any(row['track'] in {t['id'] for t in SHORT} for row in heard.rows), 'no fixture track was heard')
    only = rig.compose('Local only', local)
    other = rig.performer(only)
    status, body = other.call('play', {'target': 'station:' + only, 'station_id': only})
    text = (o18m.refusal_text(status, body) or '').lower()
    state = rig.status(other, only)
    s.note('nothing may leave: it does not start', 'unavailable' in text and state.get('available') is False
           and ask(rig.port, '/stream/%s/full.mp3' % only, token)[0] == 404, (text, state))
    wanted = [path for path, _ in rig.library.requests if 'youtube' in path.lower() or 'twitch' in path.lower() or 'Zq8Canary' in path]
    s.note('the library is not asked for a local-only source', not wanted, wanted)
    # a station that ends
    tiny, tiny_client, _ = started(rig, TINY_ALBUM, end_policy='stop')
    last = rig.listen(tiny, 'full', token)
    ended = o18m.wait_until(lambda: last.ended is not None, 8 + 14, .2)
    got = parse_mp3(last.data())['seconds']
    s.note('a station with end_policy stop ends its streams', bool(ended) and got >= 5
           and rig.status(tiny_client, tiny).get('available') is False,
           'ended by itself: %s, after %.1f s of audio (two 4 s tracks)' % (bool(ended), got))


def scenario_idle(s):
    """Criteria 13 and 16 (idle): a station nobody listens to stops, and a handoff link dies with it."""
    rig = Rig(args=('--idle-stop', str(IDLE_STOP)))
    token = rig.listener_token('phone')
    desktop = rig.service.token('den-desktop', desktop='den')
    handed_ok = True
    try:
        answer, asked = rig.handed(desktop, handoff_body())
    except AssertionError as failure:
        handed_ok, answer, asked = False, str(failure), time.monotonic()
    station, client, _ = started(rig, LONG_ALBUM)
    s.note('running right after play', rig.status(client, station).get('available') is True, '')
    idle = o18m.wait_until(lambda: rig.status(client, station).get('available') is False, IDLE_STOP + 6, .3)
    s.note('a station nobody listens to stops', idle, 'still running %d s after play with --idle-stop %d' % (IDLE_STOP + 6, IDLE_STOP))
    rig.play(client, station)
    listener = rig.listen(station, 'full', token)
    time.sleep(IDLE_STOP + 5)
    s.note('a listener keeps it running', listener.alive() and rig.status(client, station).get('available') is True, '')
    listener.stop()
    idle = o18m.wait_until(lambda: rig.status(client, station).get('available') is False, IDLE_STOP + 6, .3)
    s.note('it stops after the last listener leaves', idle, '')
    if not handed_ok:
        raise AssertionError(answer)
    time.sleep(max(0, asked + IDLE_STOP + 6 - time.monotonic()))
    parts = urllib.parse.urlsplit(answer['links']['full'])
    status, headers, data = ask(rig.port, parts.path + '?' + parts.query)
    s.note('an idle handoff link dies', status in (401, 403, 404) and no_audio(status, headers, data), 'HTTP %s' % status)


def scenario_handoff(s):
    """Criteria 14-16: the handoff's answer, where it resumes, its token, replacement, revocation and DELETE."""
    base = 'https://listening.example.test'
    rig = Rig(args=('--public-url', base))
    desktop = rig.service.token('den-desktop', desktop='den')
    wanted = LONG[1]['id']
    answer, asked = rig.handed(desktop, handoff_body(item=wanted, position=20))
    station = answer.get('station')
    links = answer['links']
    shaped = all(isinstance(links[name], str) and links[name].startswith('%s/stream/%s/%s.mp3?token=' % (base, station, name))
                 for name in ('full', 'music'))
    starts = answer.get('starts') or {}
    s.note('the answer has the contract\'s shape', shaped and isinstance(station, str) and station
           and isinstance(answer.get('skipped'), list) and starts.get('item') == wanted
           and isinstance(starts.get('position'), (int, float)) and abs(starts['position'] - 20) <= POSITION_S, answer)
    time.sleep(3)
    listener = rig.follow(links['full'])
    s.note('the full link plays with no other credential', listener.status == 200, 'HTTP %s' % listener.status)
    other = rig.follow(links['music'])
    s.note('the music-only link plays with no other credential', other.status == 200, 'HTTP %s' % other.status)
    wait_data(listener, 4)
    resumed = Capture(listener)
    wall, track, position = first_heard(resumed)
    expected = 20 + (wall - asked) if wall else None
    s.note('it resumes at the handed item and position', wall is not None and track == wanted and abs(position - expected) <= POSITION_S,
           'heard %s at %s s; expected %s at %s s (20 s handed, %s s later)'
           % (track and TRACKS[track]['name'], position and round(position, 1), TRACKS[wanted]['name'],
              expected and round(expected, 1), wall and round(wall - asked, 1)))
    minted = urllib.parse.parse_qs(urllib.parse.urlsplit(links['full']).query).get('token', [''])[0]
    elsewhere, client, _ = started(rig, SHORT_ALBUM)
    refused = ask(rig.port, '/stream/%s/full.mp3?token=%s' % (elsewhere, minted))
    on_mcp = o18m.mcp_post(rig.port, {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, token=minted)[0]
    listing = rig.service.cli('list', check=False).stdout
    records = [json.loads(line) for line in listing.splitlines() if line.strip().startswith('{')]
    named = [record for record in records if record.get('name') == 'handoff-den']
    s.note('the link\'s token plays that station only', refused[0] in (401, 403) and no_audio(*refused) and on_mcp == 401
           and len(named) == 1 and named[0].get('kind') == 'listener' and minted and minted not in listing,
           'another station: HTTP %s; /mcp: HTTP %s; token list: %r' % (refused[0], on_mcp, named))
    # a newer handoff replaces the older
    newer, asked = rig.handed(desktop, handoff_body(item=LONG[0]['id'], position=5))
    s.note('a newer handoff ends the older link\'s streams', ends_within(listener) and ends_within(other, 1), '')
    old = ask(rig.port, urllib.parse.urlsplit(links['full']).path + '?token=' + minted)
    s.note('the older link is refused', old[0] in (401, 403, 404) and no_audio(*old), 'HTTP %s' % old[0])
    listener = rig.follow(newer['links']['music'])
    wait_data(listener, 4)
    wall, track, position = first_heard(Capture(listener))
    expected = 5 + (wall - asked) if wall else None
    s.note('the newer handoff resumes at its own place', listener.status == 200 and wall is not None and track == LONG[0]['id']
           and abs(position - expected) <= POSITION_S, 'heard %s at %s s, expected %s s' % (track, position, expected))
    rig.service.cli('revoke', 'handoff-den', check=False)
    s.note('revoking handoff-<session> ends the link', ends_within(listener), '')
    # where it starts when the item or the position cannot be used
    for label, body in (('an item that is not in the station', handoff_body(item='f' * 32, position=30)),
                        ('a position past the end', handoff_body(item=wanted, position=9999)),
                        ('no item', handoff_body())):
        answer, _ = rig.handed(desktop, body)
        starts = answer.get('starts') or {}
        s.note('starts: ' + label, starts.get('item') in {track['id'] for track in LONG}
               and isinstance(starts.get('position'), (int, float)) and 0 <= starts['position'] <= 5, starts)
    listener = rig.follow(answer['links']['full'])
    wait_data(listener, 2)
    status, body = rig.handoff(desktop, None, method='DELETE')
    parts = urllib.parse.urlsplit(answer['links']['full'])
    s.note('DELETE ends the handoff', status in (200, 204) and listener.status == 200 and ends_within(listener)
           and ask(rig.port, parts.path + '?' + parts.query)[0] in (401, 403, 404), 'HTTP %s %r' % (status, body))
    s.note('the other station is untouched', rig.status(client, elsewhere).get('available') is True, '')


def scenario_hostile(s):
    """Criterion 17: whatever a handoff's definition holds, the service fetches nothing but Jellyfin's own API."""
    rig = Rig()
    canary = o18m.CanaryListener()
    desktop = rig.service.token('den-desktop', desktop='den')
    rig.handed(desktop, handoff_body())          # the route exists: what follows is judged on a working handoff
    good = library_source(LONG_ALBUM)
    c = canary.url

    def reference(identity, kind='MusicAlbum'):
        return {'source_id': 'library', 'reference': {'provider': 'jellyfin', 'id': identity, 'type': kind, 'name': 'x'}}

    definitions = {
        'a library source with a url': {'sources': [dict(good, url=c + '/a.mp3')]},
        'a stream source': {'sources': [good, {'source_id': 'custom-stream', 'id': 'custom-stream', 'name': 'x', 'url': c + '/b.mp3', 'kind': 'radio'}]},
        'a link source on loopback': {'sources': [{'source_id': 'youtube-video', 'url': c + '/watch?v=x'}]},
        'a resolver': {'sources': [dict(good, resolver={'kind': 'command', 'argv': ['curl', c + '/r']})]},
        'a fallback with a url': {'sources': [good], 'fallbacks': [{'source_id': 'custom-stream', 'id': 'f', 'name': 'f', 'url': c + '/f.mp3'}]},
        'an item id with a path': {'sources': [reference('../../../System/Logs/Log')]},
        'an item id with a query': {'sources': [reference(LONG_ALBUM + '/Items?api_key=x&Ids=' + SHORT[0]['id'])]},
        'an item id that is a url': {'sources': [reference(c + '/id', 'Audio')]},
        'another provider': {'sources': [{'source_id': 'library', 'reference': {'provider': 'http', 'id': c + '/p', 'type': 'Audio'}}]},
        'sources that are not a list': {'sources': {'url': c + '/s'}},
    }
    statuses = {}
    for label, station in definitions.items():
        statuses[label], _ = rig.handoff(desktop, {'station': dict({'name': 'Hostile'}, **station)})
        time.sleep(.6)
    statuses['a hostile item'], _ = rig.handoff(desktop, dict(handoff_body(), item={'provider': 'jellyfin', 'id': '../../Users', 'url': c + '/i'}))
    statuses['a body over 64 KiB'], _ = rig.handoff(desktop, None, raw=json.dumps(dict(handoff_body(), pad='x' * 70000)).encode())
    statuses['a body that is not JSON'], _ = rig.handoff(desktop, None, raw=b'{"station": ')
    time.sleep(2)
    bad = {label: status for label, status in statuses.items() if status not in (200, 400, 409, 413, 422)}
    s.note('every hostile handoff is answered 200, 400 or 409', not bad, bad)
    s.note('nothing outside Jellyfin was fetched', canary.accepted == [], '%d connections to the canary' % len(canary.accepted))
    known = set(TRACKS) | set(ALBUMS) | {USER_ID}
    odd = [path for path, _ in rig.library.requests
           if '..' in path or '%2e' in path.lower() or 'System/Logs' in path or '127.0.0.1' in path
           or any(len(part) == 32 and part not in known for part in re.split(r'[/?&=,]', path) if re.fullmatch(r'[0-9a-f]{32}', part))]
    s.note('Jellyfin was asked only for well-formed items', not odd, odd[:5])
    health = o18m.http_request(rig.port, 'GET', '/healthz')[0]
    answer, _ = rig.handed(desktop, handoff_body())
    s.note('the service still serves', health == 200 and rig.follow(answer['links']['full']).status == 200, 'healthz %s' % health)
    canary.stop()


SCENARIOS = {'programme': Scenario(scenario_programme), 'access': Scenario(scenario_access),
             'allowlist': Scenario(scenario_allowlist), 'live': Scenario(scenario_live),
             'lifecycle': Scenario(scenario_lifecycle), 'sources': Scenario(scenario_sources),
             'library auth': Scenario(scenario_library_auth),
             'idle': Scenario(scenario_idle), 'handoff': Scenario(scenario_handoff), 'hostile': Scenario(scenario_hostile),
             'presenter dead': Scenario(scenario_presenter_fails, 'dead'),
             'presenter slow': Scenario(scenario_presenter_fails, 'slow'),
             'presenter nonsense': Scenario(scenario_presenter_fails, 'nonsense')}
_STARTED = threading.Lock()


def run_scenarios():
    with _STARTED:
        if not SCENARIOS['programme'].thread.ident:
            for identity in TRACKS:
                track_audio(identity)
            for scenario in SCENARIOS.values():
                scenario.thread.start()


class ProductCase(unittest.TestCase):
    def verdicts(self, name, *keys):
        run_scenarios()
        failed = []
        for key in keys:
            ok, detail = SCENARIOS[name].verdict(key)
            if not ok:
                failed.append('%s: %s' % (key, detail))
        if failed:
            self.fail('\n'.join(failed))


# ================================================================================================= ORACLE self-tests

class FrameOracle(unittest.TestCase):
    def setUp(self):
        self.mp3 = encode_mp3(track_samples(SHORT[0], 0, 3))

    def test_reads_a_clean_stream(self):
        found = parse_mp3(self.mp3)
        self.assertEqual((found['first'], found['breaks']), (0, 0))
        self.assertEqual((found['formats'], found['bitrates']), ({(3, 44100, 2)}, {128}))
        self.assertAlmostEqual(found['seconds'], 3, delta=.2)

    def test_a_join_in_the_middle_of_a_frame_and_an_id3_tag(self):
        self.assertTrue(0 < parse_mp3(self.mp3[100:])['first'] < 500)
        tagged = b'ID3\x04\x00\x00\x00\x00\x00\x0a' + b'\x00' * 10 + self.mp3
        self.assertEqual(parse_mp3(tagged)['first'], 0)

    def test_finds_junk_and_a_format_change(self):
        middle = len(self.mp3) // 2
        middle = next(i for i in range(middle, len(self.mp3)) if frame_at(self.mp3, i) and frame_at(self.mp3, i + frame_at(self.mp3, i)['length']))
        self.assertGreaterEqual(parse_mp3(self.mp3[:middle] + b'\x00' * 300 + self.mp3[middle:])['breaks'], 1)
        other = encode_mp3(track_samples(SHORT[0], 0, 1), bitrate='192k')
        self.assertEqual(parse_mp3(self.mp3 + other)['bitrates'], {128, 192})
        self.assertEqual(parse_mp3(b'not audio at all' * 50)['frames'], 0)


class CaptureOracle(unittest.TestCase):
    def programme(self, speech=True, gap=0.):
        parts = [track_samples(SHORT[2], 5, 3)]
        if speech:
            parts.append(tone(SPEECH_HZ, 2, RATE, .4) + .05 * track_samples(SHORT[2], 0, 2))
        parts += [np.zeros(int(gap * RATE)), track_samples(LONG[1], 20, 3)]
        pcm, status = decode(encode_mp3(np.concatenate(parts)))
        self.assertEqual(status, 0)
        return pcm

    def test_names_the_track_and_the_position(self):
        rows = analyse(self.programme())
        found = segments(rows)
        self.assertEqual([item['track'] for item in found], [SHORT[2]['id'], LONG[1]['id']])
        self.assertAlmostEqual(found[0]['pos'], 5, delta=.5)
        self.assertAlmostEqual(found[1]['pos'], 20, delta=.5)
        self.assertAlmostEqual(found[1]['start'], 5, delta=.5)
        track, position = heard_at(rows, 6.5)
        self.assertEqual(track, LONG[1]['id'])
        self.assertAlmostEqual(position, 21.5, delta=.5)

    def test_hears_speech_and_its_absence(self):
        spoken = [row for row in analyse(self.programme()) if row['speech'] > SPEECH_PRESENT]
        self.assertGreaterEqual(len(spoken), 6)
        self.assertLess(max(row['speech'] for row in analyse(self.programme(speech=False))), SPEECH_ABSENT)
        quiet = tone(SPEECH_HZ, 2, RATE, .02) + track_samples(SHORT[2], 0, 2)        # speech 22 dB under the music
        leaked = max(row['speech'] for row in analyse(decode(encode_mp3(quiet))[0]))
        self.assertGreater(leaked, SPEECH_ABSENT, 'speech 22 dB under the music is still caught')
        noise = np.random.default_rng(7).normal(0, .1, 2 * RATE) + track_samples(SHORT[2], 0, 2)
        self.assertLess(max(row['speech'] for row in analyse(decode(encode_mp3(noise))[0])), SPEECH_ABSENT,
                        'ambience noise under the music is not speech')

    def test_measures_silence(self):
        self.assertLess(longest_silence(self.programme()), .3)
        self.assertAlmostEqual(longest_silence(self.programme(gap=2.)), 2, delta=.3)


def bed_noise(colour, seconds, seed, top=1000, level=1.):
    """A broadband presenter bed: ffmpeg's 'brown' or 'pink' noise from 70 Hz to `top`, made the way the
    implementation made the bed that the first version of the track reading misread (feat/o18s before 2045e2a:
    brown, amplitude .5, 70 to 500 Hz)."""
    need_ffmpeg()
    source = 'anoisesrc=color=%s:seed=%d:amplitude=.5:sample_rate=%d,highpass=f=70,lowpass=f=%d' % (colour, seed, RATE, top)
    done = subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', source, '-t', '%.3f' % (seconds + 1), '-ac', '1',
                           '-f', 's16le', '-'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    samples = np.frombuffer(done.stdout, dtype='<i2').astype(np.float64) / 32768
    count = int(seconds * RATE)
    if done.returncode or len(samples) < count:
        raise AssertionError('ffmpeg made no %s noise: %s' % (colour, done.stderr.decode('utf-8', 'replace')[-300:]))
    return level * samples[:count]


class BedOracle(unittest.TestCase):
    """Revision 2026-12-08: a broadband presenter bed is not a track, and criterion 10 is read through it."""
    PIECES = (SHORT[1], SHORT[4], SHORT[6], SHORT[3])
    BEDS = (('brown', 500), ('brown', 1000), ('pink', 1000))

    def heard(self, samples, **how):
        pcm, status = decode(encode_mp3(samples))
        self.assertEqual(status, 0)
        return analyse(pcm, **how)

    def variant(self, colour, top, seed, speech, slot=6., late=0.):
        """Four 6 s tracks with a presenter slot before each of the last three, over a bed that never stops. The bed
        plays alone in the slot (with the speech tone in its middle in the full variant). `slot` is the length of
        the slots and `late` moves everything after the first track."""
        parts, starts = [], []
        for index, track in enumerate(self.PIECES):
            if index:
                gap = np.zeros(int((slot + (late if index == 1 else 0)) * RATE))
                if speech:
                    gap[int(1.5 * RATE):int(1.5 * RATE) + 3 * RATE] = tone(SPEECH_HZ, 3, RATE, .4)
                parts.append(gap)
            starts.append(sum(len(part) for part in parts) / RATE)
            parts.append(track_samples(track, 0, 6))
        samples = np.concatenate(parts)
        rows = self.heard(samples + bed_noise(colour, len(samples) / RATE, seed, top))
        return types.SimpleNamespace(rows=rows, segments=segments(rows), wall=lambda t: t), starts

    def test_a_broadband_bed_names_no_track(self):
        for colour, top in self.BEDS:
            with self.subTest(colour=colour, top=top):
                bed = bed_noise(colour, 240, 11, top)
                named = [row for row in self.heard(bed) if row['track']]
                self.assertEqual(named, [], '%d of 960 quarter seconds of %s noise read as a track' % (len(named), colour))
                misread = [row for row in self.heard(bed, first_version=True) if row['track']]
                self.assertGreaterEqual(len(misread), 5, 'control: the first version of the reading named tracks in this bed')

    def test_tracks_are_named_and_timed_over_a_bed(self):
        for colour, top in self.BEDS:
            with self.subTest(colour=colour, top=top):
                capture, starts = self.variant(colour, top, 5, speech=True)
                self.assertEqual([item['track'] for item in capture.segments], [track['id'] for track in self.PIECES])
                for item, start in zip(capture.segments, starts):
                    self.assertAlmostEqual(item['start'], start + .125, delta=.2, msg='the start is read to a quarter second')
                    self.assertAlmostEqual(item['end'] - item['start'], 5.75, delta=.3)
                    self.assertAlmostEqual(item['pos'], 0, delta=.5)
                spoken = [row for row in capture.rows if row['speech'] > SPEECH_PRESENT]
                self.assertGreaterEqual(len(spoken), 30, 'the speech in the slots is still heard')
                self.assertFalse([row for row in spoken if row['track']], 'no track is named under the speech')

    def test_c10_reads_true_through_a_bed_and_still_catches_variants_apart(self):
        for colour, top in self.BEDS:
            with self.subTest(colour=colour, top=top):
                full = self.variant(colour, top, 21, speech=True)[0]
                _, same, offsets = start_offsets({'full': full, 'music': self.variant(colour, top, 22, speech=False)[0]})
                self.assertTrue(same)
                self.assertEqual(len(offsets), 3)
                self.assertLessEqual(max(offsets), .5, 'tracks that start together read as starting together')
                _, same, offsets = start_offsets({'full': full, 'music': self.variant(colour, top, 22, speech=False, late=1.5)[0]})
                self.assertTrue(same and max(offsets) <= OFFSET_S, 'starts 1.5 s apart are inside the bound: %s' % offsets)
                # Negative controls: the music-only variant runs 2.5 s late, and its slots are 2.5 s shorter.
                for label, apart in (('late', {'late': 2.5}), ('drifting', {'slot': 3.5})):
                    _, same, offsets = start_offsets({'full': full, 'music': self.variant(colour, top, 22, speech=False, **apart)[0]})
                    self.assertTrue(same, label)
                    self.assertGreater(max(offsets), OFFSET_S, '%s: starts more than 2 s apart are caught: %s' % (label, offsets))

    def test_a_single_quarter_second_is_not_a_track_but_a_short_second_is(self):
        blip = np.concatenate([np.zeros(RATE), track_samples(SHORT[5], 0, .25), np.zeros(2 * RATE),
                               track_samples(SHORT[5], 0, 1.), np.zeros(RATE)])
        rows = self.heard(blip + bed_noise('brown', len(blip) / RATE, 3, level=.2))
        named = [row['t'] for row in rows if row['track']]
        self.assertTrue(named and min(named) > 3 and max(named) < 4.3, named)
        self.assertGreaterEqual(len(named), TRACK_RUN)


class FakeAndListenerOracle(unittest.TestCase):
    def test_library_serves_tracks_and_ranges(self):
        library = FakeLibrary()
        self.addCleanup(library.stop)
        port = int(library.url.rsplit(':', 1)[1])
        # Revision 2026-12-09 (JF1): the fake answers only an authenticated request, so these carry the key.
        key = {'Authorization': 'MediaBrowser Client="oracle", Device="oracle", DeviceId="oracle", Version="1", Token="%s"'
                                % o18m.JELLYFIN_SECRET}
        status, _, raw = o18m.http_request(port, 'GET', '/Items?ParentId=%s&IncludeItemTypes=Audio&UserId=x' % SHORT_ALBUM, headers=key)
        self.assertEqual([row['Id'] for row in json.loads(raw)['Items']], [track['id'] for track in SHORT])
        status, _, raw = o18m.http_request(port, 'GET', '/Items?ParentId=' + o18m.LIBRARY_ITEM['Id'], headers=key)
        self.assertEqual(json.loads(raw)['Items'], [])
        status, headers, raw = o18m.http_request(port, 'GET', '/Audio/%s/stream?static=true' % TINY[0]['id'], headers=key)
        self.assertEqual((status, len(raw)), (200, 44 + 4 * RATE * 4))
        status, headers, raw = o18m.http_request(port, 'GET', '/Audio/%s/stream' % TINY[0]['id'], headers=dict(key, Range='bytes=44-143'))
        self.assertEqual((status, len(raw)), (206, 100))
        self.assertEqual(o18m.http_request(port, 'GET', '/Audio/%s/stream' % ('9' * 32), headers=key)[0], 404)

    def test_library_refuses_what_jellyfin_refuses(self):
        """Revision 2026-12-09 (JF1): 401 for the legacy header, for a key in the URL, for another key and for none."""
        library = FakeLibrary()
        self.addCleanup(library.stop)
        port = int(library.url.rsplit(':', 1)[1])
        canary = o18m.JELLYFIN_SECRET
        good = 'MediaBrowser Client="oracle", Device="oracle", DeviceId="oracle", Version="1", Token="%s"'
        for path in ('/Items?ParentId=%s&IncludeItemTypes=Audio&UserId=x' % SHORT_ALBUM, '/Users/%s/Items?Limit=1' % USER_ID,
                     '/System/Info?x=1', '/Audio/%s/stream?static=true' % TINY[0]['id']):
            for method in ('GET', 'HEAD'):
                self.assertEqual(o18m.http_request(port, method, path, headers={'Authorization': good % canary})[0], 200, path)
                refused = {'no credential': (path, {}), 'X-Emby-Token': (path, {'X-Emby-Token': canary}),
                           'api_key': (path + '&api_key=' + canary, {}),
                           'another key': (path, {'Authorization': good % (canary + 'x')}),
                           'a Bearer scheme': (path, {'Authorization': 'Bearer ' + canary})}
                for name, (target, headers) in refused.items():
                    self.assertEqual(o18m.http_request(port, method, target, headers=headers)[0], 401, '%s on %s %s' % (name, method, path))

    def test_listener_times_a_stream_and_sees_its_end(self):
        mp3 = encode_mp3(track_samples(SHORT[1], 0, 3))

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                if 'token=good' not in self.path:
                    self.send_response(401)
                    self.send_header('Content-Length', '0')
                    return self.end_headers()
                self.send_response(200)
                self.send_header('Content-Type', 'audio/mpeg')
                self.end_headers()
                for index in range(0, len(mp3), 16000):
                    self.wfile.write(mp3[index:index + 16000])
                    self.wfile.flush()
                    time.sleep(.4)

        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        port = server.server_address[1]
        listener = Listener(port, '/stream/x/full.mp3?token=good')
        self.assertTrue(o18m.wait_until(lambda: listener.ended is not None, 10))
        self.assertEqual((listener.status, listener.data()), (200, mp3))
        self.assertTrue(.3 < listener.longest_wait() < 1.5)
        status, headers, data = ask(port, '/stream/x/full.mp3')
        self.assertTrue(status == 401 and no_audio(status, headers, data))
        self.assertFalse(no_audio(200, {'content-type': 'text/plain'}, mp3), 'audio under another content type is still audio')


class PlanOracle(unittest.TestCase):
    def test_plan_names_the_oracle_interface(self):
        text = PLAN.read_text()
        for word in ('/stream/<station id>/full.mp3', '/stream/<station id>/music.mp3', '--listener', '?token=', '--public-url',
                     '--idle-stop', 'POST /desktop/handoff', 'DELETE /desktop/handoff', 'PRESENTER_LLM_URL', 'audio/mpeg',
                     'handoff-<session>', 'Continue on phone'):
            self.assertIn(word, text, 'the plan states ' + word)


# ================================================================================================= PRODUCT checks

class ReachAndAuthentication(ProductCase):
    """Criteria 2-5."""

    def test_c02_refused_through_the_tunnel_and_from_forwarded_addresses_outside(self):
        self.verdicts('access', 'reach: a Cloudflare ray header', 'reach: a Cloudflare client header',
                      'reach: a forwarded address outside the allow-list', 'reach: a forwarded chain ending outside the allow-list',
                      'reach: a handoff through the tunnel')

    def test_c02_refused_outside_the_allow_list_whatever_the_token(self):
        self.verdicts('allowlist', 'a stream from outside the allow-list',
                      'a stream with the token in the URL from outside the allow-list', 'a handoff from outside the allow-list')

    def test_c03_no_listener_without_a_listener_token(self):
        self.verdicts('access', 'refused without a listener token', 'a refusal does not say whether the station runs',
                      'a token scoped to another station is refused')

    def test_c03_a_listener_token_plays_from_header_or_url_and_nothing_else(self):
        self.verdicts('access', 'a listener token in the header plays', 'a listener token in the URL plays',
                      'an unknown station or variant is 404', 'a listener token is refused on /mcp',
                      'a client token in a URL is refused on /mcp', 'a listener token is refused on the desktop link',
                      'a listener token is refused on the handoff', 'a client token is refused on the handoff')

    def test_c04_revocation_stops_the_stream(self):
        self.verdicts('access', 'revocation ends the open stream', 'another listener keeps playing',
                      'a revoked token is refused', 'rotation')

    def test_c05_tokens_stay_secret(self):
        self.verdicts('access', 'tokens stay secret')

    def test_c05_one_listening_socket(self):
        self.verdicts('access', 'one listening socket')


class TheStream(ProductCase):
    """Criteria 6-13."""

    def test_c06_a_format_phone_players_accept(self):
        self.verdicts('programme', *['format: %s %s' % (name, part) for name in ('full', 'music')
                                     for part in ('headers', 'frames', 'decodes')])

    def test_c07_started_explicitly_and_stopped(self):
        self.verdicts('lifecycle', 'nothing streams before play', 'a second play does not restart it',
                      'play names this station only', 'pause is refused and changes nothing', 'next changes the track',
                      'stop ends the stream', 'no desktop was asked')

    def test_c07_the_library_is_asked_as_jellyfin_requires(self):
        """Revision 2026-12-09 (JF1): deployed 2.13.0 sent `X-Emby-Token`, Jellyfin answered 401, no station started."""
        self.verdicts('library auth', 'the track list is asked with the MediaBrowser Authorization header',
                      'the audio is fetched with the MediaBrowser Authorization header', 'the Jellyfin key is in no URL',
                      'a listener hears the library')

    def test_c07_status_reports_what_a_listener_hears(self):
        self.verdicts('programme', 'play names both stream paths')
        self.verdicts('live', 'status reports what is heard')

    def test_c08_join_live(self):
        self.verdicts('live', 'audio starts within 5 s', 'a second listener joins at the current position',
                      'the long capture stays open')

    def test_c08_real_time(self):
        self.verdicts('programme', 'pace: full', 'pace: music')

    def test_c08_a_stalled_listener_and_a_reconnect(self):
        self.verdicts('live', 'a stalled listener does not slow another', 'a reconnect after a stall is live')

    def test_c09_a_track_change_does_not_break_the_stream(self):
        self.verdicts('programme', *['continuity: %s %s' % (name, part) for name in ('full', 'music')
                                     for part in ('stays open', 'frames contiguous', 'track changes seen', 'no silence', 'no stall')])

    def test_c10_full_carries_the_presenter(self):
        self.verdicts('programme', 'full carries the presenter')

    def test_c10_music_only_carries_no_presenter_speech(self):
        self.verdicts('programme', 'music only carries no speech', 'continuity: music no silence')

    def test_c10_two_variants_one_programme(self):
        self.verdicts('programme', 'same tracks in the same order', 'tracks start together')
        print('O18S measured offset between the variants: %s s' % SCENARIOS['programme'].info.get('offset'), file=sys.stderr)

    def test_c11_the_presenter_never_delays_the_music(self):
        for mode in ('dead', 'slow', 'nonsense'):
            with self.subTest(presenter=mode):
                self.verdicts('presenter ' + mode, *['%s %s' % (name, part) for name in ('full', 'music')
                                                     for part in ('stays open', 'frames contiguous', 'track changes seen',
                                                                  'no silence', 'no stall')],
                              'music only carries no speech')

    def test_c12_sources_that_may_not_leave_are_skipped_visibly(self):
        self.verdicts('sources', 'play lists the skipped sources with a reason', 'status lists the skipped sources with a reason',
                      'the library part streams', 'nothing may leave: it does not start',
                      'the library is not asked for a local-only source')

    def test_c13_idle_stations_stop(self):
        self.verdicts('idle', 'running right after play', 'a station nobody listens to stops', 'a listener keeps it running',
                      'it stops after the last listener leaves')

    def test_c13_a_station_that_ends(self):
        self.verdicts('sources', 'a station with end_policy stop ends its streams')


class ContinueOnPhone(ProductCase):
    """Criteria 14-17 (the service's side; the window is the GUI probe's)."""

    def test_c14_the_handoff_returns_working_links(self):
        self.verdicts('handoff', 'the answer has the contract\'s shape', 'the full link plays with no other credential',
                      'the music-only link plays with no other credential', 'the link\'s token plays that station only')

    def test_c15_it_resumes_at_the_right_place(self):
        self.verdicts('handoff', 'it resumes at the handed item and position', 'the newer handoff resumes at its own place',
                      'starts: an item that is not in the station', 'starts: a position past the end', 'starts: no item')

    def test_c16_a_newer_handoff_replaces_the_older(self):
        self.verdicts('handoff', 'a newer handoff ends the older link\'s streams', 'the older link is refused',
                      'revoking handoff-<session> ends the link', 'DELETE ends the handoff', 'the other station is untouched')

    def test_c16_an_idle_handoff_link_dies(self):
        self.verdicts('idle', 'an idle handoff link dies')

    def test_c17_a_handoff_cannot_make_the_service_fetch_anything_else(self):
        self.verdicts('hostile', 'every hostile handoff is answered 200, 400 or 409', 'nothing outside Jellyfin was fetched',
                      'Jellyfin was asked only for well-formed items', 'the service still serves')

    def test_c17_a_planted_presenter_clip_is_never_broadcast(self):
        self.verdicts('presenter dead', 'planted clip: answered', 'planted clip: never broadcast')


class Documentation(unittest.TestCase):
    """Criterion 21."""

    def test_c21_readme(self):
        text = (ROOT / 'README.md').read_text()
        self.assertTrue(re.search(r'(?i)station streams?', text), 'README describes station streams')
        self.assertTrue(re.search(r'(?i)listener token', text) and '--listener' in text, 'README explains the listener token')
        self.assertTrue('full.mp3' in text and 'music.mp3' in text, 'README gives both variant URLs')
        self.assertTrue('Continue on phone' in text, 'README explains "Continue on phone"')

    def test_c21_changelog(self):
        head = (ROOT / 'CHANGELOG.md').read_text().split('## [2.11.0]')[0]
        self.assertTrue(re.search(r'(?i)station streams?', head) and 'Continue on phone' in head,
                        'CHANGELOG [Unreleased] (or the release after 2.11.0) names station streams and "Continue on phone"')

    def test_c21_programme_notes(self):
        text = (ROOT / 'docs/plans/listening-room-programme.md').read_text()
        p2 = text.split('### P2: station streams', 1)[-1].split('### P3', 1)[0]
        self.assertTrue('O18S' in p2, 'the programme\'s P2 notes what O18S shipped')
        p4 = text.split('### P4: MCP', 1)[-1]
        self.assertFalse(re.search(r'stays\s+unavailable\s+until\s+O18S', p4), 'the P4 note no longer says a station: target is unavailable')


if __name__ == '__main__':
    unittest.main()
