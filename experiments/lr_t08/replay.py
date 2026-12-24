"""Reproduce the two independent LR-T08 scores and join their decisions offline."""
import hashlib
import json
from pathlib import Path

import ballot
import compare

ROOT = Path(__file__).resolve().parent / 'results'
RUN = ROOT / 'jev-live/v1'


def verify(path, expected):
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f'Changed evidence: {path.name}')


def rows(packet, ledger, live, blind):
    if live['mode'] != 'live' or blind['mode'] != 'blind':
        raise ValueError('Expected separate live and blind ballots')
    controls = {r['id']: r for r in compare.decisions(packet, ledger, blind)}
    for row in compare.decisions(packet, ledger, live):
        control = controls.pop(row['id'])
        for stage in ('raw', 'gated'):
            pick = control[stage].pop('Jev-style')
            if control[stage] != {k: v for k, v in row[stage].items() if k != 'Jev-live'}:
                raise ValueError('Control mismatch')
            row[stage]['Jev-style'] = pick
        if any(row[k] != control[k] for k in ('truth', 'gate')):
            raise ValueError('Audit mismatch')
        yield row


def paired(data, stage, other):
    wins, losses, different = [], [], []
    for row in data:
        a, b = row[stage]['Jev-live'], row[stage][other]
        if a != b:
            different.append(row['id'])
            if a == row['truth']:
                wins.append(row['id'])
            if b == row['truth']:
                losses.append(row['id'])
    return dict(wins=wins, losses=losses, ties=len(data)-len(wins)-len(losses),
                disagreements=different)


def reproduce():
    manifest = ballot._load(RUN / 'manifest.json')
    for name, digest in manifest['sha256'].items():
        verify(ROOT / name, digest)
    packet, ledger, blind = (ballot._load(ROOT / name) for name in
                             ('packet.json', 'cases.json', 'blind.json'))
    for name, digest in ledger['frozen'].items():
        verify(ROOT.parent / name, digest)
    live = ballot._load(RUN / 'live.json')
    data = list(rows(packet, ledger, live, blind))
    if len(data) != 60 or {a['provider_model'] for a in live['answers'].values()} != {manifest['reported']}:
        raise ValueError('Unexpected sample or provider')
    for answers, path in [(blind, ROOT / 'summary.json'), (live, RUN / 'summary-live.json')]:
        if json.dumps(compare.compare(packet, ledger, answers), indent=2) + '\n' != path.read_text():
            raise ValueError('Score changed')
    return {stage: {arm: paired(data, stage, arm) for arm in ('Vision', 'Jev-style')}
            for stage in ('raw', 'gated')}


if __name__ == '__main__':
    print(json.dumps(reproduce(), indent=2))
