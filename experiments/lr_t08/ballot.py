"""LR-T08 bounded material ballots. Offline unless --live is explicitly selected."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile
import urllib.request


MODEL = 'jev-latest'
# bayleafwalker/agentops @ 1423df7e6e10b765c886c678f4db526523736b8a, scripts/jev_client.py
CLIENT_SHA256 = '465ffc2bc660d26b7bf40438c9a3bb7c980d346b4e324cb3322db27e75e570f1'
LABELS = 'ABCD'
KINDS = ('rain', 'flow', 'embers', 'bubbles', 'chase-left', 'chase-right')
UNIT = {'consistency', 'continuity', 'smoothness', 'coverage'}
LIMIT = 256


def _questions():
    return {'selection': {
        'type': 'choice',
        'instructions': (
            'Choose the best looping palette animation for the requested material. '
            'Match target cycles. Judge peak_rgb and contrast in light of target color and '
            'opacity. Peaks blend with the background, especially on chase lights. '
            'Prefer forward, consistency, continuity, smoothness and coverage near 1. '
            'Avoid large frame jumps relative to contrast. Pass if every option is unusable.'),
        'criteria': {**{k: f'Option {k} best fits the brief.' for k in LABELS},
                     'pass': 'No usable option.'},
    }}


def _check(ok, message):
    if not ok:
        raise ValueError(message)


def _fields(obj, names):
    _check(isinstance(obj, dict) and set(obj) == set(names), f'expected fields {sorted(names)}')


def _number(x, lo=0, hi=1, integer=False):
    _check(type(x) in ((int,) if integer else (int, float)) and lo <= x <= hi,
           f'expected numeric value in [{lo}, {hi}]')


def _rgb(value):
    _check(isinstance(value, list) and len(value) == 3, 'expected RGB triplet')
    for channel in value:
        _number(channel, 0, 255, integer=True)


def packet(cards):
    """Allow only anonymous IDs, material kinds, target parameters and measured features."""
    _check(isinstance(cards, list) and 1 <= len(cards) <= LIMIT, 'invalid card count')
    ids = set()
    for card in cards:
        _fields(card, {'id', 'kind', 'target', 'options'})
        q = card['id']
        _check(isinstance(q, str) and re.fullmatch(r'q[0-9]{3,5}', q) and q not in ids,
               'invalid or duplicate card ID')
        ids.add(q)
        _check(card['kind'] in KINDS, 'invalid material kind')
        target = card['target']
        _fields(target, {'cycles', 'color', 'opacity'})
        _number(target['cycles'], 0, 65535, integer=True)
        _rgb(target['color'])
        _number(target['opacity'])
        _fields(card['options'], LABELS)
        for metrics in card['options'].values():
            _fields(metrics, UNIT | {'cycles', 'peak_rgb', 'contrast', 'forward', 'jump'})
            _number(metrics['cycles'], 0, 65535, integer=True)
            _rgb(metrics['peak_rgb'])
            _number(metrics['forward'], -1, 1)
            for name in ('contrast', 'jump'):
                _number(metrics[name], 0, 255)
            for name in UNIT:
                _number(metrics[name])
    return dict(schema='lr-t08.packet.v1', questions=_questions(), cards=cards)


def digest(p):
    _check(isinstance(p, dict) and packet(p.get('cards')) == p, 'packet or question changed')
    data = json.dumps(p, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


def _header(p, mode):
    _check(mode in ('live', 'blind'), 'fake or unknown ballot mode')
    return dict(schema='lr-t08.responses.v1', packet_sha256=digest(p), mode=mode,
                model=MODEL if mode == 'live' else 'blinded-llm')


def _validate_answer(answer, mode):
    _fields(answer, {'choice', 'provider_model'} if mode == 'live' else {'choice'})
    _check(answer['choice'] in (*LABELS, 'pass'), 'invalid choice')
    if mode == 'live':
        name = answer['provider_model']
        _check(isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9._:/-]{1,128}', name),
               'invalid provider model')


def _read_answers(p, responses, partial=False):
    _check(isinstance(responses, dict), 'expected ballot object')
    header = _header(p, responses.get('mode'))
    _fields(responses, {*header, 'answers'})
    _check(all(responses[k] == v for k, v in header.items()), 'wrong packet or model')
    answers = responses['answers']
    keys = {c['id'] for c in p['cards']}
    _check(isinstance(answers, dict) and answers.keys() <= keys and
           (partial or answers.keys() == keys), 'unknown or missing card IDs')
    for row in answers.values():
        _validate_answer(row, header['mode'])
    return {q: row['choice'] for q, row in answers.items()}


def decisions(packet, responses):
    """Only score complete ballots for the exact packet, including explicit abstentions."""
    return _read_answers(packet, responses)


def blind(packet, choices):
    _check(isinstance(choices, dict), 'expected ID to choice mapping')
    result = dict(_header(packet, 'blind'), answers={k: dict(choice=v) for k, v in choices.items()})
    decisions(packet, result)
    return result


def _client(path):
    _check(path.is_absolute() and path.name == 'jev_client.py' and
           hashlib.sha256(path.read_bytes()).hexdigest() == CLIENT_SHA256,
           'expected the pinned AgentOps scripts/jev_client.py at an absolute path')
    spec = importlib.util.spec_from_file_location('agentops_jev', path)
    client = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(client)
    client.MAX_ATTEMPTS = 1
    return client


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _ask(client, card, questions):
    reply = client.system_one(card, questions, model=MODEL,
                              opener=urllib.request.build_opener(_NoRedirect).open)
    _check(isinstance(reply, dict) and reply.get('mode') == 'live',
           'refusing fake or missing Jev response')
    _fields(reply.get('answers'), {'selection'})
    item = reply['answers']['selection']
    _check(isinstance(item, dict) and item.get('type') == 'choice', 'expected a Choice answer')
    row = dict(choice=item.get('choice'), provider_model=reply.get('model'))
    _validate_answer(row, 'live')
    return row


def _load(path):
    def unique(pairs):
        obj = dict(pairs)
        _check(len(obj) == len(pairs), 'duplicate JSON key')
        return obj
    return json.loads(path.read_text(encoding='utf-8'), object_pairs_hook=unique)


def _save(path, responses):
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        staged = Path(temp) / 'response.json'
        with staged.open('w', encoding='utf-8') as out:
            json.dump(responses, out, sort_keys=True, indent=2)
            out.write('\n')
            out.flush()
            os.fsync(out.fileno())
        os.replace(staged, path)


def _run(p, args):
    path = args.out
    _check(not path.is_symlink() and path.exists() == args.resume,
           'use a fresh output or --resume with an existing live response file')
    result = _load(path) if args.resume else dict(_header(p, 'live'), answers={})
    _check(isinstance(result, dict) and result.get('mode') == 'live', 'only live ballots can resume')
    done = _read_answers(p, result, partial=True)
    pending = [card for card in p['cards'] if card['id'] not in done]
    if pending:
        client = _client(args.client)
        for card in pending[:args.max_calls]:
            result['answers'][card['id']] = _ask(client, card, p['questions'])
            _save(path, result)
    print(f"{len(result['answers'])}/{len(p['cards'])} live answers")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('packet', type=Path)
    parser.add_argument('--live', action='store_true', help='send cards to TypeSafe System One')
    parser.add_argument('--client', type=Path)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--max-calls', type=int, help='maximum API calls in this invocation')
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args(argv)
    p = _load(args.packet)
    sha = digest(p)
    if not args.live:
        _check(not (args.client or args.out or args.resume or args.max_calls is not None),
               'live arguments require --live')
        print(f"Offline validation passed for {len(p['cards'])} cards, SHA-256 {sha}")
        return
    _check(args.client and args.out and args.max_calls and 1 <= args.max_calls <= LIMIT,
           f'--live requires --client, --out and --max-calls between 1 and {LIMIT}')
    # Prevent simultaneous workstation runs from buying the same answers twice.
    import fcntl
    with args.packet.open('rb') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _run(p, args)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, OSError) as exc:
        raise SystemExit(str(exc)) from None
