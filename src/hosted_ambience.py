"""Opt-in, capped hosted sound-effect authoring. Playback never imports this tool."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone
import fcntl
import hashlib
import http.client
import io
import json
import math
import os
from pathlib import Path
import re
import stat
import tempfile
import time
from urllib.parse import urlencode, urlsplit

import soundfile as sf
import numpy as np

from src.atmosphere_catalogue import SOUNDS


SCHEMA = 'listening-room.hosted-ambience/v1'
ELEVEN = 'elevenlabs'
STABILITY = 'stability'
ELEVEN_URL = 'https://api.elevenlabs.io/v1/sound-generation'
STABILITY_URL = 'https://api.stability.ai/v2beta/audio/stable-audio/text-to-audio'
RESULT_URL = 'https://api.stability.ai/v2beta/audio/results/'
CREDENTIAL_ENV = {ELEVEN: 'ELEVENLABS_API_KEY', STABILITY: 'STABILITY_API_KEY'}
MAX_AUDIO_BYTES = 160 * 1024 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
HTTP_TIMEOUT = 60
MAX_POLLS = 60
POLL_INTERVAL = 10
RATES = {ELEVEN: Decimal('0.0002'), STABILITY: Decimal('0.01')}
ID = re.compile(r'[A-Za-z0-9_-]{64}\Z')
SAFE_REQUEST_ID = re.compile(r'[A-Za-z0-9._:-]{1,128}\Z')
SOURCES = {
    ELEVEN: 'https://elevenlabs.io/docs/api-reference/text-to-sound-effects/convert',
    STABILITY: 'https://docs.stability.ai/api-reference/stable-audio/text-to-audio',
}
BRIEFS = {
    'rain-glass': (
        'Heavy autumn rain heard by a stationary listener and microphone inside one quiet study, facing the same thick old pane throughout. Diffuse steady rain wash, changing only in rainfall intensity, with consistent spectral perspective; no movement, drone, speech, music or extra sounds.',
        'Muffled rain droplets against the same thick old pane in one quiet study, heard from a stationary listener and microphone. Preserve the same spectral perspective; vary only rain intensity. No movement, drone, harsh impacts, speech, music or extra sounds.'),
    'fireplace': (
        'Warm low hearth rumble with uneven natural dry wood crackles and slow gentle changes; no music or voices.',
        'Isolated quiet crackles, low pops and small hisses; no explosions.'),
    'distant-thunder': (
        'Light rain with rare far-off low rolling thunder, spacious and gently changing; no sudden close strikes.',
        'Soft distant thunder roll that fades naturally, with no close crack.'),
    'forest-wind': (
        'Gentle fluctuating wind through autumn leaves and tree canopy; no birds, speech or music.',
        'Soft leaf rustles and isolated low gusts, no piercing whistles.'),
    'train-carriage': (
        'Low train carriage rumble from inside a closed passenger cabin and subtle irregular rail sounds; no announcements or music.',
        'Soft pairs of rail-joint clacks and gentle carriage vibration, no horns.'),
    'cafe-murmur': (
        'Distant unintelligible room murmur with soft cups and occasional chair movement, no recognizable words or music.',
        'Quiet porcelain clinks and subdued room movement; avoid distinct speech.'),
}


class BatchError(RuntimeError):
    """An actionable, redacted authoring error; never includes a provider body."""


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes


def require(condition, message):
    if not condition:
        raise BatchError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


def digest(value):
    return hashlib.sha256(value).hexdigest()


def strict_json(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                raise ValueError('duplicate JSON field')
            value[key] = item
        return value
    return json.loads(raw, object_pairs_hook=unique)


def money(value):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise BatchError('Choose a finite USD estimate cap') from None
    require(number.is_finite() and 0 <= number <= 10000 and number.as_tuple().exponent >= -4,
            'Choose a finite USD estimate cap from 0 to 10000, at most four decimals')
    return number


def credit_cap(value):
    require(type(value) is int and 0 <= value <= 10_000_000, 'Choose an integer provider credit cap from 0 to 10000000')
    return value


def estimate(provider, credits):
    return format(RATES[provider] * credits, '.4f')


def plan_for(scope, max_estimated_usd, max_eleven_credits, max_stability_credits, provider='both',
             long_variants=None, long_duration=None, catalogue_ids=None, short_variants=None, short_duration=None):
    require(scope in ('pilot', 'catalogue', 'focused'), 'Choose pilot, catalogue or focused')
    require(provider in ('both', STABILITY, ELEVEN), 'Choose both, stability or elevenlabs')
    if long_variants is None:
        long_variants = {'pilot': 2, 'catalogue': 4, 'focused': 1}[scope]
    require(type(long_variants) is int and 1 <= long_variants <= 12, 'Choose 1–12 long variants per catalogue bed')
    require(long_duration is None or type(long_duration) is int and long_duration in (180, 360),
            'Choose 180 or 360 seconds for fixed catalogue duration')
    require(scope != 'pilot' or long_variants == 2 and long_duration is None, 'The pilot uses two fixed 180/360-second long variants')
    caps = {'estimated_usd': format(money(max_estimated_usd), '.4f'),
            ELEVEN: credit_cap(max_eleven_credits), STABILITY: credit_cap(max_stability_credits)}
    ids = [sound['id'] for sound in SOUNDS]
    require(set(ids) == set(BRIEFS), 'Catalogue and hosted briefs differ')
    if scope == 'focused':
        require(isinstance(catalogue_ids, (list, tuple)) and 1 <= len(catalogue_ids) <= len(ids)
                and all(isinstance(item, str) and item in ids for item in catalogue_ids)
                and len(set(catalogue_ids)) == len(catalogue_ids), 'Choose one or more distinct existing catalogue IDs')
        selected = list(catalogue_ids)
        short_variants = 1 if short_variants is None else short_variants
        short_duration = 30 if short_duration is None else short_duration
        require(type(short_variants) is int and 1 <= short_variants <= 6, 'Choose 1–6 short variants per selected bed')
        require(type(short_duration) is int and 1 <= short_duration <= 30, 'Choose 1–30 whole seconds for short variants')
    else:
        require(catalogue_ids is None and short_variants is None and short_duration is None,
                'Catalogue selection and short controls require focused scope')
        selected = ids if scope == 'catalogue' else ['rain-glass']
        short_variants = 6 if scope == 'catalogue' else 1
        short_duration = 30
    jobs = []
    for catalogue in selected:
        index = ids.index(catalogue)
        long, short = BRIEFS[catalogue]
        for variant in range(1, long_variants + 1):
            duration = long_duration if long_duration is not None else (180 if variant % 2 else 360)
            jobs.append({'id': f'{catalogue}-long-{variant}', 'catalogue_id': catalogue, 'role': 'long',
                         'provider': STABILITY, 'model': 'stable-audio-3',
                         'parameters': {'prompt': 'TrackType: SFX. ' + long, 'model': 'stable-audio-3', 'duration': duration,
                                        'seed': 41000 + index * 100 + variant, 'steps': 8, 'cfg_scale': 1, 'output_format': 'wav'},
                         'estimated_credits': 8, 'estimated_usd': estimate(STABILITY, 8)})
        for variant in range(1, short_variants + 1):
            credits = 40 * short_duration
            jobs.append({'id': f'{catalogue}-short-{variant}', 'catalogue_id': catalogue, 'role': 'short',
                         'provider': ELEVEN, 'model': 'eleven_text_to_sound_v3',
                         'parameters': {'text': short + ' Environmental sound effect only; no music or recognizable words.',
                                        'model_id': 'eleven_text_to_sound_v3', 'duration_seconds': short_duration,
                                        'loop': scope != 'focused' and variant % 2 == 1, 'prompt_influence': 0.3,
                                        'output_format': 'mp3_44100_128'},
                         'estimated_credits': credits, 'estimated_usd': estimate(ELEVEN, credits)})
    if provider != 'both':
        jobs = [job for job in jobs if job['provider'] == provider]
    totals = {provider: sum(job['estimated_credits'] for job in jobs if job['provider'] == provider)
              for provider in RATES}
    totals['estimated_usd'] = format(sum(RATES[provider] * totals[provider] for provider in RATES), '.4f')
    require(Decimal(totals['estimated_usd']) <= Decimal(caps['estimated_usd'])
            and all(totals[provider] <= caps[provider] for provider in RATES), 'Planned catalogue exceeds the supplied cap')
    plan = {'scope': scope, 'provider': provider, 'long_variants': long_variants, 'long_duration': long_duration,
            'caps': caps, 'totals': totals, 'jobs': jobs,
            'estimate_basis': {'elevenlabs_credits_per_second': 40, 'stability_credits_per_success': 8,
                               'allocated_usd_per_credit': {key: str(value) for key, value in RATES.items()},
                               'basis': 'Prospective allocated usage; excludes subscription fees, tax, plan changes and format surcharges'},
            'source_contracts': dict(SOURCES), 'license': 'Provider terms and redistribution rights need human confirmation'}
    if scope == 'focused':
        plan.update(catalogue_ids=selected, short_variants=short_variants, short_duration=short_duration)
    return plan


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_file(path, data, *, replace=False):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            os.replace(temporary, path)
        else:
            os.link(temporary, path)
        sync_directory(path.parent)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def save_manifest(path, manifest, *, replace=False):
    manifest['state_sha256'] = digest(canonical({'plan_sha256': manifest['plan_sha256'], 'state': manifest['state']}))
    data = json.dumps(manifest, indent=2, ensure_ascii=False, allow_nan=False).encode('utf-8') + b'\n'
    require(len(data) <= MAX_MANIFEST_BYTES, 'Manifest exceeded the size limit')
    atomic_file(path, data, replace=replace)


def create_plan(path, *, scope='pilot', provider='both', max_estimated_usd='20.00', max_eleven_credits=43200,
                max_stability_credits=192, long_variants=None, long_duration=None, catalogue_ids=None,
                short_variants=None, short_duration=None):
    path = Path(path).absolute()
    plan = plan_for(scope, max_estimated_usd, max_eleven_credits, max_stability_credits, provider, long_variants,
                    long_duration, catalogue_ids, short_variants, short_duration)
    manifest = {'schema': SCHEMA, 'created_at': now(), 'plan': plan, 'plan_sha256': digest(canonical(plan)),
                'state': {job['id']: {'status': 'pending'} for job in plan['jobs']}}
    require(not path.exists() and not path.is_symlink(), 'Choose a new manifest file')
    save_manifest(path, manifest)
    return manifest


def read_manifest(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_MANIFEST_BYTES,
            'Choose an existing bounded regular manifest file')
    try:
        manifest = strict_json(path.read_bytes())
        require(set(manifest) == {'schema', 'created_at', 'plan', 'plan_sha256', 'state', 'state_sha256'} and manifest['schema'] == SCHEMA,
                'Unsupported manifest schema')
        plan = manifest['plan']
        caps = plan['caps']
        focused = plan['scope'] == 'focused'
        expected = plan_for(plan['scope'], caps['estimated_usd'], caps[ELEVEN], caps[STABILITY], plan['provider'],
                            plan['long_variants'], plan['long_duration'], plan['catalogue_ids'] if focused else None,
                            plan['short_variants'] if focused else None, plan['short_duration'] if focused else None)
        require(canonical(expected) == canonical(plan) and digest(canonical(plan)) == manifest['plan_sha256'],
                'Manifest plan has changed or is invalid')
        require(set(manifest['state']) == {job['id'] for job in plan['jobs']}, 'Manifest job state differs from the plan')
        require(manifest['state_sha256'] == digest(canonical({'plan_sha256': manifest['plan_sha256'], 'state': manifest['state']})),
                'Manifest receipt state has changed; reconcile before continuing')
    except (ValueError, KeyError, TypeError, RecursionError, AttributeError):
        raise BatchError('Invalid hosted ambience manifest') from None
    return manifest


def artifact_directory(path):
    return path.parent / (path.stem + '-artifacts')


def artifact_name(job):
    return job['id'] + ('.mp3' if job['provider'] == ELEVEN else '.' + job['parameters']['output_format'])


def read_raw(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_AUDIO_BYTES,
            'Missing or invalid raw audio artifact; inspect the manifest')
    with path.open('rb') as stream:
        data = stream.read(MAX_AUDIO_BYTES + 1)
    require(0 < len(data) <= MAX_AUDIO_BYTES, 'Missing or invalid raw audio artifact; inspect the manifest')
    return data


def audio_metadata(body, codec, content_type):
    wanted = {'mp3': ({'MP3', 'MPEG'}, {'audio/mpeg', 'audio/mp3'}),
              'wav': ({'WAV', 'WAVEX', 'RF64'}, {'audio/wav', 'audio/x-wav', 'audio/wave'})}[codec]
    require(0 < len(body) <= MAX_AUDIO_BYTES and content_type in wanted[1], 'Provider audio content type or size is invalid')
    try:
        with sf.SoundFile(io.BytesIO(body)) as audio:
            format_ok = audio.format in wanted[0]
            require(format_ok and (codec != 'mp3' or audio.subtype == 'MPEG_LAYER_III')
                    and 1 <= audio.channels <= 2 and 8000 <= audio.samplerate <= 192000
                    and 0 < audio.frames <= 600 * audio.samplerate, 'Provider audio codec or dimensions are invalid')
            count = 0
            for block in audio.blocks(blocksize=65536, dtype='float32', always_2d=True):
                require(np.isfinite(block).all(), 'Provider audio contains invalid samples')
                count += len(block)
            require(count == audio.frames, 'Provider audio is incomplete')
            return {'codec': codec, 'content_type': content_type, 'format': audio.format, 'subtype': audio.subtype,
                    'sample_rate_hz': audio.samplerate, 'channels': audio.channels, 'frames': count,
                    'duration_seconds': count / audio.samplerate, 'bytes': len(body), 'sha256': digest(body)}
    except (sf.LibsndfileError, ValueError, RuntimeError) as exc:
        if isinstance(exc, BatchError):
            raise
        raise BatchError('Provider returned undecodable audio') from None


def validated_state(manifest, directory):
    require(not directory.is_symlink() and (not directory.exists() or directory.is_dir()), 'Artifact directory must be a regular directory')
    jobs = manifest['plan']['jobs']
    states = manifest['state']
    for job in jobs:
        state = states[job['id']]
        require(type(state) is dict and state.get('status') in ('pending', 'submitting', 'submitted', 'complete', 'ambiguous'),
                'Invalid or missing job state')
        status = state['status']
        path = directory / artifact_name(job)
        if status == 'pending':
            require(state == {'status': 'pending'} and not path.exists() and not path.is_symlink(), 'Pending job has an unexpected receipt or artifact')
        elif status == 'submitted':
            require(job['provider'] == STABILITY and isinstance(state.get('generation_id'), str)
                    and ID.fullmatch(state['generation_id']) and state.get('reserved_credits') == job['estimated_credits'],
                    'Submitted job has no valid receipt; reconcile before continuing')
        elif status == 'complete':
            receipt = state.get('artifact')
            require(type(receipt) is dict and receipt.get('filename') == path.name and state.get('reserved_credits') == job['estimated_credits'],
                    'Completed job has no valid receipt')
            require(path.is_file() and not path.is_symlink() and 0 < path.stat().st_size <= MAX_AUDIO_BYTES,
                    'Completed raw artifact is missing or invalid')
            with path.open('rb') as stream:
                file_digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            require(receipt.get('sha256') == file_digest and receipt.get('bytes') == path.stat().st_size,
                    'Completed raw artifact digest or size mismatch')
            billed = state.get('actual_credits')
            require(billed is None or type(billed) is int and 0 <= billed <= 999999999, 'Invalid recorded billing')
            if job['provider'] == ELEVEN:
                require(state.get('billing_source') == ('character-cost-header' if billed is not None else 'unreported')
                        and receipt.get('codec') == 'mp3', 'Invalid ElevenLabs receipt')
            else:
                require(billed is None and state.get('billing_source') == 'published-flat-rate-estimate'
                        and (state.get('finish_reason') == 'SUCCESS' or ('finish_reason' in state
                             and state['finish_reason'] is None
                             and state.get('completion_basis') == 'http-200-exact-seed-decoded-codec'))
                        and isinstance(state.get('generation_id'), str)
                        and ID.fullmatch(state['generation_id']) and type(state.get('seed')) is int
                        and state['seed'] == job['parameters']['seed'] and receipt.get('codec') == job['parameters']['output_format'],
                        'Invalid Stable Audio receipt')
        else:
            require(state.get('reserved_credits') == job['estimated_credits'], 'Unresolved paid request has no valid reservation')


def consumption(manifest):
    totals = {provider: 0 for provider in RATES}
    unknown_eleven = False
    for job in manifest['plan']['jobs']:
        state = manifest['state'][job['id']]
        if state['status'] == 'pending':
            continue
        billed = state.get('actual_credits')
        totals[job['provider']] += max(job['estimated_credits'], billed or 0)
        if job['provider'] == ELEVEN and state['status'] == 'complete' and billed is None:
            unknown_eleven = True
    return totals, unknown_eleven


def within_budget(manifest, totals):
    caps = manifest['plan']['caps']
    return (all(totals[provider] <= caps[provider] for provider in RATES)
            and sum(totals[provider] * RATES[provider] for provider in RATES) <= Decimal(caps['estimated_usd']))


def preflight_budget(manifest, job):
    totals, unknown = consumption(manifest)
    require(not unknown, 'ElevenLabs billing was not reported; reconcile before another paid submission')
    totals[job['provider']] += job['estimated_credits']
    require(within_budget(manifest, totals), 'Batch credit or allocated-USD estimate cap reached; no further submission')


def transport_http(method, url, headers, body, timeout):
    parsed = urlsplit(url)
    require(parsed.scheme == 'https' and parsed.hostname in ('api.elevenlabs.io', 'api.stability.ai')
            and parsed.netloc == parsed.hostname and not parsed.fragment, 'Invalid hosted provider endpoint')
    connection = http.client.HTTPSConnection(parsed.hostname, timeout=timeout)
    try:
        connection.request(method, parsed.path + ('?' + parsed.query if parsed.query else ''), body=body, headers=headers)
        with connection.getresponse() as response:
            limit = MAX_AUDIO_BYTES if response.status == 200 else 65536
            deadline = time.monotonic() + timeout
            raw = bytearray()
            while len(raw) <= limit:
                require(time.monotonic() < deadline, 'Provider response timed out')
                chunk = response.read1(min(65536, limit + 1 - len(raw)))
                if not chunk:
                    break
                raw.extend(chunk)
            require(len(raw) <= limit, 'Provider response exceeded size limit')
            return HttpResponse(response.status, dict(response.getheaders()), bytes(raw))
    finally:
        connection.close()


def send(transport, method, url, headers, body=None):
    try:
        response = transport(method, url, headers, body, HTTP_TIMEOUT)
        require(type(response.status) is int and 100 <= response.status <= 599 and isinstance(response.body, bytes)
                and isinstance(response.headers, dict), 'Invalid provider response envelope')
        fields = {key.lower(): value for key, value in response.headers.items() if isinstance(key, str) and isinstance(value, str)}
        require(len(response.body) <= (MAX_AUDIO_BYTES if response.status == 200 else 65536), 'Provider response exceeded size limit')
        return HttpResponse(response.status, fields, response.body)
    except Exception:
        # Never disclose provider error bodies, URL credentials, headers or exception text.
        raise BatchError('Provider request failed or returned an uncertain response') from None


def multipart(parameters):
    boundary = 'listeningroom-' + os.urandom(18).hex()
    fields = []
    for key, value in parameters.items():
        fields.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode('utf-8'))
    fields.append(f'--{boundary}--\r\n'.encode('ascii'))
    return b''.join(fields), f'multipart/form-data; boundary={boundary}'


def response_id(response, key):
    value = response.headers.get('x-request-id') or response.headers.get('request-id')
    return value if value and SAFE_REQUEST_ID.fullmatch(value) and key not in value else None


def header_number(value, maximum):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,10}', value):
        return None
    number = int(value)
    return number if number <= maximum else None


def parse_generation(response, key):
    require(response.status == 202, f'Stable Audio submission returned HTTP {response.status}; reconcile before resubmitting')
    try:
        value = strict_json(response.body.decode('utf-8'))
        generation = value['id']
    except (ValueError, KeyError, TypeError, RecursionError):
        raise BatchError('Stable Audio submission returned no valid generation receipt') from None
    require(isinstance(generation, str) and ID.fullmatch(generation) and key not in generation,
            'Stable Audio submission returned no valid generation receipt')
    return generation


def store_result(directory, job, response):
    content_type = response.headers.get('content-type', '').partition(';')[0].strip().lower()
    codec = 'mp3' if job['provider'] == ELEVEN else job['parameters']['output_format']
    receipt = audio_metadata(response.body, codec, content_type)
    path = directory / artifact_name(job)
    if path.exists() or path.is_symlink():
        require(read_raw(path) == response.body, 'Raw artifact already exists and differs; reconcile before continuing')
    else:
        atomic_file(path, response.body)
    return {'filename': path.name, **receipt}


def complete_eleven(directory, job, response, key):
    require(response.status == 200, f'ElevenLabs submission returned HTTP {response.status}; reconcile before resubmitting')
    receipt = store_result(directory, job, response)
    billed = header_number(response.headers.get('character-cost'), 999999999)
    return {'artifact': receipt, 'actual_credits': billed, 'billing_source': 'character-cost-header' if billed is not None else 'unreported',
            'request_id': response_id(response, key)}


def complete_stable(directory, job, response, key):
    require(response.status == 200, 'Stable Audio result did not return HTTP 200')
    finish_reason = response.headers.get('finish-reason')
    require(finish_reason is None or finish_reason == 'SUCCESS', 'Stable Audio result has an unsuccessful finish receipt')
    seed = header_number(response.headers.get('seed'), 4294967294)
    require(seed is not None and seed == job['parameters']['seed'], 'Stable Audio result seed differs from the planned seed; existing generation retained')
    receipt = store_result(directory, job, response)
    result = {'artifact': receipt, 'actual_credits': None, 'billing_source': 'published-flat-rate-estimate',
              'seed': seed, 'finish_reason': finish_reason, 'request_id': response_id(response, key)}
    if finish_reason is None:
        result['completion_basis'] = 'http-200-exact-seed-decoded-codec'
    return result


def submit(path, manifest, directory, job, transport, key):
    preflight_budget(manifest, job)
    state = manifest['state'][job['id']]
    params = job['parameters']
    if job['provider'] == ELEVEN:
        url = ELEVEN_URL + '?' + urlencode({'output_format': params['output_format']})
        headers = {'xi-api-key': key, 'Content-Type': 'application/json', 'Accept': 'audio/mpeg'}
        body = canonical({name: value for name, value in params.items() if name != 'output_format'})
    else:
        url = STABILITY_URL
        body, content_type = multipart(params)
        headers = {'Authorization': 'Bearer ' + key, 'Content-Type': content_type, 'Accept': 'audio/*'}
    # Persist the reservation before the first byte can leave this process. A
    # crash after this point leaves a deliberately unretryable paid POST state.
    state.update(status='submitting', reserved_credits=job['estimated_credits'], submitted_at=now())
    save_manifest(path, manifest, replace=True)
    try:
        response = send(transport, 'POST', url, headers, body)
        if job['provider'] == ELEVEN:
            state.update(complete_eleven(directory, job, response, key), status='complete', completed_at=now())
        else:
            generation = parse_generation(response, key)
            state.update(status='submitted', generation_id=generation, submission_request_id=response_id(response, key))
    except BatchError as exc:
        state.update(status='ambiguous', last_error=str(exc))
        save_manifest(path, manifest, replace=True)
        raise
    save_manifest(path, manifest, replace=True)


def poll(path, manifest, directory, job, transport, key, max_polls, poll_interval, sleep):
    state = manifest['state'][job['id']]
    headers = {'Authorization': 'Bearer ' + key, 'Accept': 'audio/*'}
    url = RESULT_URL + state['generation_id']
    for attempt in range(max_polls):
        try:
            response = send(transport, 'GET', url, headers)
            if response.status == 200:
                state.update(complete_stable(directory, job, response, key), status='complete', completed_at=now())
                state.pop('last_error', None)
                save_manifest(path, manifest, replace=True)
                return True
            if response.status == 404:
                state.update(status='ambiguous')
                raise BatchError('Stable Audio result missing or expired; reconcile the existing generation')
            require(response.status == 202, f'Stable Audio result returned HTTP {response.status}; existing generation retained')
            try:
                progress = strict_json(response.body.decode('utf-8'))
                require(progress.get('id') == state['generation_id'] and progress.get('status') == 'in-progress',
                        'Stable Audio returned an invalid progress receipt; existing generation retained')
            except (ValueError, AttributeError, RecursionError):
                raise BatchError('Stable Audio returned an invalid progress receipt; existing generation retained') from None
        except BatchError as exc:
            state['last_error'] = str(exc)
            save_manifest(path, manifest, replace=True)
            raise
        if attempt + 1 < max_polls:
            sleep(poll_interval)
    state['last_error'] = 'Polling limit reached; resume the existing generation'
    save_manifest(path, manifest, replace=True)
    return False


def credentials_for(manifest, credentials):
    providers = {job['provider'] for job in manifest['plan']['jobs']
                 if manifest['state'][job['id']]['status'] in ('pending', 'submitted')}
    supplied = credentials if credentials is not None else {provider: os.environ.get(CREDENTIAL_ENV[provider]) for provider in providers}
    require(isinstance(supplied, dict), 'Supply provider credentials explicitly')
    result = {}
    for provider in providers:
        value = supplied.get(provider)
        require(isinstance(value, str) and 1 <= len(value) <= 4096 and value.isascii()
                and all(33 <= ord(char) <= 126 for char in value), f'Set the explicit {CREDENTIAL_ENV[provider]} credential')
        result[provider] = value
    return result


def run_batch(path, *, execute=False, transport=None, credentials=None, max_polls=MAX_POLLS, poll_interval=POLL_INTERVAL, sleep=time.sleep):
    path = Path(path).absolute()
    require(type(max_polls) is int and 1 <= max_polls <= MAX_POLLS and type(poll_interval) in (int, float)
            and math.isfinite(poll_interval) and 10 <= poll_interval <= 60, 'Choose a bounded poll count (1–60) and interval (10–60 seconds)')
    directory = artifact_directory(path)
    if not execute:
        manifest = read_manifest(path)
        validated_state(manifest, directory)
        return manifest
    lock_path = path.with_name(path.name + '.lock')
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        require(stat.S_ISREG(os.fstat(fd).st_mode), 'Manifest lock is not a regular file')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BatchError('Hosted ambience batch is already running') from None
        manifest = read_manifest(path)
        validated_state(manifest, directory)
        require(not any(state['status'] in ('submitting', 'ambiguous') for state in manifest['state'].values()),
                'An earlier paid submission is uncertain; reconcile it before executing this batch')
        totals, _ = consumption(manifest)
        require(within_budget(manifest, totals), 'Recorded credit usage exceeds the approved cap; no further submission')
        keys = credentials_for(manifest, credentials)
        if not keys:
            return manifest
        directory.mkdir(mode=0o700, exist_ok=True)
        sync_directory(directory.parent)
        transport = transport or transport_http
        for job in manifest['plan']['jobs']:
            state = manifest['state'][job['id']]
            if state['status'] == 'complete':
                continue
            if state['status'] == 'pending':
                submit(path, manifest, directory, job, transport, keys[job['provider']])
            if state['status'] == 'submitted' and not poll(path, manifest, directory, job, transport, keys[job['provider']], max_polls, poll_interval, sleep):
                break
            totals, _ = consumption(manifest)
            require(within_budget(manifest, totals), 'Reported credit usage exceeds the approved cap; no further submission')
        return manifest
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    plan = commands.add_parser('plan', help='write a new capped local manifest')
    plan.add_argument('--out', required=True, type=Path)
    plan.add_argument('--scope', choices=('pilot', 'catalogue', 'focused'), default='pilot')
    plan.add_argument('--catalogue-id', dest='catalogue_ids', action='append', choices=[bed['id'] for bed in SOUNDS],
                      help='select one or more beds for focused scope (repeat this option)')
    plan.add_argument('--provider', choices=('both', STABILITY, ELEVEN), default='both')
    plan.add_argument('--long-variants', type=int, help='1–12 long variants per bed (catalogue default: 4, focused: 1)')
    plan.add_argument('--long-duration', type=int, choices=(180, 360), help='fixed long duration (default: alternate 180/360)')
    plan.add_argument('--short-variants', type=int, help='1–6 one-shot short variants per focused bed (default: 1)')
    plan.add_argument('--short-duration', type=int, help='1–30 whole seconds per focused short variant (default: 30)')
    plan.add_argument('--max-estimated-usd', required=True)
    plan.add_argument('--max-eleven-credits', type=int, default=43200)
    plan.add_argument('--max-stability-credits', type=int, default=192)
    run = commands.add_parser('run', help='validate and preview; --execute explicitly enables paid requests')
    run.add_argument('manifest', type=Path)
    run.add_argument('--execute', action='store_true')
    run.add_argument('--max-polls', type=int, default=MAX_POLLS)
    try:
        args = parser.parse_args(argv)
        if args.command == 'plan':
            manifest = create_plan(args.out, scope=args.scope, provider=args.provider, max_estimated_usd=args.max_estimated_usd,
                                   max_eleven_credits=args.max_eleven_credits, max_stability_credits=args.max_stability_credits,
                                   long_variants=args.long_variants, long_duration=args.long_duration,
                                   catalogue_ids=args.catalogue_ids, short_variants=args.short_variants,
                                   short_duration=args.short_duration)
        else:
            manifest = run_batch(args.manifest, execute=args.execute, max_polls=args.max_polls)
    except BatchError as exc:
        parser.error(str(exc))
    except (OSError, ValueError, TypeError):
        parser.error('Unable to access the local manifest or artifacts')
    print(json.dumps(manifest, indent=2, ensure_ascii=False, allow_nan=False))
    return 0
