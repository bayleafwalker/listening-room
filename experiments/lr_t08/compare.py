"""Re-score complete blind or live ballots against the same immutable ledger."""
import argparse
import json
from pathlib import Path

import ballot


def resolve(row, pick):
    return pick if pick != 'pass' and row['gate'][pick]['passed'] else 'pass'


def incumbent(row):
    for k in (row['incoming'], *ballot.LABELS):
        if row['gate'][k]['passed']:
            return k
    return 'pass'


def decisions(packet, ledger, answers):
    if ledger['packet_sha256'] != ballot.digest(packet):
        raise ValueError('Mismatched evidence and packet')
    choices = ballot.decisions(packet, answers)
    if choices.keys() != ledger['cases'].keys():
        raise ValueError('Mismatched slates')
    label = 'Jev-style' if answers['mode'] == 'blind' else 'Jev-live'
    for q, row in ledger['cases'].items():
        raw = dict(row['picks'], Incumbent=incumbent(row), **{label:choices[q]})
        gated = {name: resolve(row, k) for name, k in raw.items()}
        yield dict(id=q, raw=raw, gated=gated, **row)


def summarize(rows, stage):
    result = {}
    for method in rows[0][stage]:
        correct = repair = clean = absent = referrals = wrong = edits = vetoes = protected = 0
        for row in rows:
            truth, k = row['truth'], row[stage][method]
            exact = k == truth
            correct += exact
            repair += exact and row['condition'] not in ('clean', 'absent')
            clean += exact and row['condition'] == 'clean'
            absent += exact and row['condition'] == 'absent'
            referrals += k == 'pass'
            wrong += not exact and k != 'pass'
            edits += (row['condition'] == 'clean' and k not in ('pass', truth))
            vetoes += k != row['raw'][method]
            if k != 'pass':
                protected += row['gate'][k]['protected']
        result[method] = dict(exact=correct, repaired=repair, clean_kept=clean,
                              clean_damaged=edits, absent_referred=absent, referrals=referrals,
                              wrong_choices=wrong, vetoes=vetoes, protected_writes=protected)
    return result


def compare(packet, ledger, answers):
    rows = list(decisions(packet, ledger, answers))
    def splits(field):
        return {key: {k: v['exact'] for k, v in
                      summarize([r for r in rows if r[field] == key], 'gated').items()}
                for key in sorted({r[field] for r in rows})}
    paired = {}
    for method in rows[0]['gated']:
        if method == 'Vision':
            continue
        def win(a, b):
            return [r['id'] for r in rows if r['gated'][a] == r['truth'] != r['gated'][b]]
        paired[method] = dict(vision_only=win('Vision', method), other_only=win(method, 'Vision'))
    return dict(packet_sha256=ballot.digest(packet), mode=answers['mode'], count=len(rows),
                raw=summarize(rows, 'raw'), gated=summarize(rows, 'gated'),
                by_scene=splits('scene'), by_condition=splits('condition'), paired=paired)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder', type=Path)
    p.add_argument('responses', type=Path)
    args = p.parse_args()
    print(json.dumps(compare(ballot._load(args.folder / 'packet.json'),
                             ballot._load(args.folder / 'cases.json'),
                             ballot._load(args.responses)), indent=2))
