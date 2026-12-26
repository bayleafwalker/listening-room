"""Intake an explicitly supplied local sound artifact for offline ambience review."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

import soundfile as sf

from src import audio_review, atmosphere_catalogue


SCHEMA = 'listening-room.ambience-intake/v1'
MAX_AUDIO_BYTES = 512 * 1024 * 1024
MAX_PROMPT_BYTES = 64 * 1024
BLOCK_BYTES = 1024 * 1024
SURFACES = {
    'stable-audio-web': 'stable-audio',
    'stable-audio-daw': 'stable-audio',
    'pika-web': 'pika',
    'pika-mcp': 'pika',
    'elevenlabs-web': 'elevenlabs',
}
EXTENSIONS = {'.wav': 'wav', '.wave': 'wav', '.mp3': 'mp3', '.flac': 'flac', '.ogg': 'ogg', '.oga': 'ogg'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def format_json(value):
    return (json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + '\n').encode('utf-8')


def sha256(value):
    return hashlib.sha256(value).hexdigest()


def local_file(path, maximum):
    path = Path(path).resolve(strict=True)
    identity = audio_review.identity(path)
    require(0 < identity[2] <= maximum, 'Local file is empty or exceeds the intake size limit')
    return path, identity


def open_snapshot(path, identity):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and identity == (info.st_dev, info.st_ino, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns), 'Local file changed before intake')
        return os.fdopen(fd, 'rb')
    except BaseException:
        os.close(fd)
        raise


def prompt_record(prompt, prompt_file):
    require((prompt is None) != (prompt_file is None), 'Supply exactly one original prompt or prompt file')
    if prompt_file is not None:
        source, identity = local_file(prompt_file, MAX_PROMPT_BYTES)
        with open_snapshot(source, identity) as stream:
            raw = stream.read(MAX_PROMPT_BYTES + 1)
        require(len(raw) == identity[2] and audio_review.identity(source) == identity,
                'Prompt file changed during intake')
        record = {'source': 'file', 'original_filename': Path(prompt_file).name}
    else:
        require(type(prompt) is str, 'Provide the original prompt text')
        raw = prompt.encode('utf-8')
        record = {'source': 'explicit'}
    require(0 < len(raw) <= MAX_PROMPT_BYTES, 'Prompt is empty or exceeds the intake size limit')
    text = raw.decode('utf-8')
    require(bool(text.strip()) and '\x00' not in text, 'Prompt must be nonempty UTF-8 text')
    return dict(record, text=text, sha256=sha256(raw))


def source_record(surface, model, seed, provider_artifact_id, license, actual_credits):
    require(surface in SURFACES, 'Choose a supported authoring surface')
    record = {'surface': surface, 'provider': SURFACES[surface], 'metadata_basis': 'intake caller supplied; unverified'}
    for key, value in (('model', model), ('provider_artifact_id', provider_artifact_id), ('license', license)):
        if value is not None:
            require(type(value) is str and 0 < len(value) <= 2048 and value.isprintable() and bool(value.strip()),
                    f'Invalid supplied {key}')
            if key == 'provider_artifact_id':
                require('://' not in value and '?' not in value and '#' not in value,
                        'Provide an artifact identifier rather than a download URL')
            record[key] = value
    if seed is not None:
        require(type(seed) is int and -(2**64 - 1) <= seed <= 2**64 - 1, 'Invalid supplied seed')
        record['seed'] = seed
    if actual_credits is not None:
        raw = str(actual_credits)
        require(len(raw) <= 128 and bool(raw.strip()), 'Invalid supplied actual credits')
        try:
            number = Decimal(raw)
        except InvalidOperation:
            raise ValueError('Invalid supplied actual credits') from None
        require(number.is_finite() and 0 <= number <= 10**12 and abs(number.as_tuple().exponent) <= 64,
                'Invalid supplied actual credits')
        record['actual_credits'] = str(number)
    return record


def audio_input(path):
    codec = EXTENSIONS.get(Path(path).suffix.lower())
    require(codec is not None, 'Choose a local WAV, MP3, FLAC or Ogg file')
    source, identity = local_file(path, MAX_AUDIO_BYTES)
    return source, identity, codec


def validate_codec(path, expected):
    try:
        info = sf.info(path)
    except (RuntimeError, ValueError):
        raise ValueError('Undecodable local audio file') from None
    require(audio_review.FORMATS.get(info.format) == expected
            and (expected != 'mp3' or info.subtype == 'MPEG_LAYER_III'),
            'Local audio contents do not match the supplied file format')


def copy_audio(source, identity, destination):
    digest = hashlib.sha256()
    count = 0
    with open_snapshot(source, identity) as stream, destination.open('xb') as copy:
        while block := stream.read(BLOCK_BYTES):
            count += len(block)
            require(count <= MAX_AUDIO_BYTES, 'Audio input exceeded the intake size limit')
            digest.update(block)
            copy.write(block)
        copy.flush()
        os.fsync(copy.fileno())
    require(count == identity[2] and audio_review.identity(source) == identity, 'Audio input changed during intake')
    return digest.hexdigest()


def write_file(path, raw):
    with path.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(stage, output, filenames):
    # mkdir is exclusive, including when a second intake targets a previously
    # absent directory. Each hard-link exposes only a fully staged file; the
    # manifest is the final completion marker. Never replace an existing path.
    output.mkdir(mode=0o700)
    linked = []
    try:
        for filename in filenames:
            target = output / filename
            os.link(stage / filename, target)
            linked.append(target)
        sync_directory(output)
        sync_directory(output.parent)
    except BaseException:
        for target in reversed(linked):
            target.unlink(missing_ok=True)
        output.rmdir()
        raise


def intake(candidate, reference, output, *, catalogue_id, source_surface, prompt=None, prompt_file=None,
           model=None, seed=None, provider_artifact_id=None, license=None, actual_credits=None):
    require(catalogue_id in {bed['id'] for bed in atmosphere_catalogue.SOUNDS}, 'Choose an existing ambience catalogue ID')
    provenance = source_record(source_surface, model, seed, provider_artifact_id, license, actual_credits)
    original_prompt = prompt_record(prompt, prompt_file)
    candidate_path, candidate_before, candidate_codec = audio_input(candidate)
    reference_path, reference_before, reference_codec = audio_input(reference)
    output = Path(output)
    require(output.name not in ('', '.', '..'), 'Choose a fresh named output folder')
    output = output.parent.resolve(strict=True) / output.name
    require(not os.path.lexists(output), 'Choose a fresh output folder; destination already exists')
    require(not output.is_relative_to(atmosphere_catalogue.asset_directory().parent.resolve()),
            'Keep candidate intake outside the shipped asset collection')
    filename = 'candidate.' + candidate_codec
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='.ambience-intake-') as temporary:
        stage = Path(temporary)
        copied = copy_audio(candidate_path, candidate_before, stage / filename)
        # Measure a private reference snapshot too, so both decoder passes see
        # the same local bytes even if an external editor touches the source.
        reference_stage = stage / 'reference'
        reference_stage.mkdir()
        reference_copy = reference_stage / reference_path.name
        reference_digest = copy_audio(reference_path, reference_before, reference_copy)
        validate_codec(stage / filename, candidate_codec)
        validate_codec(reference_copy, reference_codec)
        report = audio_review.compare(reference_copy, [stage / filename])
        measured = report['candidates'][0]['artifact']
        require(measured['sha256'] == copied and audio_review.identity(candidate_path) == candidate_before,
                'Candidate changed during review')
        require(report['reference']['sha256'] == reference_digest and audio_review.identity(reference_path) == reference_before,
                'Reference changed during review')
        metrics_raw = format_json(report)
        manifest = {
            'schema': SCHEMA, 'created_at': datetime.now(timezone.utc).isoformat(),
            'catalogue_id': catalogue_id, 'source': provenance, 'prompt': original_prompt,
            'candidate': {'original_filename': Path(candidate).name, 'file': filename, 'bytes': candidate_before[2],
                          'sha256': copied, 'codec': candidate_codec},
            'reference': {'original_filename': Path(reference).name, 'bytes': reference_before[2],
                          'sha256': report['reference']['sha256']},
            'metrics': {'file': 'comparison.json', 'sha256': sha256(metrics_raw)},
            'listening_review': 'pending', 'publication': 'unpublished',
        }
        manifest['manifest_sha256'] = sha256(canonical(manifest))
        write_file(stage / 'comparison.json', metrics_raw)
        write_file(stage / 'manifest.json', format_json(manifest))
        publish(stage, output, (filename, 'comparison.json', 'manifest.json'))
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('--reference', required=True, type=Path)
    parser.add_argument('--catalogue-id', required=True, choices=[bed['id'] for bed in atmosphere_catalogue.SOUNDS])
    parser.add_argument('--source', '--source-surface', dest='source_surface', required=True, choices=SURFACES)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--prompt')
    inputs.add_argument('--prompt-file', type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--model')
    parser.add_argument('--seed', type=int)
    parser.add_argument('--provider-artifact-id')
    parser.add_argument('--license')
    parser.add_argument('--actual-credits')
    args = parser.parse_args(argv)
    try:
        result = intake(args.candidate, args.reference, args.out, catalogue_id=args.catalogue_id,
                        source_surface=args.source_surface, prompt=args.prompt, prompt_file=args.prompt_file,
                        model=args.model, seed=args.seed, provider_artifact_id=args.provider_artifact_id,
                        license=args.license, actual_credits=args.actual_credits)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(format_json(result).decode('utf-8'), end='')
    return 0
