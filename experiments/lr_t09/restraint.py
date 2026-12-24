def judge(events):
    # Independent decoder. No model, source seed or training labels.
    time = level = longest = 0
    if not events:
        raise ValueError('missing end')
    for wait, kind, entity, target in events[:-1]:
        if type(wait) is not int or wait < 3 or entity != 'sky':
            raise ValueError('bad wait or reference')
        if type(target) is not int or not 0 <= target <= 2 or (kind, target-level) not in (
                ('RISE', 1), ('FALL', -1)):
            raise ValueError('bad mark')
        level = target
        time += wait
        longest = max(longest, wait)
    tail, end = events[-1]
    if type(tail) is not int or tail < 0 or end != 'END' or time+tail != 60:
        raise ValueError('bad censoring boundary')
    return dict(incidents=len(events)-1, quiet=max(longest, tail),
                passed=len(events) <= 9 and max(longest, tail) >= 10)
