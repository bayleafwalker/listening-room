"""Edit both real drawings, publish copies and reopen them across the player boundary."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import source_tree  # noqa: E402
source_tree.use_source(Path(__file__).resolve().parents[1] / 'src/listening_hub.py')
import pixel_catalogue as catalogue
import pixel_documents as documents
import pixel_scene


class Documents(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        env = mock.patch.dict(os.environ, XDG_DATA_HOME=str(self.root / 'data'))
        env.start()
        self.addCleanup(env.stop)
        self.personal = catalogue.personal_root()
        self.addCleanup(catalogue._copies.cache_clear)
        self.addCleanup(catalogue._copy_entry.cache_clear)

    def test_existing_paintings_keep_the_edited_frame_and_authored_controls(self):
        for slug in ('talvisatama', 'kipinakoski'):
            with self.subTest(slug=slug):
                directory = catalogue.ROOT / slug
                originals = {p.name: p.read_bytes() for p in directory.iterdir()}
                source, engine = documents.open_scene(directory)
                self.assertEqual(documents.compile_spec(source), engine.spec)
                if slug == 'talvisatama':
                    source['layers'][0]['delta'] = [64, 34, 20]
                    source['layers'][0]['area'][0][0][0] += 5
                else:
                    layer = next(layer for layer in source['layers'] if layer['id'] == 'main-fall')
                    layer['strokes'][0][2][1] += 8
                    layer['strokes'][0][2][3] += 5
                    layer['colors'][0] = [255, 190, 255]
                snapshot = deepcopy(source)
                compiled = documents.compile_spec(source)
                scene = pixel_scene.Scene(compiled, engine.indices, engine.palette)
                self.assertTrue(scene.rgba(31) != engine.rgba(31))
                saved = documents.save_copy(directory, source, 'Edit ' + source['title'])
                self.assertEqual(saved.parent, self.personal)
                self.assertEqual(source, snapshot)
                self.assertEqual(originals, {p.name: p.read_bytes() for p in directory.iterdir()})
                self.assertEqual((saved / 'ARTWORK.md').read_bytes(), originals['ARTWORK.md'])
                self.assertTrue((saved / 'plate.png').read_bytes() == originals['plate.png'])
                self.assertEqual((saved / 'strokes.json').exists(), slug == 'kipinakoski')
                drawing, reopened = documents.open_scene(saved)
                self.assertEqual(drawing, dict(snapshot, id=saved.name, title='Edit ' + source['title'], revision=1))
                self.assertTrue(scene.rgba(31) == reopened.rgba(31))
                self.assertTrue(scene.rgba(575) == reopened.rgba(-1))
                self.assertEqual(catalogue.focal(str(saved / 'plate.png')), tuple(source['focal']))
                self.assertEqual(catalogue.for_picture({'preset_id': 'pixel-' + saved.name})['name'], drawing['title'])

    def test_reuses_only_unchanged_strokes_and_detects_a_stale_drawing(self):
        directory = catalogue.ROOT / 'kipinakoski'
        source, engine = documents.open_scene(directory)
        changes = deepcopy(source)
        first = next(layer for layer in changes['layers'] if 'strokes' in layer)
        first['strokes'][0][1][1] += 1
        with mock.patch.object(documents, 'stroke_path', wraps=documents.stroke_path) as trace:
            edited = documents.compile_spec(changes, source, engine.spec)
            self.assertEqual(trace.call_count, 1)
        self.assertEqual(edited, documents.compile_spec(changes))
        self.assertEqual(documents.compile_spec(source), engine.spec)
        pack = documents.export_copy(directory, changes, 'Draft', self.root / 'export')
        path = pack / 'strokes.json'
        spec = json.loads(path.read_text())
        spec['layers'][0]['cycles'] += 1
        path.write_text(json.dumps(spec))
        with self.assertRaisesRegex(ValueError, 'differs'):
            documents.open_scene(pack)

    def tiny(self):
        path = self.root / 'small.png'
        image = Image.new('P', (16, 16))
        image.putpalette([7, 32, 54, 255, 246, 227])
        image.save(path)
        directory = self.root / 'starter'
        source, _ = documents.new(directory, path, 'A drawing', 'A two-colour picture.')
        return directory, source

    def test_repeat_titles_existing_names_and_exports_never_overwrite(self):
        directory, source = self.tiny()
        self.personal.mkdir(parents=True)
        empty = self.personal / 'my-sade'
        empty.mkdir()
        (self.personal / 'my-sade-2').symlink_to(self.root / 'absent')
        first = documents.save_copy(directory, source, 'Säde')
        snapshot = (first / 'scene.json').read_bytes()
        source['layers'][0]['count'] = 1
        second = documents.save_copy(directory, source, 'Säde')
        self.assertNotEqual(first, second)
        self.assertNotEqual(catalogue.read(first)['title'], catalogue.read(second)['title'])
        self.assertEqual(snapshot, (first / 'scene.json').read_bytes())
        self.assertFalse(list(empty.iterdir()))
        self.assertTrue((self.personal / 'my-sade-2').is_symlink())
        exported = documents.export_copy(directory, source, '../../Moon', self.root / 'exports')
        self.assertEqual(exported.parent, self.root / 'exports')
        self.assertIsNone(catalogue.focal(str(exported / 'plate.png')))
        self.assertEqual(documents.open_scene(exported)[0]['layers'][0]['count'], 1)
        with self.assertRaises(ValueError):
            documents.export_copy(directory, source, 'Inside', directory / 'nested')
        self.assertFalse((directory / 'nested').exists())

    def test_a_failed_save_leaves_no_partial_pack(self):
        directory, source = self.tiny()
        for bad in ('', ' ', 'two\nlines'):
            with self.assertRaises(ValueError):
                documents.save_copy(directory, source, bad)
        # A nonempty mask is a renderer requirement beyond schema validation.
        source['layers'][0]['select'] = {'red': [250, 255]}
        with self.assertRaisesRegex(ValueError, 'selects no pixels'):
            documents.save_copy(directory, source, 'Nowhere')
        self.assertEqual(list(self.personal.iterdir()), [])
        del source['layers'][0]['select']
        with mock.patch.object(documents.shutil, 'copyfile', side_effect=OSError('out of space')):
            with self.assertRaisesRegex(OSError, 'out of space'):
                documents.save_copy(directory, source, 'No space')
        self.assertEqual(list(self.personal.iterdir()), [])

    def test_simultaneous_saves_get_distinct_complete_copies(self):
        directory, source = self.tiny()
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(documents.save_copy, directory, source, 'Twin') for _ in range(2)]
            copies = {task.result(timeout=30) for task in tasks}
        self.assertEqual(len(copies), 2)
        self.assertEqual(set(self.personal.iterdir()), copies)
        titles = {documents.open_scene(folder)[0]['title'] for folder in copies}
        self.assertEqual(titles, {'Twin', 'Twin (2)'})

    def test_an_existing_session_sees_a_save_in_another_process_without_image_imports(self):
        directory, source = self.tiny()
        documents.save_copy(directory, source, 'One')
        self.assertIn('One', [item['name'] for item in catalogue.presets()])
        # Keep this index warm while another process publishes the new directory.
        child = """import sys
from pathlib import Path
import pixel_documents as docs
p = Path(sys.argv[1])
print(docs.save_copy(p, docs.open_scene(p)[0], 'Two').name)
"""
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(catalogue.ROOT.parent), os.environ.get('PYTHONPATH', '')]))
        slug = subprocess.check_output([sys.executable, '-c', child, directory],
                                       env=env, text=True, timeout=30).strip()
        choice = {'preset_id': 'pixel-' + slug}
        item = catalogue.for_picture(choice)
        self.assertEqual(item['name'], 'Two')
        with mock.patch.object(catalogue, '_index', side_effect=AssertionError('unexpected rescan')):
            self.assertEqual(catalogue.focal(item['url']), (.5, .5))
            self.assertIn(item, catalogue.presets())
        reader = """import sys
import pixel_catalogue
assert pixel_catalogue.for_picture({'preset_id': sys.argv[1]})['name'] == 'Two'
assert not any(k in sys.modules for k in ('gi', 'PIL', 'numpy'))
"""
        subprocess.run([sys.executable, '-c', reader, choice['preset_id']], env=env, timeout=30, check=True)

    def test_symlinks_and_conflicting_ids_are_never_registered(self):
        directory, source = self.tiny()
        self.personal.mkdir(parents=True)
        for name in ('my-alias', 'my-manifest', 'my-plate'):
            pack = self.personal / name
            if name == 'my-alias':
                pack.symlink_to(directory, target_is_directory=True)
            else:
                pack.mkdir()
                if name == 'my-plate':
                    (pack / 'plate.png').symlink_to(directory / 'plate.png')
                    (pack / 'scene.json').write_text(json.dumps(dict(source, id=name)))
                else:
                    (pack / 'plate.png').write_bytes((directory / 'plate.png').read_bytes())
                    (pack / 'scene.json').symlink_to(directory / 'scene.json')
        fake = self.personal / 'talvisatama'
        fake.mkdir()
        (fake / 'plate.png').write_bytes((directory / 'plate.png').read_bytes())
        (fake / 'scene.json').write_text(json.dumps(dict(source, id=fake.name)))
        with self.assertLogs('pixel_catalogue', level='WARNING'):
            entries = catalogue.presets()
        self.assertTrue(all(str(self.personal) not in p['url'] for p in entries))
        self.assertEqual(catalogue.for_picture({'preset_id': 'pixel-talvisatama'})['name'], 'Talvisatama')


if __name__ == '__main__':
    unittest.main()
