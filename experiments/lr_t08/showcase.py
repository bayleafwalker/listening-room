"""Reopen three disagreements as editable alternatives and a method-blind browser review."""
import argparse
from hashlib import sha256
from pathlib import Path

import ballot
import compare
import study
import viewer


def export(run, output, questions, response):
    ledger = ballot._load(run / 'cases.json')
    votes = ballot._load(response)
    if votes['mode'] != 'blind':
        raise ValueError('This viewer expects the blinded Jev-style arm')
    results = compare.decisions(ballot._load(run / 'packet.json'), ledger, votes)
    rows = {r['id']: r for r in results}
    specs = study.cases()
    demo = run / 'demo'
    demo.mkdir()
    items = []
    for q in questions:
        row = rows[q]
        name = row['scene']
        brief, _, world, options, meta = study.materialize(run / 'projects', specs[q])
        if any(row[k] != v for k, v in meta.items()):
            raise ValueError('Changed slate')
        track = brief['tracks'][specs[q][1]]
        incoming = row['incoming']
        order = [incoming, *(k for k in ballot.LABELS if k != incoming)]
        labels = dict(zip(order, ballot.LABELS), **{'pass':'pass'})
        picks = {k:labels[v] for k, v in row['gated'].items() if k != 'Incumbent'}
        items.append(dict(id=name, title=study.NAMES[name], case=q, box=track['box'],
                          track=f"{track['id']} · {track['cycles']} cycles per 4 s",
                          intent=brief['intent'], truth=labels[row['truth']], picks=picks))
        folder = demo / name
        folder.mkdir()
        study.authoring.save_brief(folder / 'brief.json', brief)
        for k in order:
            parent = folder / labels[k]
            parent.mkdir()
            scene = study.author_projects._save(parent / 'painting', run / 'projects' / name / 'painting',
                                                 dict(source=options[k], world=world))
            obs = study.observe(scene, track)
            digest = sha256(obs['xy'].astype('<i4').tobytes()+obs['rgb'].tobytes()).hexdigest()
            if digest != row['render_sha256'][k]:
                raise ValueError(f'{q} {k} changed on disk')
    study.authoring.write_json(demo / 'demo.json', items)
    return viewer.export(demo, output)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('run', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('responses', type=Path)
    p.add_argument('questions', nargs='+')
    args = p.parse_args()
    export(args.run, args.output, args.questions, args.responses)
