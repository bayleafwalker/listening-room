"""Offline regression checks for the archived comparison."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'experiments/lr_t08'))
import ballot
import replay


class Replay(unittest.TestCase):
    def setUp(self):
        self.packet = ballot._load(replay.ROOT / 'packet.json')
        self.ledger = ballot._load(replay.ROOT / 'cases.json')
        self.live = ballot._load(replay.RUN / 'live.json')
        self.blind = ballot._load(replay.ROOT / 'blind.json')

    def test_exact_scores_and_pairs(self):
        self.assertEqual(json.dumps(replay.reproduce(), indent=2) + '\n',
                         (replay.RUN / 'paired.json').read_text())

    def test_invalid_ballots(self):
        del self.live['answers']['q001']
        for invalid in (self.blind, dict(self.live, mode='fake'), self.live):
            with self.assertRaises(ValueError):
                list(replay.rows(self.packet, self.ledger, invalid, self.blind))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'duplicate.json'
            path.write_text('{"answers":{"q001":{}, "q001":{}}}')
            with self.assertRaisesRegex(ValueError, 'duplicate'):
                ballot._load(path)

    def test_changed_inputs(self):
        hashes = ballot._load(replay.RUN / 'manifest.json')['sha256']
        with tempfile.TemporaryDirectory() as folder:
            for name in ('packet.json', 'cases.json'):
                path = Path(folder) / name
                path.write_bytes((replay.ROOT / name).read_bytes() + b' ')
                with self.assertRaisesRegex(ValueError, 'Changed'):
                    replay.verify(path, hashes[name])

    def test_veto_and_voluntary_pass(self):
        data = replay.rows(self.packet, self.ledger, self.live, self.blind)
        case = next(row for row in data if row['id'] == 'q053')
        self.assertEqual(case['raw']['Vision'], 'pass')
        self.assertEqual(case['raw']['Jev-live'], 'D')
        for arm in ('Vision', 'Jev-live'):
            self.assertEqual(case['gated'][arm], 'pass')


if __name__ == '__main__':
    unittest.main()
