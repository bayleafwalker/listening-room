"""Offline discrete competing hazards. Tokens are HOLD, RISE and FALL."""
from collections import defaultdict
from math import log
from random import Random

METHODS = ('timer', 'dwell', 'tokens')
INITIAL = (0, 0, 0, 0)  # level, elapsed silent minutes, last delta, preceding gap


def legal(state):
    level, age, _, _ = state
    return [0] + [d for d in (1, -1) if age >= 2 and 0 <= level+d <= 2]


def advance(state, delta):
    level, age, direction, gap = state
    if type(delta) is not int or delta not in legal(state):
        raise ValueError('illegal transition')
    if delta:
        return level+delta, 0, delta, age+1
    return level, age+1, direction, gap


def recordings(family):
    base = Random(family).uniform(.06, .17)
    for take in range(16):
        rng = Random(10000+family*16+take)
        state = INITIAL
        stream = []
        for _ in range(rng.randint(20, 60)):
            level, age, direction, gap = state
            rate = base * (1.7 if gap and gap <= 8 else .8)
            delta = 0
            if take and age >= 2 and rng.random() < rate:
                if level == 1:
                    delta = direction if rng.random() < .83 else -direction
                else:
                    delta = 1-level
            state = advance(state, delta)
            stream.append(delta)
        yield stream


def context(method, state):
    level, age, direction, gap = state
    basic = (level, min(age, 15))
    return basic if method == 'dwell' else basic+(direction, 0 < gap <= 8)


def fit(method):
    counts = defaultdict(lambda: {0: 0, 1: 0, -1: 0})
    for family in range(32):
        for stream in recordings(family):
            state = INITIAL
            for delta in stream:
                counts[context(method, state)][delta] += 1
                state = advance(state, delta)
    return dict(counts)


def forecast(model, state):
    method, counts, strength = model
    choices = legal(state)
    if len(choices) == 1:
        return {0: 1.}
    if method == 'timer':
        level, age, direction, _ = state
        target = (direction if level == 1 else 1-level) if age == 9 else 0
        return {d: 1-strength if d == target else strength/(len(choices)-1) for d in choices}
    row = counts.get(context(method, state), {})
    total = sum(row.values())+strength
    return {d: (row.get(d, 0)+strength*(.9 if d == 0 else .1/(len(choices)-1)))/total
            for d in choices}


def score(model, streams):
    gap = joint = brier = 0.
    bins = [[0, 0., 0] for _ in range(10)]
    n = 0
    for stream in streams:
        state = INITIAL
        for delta in stream:
            probs = forecast(model, state)
            p = 1-probs[0]
            event = int(delta != 0)
            gap -= log(p if event else probs[0])
            joint -= log(probs[delta])
            brier += (p-event)**2
            bucket = bins[min(int(p*10), 9)]
            bucket[0] += 1
            bucket[1] += p
            bucket[2] += event
            state = advance(state, delta)
            n += 1
    return dict(minutes=n, events=sum(b[2] for b in bins), gap=gap/n, joint=joint/n,
                brier=brier/n, ece=sum(abs(p-y) for _, p, y in bins)/n)


def calibrate(method):
    counts = {} if method == 'timer' else fit(method)
    dev = [s for f in range(32, 40) for s in recordings(f)]
    grid = (.02, .1, .2) if method == 'timer' else (1, 10, 50)
    losses = {k: score((method, counts, k), dev)['joint'] for k in grid}
    return (method, counts, min(losses, key=losses.get)), losses


def generate(model, seed, prefix=(), horizon=60):
    if not 0 <= len(prefix) <= horizon <= 60:
        raise ValueError('invalid horizon')
    rng = Random(seed)
    state = INITIAL
    stream = list(prefix)
    for minute in range(horizon):
        draw = rng.random()
        if minute >= len(prefix):
            probs = forecast(model, state)
            if model[0] == 'timer':
                delta = max(probs, key=probs.get)
            else:
                for delta, weight in probs.items():
                    draw -= weight
                    if draw <= 0:
                        break
            stream.append(delta)
        state = advance(state, stream[minute])
    return stream


def encode(stream):
    state = INITIAL
    events = []
    for delta in stream:
        state = advance(state, delta)
        if delta:
            level, _, _, gap = state
            events.append([gap, 'RISE' if delta > 0 else 'FALL', 'sky', level])
    return events + [[state[1], 'END']]
