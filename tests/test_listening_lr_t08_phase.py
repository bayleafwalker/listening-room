"""Offline checks for phase transfer, including independent signal and damage oracles."""
from copy import deepcopy
from itertools import product
import json
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1] / 'experiments/lr_t08/phase'
sys.path.insert(0, str(ROOT))
import evaluate as study
from localise import detect
from review import review


def signal(turns, rising=False):
    y, x = np.indices((48, 6))
    phase = y*(-1 if rising else 1)/24 + turns*((y > 10) & (y <= 33))
    times = np.arange(96)[:, None]/24
    samples = 100+80*np.cos(2*np.pi*(times-phase.ravel()))
    return dict(xy=np.column_stack((x.ravel(), y.ravel())),
                track=dict(kind='embers' if rising else 'rain', cycles=4, box=[0, 0, 5, 47]),
                rgb=np.repeat(samples.astype(np.uint8)[:, :, None], 3, axis=2))


class PhaseTransfer(unittest.TestCase):
    def test_signed_phase_and_origin(self):
        for rising, slip in product((False, True), (.125, -.125, 1/3)):
            obs = signal(slip, rising)
            result = detect(obs)
            self.assertEqual(result['rows'], [10, 33])
            self.assertAlmostEqual(result['turns'], slip, places=3)
            obs['rgb'] = np.roll(obs['rgb'], 17, axis=0)
            self.assertEqual(detect(obs), result)

    def test_support_and_conflicts(self):
        clean = signal(0)
        self.assertEqual(detect(clean)['action'], 'clear')
        hidden = signal(.125)
        keep = hidden['xy'][:, 1] != 10
        for key in ('xy', 'rgb'):
            hidden[key] = np.compress(keep, hidden[key], axis=int(key == 'rgb'))
        self.assertEqual(detect(hidden)['action'], 'abstain')
        weak = signal(.125)
        weak['rgb'][:] = 0
        self.assertEqual(detect(weak)['action'], 'abstain')
        partial = signal(.125)
        partial['rgb'][:, partial['xy'][:, 0] >= 2] = clean['rgb'][:, clean['xy'][:, 0] >= 2]
        self.assertEqual(detect(partial)['action'], 'abstain')

    def test_long_edges_can_withhold_a_short_band(self):
        obs = signal(.125)
        clear = signal(0)
        tail = obs['xy'][:, 1] > 12
        obs['rgb'][:, tail] = clear['rgb'][:, tail]
        self.assertEqual(detect(obs, (1,))['action'], 'flag')
        self.assertEqual(detect(obs)['action'], 'abstain')

    def test_exact_native_phase_and_protected_mask(self):
        blank, track = study.plate('pines', 0)
        plan = study.layout('curve', 112)
        clean = study.cycle(blank, track, plan, 'rotate')
        fault = study.cycle(blank, track, plan, 'small')
        original = deepcopy(fault)
        obs, _ = study.render(blank, track, fault, plan[0])
        decision = study.classify(obs)['multiscale']
        self.assertEqual(decision['rows'], plan[2])
        self.assertEqual(study.correct(fault, decision), clean)
        self.assertEqual(fault, original)
        fault['path'][0] = [0, 0]
        with self.assertRaisesRegex(ValueError, 'registered mask'):
            study.render(blank, track, fault, plan[0])

    def test_complete_evidence(self):
        data = json.loads((ROOT / 'evidence.json').read_text())
        rows = data['records']
        self.assertCountEqual([(r['family'], r['version'], r['geometry'], r['condition'])
                               for r in rows], product(study.FAMILIES, range(2),
                                                      study.GEOMETRY, study.CONDITIONS))
        self.assertEqual(len({r['before'] for r in rows}), 144)
        self.assertEqual(study.summary(rows), data['summary'])
        for key, split in data['splits'].items():
            for value, counts in split.items():
                self.assertEqual(study.summary([r for r in rows if r[key] == value]), counts)
        for r in rows:
            self.assertEqual(bool(r['truth']), r['condition'] in study.FAULTS)
            self.assertEqual(r['expected'] != r['before'], bool(r['truth']))
            self.assertEqual(set(r['methods']), {'row', 'trained', 'graph', 'adjacent', 'multiscale'})
            if r['methods']['multiscale']['action'] == 'flag':
                self.assertEqual(r['methods']['multiscale']['rows'], r['truth'])
                self.assertEqual(r['after'], r['expected'])
            else:
                self.assertEqual(r['after'], r['before'])

    def test_read_only_pack_review(self):
        blank, track = study.plate('lanterns', 1)
        plan = study.layout('straight', 419)
        layer = study.cycle(blank, track, plan, 'large')
        with tempfile.TemporaryDirectory() as root:
            pack = Path(root) / 'study'
            pack.mkdir()
            image = Image.fromarray(blank.indices)
            image.putpalette(blank.palette.ravel().tolist())
            image.save(pack / 'plate.png')
            (pack / 'scene.json').write_text(json.dumps(dict(blank.spec, layers=[layer])))
            brief = pack / 'brief.json'
            brief.write_text(json.dumps(dict(schema=study.authoring.SCHEMA, intent='Rise',
                                             size=[study.W, study.H], tracks=[track])))
            before = {p: p.read_bytes() for p in pack.iterdir()}
            result = review(pack, brief)['stream']
            self.assertEqual(result['multiscale']['rows'], plan[2])
            self.assertIn('score', result['trained'])
            self.assertIn('score', result['graph'])
            self.assertEqual(before, {p: p.read_bytes() for p in pack.iterdir()})

    def test_native_reproduction(self):
        data = json.loads((ROOT / 'evidence.json').read_text())
        self.assertEqual(list(study.group('viaduct', 0, 'straight')), data['records'][:6])


if __name__ == '__main__':
    unittest.main()
