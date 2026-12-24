"""Private facilitator intake and descriptive analysis. Never publish raw records."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import shutil

from commission import ARMS, SCHEMA, author, projects, require, reviews, verify_packets
from families import FAMILIES, PLATES

SESSION = 'lr-t07.session.v1'
SLOTS = [f'v{i+1}' for i in range(6)] + [f'e{i+1}' for i in range(3)]


def block(root):
    key = projects._check(root / 'key.json', SCHEMA)
    require(key['rehearsal'] is False, 'Rehearsal cannot admit human observations')
    return key


def timing(attempts):
    require(1 <= len(attempts) <= 3, 'Expected one to three attempts')
    elapsed = idle = changes = 0
    seen = set()
    for i, (capture, pause) in enumerate(attempts):
        require(capture['sha256'] not in seen, 'Duplicate review')
        seen.add(capture['sha256'])
        duration = reviews.human_elapsed_ms(capture)
        require(duration and type(pause) is int and 0 <= pause <= duration,
                'Real editor clock and valid observed idle time required')
        accepted = capture['outcome'] == 'accepted'
        require(not accepted or i == len(attempts)-1, 'Attempt after acceptance')
        elapsed += duration
        idle += pause
        changes += len(capture['edits'])
    return dict(accepted=accepted, elapsed_ms=elapsed, active_ms=elapsed-idle,
                idle_ms=idle, retries=len(attempts)-1, rejected_attempts=len(attempts)-int(accepted),
                edits=changes, to_accept_ms=elapsed if accepted else None,
                output=reviews._digest(capture['final']) if accepted else None)


def evaluate(root, key, slot, folder, responses):
    assigned = {k: t for k, t in key['tasks'].items() if t['slot'] == slot}
    require(set(responses) == set(assigned) and len(assigned) == 6, 'Provide all six assigned tasks')
    results = {}
    for token, task in assigned.items():
        value = responses[token]
        if value is None:
            continue
        plate, arms = task['plate'], task['arms']
        if slot.startswith('v'):
            require(value in ('A', 'B', 'C', 'tie', 'none'), 'Unknown vote')
            vote = arms['ABC'.index(value)] if value in ('A', 'B', 'C') else value
            results[token] = dict(plate=plate, vote=vote)
            continue
        arm, = arms
        run, baseline, scene, brief = projects._verified(root / plate, arm)
        require(run['sha256'] == key['cases'][plate]['runs'][arm]['run'], 'Run changed')
        require(isinstance(value, list) and 1 <= len(value) <= 3, 'List observed idle ms per attempt')
        attempts = []
        for n, pause in enumerate(value, 1):
            path = folder / f'{token}-{n}.json'
            capture = projects._human(path, scene, baseline, reviews.read(path)['outcome'])
            require(capture['method'] == token, 'Wrong task token')
            attempts.append((capture, pause))
        result = timing(attempts)
        if result['accepted']:
            require(projects._audit(attempts[-1][0]['final'], scene, brief)['passed'],
                    'Accepted output failed native audit')
        results[token] = dict(plate=plate, arm=arm, reviews=[c['sha256'] for c, _ in attempts], **result)
    return results


def collect(root, slot, source, consented, unblinded):
    key = block(root)
    require(slot in SLOTS and consented and unblinded in ('yes', 'no', 'unknown'),
            'Confirm consent and record debrief')
    require(not (root / 'responses' / (slot+'.withdrawn')).exists(), 'Withdrawn')
    replies = author.read_json(source / 'responses.json')
    with projects._create(root / 'responses' / slot) as stage:
        if slot.startswith('e'):
            for token, task in key['tasks'].items():
                if task['slot'] == slot and isinstance(replies.get(token), list):
                    require(len(replies[token]) <= 3, 'Too many attempts')
                    for n in range(1, len(replies[token])+1):
                        path = source / f'{token}-{n}.json'
                        require(path.is_file() and not path.is_symlink(), 'Missing native capture')
                        shutil.copyfile(path, stage / path.name)
        rows = evaluate(root, key, slot, stage, replies)
        projects._signed(stage / 'session.json', dict(schema=SESSION, slot=slot, block=key['sha256'],
                                                     unblinded=unblinded, responses=replies, rows=rows))


def total_known(items):
    return sum(items) if items and None not in items else None


def aggregate(rows, generation):
    accepted = sum(r['accepted'] for r in rows)
    costs = total_known([g['cost_eur_micros'] for g in generation])
    complete = len(rows) == len(generation)
    return dict(planned=len(generation), observed=len(rows), accepted=accepted,
                rejected=len(rows)-accepted, missing=len(generation)-len(rows),
                effort={k: sum(r[k] for r in rows) if rows else None
                        for k in ('elapsed_ms', 'active_ms', 'idle_ms', 'retries', 'rejected_attempts', 'edits')},
                to_accept_ms=[r['to_accept_ms'] for r in rows if r['accepted']],
                outputs=[r['output'] for r in rows if r['accepted']],
                generation={k: total_known([g[k] for g in generation]) for k in generation[0]},
                cost_per_accept_eur_micros=costs/accepted if complete and accepted and costs is not None else None)


def settle(root, plate, arm, amount):
    """Append a late invoice total once, without rewriting the assignment key."""
    key = block(root)
    require(plate in PLATES and arm in ARMS and type(amount) is int and amount >= 0,
            'Invalid settlement')
    run = key['cases'][plate]['runs'][arm]
    require(run['generation']['cost_eur_micros'] is None, 'Already billed')
    projects._signed(root / 'responses' / f'{plate}-{arm}.bill',
                     dict(schema='lr-t07.bill.v1', block=key['sha256'], plate=plate,
                          arm=arm, run=run['run'], amount=amount))


def generation_cost(root, key, plate, arm):
    run = key['cases'][plate]['runs'][arm]
    usage = run['generation'].copy()
    path = root / 'responses' / f'{plate}-{arm}.bill'
    if path.exists():
        bill = projects._check(path, 'lr-t07.bill.v1')
        require(usage['cost_eur_micros'] is None and bill['block'] == key['sha256']
                and bill['plate'] == plate and bill['arm'] == arm and bill['run'] == run['run']
                and type(bill['amount']) is int and bill['amount'] >= 0, 'Invalid invoice binding')
        usage['cost_eur_micros'] = bill['amount']
    return usage


def report(root):
    key = block(root)
    rows, withdrawn, pending, debrief = [], [], [], Counter()
    for slot in SLOTS:
        folder = root / 'responses' / slot
        if folder.with_suffix('.withdrawn').exists():
            withdrawn.append(slot)
        elif not folder.exists():
            pending.append(slot)
        else:
            record = projects._check(folder / 'session.json', SESSION)
            require(record['slot'] == slot and record['block'] == key['sha256'], 'Wrong session')
            verified = evaluate(root, key, slot, folder, record['responses'])
            require(verified == record['rows'], 'Changed evidence')
            rows.extend(verified.values())
            debrief[record['unblinded']] += 1

    def group(plates):
        votes = Counter(r['vote'] for r in rows if r['plate'] in plates and 'vote' in r)
        edits = {}
        for arm in ARMS:
            samples = [r for r in rows if r['plate'] in plates and r.get('arm') == arm]
            generation = [generation_cost(root, key, p, arm) for p in plates]
            edits[arm] = aggregate(samples, generation)
        return dict(preview=dict(votes=votes, missing=6*len(plates)-sum(votes.values())), editing=edits)

    return dict(block=key['sha256'], withdrawn=withdrawn, pending=pending, suspected_unblinding=debrief,
                complete=len(rows) == 54, painting={p: group([p]) for p in PLATES},
                family={f: group([p for p in PLATES if p.startswith(f+'-')]) for f in FAMILIES},
                overall=group(PLATES))


if __name__ == '__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('block', type=Path)
    sub = parser.add_subparsers(dest='action', required=True)
    sub.add_parser('template').add_argument('slot', choices=SLOTS)
    intake = sub.add_parser('collect')
    intake.add_argument('slot', choices=SLOTS)
    intake.add_argument('source', type=Path)
    intake.add_argument('--consented', action='store_true', required=True)
    intake.add_argument('--unblinded', choices=['yes', 'no', 'unknown'], required=True)
    sub.add_parser('withdraw').add_argument('slot', choices=SLOTS)
    invoice = sub.add_parser('settle')
    invoice.add_argument('plate', choices=PLATES)
    invoice.add_argument('arm', choices=ARMS)
    invoice.add_argument('micro_euros', type=int)
    sub.add_parser('report')
    args = parser.parse_args()
    if args.action == 'settle':
        settle(args.block, args.plate, args.arm, args.micro_euros)
    elif args.action == 'template':
        key = verify_packets(args.block)
        print(json.dumps({k: None for k, t in key['tasks'].items() if t['slot'] == args.slot}, indent=2))
    elif args.action == 'collect':
        collect(args.block, args.slot, args.source, args.consented, args.unblinded)
    elif args.action == 'withdraw':
        block(args.block)
        author.write_json(args.block / 'responses' / (args.slot+'.withdrawn'), True)
    else:
        print(json.dumps(report(args.block), indent=2))
