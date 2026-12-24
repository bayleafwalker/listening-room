"""Fit, score and freeze. Replay is a separate interpreter."""
import json
from pathlib import Path
import subprocess
import sys

from predict import METHODS, calibrate, encode, generate, recordings, score
from restraint import judge
from replay import PACKS, revision


def compare():
    results, frozen = {}, {}
    for method in METHODS:
        model, grid = calibrate(method)
        held = {f: list(recordings(f)) for f in range(40, 56)}
        hours = [encode(generate(model, seed)) for seed in range(64)]
        verdicts = [judge(h) for h in hours]
        accepted = [i for i, v in enumerate(verdicts) if v['passed']]
        results[method] = dict(
            calibration=grid, strength=model[2],
            families={f: score(model, streams) for f, streams in held.items()},
            pooled=score(model, [s for streams in held.values() for s in streams]),
            silence=score(model, [[0]*60]), passed=len(accepted),
            first=accepted[0] if accepted else None, verdicts=verdicts, proposals=hours)
        if accepted:
            for name in PACKS:
                frozen[f'{method}-{name}'] = revision(name, hours[accepted[0]])
    token = results['tokens']['pooled']
    better = all(token['gap'] < results[m]['pooled']['gap'] and
                 token['brier'] <= results[m]['pooled']['brier'] for m in METHODS[:2])
    return dict(methods=results, clears_prediction_gate=better), frozen


def run(root):
    root.mkdir(parents=True, exist_ok=True)
    results, frozen = compare()
    for name, data in [('scores', results), ('events', frozen)]:
        (root/f'{name}.json').write_text(json.dumps(data, sort_keys=True, indent=1)+'\n')
    proof = subprocess.check_output([sys.executable, str(Path(__file__).with_name('replay.py')),
                                     str(root/'events.json')])
    (root/'replay.json').write_bytes(proof)


if __name__ == '__main__':
    run(Path(sys.argv[1]))
