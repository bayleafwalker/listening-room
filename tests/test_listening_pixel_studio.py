"""One undo stack, spatial cache isolation and public explanation commands."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/pixel-scene.py'
sys.path.insert(0, str(ROOT / 'src'))
import pixel_catalogue as packs  # noqa: E402
import pixel_corrections as records  # noqa: E402
import pixel_documents as files  # noqa: E402
import pixel_world  # noqa: E402
from pixel_edit import Document  # noqa: E402


class StudioTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pairs = [files.open_scene(packs.ROOT / key) for key in ('talvisatama', 'kipinakoski')]

    def test_interleaved_edits_are_reversible_and_only_changes_are_recorded(self):
        for source, engine in self.pairs:
            first = engine.world.spec
            capture = records.Capture(source, first, method='fixture')
            d = Document(source, first, on_edit=capture.record)
            d.select(d.active)
            d.hidden.add(d.active)
            d.set_world(deepcopy(first))
            self.assertFalse(d.dirty)
            self.assertEqual(len(capture), 0)
            edited = deepcopy(first)
            edited['timeline']['axes']['daylight'] = .75
            d.set_world(edited, 'Brighten')
            d.rename('revised')
            d.undo()
            self.assertEqual(d.world, edited)
            self.assertEqual(d.source, source)
            d.undo()
            self.assertFalse(d.dirty)
            d.redo()
            d.redo()
            self.assertEqual(d.active, 'revised')
            self.assertEqual(d.world, edited)
            self.assertEqual(len(capture), 6)
            d.undo()
            d.set_world(first)
            self.assertFalse(d.redo_stack)
            self.assertFalse(d.dirty)
            self.assertEqual(engine.world.axes['daylight'], .5)

    def test_retime_reuses_geometry_but_changed_masks_and_other_plates_do_not(self):
        _, engine = self.pairs[0]
        before = engine.world
        candidate = deepcopy(before.spec)
        candidate['timeline']['events'][1]['at_ms'] += 5000
        changed = pixel_world.World(candidate, engine, previous=before)
        self.assertTrue(all(a is b for a, b in zip(changed._effects, before._effects)))
        self.assertEqual(changed.at(138000).ages['pass'], 13000)
        self.assertEqual(before.at(138000).ages['pass'], 18000)
        another = deepcopy(candidate)
        another['regions']['harbour']['area'][0][0][0] += 8
        reshaped = pixel_world.World(another, engine, previous=changed)
        self.assertIsNot(reshaped._masks['harbour'], changed._masks['harbour'])
        self.assertIsNot(reshaped._effects[-1], changed._effects[-1])
        self.assertIs(reshaped._effects[0], changed._effects[0])
        fresh = files.open_scene(packs.ROOT / 'talvisatama')[1]
        isolated = pixel_world.World(candidate, fresh, previous=before)
        self.assertIsNot(isolated._effects[-1], changed._effects[-1])
        # Python considers bool and int equal. The byte-level check must reject it.
        another['effects'][0]['delta'] = [1, 0, 0]
        ref = pixel_world.World(another, engine)
        invalid = deepcopy(another)
        invalid['effects'][0]['delta'][0] = True
        with self.assertRaises(ValueError):
            pixel_world.World(invalid, engine, previous=ref)

    def test_save_edited_history_rejects_bad_copies_and_can_add_history_to_legacy(self):
        with tempfile.TemporaryDirectory() as output:
            root = Path(output)
            for source, engine in self.pairs:
                directory = packs.ROOT / source['id']
                legacy = files.export_copy(directory, source, 'Legacy', root, world=None)
                drawing, local = files.open_scene(legacy)
                self.assertIsNone(local.world)
                edited = deepcopy(engine.world.spec)
                edited['timeline']['axes']['season'] = .87
                saved = files.export_copy(legacy, drawing, 'Restored', root, world=edited)
                self.assertEqual(files.open_scene(saved)[1].world.spec, edited)
                before = set(root.iterdir())
                edited['timeline']['signals']['invalid'] = {'op': 'invert', 'input': 'invalid'}
                with self.assertRaises(ValueError):
                    files.export_copy(saved, drawing, 'Invalid', root, world=edited)
                self.assertEqual(set(root.iterdir()), before)
                self.assertEqual(engine.world.axes['season'], .5)

    def test_explain_cli_matches_displayed_pixel_and_reports_event_membership(self):
        for (source, engine), x, y, ms, event in zip(self.pairs, [500, 1280], [456, 479],
                                                     [138000, 690000], ['pass', 'log']):
            cmd = [sys.executable, SCRIPT, 'explain', packs.ROOT / source['id'], str(x), str(y), '--time-ms', str(ms)]
            for branch in engine.world.branches:
                report = json.loads(subprocess.check_output([*cmd, '--branch', branch]))
                status = 'active' if branch == engine.world.default_branch else 'excluded'
                self.assertEqual(report['events'][event]['status'], status)
                i = 4*(engine.width*y + x)
                self.assertEqual(report['rgb'], list(engine.rgba_at(ms, branch=branch)[i:i+3]))
            result = subprocess.run([*cmd[:4], '-1', '0'], text=True, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn('Traceback', result.stderr)


if __name__ == '__main__':
    unittest.main()
