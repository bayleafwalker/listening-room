"""Portable briefs, proposal binding, gated publication and the installed CLI."""
from copy import deepcopy
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image, PngImagePlugin

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

import author_cli
import author_projects as projects
import authoring as a
import pixel_corrections as reviews
import pixel_documents as documents


class Workflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.input = self.work / 'Night.png'
        image = Image.new('RGB', (120, 80), '#101d29')
        fields = PngImagePlugin.PngInfo()
        fields.add_text('Comment', 'Private metadata')
        image.save(self.input, pnginfo=fields)
        self.spec = dict(schema=a.SCHEMA, intent='Rain on the bay', size=[120, 80],
                         tracks=[dict(id='rain', kind='rain', box=[2, 1, 64, 69])],
                         protect=[[66, 0, 68, 79]], cue=dict(source=[70, 5, 95, 29], spill=[70, 50, 95, 75]))
        self.brief = a.save_brief(self.work / 'brief.json', self.spec)
        self.root = self.work / 'workshop'
        projects.create(self.root, self.input, self.brief, credit='Fixture')
        self.source, self.engine = documents.open_scene(self.root / 'painting')
        self.reply = a.read_json(self.root / 'request.json')['response']

    def build(self, **kw):
        return a.run(self.source, None, self.engine, self.spec, **kw)

    def cli(self, *args, status=0):
        proc = subprocess.run([sys.executable, ROOT / 'src/author_cli.py', *args], cwd=self.work,
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, status, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout else None

    def test_strict_contract_and_fresh_writes(self):
        original = deepcopy(self.spec)
        normalized = a.validate(self.spec, [120, 80])
        normalized['tracks'][0]['box'][0] = 100
        self.assertEqual(self.spec, original)
        for change in (dict(size=[121, 80]), dict(intent=''), dict(protect=[[4, 5, 3, 5]]),
                       dict(cue=dict(self.spec['cue'], duration_ms=7000)),
                       dict(cue=dict(self.spec['cue'], spill=[80, 10, 89, 15])),
                       dict(unknown=0), dict(tracks=self.spec['tracks']*2),
                       dict(tracks=[dict(self.spec['tracks'][0], count=True)])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                a.validate(dict(self.spec, **change), [120, 80])
        with self.assertRaises(FileExistsError):
            a.save_brief(self.brief, self.spec)
        path = self.work / 'bad.json'
        for raw in ('{"a":1,"a":2}', '{"a":NaN}', '{"a":1e999}'):
            path.write_text(raw)
            with self.assertRaises(ValueError):
                a.read_json(path)

    def test_registration_metadata_transparency_and_opaque_input(self):
        with Image.open(self.root / 'painting/plate.png') as im:
            self.assertNotIn('Comment', im.info)
            self.assertEqual(im.mode, 'P')
        Image.new('RGBA', (120, 80), (0, 0, 0, 254)).save(self.input)
        with self.assertRaisesRegex(ValueError, 'opaque'):
            a.new(self.work / 'alpha', self.input, 'Alpha', 'Demo')
        self.assertFalse((self.work / 'alpha').exists())
        jpeg = self.work / 'registered.jpg'
        Image.new('RGB', (120, 80)).save(jpeg)
        a.new(self.work / 'jpg', jpeg, 'JPEG', 'Demo')
        self.assertEqual(documents.open_scene(self.work / 'jpg')[0]['size'], [120, 80])

    def test_response_bound_to_plate_brief_and_vocabulary(self):
        before = deepcopy(self.source)
        result = self.build(method='direct', proposal=self.reply)
        self.assertTrue(result.report['passed'])
        self.assertEqual(self.source, before)
        for item in (dict(plate_sha256='x'), dict(brief_sha256='stale'),
                     dict(tracks=[dict(id='rain', mode='recipe', run='unsafe')]),
                     dict(tracks=[dict(id='rain', mode='path', path=[[2, 1], [2, 1]], opacity=.9,
                                       colors=[[5, 5, 5], [70, 60, 50]], cycles=1)]),
                     dict(tracks=[dict(id='rain', mode='strokes', strokes=[[[0, 1, 0, 1], [9, 1, 100000, 1]]],
                                       colors=[[5, 5, 5], [70, 60, 50]], cycles=1, opacity=.9)])):
            with self.subTest(item=item), self.assertRaises(ValueError):
                self.build(method='direct', proposal=dict(self.reply, **item))
        for kw in (dict(method='direct'), dict(method='reference'), dict(max_passes=4),
                   dict(method='current', proposal=self.reply)):
            with self.assertRaises(ValueError):
                self.build(**kw)

    def test_decisions_are_separate_and_publish_only_new_verified_pack(self):
        data = projects.build(self.root, 'try-one')
        self.assertTrue(data['report']['passed'])
        target = self.work / 'copies'
        with self.assertRaisesRegex(ValueError, 'acceptance'):
            projects.publish(self.root, 'try-one', target, 'My bay')
        projects.decide(self.root, 'try-one', 'accepted', note='Private decision')
        with self.assertRaisesRegex(ValueError, 'exists'):
            projects.decide(self.root, 'try-one', 'rejected')
        one = projects.publish(self.root, 'try-one', target, 'My bay')
        two = projects.publish(self.root, 'try-one', target, 'My bay')
        self.assertNotEqual(one, two)
        self.assertEqual({p.name for p in one.iterdir()}, {'ARTWORK.md', 'plate.png', 'scene.json', 'world.json'})
        self.assertEqual(documents.open_scene(one)[1].rgba_at(5547), documents.open_scene(two)[1].rgba_at(5547))
        path = self.root / 'runs/try-one/final/painting/scene.json'
        path.write_text(json.dumps(dict(a.read_json(path), seed=111)))
        with self.assertRaisesRegex(ValueError, 'Changed scene'):
            projects.publish(self.root, 'try-one', target, 'Changed')
        self.assertEqual(len(list(target.iterdir())), 2)

    def test_editor_revision_is_freshly_audited_and_bound(self):
        projects.build(self.root, 'revision')
        pack = self.root / 'runs/revision/final/painting'
        source, engine = documents.open_scene(pack)
        edit = deepcopy(source)
        edit['layers'][0]['path'].reverse()
        capture = reviews.Capture(source, engine.world.spec)
        capture.record(edit, engine.world.spec, 'Reverse travel')
        path = capture.write(self.work, engine)
        with self.assertRaisesRegex(ValueError, 'technical failures'):
            projects.decide(self.root, 'revision', 'accepted', review=path)
        with self.assertRaisesRegex(ValueError, 'matching editor'):
            projects.decide(self.root, 'revision', 'rejected', review=path)
        capture.record(source, engine.world.spec, 'Undo')
        reviewed = dict(source, title='Bay revisited')
        capture.record(reviewed, engine.world.spec, 'Title')
        path = capture.write(self.work, engine)
        projects.decide(self.root, 'revision', 'accepted', review=path)
        data, snapshot, decision = projects.verify(self.root, 'revision')
        self.assertEqual(snapshot['source'], reviewed)
        self.assertEqual(decision['human_ms'], reviews.read(path)['elapsed_ms'])
        self.assertNotIn('Private', str(data))

    def test_cli_batch_isolation_resume_and_incomplete_costs(self):
        first = self.cli('batch', 'r1', self.work / 'missing', self.root, status=2)
        self.assertEqual([r['state'] for r in first['results']], ['error', 'created'])
        again = self.cli('batch', 'r1', self.root, '--resume')
        self.assertEqual(again['results'][0]['state'], 'verified existing')
        self.cli('run', self.root, 'r1', status=1)
        self.cli('run', self.root, 'legacy', '--method', 'current', status=2)
        self.cli('decide', self.root, 'legacy', 'accepted', status=1)
        self.cli('decide', self.root, 'legacy', 'rejected')
        self.cli('publish', self.root, 'legacy', self.work, '--title', 'Rejected', status=1)
        self.cli('decide', self.root, 'r1', 'accepted')
        result = self.cli('report', self.root, self.root)
        self.assertEqual(len(result['runs']), 2)
        self.assertIsNone(result['methods']['layout']['cost_eur_micros_per_accept'])
        self.assertIsNone(result['methods']['layout']['human_ms'])
        self.cli('run', self.root, '../escape', status=1)

    def test_explicit_loopback_provider_one_shot_saved_response_and_offline_replay(self):
        requests = []

        class FakeModel(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.append((self.path, payload['model']))
                request = json.loads(payload['messages'][1]['content'][0]['text'])
                response = request['response']
                response['tracks'][0].update(opacity=.44)
                message = dict(role='assistant', content=json.dumps(response))
                body = json.dumps(dict(choices=[dict(message=message, finish_reason='stop')],
                                       usage=dict(total_tokens=314))).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        with HTTPServer(('127.0.0.1', 0), FakeModel) as server:
            server.timeout = 10
            worker = threading.Thread(target=server.handle_request, daemon=True)
            worker.start()
            settings = ['--method', 'direct', '--model', 'test-vision', '--port', str(server.server_port)]
            row = self.cli('run', self.root, 'local', *settings)
            worker.join(timeout=10)
        self.assertEqual(requests, [('/v1/chat/completions', 'test-vision')])
        self.assertEqual(row['provider']['usage'], {'total_tokens': 314})
        self.assertTrue(self.cli('batch', 'local', self.root, '--resume', *settings)['passed'])
        self.assertTrue(self.cli('verify', self.root, 'local')['passed'])
        path = self.root / 'runs/local/proposal.json'
        self.assertEqual(a.read_json(path)['tracks'][0]['opacity'], .44)
        path.write_text('{}')
        with self.assertRaisesRegex(ValueError, 'Proposal changed'):
            projects.verify(self.root, 'local')

    def test_measured_cost_includes_rejected_attempts(self):
        response = a.write_json(self.work / 'reply.json', self.reply)
        for name, price, outcome in [('n1', 17, 'rejected'), ('n2', 23, 'accepted')]:
            projects.build(self.root, name, method='direct', proposal=response, cost_micros=price)
            projects.decide(self.root, name, outcome)
        group = author_cli._report([self.root])['methods']['direct']
        self.assertEqual(group['cost_eur_micros_per_accept'], 40)
        projects.build(self.root, 'n3', method='direct', proposal=response, cost_micros=0)
        self.assertIsNone(author_cli._report([self.root])['methods']['direct']['cost_eur_micros_per_accept'])

    def test_overlay_preserves_two_bundled_histories_and_untouched_pixels(self):
        for name in ('talvisatama', 'kipinakoski'):
            source, scene = documents.open_scene(ROOT / 'src/pixel_scenes' / name)
            before = deepcopy(source)
            brief = dict(self.spec, size=source['size'], cue=None, protect=[], tracks=[
                dict(kind='rain', box=[2, 1, 84, 89], id='added')])
            result = a.run(source, scene.world.spec, scene, brief)
            merged, history = a.insert_tracks(source, scene.world.spec, result, scene)
            self.assertIs(history, scene.world.spec)
            self.assertEqual(source, before)
            self.assertEqual([l for l in merged['layers'] if l['id'] != 'added'], source['layers'])
            overlay = a.compile_scene(merged, history, scene)
            for ms in (0, 138000, 690000, 959997):
                for key in scene.world.branches:
                    original = scene.rgba_at(ms, branch=key)
                    revised = overlay.rgba_at(ms, branch=key)
                    self.assertEqual(original[90*scene.width*4:], revised[90*scene.width*4:])
                    self.assertNotEqual(original, revised)
            with self.assertRaisesRegex(ValueError, 'Rename'):
                a.insert_tracks(merged, history, result, scene)

    def test_delivered_model_response_matches_the_registered_example(self):
        folder = ROOT / 'docs/runbooks/author'
        test = self.work / 'canal'
        projects.create(test, folder / 'yosulku.png', folder / 'yosulku.json')
        data = projects.build(test, 'direct', method='direct', proposal=folder / 'yosulku-proposal.json')
        self.assertTrue(data['report']['passed'])
        metrics = data['report']['audit']['metrics']
        self.assertEqual(metrics['protected_pixels'], 0)
        self.assertEqual(metrics['tracks']['rail']['lamps']['forward'], 1)
        self.assertEqual(metrics['cue']['spill']['onset']-metrics['cue']['source']['onset'], 750)


if __name__ == '__main__':
    unittest.main()
