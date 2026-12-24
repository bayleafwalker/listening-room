"""Small indexed controls for the production authoring critic."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

import author_critic as critic
import author_score
import authoring
import pixel_catalogue
import pixel_scene


def proposal(tracks=None, light=True):
    size = [144, 96]
    tracks = tracks or [dict(id='drops', kind='rain', box=[10, 4, 69, 51])]
    cue = dict(source=[88, 8, 118, 23], spill=[88, 42, 118, 60],
               at_ms=1137, lag_ms=717, rise_ms=895, hold_ms=2471, fade_ms=1632, duration_ms=9200)
    brief = authoring.validate(dict(schema=authoring.SCHEMA, intent='A blue evening.', size=size,
                                    protect=[[72, 0, 76, 80]], tracks=tracks, cue=cue if light else None), size)
    layer = dict(kind='cycle', id='drops', cycles=4,
                 colors=[[v, v+20, v+24] for v in [25, 30, 48, 65, 75, 65, 48, 30]],
                 path=[[x, y] for x in range(10, 70, 5) for y in range(4, 52)])
    source = dict(schema=pixel_catalogue.SCHEMA, id='evening', title='Evening', motion=brief['intent'],
                  description='A street.', revision=1, size=size, focal=[.2, .5], accent='#555566',
                  fps=24, frames=96, seed=7, signals={}, layers=[layer])
    plate = pixel_scene.Scene(source, np.zeros(size[::-1], np.uint8), np.full((256, 3), 38, np.int16))
    if tracks[0]['id'] != 'drops':
        source, world, _ = author_score.propose(source, plate, brief)
    else:
        world = author_score.world(brief)
    return source, world, plate, brief


def review(source, world, plate, brief, budget=3):
    scene = authoring.compile_scene(source, world, plate)
    revisions, report = critic.improve(source, world, scene, brief, max_passes=budget)
    json.dumps(report, allow_nan=False)
    return revisions, report


def box(l, t, r, b):
    return dict(area=[[[l, t], [r, t], [r, b], [l, b]]])


class Critic(unittest.TestCase):
    def setUp(self):
        self.source, self.world, self.plate, self.brief = proposal()

    def run_review(self, *args):
        return review(self.source, self.world, self.plate, self.brief, *args)

    def test_silent_fork_and_direction_are_observed(self):
        revisions, report = self.run_review()
        self.assertTrue(report['passed'], report)
        self.assertEqual(revisions, [])
        stats = report['first']['metrics']
        self.assertAlmostEqual(stats['tracks']['drops']['advance'], np.sqrt(.5), places=5)
        self.assertEqual(stats['cue']['spill']['onset'], 1854)
        self.assertGreater(report['audit']['metrics']['cue']['measurements'], stats['cue']['measurements'])
        self.assertEqual(stats['protected_pixels'], 0)

    def test_incompatible_edits_cannot_pass_silently(self):
        self.source['frames'] = 192
        self.assertIn('96-frame', self.run_review()[1]['first']['failures'][0])
        self.source['frames'] = 96
        self.source['layers'][0]['id'] = 'moved'
        self.assertIn('moved', self.run_review()[1]['first']['failures'][0])
        self.source['layers'][0]['id'] = 'drops'
        self.world['timeline']['default_branch'] = 'quiet'
        self.assertFalse(self.run_review()[1]['passed'])
        with self.assertRaises(ValueError):
            self.run_review(4)

    def test_repair_clips_only_faults_and_keeps_frozen_first(self):
        self.source['layers'][0]['path'].reverse()
        self.source['layers'][0]['path'].append([72, 17])
        self.world['regions']['source'] = box(69, 8, 118, 23)
        self.world['timeline']['events'][0]['branches'] = ['quiet']
        signals = self.world['timeline']['signals']
        signals['spill'] = deepcopy(signals['source'])
        original = deepcopy((self.source, self.world))
        revisions, report = self.run_review()
        self.assertEqual(original, (self.source, self.world))
        self.assertTrue(report['passed'], report)
        self.assertEqual(len(revisions), 1)
        self.assertIn('drops: reversed travel', report['first']['failures'])
        self.assertIn('source outside guide', report['first']['failures'])
        self.assertIn('quiet branch changes', report['first']['failures'])
        self.assertEqual(report['final']['metrics']['protected_pixels'], 0)
        self.assertEqual(revisions[0][0], proposal()[0])
        self.assertFalse(self.run_review(0)[1]['passed'])

    def test_fully_covered_track_does_not_borrow_its_neighbours_motion(self):
        track = self.brief['tracks'][0]
        self.brief['tracks'].append(dict(track, id='foreground'))
        self.source['layers'].append(dict(self.source['layers'][0], id='foreground'))
        revisions, report = self.run_review()
        self.assertFalse(report['passed'])
        self.assertIn('drops: fully covered', report['first']['failures'])
        self.assertEqual(revisions, [])

    def test_rollback_of_edit_that_introduces_a_new_violation(self):
        self.source['layers'][0]['path'].reverse()
        new, _, _, _ = proposal()
        new['layers'][0]['path'].append([72, 34])
        with mock.patch.object(critic, '_propose', return_value=(new, self.world, 'Bad edit')):
            revisions, report = self.run_review()
        self.assertEqual(revisions, [])
        self.assertFalse(report['passed'])
        self.assertFalse(report['attempts'][0]['kept'])
        self.assertIn('drops: protected pixels', report['attempts'][0]['result']['failures'])
        self.assertEqual(report['final'], report['first'])

    def test_unseen_curve_dip_is_vetoed_at_audit_with_no_feedback(self):
        # A two-millisecond dip during a long plateau, away from normal samples.
        keys = self.world['timeline']['signals']['source']['keys']
        keys[2:2] = [[1826, 1], [1827, .15], [1828, 1]]
        revisions, report = self.run_review()
        self.assertTrue(report['first']['passed'])
        self.assertFalse(report['passed'])
        self.assertIn('source timing or gain', report['audit']['failures'])
        self.assertEqual(revisions, [])
        self.assertEqual(report['attempts'], [])

    def test_perfectly_timed_one_pixel_light_is_still_insufficient(self):
        self.world['regions']['source'] = box(88, 8, 88, 8)
        revisions, report = self.run_review()
        self.assertFalse(report['passed'])
        self.assertIn('source tiny light', report['first']['failures'])
        self.assertFalse(revisions)

    def test_flat_palette_abstains_and_invisible_addresses_still_fail(self):
        layer = self.source['layers'][0]
        layer['colors'] = [[38]*3]*8
        layer['path'].append([72, 47])
        revisions, report = self.run_review()
        self.assertEqual(report['first']['metrics']['protected_pixels'], 1)
        self.assertIn('drops: faint motion', report['first']['failures'])
        self.assertFalse(report['passed'])
        self.assertEqual(len(revisions), 1)
        self.assertEqual(report['final']['metrics']['protected_pixels'], 0)

    def test_lamp_order_is_measured_across_objects_for_both_directions(self):
        for kind in ['chase-right', 'chase-left']:
            with self.subTest(kind=kind):
                track = dict(id='lens', kind=kind, box=[0, 82, 143, 95], count=7, opacity=.6)
                source, world, plate, brief = proposal([track], light=False)
                source['layers'][0]['path'].reverse()
                revisions, report = review(source, world, plate, brief)
                self.assertIn('lens: lamp order', report['first']['failures'])
                self.assertTrue(report['passed'], report)
                self.assertEqual(len(revisions), 1)
                self.assertEqual(report['final']['metrics']['tracks']['lens']['lamps']['forward'], 1.)

    def test_well_ordered_lamps_can_be_faint(self):
        track = dict(id='lens', kind='chase-left', box=[0, 82, 143, 95], count=7)
        source, world, plate, brief = proposal([track], light=False)
        source['layers'][0]['opacity'] = .04
        revisions, report = review(source, world, plate, brief)
        self.assertIn('lens: faint lamps', report['first']['failures'])
        self.assertTrue(report['passed'], report)
        self.assertGreater(revisions[-1][0]['layers'][0]['opacity'], .04)

    def test_second_track_cannot_borrow_the_first_lamps_at_audit(self):
        track = dict(id='lens', kind='chase-left', box=[0, 82, 143, 95], count=7, opacity=.6)
        source, world, plate, brief = proposal([track], light=False)
        # One visible animated pixel per lamp. The underlying score lights
        # the remaining pixels and supplies almost the entire perceived chase.
        path = [list(c) for c in reversed(author_score.lamps(plate, brief['tracks'][0]))]
        source['layers'].append(dict(source['layers'][0], id='ghost', path=path))
        brief['tracks'].append(dict(brief['tracks'][0], id='ghost'))
        revisions, report = review(source, world, plate, brief)
        self.assertTrue(report['first']['passed'], report)
        self.assertFalse(report['passed'])
        self.assertIn('ghost: faint lamps', report['audit']['failures'])
        self.assertEqual(revisions, [])

    def test_invalid_cutout_is_rolled_back(self):
        fixture = proposal([dict(id='pool', kind='ripple', box=[10, 4, 69, 51])], light=False)
        source = fixture[0]
        source['layers'][0].update(box(80, 5, 120, 45))
        revisions, report = review(*fixture)
        self.assertFalse(report['passed'])
        self.assertFalse(report['attempts'][0]['kept'])
        self.assertIn('selects no pixels', report['attempts'][0]['result']['failures'][0])
        self.assertEqual(revisions, [])

    def test_extreme_flash_is_softened_by_rendered_peak(self):
        self.source['layers'][0]['colors'] = [[243, 246, 254]] + [[0, 0, 0]]*7
        revisions, report = self.run_review()
        self.assertIn('drops: abrupt flash', report['first']['failures'])
        self.assertTrue(report['passed'], report)
        self.assertLess(revisions[0][0]['layers'][0]['opacity'], .5)

    def test_reversed_stroke_stays_editable(self):
        layer = self.source['layers'][0]
        del layer['path']
        layer['strokes'] = [[[0, 20, 51, 2], [47, 20, 4, 2]]]
        revisions, report = self.run_review()
        self.assertTrue(report['passed'], report)
        self.assertEqual(revisions[-1][0]['layers'][0]['strokes'], [[[0, 20, 4, 2], [47, 20, 51, 2]]])

    def test_all_materials_on_an_unregistered_plate(self):
        for kind in authoring.KINDS:
            with self.subTest(kind=kind):
                fixture = proposal([dict(id='test', kind=kind, box=[0, 0, 69, 95], count=6)], light=False)
                revisions, report = review(*fixture)
                self.assertTrue(report['passed'], report)


if __name__ == '__main__':
    unittest.main()
