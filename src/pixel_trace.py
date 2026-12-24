"""Explain one sample by observing the real compositing pass on a worker.

Only matching masks are listed. A matching mask, an active operation and a
visible colour change are three different facts. Keep the order and the
unrounded scalar dependencies even when two RGB triples happen to match.
"""


class _Trace:
    def __init__(self, engine, x, y, snow):
        self.engine, self.world = engine, engine.world
        self.x, self.y, self.snow = x, y, snow
        self.address = y * engine.width + x
        index = int(engine.indices[y, x])
        self.previous = engine.palette[index].tolist()
        self.report = dict(x=x, y=y, palette_index=index, plate=self.previous,
                           episode_ms=None, branch=None, axes={}, marker=None,
                           steps=[], signals={}, events={})

    def begin(self, tick, state):
        self.state = state
        self.report['frame'] = tick
        if state is None:
            return
        self.timeline = self.world.spec['timeline']
        self.events = {e['id']: e for e in self.timeline['events']}
        self.report.update(episode_ms=state.elapsed_ms, branch=state.branch, axes=dict(state.axes))
        for ms, title in self.world.markers.items():
            if ms <= state.elapsed_ms:
                self.report['marker'] = dict(at_ms=ms, title=title)

    def event(self, name):
        event = self.events[name]
        age = self.state.ages.get(name)
        branches = event.get('branches', self.timeline['branches'])
        status = 'excluded' if self.state.branch not in branches else 'scheduled' if age is None else 'active'
        self.report['events'][name] = dict(at_ms=event['at_ms'], branches=list(branches),
                                          status=status, age_ms=age)

    def signal(self, name):
        # A shared ancestor appears just once, even in a deeply branching DAG.
        nodes = self.report['signals']
        if name in nodes:
            return
        spec = self.timeline['signals'].get(name, {'op': 'axis'})
        op = spec['op']
        data = nodes[name] = dict(op=op, value=self.state.values[name], inputs=[])
        if op == 'curve':
            data['event'] = spec['event']
            self.event(spec['event'])
            age = self.state.ages.get(spec['event'])
            data['idle'] = age is None or age < spec['keys'][0][0]
        elif op == 'mix':
            data.update(inputs=[spec['a'], spec['b']], weight=spec['weight'])
        elif op == 'product':
            data['inputs'] = list(spec['inputs'])
        elif op == 'invert':
            data['inputs'] = [spec['input']]
        for source in data['inputs']:
            self.signal(source)

    def record(self, rgb, **step):
        step.update(before=self.previous, after=rgb, changed=self.previous != rgb)
        self.report['steps'].append(step)
        self.previous = rgb

    def layer(self, layer, out, muted, flakes):
        op = layer['kind']
        if not self.engine.mask(layer)[self.y, self.x]:
            return
        details = {}
        if 'signal' in layer:
            name = layer['signal']
            details.update(loop_signal=name, value=float(self.engine.signals[name][self.report['frame']]))
        status = 'hidden' if muted else 'active'
        if op == 'snow':
            if self.world and self.world.snow_gain:
                details['signal'] = self.world.snow_gain
                self.signal(self.world.snow_gain)
            if not muted:
                if not self.snow or flakes is None:
                    status = 'disabled'
                elif self.address not in flakes:
                    status = 'no-flake'
        word = int(out[self.address])
        self.record([word & 255, (word >> 8) & 255, (word >> 16) & 255],
                    kind='layer', key=layer['id'], op=op, status=status, **details)

    def effect(self, index, pixels, front):
        effect = self.world.spec['effects'][index]
        region = effect['region']
        if self.address not in self.world._masks[region]:
            return
        signal, op = effect['signal'], effect['op']
        self.signal(signal)
        status, details = 'active', {}
        if op == 'wave':
            name = details['event'] = effect['event']
            self.event(name)
            if name not in self.state.ages:
                status = self.report['events'][name]['status']
            elif front is None or self.address not in front:
                status = 'outside-front'
        elif op == 'patch':
            dx, dy = effect['offset']
            details['source'] = [self.x + dx, self.y + dy]
        elif op == 'add' and self.state.values[signal] == effect['neutral']:
            status = 'neutral'
        self.record(pixels[self.address, :3].tolist(), kind='effect', key=index, op=op,
                    signal=signal, region=region, status=status, **details)


def render(engine, x, y, elapsed_ms, *, branch=None, daylight=None, season=None, weather=None,
           hidden=(), snow=True):
    """Return the preview pixels and their explanation from the very same render."""
    if type(x) is not int or type(y) is not int or not (0 <= x < engine.width and 0 <= y < engine.height):
        raise ValueError('Choose an integer pixel inside the painting.')
    trace = _Trace(engine, x, y, snow)
    frame = engine.rgba_at(elapsed_ms, branch=branch, daylight=daylight, season=season, weather=weather,
                           hidden=hidden, snow=snow, trace=trace)
    start = trace.address * 4
    trace.report.update(elapsed_ms=elapsed_ms, rgb=list(frame[start:start+3]))
    return frame, trace.report


def explain(engine, x, y, elapsed_ms, **options):
    """Return a standalone JSON-safe trace, including hidden and inactive contributors."""
    return render(engine, x, y, elapsed_ms, **options)[1]
