"""LR-T08 ballot contract, with a stub at the AgentOps boundary and no provider I/O."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'experiments/lr_t08'))
import ballot  # noqa: E402


def card(name):
    return dict(id=name, kind='flow', target=dict(cycles=4, color=[5, 6, 8], opacity=.5),
                options={k: dict(cycles=4, peak_rgb=[3, 5, 6], contrast=2.3, forward=-.4,
                                 consistency=.9, continuity=.8, smoothness=.7, coverage=1, jump=1)
                         for k in 'ABCD'})


class Ballot(unittest.TestCase):
    def setUp(self):
        self.p = ballot.packet([card('q001'), card('q002')])
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'cards.json'
        self.out = self.path.with_name('live.json')
        self.path.write_text(json.dumps(self.p))
        self.args = [str(self.path), '--live', '--client', '/agentops/scripts/jev_client.py',
                     '--out', str(self.out), '--max-calls', '1']

    def test_blind_is_complete_and_pinned(self):
        choices = dict(q001='B', q002='pass')
        response = ballot.blind(self.p, choices)
        self.assertEqual(response['mode'], 'blind')
        self.assertEqual(response['answers']['q002'], dict(choice='pass'))
        self.assertEqual(ballot.decisions(self.p, response), choices)
        for invalid in [dict(q001='B'), dict(choices, q002='X'), dict(choices, q003='D')]:
            with self.assertRaises(ValueError):
                ballot.blind(self.p, invalid)
        with self.assertRaises(ValueError):
            ballot.decisions(self.p, dict(response, mode='fake'))
        self.p['cards'][0]['target']['opacity'] = .6
        with self.assertRaisesRegex(ValueError, 'packet'):
            ballot.decisions(self.p, response)

    def test_closed_input_schema(self):
        first = self.p['cards'][0]
        for extra in [dict(jump=float('nan')), dict(cycles=True), dict(peak_rgb=[0, 0, 256]),
                      dict(recipe='leak'), dict(forward=-1.1)]:
            altered = dict(first['options']['A'], **extra)
            with self.assertRaises(ValueError):
                ballot.packet([dict(first, options=dict(first['options'], A=altered))])
        with self.assertRaises(ValueError):
            ballot.packet([first, first])
        self.p['questions']['selection']['instructions'] = 'changed'
        with self.assertRaises(ValueError):
            ballot.digest(self.p)

    def test_untrusted_client_and_duplicate_keys(self):
        stub = self.path.with_name('jev_client.py')
        stub.write_text('raise AssertionError()')
        with self.assertRaisesRegex(ValueError, 'pinned'):
            ballot._client(stub)
        self.path.write_text('{"cards": [], "cards": []}')
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            ballot.main([str(self.path)])

    @patch.object(ballot, '_client')
    def test_offline_default_and_no_fake_answers(self, client):
        ballot.main([str(self.path)])
        with self.assertRaises(ValueError):
            ballot.main(self.args[:-2])
        with self.assertRaises(ValueError):
            ballot.main([*self.args[:-1], '0'])
        client.assert_not_called()
        client.return_value.system_one.return_value = dict(mode='fake')
        with self.assertRaisesRegex(ValueError, 'fake'):
            ballot.main(self.args)
        self.assertFalse(self.out.exists())

    @patch.object(ballot, '_client')
    def test_budget_resume_and_blind_separation(self, client):
        ask = client.return_value.system_one
        ask.return_value = dict(mode='live', model='jev-stub',
                                answers=dict(selection=dict(type='choice', choice='C')))
        ballot.main(self.args)
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(ask.call_args.args, (self.p['cards'][0], self.p['questions']))
        with self.assertRaisesRegex(ValueError, 'missing'):
            ballot.decisions(self.p, ballot._load(self.out))
        with self.assertRaises(ValueError):
            ballot.main(self.args)
        resume = [*self.args, '--resume']
        ballot.main(resume)
        ballot.main(resume)
        self.assertEqual(ask.call_args.args[0]['id'], 'q002')
        self.assertEqual(ballot.decisions(self.p, ballot._load(self.out)), dict(q001='C', q002='C'))
        self.out.write_text(json.dumps(ballot.blind(self.p, dict(q001='D', q002='B'))))
        with self.assertRaisesRegex(ValueError, 'live'):
            ballot.main(resume)
        self.assertEqual(ask.call_count, 2)


if __name__ == '__main__':
    unittest.main()
