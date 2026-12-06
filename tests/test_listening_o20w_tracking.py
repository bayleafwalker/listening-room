"""O20W weather in situ: the tracking oracles in full (manual suite, about five minutes of CPU).

The oracles, rigs and reference masks are tests/test_listening_o20w_oracles.py, which runs in every build with
one tracked series (Long chant in winter: depth, sway, pop-in). This file is the rest of what was one suite until
the third O20W revision entry (docs/plans/listening-room-feedback-2026-12-06.md): the painted rooms, autumn and
spring, tumbling, and the negative controls of the three tracking oracles. Nothing was dropped or loosened in the
move. Run it when the weather or an oracle changes, and for O20W acceptance:

    scripts/listening-dev.sh test test_listening_o20w_tracking.py
"""
import math
import unittest

from test_listening_o20w_oracles import (LONG_CHANT, PAINTED, PillowRig, SyntheticRig, drifting, oracle_depth,
                                         oracle_popin, oracle_sway, oracle_tumble, verdict)


class TrackingControls(unittest.TestCase):
    """The tracking oracles reject what they exist to reject and accept what they should, without the feature."""

    def rig(self, **kw):
        return SyntheticRig(drifting(kw.pop('count', 90), 5, **kw))

    def test_depth_control(self):
        good = oracle_depth(self.rig(), 'winter', 'day', seconds=12)
        self.assertTrue(good[0], good[1])
        flat = oracle_depth(self.rig(layered=False, flat_size=2.0), 'winter', 'day', seconds=12)
        self.assertFalse(flat[0], flat[1])

    def test_sway_control(self):
        good = oracle_sway(self.rig(), 'winter', 'day', seconds=12)
        self.assertTrue(good[0], good[1])
        still = oracle_sway(self.rig(sway=0.0), 'winter', 'day', seconds=12)
        self.assertFalse(still[0], still[1])
        self.assertIn('sway not measurable', still[1])   # rejected because the sway is absent, nothing else
        calm = oracle_sway(self.rig(wind=0.0), 'winter', 'day', seconds=12)
        self.assertFalse(calm[0], calm[1])               # no shared wind at all
        fast = oracle_sway(SyntheticRig(self.fast()), 'winter', 'day', seconds=12)
        self.assertFalse(fast[0], fast[1])

    @staticmethod
    def fast():
        base = drifting(60, 9, sway=0.0)

        def particles(t):
            return [dict(p, x=p['x'] + 1.4 * math.sin(2 * math.pi * 3.5 * t + i)) for i, p in enumerate(base(t))]
        return particles

    def test_popin_control(self):
        good = oracle_popin(self.rig(count=60), 'winter', 'day', seconds=12)
        self.assertTrue(good[0], good[1])
        bad = oracle_popin(self.rig(entry=False, mid_air=0.6, count=120), 'winter', 'day', seconds=12)
        self.assertFalse(bad[0], bad[1])


class O20WTrackingTests(unittest.TestCase):
    """Criteria 2, 3 and 5 on room_hours.compose, beyond the one series the automatic suite tracks."""

    @classmethod
    def setUpClass(cls):
        cls.chant = PillowRig(LONG_CHANT, 958)
        cls.rooms = {room: PillowRig(room, 960) for room in PAINTED}

    def test_2_depth_layers_painted_rooms(self):
        for room, rig in self.rooms.items():
            with self.subTest(room=room):
                verdict(self, oracle_depth(rig, 'winter', 'day'))

    def test_3_sway_and_wind_painted_rooms(self):
        for room, rig in self.rooms.items():
            with self.subTest(room=room):
                verdict(self, oracle_sway(rig, 'winter', 'day'))

    def test_3_leaves_and_petals_tumble(self):
        rig = PillowRig(LONG_CHANT, 1915)
        for season in ('autumn', 'spring'):
            with self.subTest(season=season):
                verdict(self, oracle_tumble(rig, season, 'day'))

    def test_5_nothing_pops_in_mid_air(self):
        verdict(self, oracle_popin(self.chant, 'autumn', 'day'))
        verdict(self, oracle_popin(self.rooms['room-after-hours'], 'winter', 'day'))


if __name__ == '__main__':
    unittest.main()
