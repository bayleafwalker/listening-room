"""Compile a finite event history to a pure, random-access state query.

A clock reading selects one instant on a branch. No wall clock, random streams,
images or previous sample enter the calculation. Curves use elapsed milliseconds
since their event, so the state survives any number of short painting loops.
"""
from bisect import bisect_right
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from math import prod
from types import MappingProxyType
from typing import Mapping

from pixel_catalogue import ID

AXES = ('daylight', 'season', 'weather')
MAX_DURATION_MS = 366 * 86_400_000


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _fields(obj, required, name, optional=()):
    _require(isinstance(obj, dict), name + ' must be an object')
    _require(required <= obj.keys() <= required.union(optional), name + ' has missing or unknown fields')


def _id(name):
    return isinstance(name, str) and len(name) <= 64 and ID.fullmatch(name)


def _level(value, name):
    _require(type(value) in (int, float) and 0 <= value <= 1, name + ' must be a fraction from 0 to 1')
    return float(value)


def _curve(name, node, events, duration):
    _fields(node, {'op', 'event', 'keys', 'idle'}, name)
    event = node['event']
    _require(_id(event) and event in events, name + ' references an unknown event')
    idle = _level(node['idle'], name + ' idle')
    keys = node['keys']
    _require(isinstance(keys, list) and 1 <= len(keys) <= 256, name + ' needs 1 to 256 keys')
    times, levels = [], []
    for key in keys:
        _require(isinstance(key, list) and len(key) == 2, name + ' needs [age_ms, level] pairs')
        age, level = key
        _require(type(age) is int and 0 <= age <= duration - events[event] and
                 (not times or age > times[-1]), name + ' needs increasing millisecond ages inside the timeline')
        times.append(age)
        levels.append(_level(level, name))

    def sample(values, ages):
        age = ages.get(event, -1)
        end = bisect_right(times, age)
        if end == 0:
            return idle
        if end == len(times):
            return levels[-1]
        start = end - 1
        fraction = (age - times[start]) / (times[end] - times[start])
        return levels[start] + (levels[end] - levels[start]) * fraction

    return sample


def _compile(name, node, events, duration):
    """Return input signal names and a closed evaluator that owns its parameters."""
    _require(isinstance(node, dict), name + ' must be a signal object')
    op = node.get('op')
    if op == 'curve':
        return (), _curve(name, node, events, duration)
    if op == 'mix':
        _fields(node, {'op', 'a', 'b', 'weight'}, name)
        a, b = node['a'], node['b']
        weight = _level(node['weight'], name + ' weight')
        return (a, b), lambda v, ages: (1 - weight) * v[a] + weight * v[b]
    if op == 'product':
        _fields(node, {'op', 'inputs'}, name)
        inputs = node['inputs']
        _require(isinstance(inputs, list) and 2 <= len(inputs) <= 16 and
                 all(_id(i) for i in inputs) and len(set(inputs)) == len(inputs),
                 name + ' needs 2 to 16 distinct inputs')
        refs = tuple(inputs)
        return refs, lambda v, ages: prod(v[i] for i in refs)
    if op == 'invert':
        _fields(node, {'op', 'input'}, name)
        source = node['input']
        return (source,), lambda v, ages: 1 - v[source]
    raise ValueError(name + ' has unknown signal operation')


@dataclass(frozen=True)
class State:
    elapsed_ms: int
    branch: str
    axes: Mapping[str, float]
    values: Mapping[str, float]
    ages: Mapping[str, int]

    def as_dict(self):
        return dict(elapsed_ms=self.elapsed_ms, branch=self.branch, axes=dict(self.axes),
                    values=dict(self.values), ages=dict(self.ages))


class Timeline:
    """Validate all branches and compile a shared order for their signal graph."""
    def __init__(self, spec):
        _fields(spec, {'duration_ms', 'default_branch', 'branches', 'axes', 'events', 'signals'}, 'timeline')
        duration = self.duration_ms = spec['duration_ms']
        _require(type(duration) is int and 1 <= duration <= MAX_DURATION_MS, 'invalid timeline duration_ms')
        branches = spec['branches']
        _require(isinstance(branches, dict) and 1 <= len(branches) <= 16, 'expected 1 to 16 branches')
        for key, label in branches.items():
            _require(_id(key) and isinstance(label, str) and 1 <= len(label) <= 128 and
                     label.strip() and label.isprintable(), 'invalid branch id or label')
        self._branches = dict(branches)
        self.default_branch = spec['default_branch']
        _require(_id(self.default_branch) and self.default_branch in branches, 'unknown default branch')
        _fields(spec['axes'], set(AXES), 'axes')
        self._axes = {k: _level(spec['axes'][k], k) for k in AXES}

        events = spec['events']
        _require(isinstance(events, list) and len(events) <= 256, 'expected at most 256 events')
        starts = {}
        self._schedule = {key: {} for key in branches}
        for event in events:
            _fields(event, {'id', 'at_ms'}, 'event', {'branches'})
            key, when = event['id'], event['at_ms']
            _require(_id(key) and key not in starts, 'invalid or duplicate event id')
            _require(type(when) is int and 0 <= when < duration, key + ' has invalid event time')
            active = event.get('branches', list(branches))
            _require(isinstance(active, list) and 1 <= len(active) <= len(branches) and
                     all(_id(i) and i in branches for i in active) and len(active) == len(set(active)),
                     key + ' needs distinct known branches')
            starts[key] = when
            for branch in active:
                self._schedule[branch][key] = when
        self.event_ids = frozenset(starts)

        nodes = spec['signals']
        _require(isinstance(nodes, dict) and len(nodes) <= 128, 'expected at most 128 signals')
        _require(all(_id(k) and k not in AXES for k in nodes), 'invalid or reserved signal id')
        self.signal_names = frozenset(nodes)
        order = TopologicalSorter()
        programs = {}
        for name, node in nodes.items():
            inputs, programs[name] = _compile(name, node, starts, duration)
            _require(all(_id(k) and (k in AXES or k in nodes) for k in inputs), name + ' has unknown signal input')
            order.add(name, *(k for k in inputs if k in nodes))
        try:
            self._program = tuple((name, programs[name]) for name in order.static_order())
        except CycleError as error:
            raise ValueError('signal cycle through ' + ' → '.join(error.args[1])) from error

    @property
    def branches(self):
        return self._branches.copy()

    @property
    def axes(self):
        return self._axes.copy()

    def at(self, elapsed_ms, branch=None, daylight=None, season=None, weather=None):
        _require(type(elapsed_ms) is int, 'elapsed_ms must be an integer')
        time = elapsed_ms % self.duration_ms
        if branch is None:
            branch = self.default_branch
        _require(isinstance(branch, str) and branch in self._branches, 'unknown timeline branch')
        axes = self._axes.copy()
        for key, value in zip(AXES, (daylight, season, weather)):
            if value is not None:
                axes[key] = _level(value, key)
        ages = {key: time - start for key, start in self._schedule[branch].items() if start <= time}
        values = axes.copy()
        for name, evaluate in self._program:
            values[name] = evaluate(values, ages)
        return State(time, branch, MappingProxyType(axes), MappingProxyType(values), MappingProxyType(ages))
