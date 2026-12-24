"""Signal graph admission, branch history and deterministic millisecond sampling."""
from copy import deepcopy
from dataclasses import FrozenInstanceError
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_tree  # noqa: E402
source_tree.use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')
from pixel_timeline import Timeline, MAX_DURATION_MS


def example():
    return dict(
        duration_ms=960000, default_branch='crossing',
        branches={'crossing': 'Ferry runs', 'cancelled': 'Cancelled'},
        axes={'daylight': .8, 'season': .75, 'weather': .5},
        events=[dict(id='pass', at_ms=120000, branches=['crossing']),
                dict(id='open', at_ms=60000),
                dict(id='wait', at_ms=120000, branches=['cancelled'])],
        signals={
            # Deliberately declare children before their inputs.
            'glare': dict(op='product', inputs=['wash', 'season', 'glow']),
            'wash': dict(op='mix', a='wake', b='weather', weight=.25),
            'glow': dict(op='invert', input='daylight'),
            'wake': dict(op='curve', event='pass', keys=[[0, 0], [1000, 1], [4000, 0]], idle=0),
            'windows': dict(op='curve', event='open', keys=[[200, .3], [1000, .8]], idle=.1),
            'hold': dict(op='curve', event='wait', keys=[[0, 1]], idle=0),
        })


class TimelineTest(unittest.TestCase):
    def setUp(self):
        self.spec = example()
        self.timeline = Timeline(self.spec)

    def test_event_age_zero_relative_keys_and_hold(self):
        at = self.timeline.at
        self.assertEqual(at(59999).ages, {})
        self.assertEqual(at(60000).ages, {'open': 0})
        self.assertEqual(at(60199).values['windows'], .1)
        self.assertEqual(at(60200).values['windows'], .3)
        self.assertAlmostEqual(at(60600).values['windows'], .55)
        self.assertEqual(at(61000).values['windows'], .8)
        self.assertEqual(at(959999).values['windows'], .8)
        self.assertEqual(at(960000).values['windows'], .1)
        self.assertEqual(at(120000).ages, {'open': 60000, 'pass': 0})
        self.assertEqual(at(120500).values['wake'], .5)
        self.assertEqual(at(121000).values['wake'], 1)
        self.assertEqual(at(124000).values['wake'], 0)

    def test_branch_point_and_unchanged_shared_state(self):
        at = self.timeline.at
        for time in (0, 60000, 119999):
            self.assertEqual(at(time).values, at(time, 'cancelled').values)
            self.assertEqual(at(time).ages, at(time, 'cancelled').ages)
        for time in (120000, 120001, 121000, 959999):
            runs, cancelled = at(time), at(time, 'cancelled')
            self.assertEqual(runs.branch, 'crossing')
            self.assertEqual(cancelled.ages, {'wait': time-120000, 'open': time-60000})
            self.assertNotIn('wait', runs.ages)
            self.assertEqual(cancelled.values['wake'], 0)
            self.assertEqual(cancelled.values['hold'], 1)
            self.assertEqual(runs.values['hold'], 0)
            self.assertEqual(runs.values['windows'], cancelled.values['windows'])

    def test_dependency_order_and_axis_overrides(self):
        state = self.timeline.at(121000)
        self.assertAlmostEqual(state.values['glare'], .875 * .75 * .2)
        backwards = dict(self.spec, signals=dict(reversed(self.spec['signals'].items())))
        self.assertEqual(state, Timeline(backwards).at(121000))
        for axis in ('daylight', 'season', 'weather'):
            override = self.timeline.at(121000, **{axis: 0})
            self.assertEqual(override.axes, dict(self.spec['axes'], **{axis: 0}))
            self.assertEqual(override.values[axis], 0)
            self.assertNotEqual(override.values['glare'], state.values['glare'])
            self.assertEqual(override.values['wake'], 1)
            self.assertEqual(override.ages, state.ages)
        self.assertEqual(self.timeline.at(121000), state)

    def test_seek_backwards_and_wrap_without_visiting_intermediate_states(self):
        at = self.timeline.at
        expected = at(120547)
        for elapsed in (959999, 300, -20, 0, 120000):
            at(elapsed, 'cancelled', weather=.9)
            self.assertEqual(at(120547), expected)
        for periods in (-2**31, -1, 0, 1, 2**31):
            self.assertEqual(at(120547 + periods*960000), expected)
        self.assertEqual(at(-1), at(959999))
        self.assertEqual(at(0), at(960000))

    def test_detached_inputs_immutable_samples_and_json_output(self):
        at = self.timeline.at
        state = at(121000)
        self.assertEqual(self.timeline.event_ids, {'open', 'pass', 'wait'})
        self.assertEqual(self.timeline.signal_names, self.spec['signals'].keys())
        self.spec['signals']['glare']['inputs'].clear()
        self.spec['signals']['wake']['keys'].clear()
        self.spec['events'][0]['branches'].clear()
        self.spec['axes'].clear()
        self.spec['branches'].clear()
        self.timeline.axes.clear()
        self.timeline.branches.clear()
        self.assertEqual(at(121000), state)
        for mapping in (state.ages, state.values, state.axes):
            with self.assertRaises(TypeError):
                mapping['change'] = 1
        with self.assertRaises(FrozenInstanceError):
            state.branch = 'cancelled'
        copy = json.loads(json.dumps(state.as_dict(), allow_nan=False))
        self.assertEqual(copy, state.as_dict())
        copy['values'].clear()
        self.assertNotEqual(copy, state.as_dict())

    def test_reject_unknown_fields_ids_types_and_bounds(self):
        invalid = [
            None, [], {}, dict(self.spec, extra=5), dict(self.spec, default_branch='other'),
            dict(self.spec, default_branch=[]), dict(self.spec, axes=dict(self.spec['axes'], wind=0)),
            dict(self.spec, axes={'daylight': 1}), dict(self.spec, signals={'daylight': None}),
            dict(self.spec, branches={}), dict(self.spec, branches={'crossing': ' '}),
            dict(self.spec, branches={'crossing': 'foo\nbar'}),
            dict(self.spec, branches={'crossing': 'Runs', '-wrong': 'Wrong'}),
            dict(self.spec, events=[dict(id='pass', at_ms=1)] * 257),
            dict(self.spec, signals={f's-{i}': dict(op='invert', input='weather') for i in range(129)}),
            dict(self.spec, branches={f'b-{i}': str(i) for i in range(17)}, default_branch='b-0', events=[], signals={}),
        ]
        for value in (True, 1.1, 0, -1, MAX_DURATION_MS+1):
            invalid.append(dict(self.spec, duration_ms=value))
        for field in (dict(at_ms=True), dict(at_ms=1.5), dict(at_ms=960000), dict(at_ms=-1),
                      dict(id='wait'), dict(id='upperCase'), dict(branches=[]), dict(branches='crossing'),
                      dict(branches=[{}]), dict(branches=['missing']), dict(branches=['crossing', 'crossing'])):
            modified = deepcopy(self.spec)
            modified['events'][0].update(field)
            invalid.append(modified)
        for i, spec in enumerate(invalid):
            with self.subTest(case=i), self.assertRaises(ValueError):
                Timeline(spec)

    def test_cycles_and_bad_references_fail_at_compile_time(self):
        for nodes in (
                {'a': dict(op='invert', input='a')},
                {'a': dict(op='invert', input='b'), 'b': dict(op='mix', a='a', b='weather', weight=0)}):
            with self.assertRaisesRegex(ValueError, 'cycle'):
                Timeline(dict(self.spec, signals=nodes))
        for node in (
                {}, None, dict(op='read', path='foo'), dict(op='invert', input=[]),
                dict(op='invert', input='no-such-signal'), dict(op='product', inputs=['season', 'season']),
                dict(op='product', inputs=['weather', 'unknown']), dict(op='product', inputs=[{}]),
                dict(op='mix', a='daylight', b='weather', weight=2),
                dict(self.spec['signals']['wake'], event='unknown'),
                dict(self.spec['signals']['wake'], unknown=True)):
            with self.subTest(node=node), self.assertRaises(ValueError):
                Timeline(dict(self.spec, signals={'s': node}))

    def test_bad_keys_and_fractions(self):
        for keys in ([], 5, [3], [[False, .5]], [[.5, 0]], [[0, 0], [0, 1]], [[-1, .2]],
                     [[840001, 1]], [[100, 1], [90, 0]], [[i, 1] for i in range(257)]):
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                Timeline(dict(self.spec, signals={'s': dict(op='curve', event='pass', keys=keys, idle=0)}))
        for v in (float('nan'), float('inf'), -1, 1.2, True, '1', {}):
            with self.subTest(value=v):
                with self.assertRaises(ValueError):
                    self.timeline.at(0, season=v)
                with self.assertRaises(ValueError):
                    Timeline(dict(self.spec, axes=dict(self.spec['axes'], daylight=v)))
                with self.assertRaises(ValueError):
                    Timeline(dict(self.spec, signals={'s': dict(op='curve', event='pass', keys=[[0, v]], idle=0)}))

    def test_query_requires_a_known_branch_and_integer_time(self):
        for branch in ('', 'elsewhere', False, [], {}):
            with self.assertRaises(ValueError):
                self.timeline.at(1, branch)
        for elapsed in (False, None, '1', 1.3, float('nan')):
            with self.assertRaises(ValueError):
                self.timeline.at(elapsed)


if __name__ == '__main__':
    unittest.main()
