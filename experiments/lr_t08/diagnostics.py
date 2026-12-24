"""Post-hoc sensitivity checks on the frozen scores. No replacement model is fitted."""
from collections import Counter
import json

import ballot
import critic
import graph
from signal_features import HERE


def diagnostic(ledger, threshold):
    cases = list(ledger['cases'].values())
    total = Counter(f for r in cases for f in r['faults'].values())
    results = {}
    for method, cut in [('Rules', .78), ('Vision', threshold), ('Graph', graph.THRESHOLD)]:
        offered, allowed, selected = Counter(), Counter(), Counter()
        near = withdrawn = 0
        for row in cases:
            scores = {k: v[method] for k, v in row['scores'].items()}
            top, second = sorted(scores.values())[-2:]
            near += abs(top-second) < 1e-5
            if row['truth'] != 'pass':
                withdrawn += all(x < cut for k, x in scores.items() if k != row['truth'])
            for k, score in scores.items():
                if score >= cut:
                    fault = row['faults'][k]
                    offered[fault] += 1
                    if row['gate'][k]['passed']:
                        allowed[fault] += 1
            selected[row['faults'].get(row['picks'][method], 'pass')] += 1
        results[method] = dict(above_threshold=offered, also_passed_audit=allowed,
                               chosen_raw=selected, near_ties=near, referred_if_reference_removed=withdrawn)
    return dict(candidates=total, reference_present=total['clean'], methods=results)


if __name__ == '__main__':
    data = ballot._load(HERE / 'results/cases.json')
    print(json.dumps(diagnostic(data, ballot._load(critic.MODEL)['threshold']), indent=2))
