"""Reproducible, plate-disjoint proof samples and an editable program index."""
from contextlib import ExitStack
from pathlib import Path
import re
import tempfile

import pixel_catalogue
import pixel_corrections as reviews
import pixel_scene

SCHEMA = 'listening-room.pixel-corpus/v1'
PARTITIONS = ('train-accepted', 'train-rejected', 'holdout-accepted', 'holdout-rejected')
ABSOLUTE = re.compile(r"""(?:^|[\s"'=])(?:/|[A-Za-z]:[\\/]|\\\\)\S""")


def _check_text(value):
    # An authored string can itself contain a workstation path. Refuse that
    # program instead of silently rewriting its exact replayable contents.
    if isinstance(value, dict):
        for key, child in value.items():
            _check_text(key)
            _check_text(child)
    elif isinstance(value, list):
        for child in value:
            _check_text(child)
    elif isinstance(value, str) and ABSOLUTE.search(value):
        raise ValueError('remove absolute paths from the proposal, edits and method before export')


def _write(path, data):
    path.write_bytes(reviews._encode(data) + b'\n')
    path.chmod(0o600)


def export(output, pairs, holdout=()):
    """Verify every pair, including duplicates. A bad input publishes nothing."""
    output = Path(output)
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise ValueError('choose a fresh corpus directory under an existing folder')
    if not pairs:
        raise ValueError('the corpus needs at least one pair')
    packs = [Path(p) for p, _ in pairs] + list(map(Path, holdout))
    if any(output.resolve().is_relative_to(p.resolve()) for p in packs + [pixel_catalogue.ROOT]):
        raise ValueError('choose a corpus directory outside the scene packs')
    # Reviews bind to the exact registered art, but variants still share
    # one source painting for training/holdout isolation.
    reserved = {reviews._plate(pixel_scene.load(p), include_artwork=False) for p in holdout}
    seen = set()
    entries, samples = {}, {}
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / 'corpus'
        programs = stage / 'records'
        stage.mkdir(mode=0o700)
        programs.mkdir(mode=0o700)
        for pack, path in pairs:
            scene = pixel_scene.load(pack)
            record = reviews.verify(path, scene)
            key, plate = record['sha256'], record['plate_sha256']
            if key in entries:
                continue
            family = reviews._plate(scene, include_artwork=False)
            seen.add(family)
            split = 'holdout' if family in reserved else 'train'
            program = {k: record[k] for k in ('proposal', 'edits', 'final')}
            _check_text(record['method'])
            _check_text(program)
            _write(programs / (key + '.json'), program)
            entries[key] = dict(plate_sha256=plate, split=split, outcome=record['outcome'],
                                origin=record['origin'], method=record['method'], fixture=reviews.is_fixture(record),
                                human_elapsed_ms=reviews.human_elapsed_ms(record),
                                program_sha256=reviews._digest(program), samples=len(record['proofs']))
            samples[key] = record['proofs']
        if reserved - seen:
            raise ValueError('every holdout plate needs at least one verified review')
        counts = dict.fromkeys(PARTITIONS, 0)
        with ExitStack() as stack:
            outputs = {name: stack.enter_context((stage / (name + '.jsonl')).open('xb')) for name in counts}
            for stream in outputs.values():
                Path(stream.name).chmod(0o600)
            for key in sorted(entries):
                entry = entries[key]
                name = entry['split'] + '-' + entry['outcome']
                for i, proof in enumerate(samples[key]):
                    row = dict(record_sha256=key, plate_sha256=entry['plate_sha256'], sample_index=i, **proof)
                    outputs[name].write(reviews._encode(row) + b'\n')
                    counts[name] += 1
        manifest = dict(schema=SCHEMA, samples=counts, records=dict(sorted(entries.items())))
        _write(stage / 'manifest.json', manifest)
        if output.exists() or output.is_symlink():
            raise ValueError('corpus destination already exists')
        stage.rename(output)
    return manifest
