"""Small end-to-end project checks against independent studies of the same art."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import author_projects as projects
import authoring
import pixel_documents


class ProjectIntegrityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.image = self.root / 'image.png'
        Image.new('RGB', (64, 64), (17, 26, 37)).save(self.image)
        self.brief = dict(schema=authoring.SCHEMA, intent='Rain', size=[64, 64],
                          tracks=[dict(id='rain', kind='rain', box=[0, 0, 55, 59])])
        self.guide = authoring.save_brief(self.root / 'guide.json', self.brief)
        self.study = self.root / 'study'
        projects.create(self.study, self.image, self.guide)

    def test_in_memory_run_reopens_as_a_verified_draft(self):
        pack = self.study / 'painting'
        source, engine = pixel_documents.open_scene(pack)
        result = authoring.run(source, None, engine, self.brief)
        project = projects.save_study(self.root, pack, source, None, engine, result)
        run, snapshot, decision = projects.verify(project, 'draft')
        self.assertEqual(run['report'], result.report)
        self.assertEqual(snapshot['source'], result.final[0])
        self.assertIsNone(decision)

    def test_same_painting_and_brief_do_not_transfer_approval(self):
        sibling = self.root / 'sibling'
        projects.create(sibling, self.image, self.guide)
        projects.build(self.study, 'rain')
        projects.decide(self.study, 'rain', 'accepted')
        for folder in ('runs', 'decisions'):
            shutil.copytree(self.study / folder / 'rain', sibling / folder / 'rain')
        with self.assertRaisesRegex(ValueError, 'project'):
            projects.verify(sibling, 'rain')

    def test_import_preserves_nonstandard_manifest_field_order(self):
        drawing = self.root / 'drawing'
        shutil.copytree(self.study / 'painting', drawing)
        manifest = drawing / 'scene.json'
        old = json.loads(manifest.read_text())
        reordered = {'layers': old['layers'], **old, 'id': drawing.name}
        manifest.write_text(json.dumps(reordered))
        pixel_documents.open_scene(drawing)
        other = self.root / 'import'
        projects.create(other, drawing, self.guide)
        imported, _ = pixel_documents.open_scene(other / 'painting')
        self.assertEqual(list(imported), list(reordered))
        projects.build(other, 'rain')
        projects.verify(other, 'rain')

    def test_replacing_the_plate_after_verification_cannot_publish(self):
        projects.build(self.study, 'rain')
        projects.decide(self.study, 'rain', 'accepted')
        destination = self.root / 'export'
        destination.mkdir()
        verify = projects.verify

        def replace_after_verification(*args, **kwargs):
            result = verify(*args, **kwargs)
            image = Image.new('RGB', (64, 64), 'white').quantize(colors=256)
            image.save(self.study / 'painting' / 'plate.png')
            return result

        with patch.object(projects, 'verify', side_effect=replace_after_verification):
            with self.assertRaisesRegex(ValueError, 'changed'):
                projects.publish(self.study, 'rain', destination, 'New room')
        self.assertEqual(list(destination.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
