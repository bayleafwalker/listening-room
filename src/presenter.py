"""The optional, best-effort station presenter.

Preparation is deliberately separate from playback.  A failed or slow provider only
records a dropped slot: music carries on and no audio is retained in station state.
"""
import json
import io
import os
from pathlib import Path
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave

import online_services
import room_arrival

# How the part of the day reads in a link; the season is added in its own word. Only room_hours' phase and season
# are used, so the request carries no place and no coordinates.
HOUR_WORDS = {'night': 'at night', 'dawn': 'at dawn', 'golden-morning': 'in the morning, in golden light',
              'day': 'in the daytime', 'golden-evening': 'in the evening, in golden light', 'dusk': 'at dusk'}

DEFAULT_BUDGET = {'every_tracks': 4, 'max_seconds': 18}
# The longest legitimate segment: 90 s of 48 kHz 16-bit stereo, plus header room.
MAX_AUDIO_BYTES = 90 * 48000 * 2 * 2 + 4096


def runtime_dir():
    """The private runtime directory for prepared voice files and presenter players."""
    root = os.environ.get('XDG_RUNTIME_DIR')
    if not root:
        raise ValueError('Presenter voice unavailable; music only')
    directory = Path(root) / 'listening-hub' / 'presenter'
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def budget(value=None):
    value = value or {}
    every = value.get('every_tracks', DEFAULT_BUDGET['every_tracks'])
    length = value.get('max_seconds', DEFAULT_BUDGET['max_seconds'])
    if isinstance(every, bool) or not isinstance(every, int) or not 2 <= every <= 20:
        raise ValueError('Presenter frequency must be from 2 to 20 tracks')
    if isinstance(length, bool) or not isinstance(length, int) or not 5 <= length <= 90:
        raise ValueError('Presenter length must be from 5 to 90 seconds')
    return {'every_tracks': every, 'max_seconds': length}


def preferences(value=None):
    value = value or {}
    enabled = value.get('enabled', False)
    if not isinstance(enabled, bool):
        raise ValueError('Presenter must be on or off')
    return {'enabled': enabled, 'budget': budget(value.get('budget'))}


def hour_context():
    """A sentence for the language request that says what time of day and season it is, or '' when that cannot
    be worked out: the hour never blocks or fails a segment."""
    try:
        value = room_arrival.hour_state()
        return 'It is %s in %s; let that colour the link.' % (HOUR_WORDS[value['phase']], value['season'])
    except Exception:
        return ''


def metadata_sources(record, item=None):
    """Project facts from a captured record and the resolved library item's tags."""
    if not isinstance(record, dict) or not record.get('item_id'):
        return []
    result = []
    receipt = str(record.get('origin') or 'unknown') + ':' + str(record['item_id'])
    for field in ('title', 'name', 'artist', 'album'):
        value = (item or {}).get(field)
        if isinstance(value, str) and value.strip() and not (field == 'name' and (item or {}).get('title')):
            result.append({'field': 'title' if field == 'name' else field, 'value': value.strip(),
                           'source': receipt, 'record': receipt})
    for collection in ('identities', 'features'):
        for observation in record.get(collection) or []:
            if (isinstance(observation, dict) and isinstance(observation.get('name'), str)
                    and observation.get('value') not in (None, '') and observation.get('name') != 'revision'):
                result.append({'field': observation['name'], 'value': observation['value'],
                               'source': receipt, 'record': receipt})
    return result


class Presenter:
    def __init__(self, clock=time.time, history=12, records=60):
        # history: spoken texts remembered per station; records: outcomes the snapshot lists.
        self.clock, self.history, self.records = clock, history, records
        self.segments, self.status, self._texts = [], '', {}  # _texts: recent spoken text per station
        self.level, self.muted = 50., False
        self._lock = threading.RLock()

    def snapshot(self, station=None, ready=False):
        setting = preferences((station or {}).get('presenter'))
        with self._lock:
            return {'enabled': setting['enabled'], 'budget': setting['budget'], 'status': self.status,
                    'ready': bool(ready),
                    'segments': [{k: v for k, v in segment.items() if not k.startswith('_')}
                                 for segment in self.segments], 'level': self.level, 'muted': self.muted}

    def record_drop(self, reason, sources=()):
        with self._lock:
            record = {'text': '', 'sources': list(sources), 'outcome': 'dropped', 'reason': reason}
            self.segments.append(record)
            del self.segments[:-self.records]

    def prepare(self, *args, **kwargs):
        """Prepare a segment and record its drop, if any (the session records drops per slot)."""
        segment, drop = self.prepare_slot(*args, **kwargs)
        if drop:
            self.record_drop(*drop)
        return segment

    def prepare_slot(self, station, item, metadata_record=None, primary_speech=False, clip=None, timeout=3, cancel=None):
        """Return (segment, None), or (None, (reason, sources)) for a drop the caller records."""
        setting = preferences((station or {}).get('presenter'))
        sources = metadata_sources(metadata_record, item)
        if not setting['enabled']:
            return None, None
        if primary_speech:
            return None, ('primary speech source', sources)
        if clip:
            if clip.get('expires_at', float('inf')) < self.clock():
                return None, ('clip expired', sources)
            if clip.get('allowed_placement') != 'between_tracks' or not clip.get('source'):
                return None, ('invalid clip', sources)
            text = clip.get('text') or clip['source']
        elif not sources:
            return None, ('no captured metadata', ())
        else:
            try:
                text = self._chat(sources, setting['budget']['max_seconds'], timeout)
            except (ValueError, OSError, TimeoutError, urllib.error.URLError) as error:
                if cancel is not None and cancel.is_set():
                    return None, None
                with self._lock: self.status = str(error) or 'Presenter unavailable; music only'
                return None, ('language unavailable', sources)
        if cancel is not None and cancel.is_set():
            return None, None
        if not isinstance(text, str) or not text.strip() or len(text) > setting['budget']['max_seconds'] * 18:
            return None, ('malformed generation', sources)
        text = text.strip()
        with self._lock:
            if text in self._texts.get(station.get('id'), ()):
                return None, ('repeated segment', sources)
        try:
            if clip and Path(clip['audio']).stat().st_size > MAX_AUDIO_BYTES:
                raise ValueError('Presenter voice unavailable; music only')
            audio = Path(clip['audio']).read_bytes() if clip else self._speech(text, timeout)
            if cancel is not None and cancel.is_set():
                return None, None
            duration = self._wav_duration(audio)
            if duration > setting['budget']['max_seconds']:
                return None, ('over budget', sources)
            path = self._runtime_audio(audio)
        except (ValueError, OSError, TypeError) as error:
            with self._lock: self.status = str(error) or 'Presenter voice unavailable; music only'
            return None, ('voice unavailable', sources)
        segment = {'text': text, 'sources': sources, 'outcome': 'played', '_audio_path': str(path),
                   '_max_seconds': setting['budget']['max_seconds'], '_station_id': station.get('id'),
                   'duration': duration}
        if clip:
            segment.update(source=clip['source'], placement=clip['allowed_placement'])
        with self._lock:
            self.status = ''
        return segment, None

    def record_played(self, segment):
        """The slot started: this is the segment's one record, and its text joins the repeat window."""
        with self._lock:
            self.segments.append(segment)
            recent = self._texts.setdefault(segment.get('_station_id'), [])
            recent.append(segment['text'])
            del self.segments[:-self.records]; del recent[:-self.history]

    def discard(self, segment):
        """Remove the ephemeral voice file; a segment never recorded leaves no trace."""
        if isinstance(segment, dict):
            try: Path(segment.get('_audio_path', '')).unlink(missing_ok=True)
            except (OSError, TypeError): pass

    def _runtime_audio(self, audio):
        if not isinstance(audio, bytes) or not audio:
            raise ValueError('Presenter voice unavailable; music only')
        directory = runtime_dir()
        fd, name = tempfile.mkstemp(prefix='segment-', suffix='.audio', dir=directory)
        try:
            with os.fdopen(fd, 'wb') as output:
                output.write(audio)
            return Path(name)
        except Exception:
            Path(name).unlink(missing_ok=True)
            raise

    @staticmethod
    def _wav_duration(audio):
        try:
            with wave.open(io.BytesIO(audio), 'rb') as value:
                frames, rate = value.getnframes(), value.getframerate()
                if rate <= 0 or frames <= 0:
                    raise ValueError()
                return frames / rate
        except (EOFError, wave.Error, ValueError, TypeError):
            raise ValueError('Presenter voice unavailable; music only') from None

    def _request(self, service, path, payload, timeout):
        try:
            context = online_services._request_context(service, required=False, settings=online_services.connection(service))
            endpoint = context['settings']['endpoint'].rstrip('/') + path
            headers = {'Content-Type': 'application/json'}
            if context['token']: headers['Authorization'] = 'Bearer ' + context['token']
            request = urllib.request.Request(endpoint, data=json.dumps(payload).encode(), headers=headers, method='POST')
            with urllib.request.urlopen(request, timeout=timeout) as response:
                if response.status != 200: raise ValueError('presenter service unavailable')
                data = response.read(MAX_AUDIO_BYTES + 1)
                if len(data) > MAX_AUDIO_BYTES:
                    raise ValueError('presenter response too large')
                return data
        except (online_services.ConnectionError, urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
            raise ValueError('Presenter unavailable; music only') from error

    def _chat(self, sources, seconds, timeout):
        prompt = 'Write one brief presenter link using only this captured metadata: ' + json.dumps(sources)
        context = hour_context()
        if context:
            prompt += '\n' + context
        raw = self._request('presenter_llm', '/v1/chat/completions',
                            {'model': 'presenter', 'messages': [{'role': 'user', 'content': prompt}], 'max_tokens': seconds * 3}, timeout)
        try: return json.loads(raw)['choices'][0]['message']['content']
        except (ValueError, KeyError, IndexError, TypeError): return ''

    def _speech(self, text, timeout):
        raw = self._request('presenter_voice', '/v1/audio/speech',
                            {'model': 'presenter', 'voice': 'default', 'input': text, 'response_format': 'wav'}, timeout)
        if not raw: raise ValueError('Presenter voice unavailable; music only')
        return raw
