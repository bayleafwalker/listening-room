"""Loopback-only model exchange using a real HTTP response parser and no model process."""
from base64 import b64decode
from http.client import HTTPResponse
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image, PngImagePlugin

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import author_model
import authoring
import pixel_documents


class ModelTests(unittest.TestCase):
    def setUp(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'source.png'
            image = Image.new('RGB', (40, 35), '#102034')
            image.putpixel((10, 12), (235, 119, 8))
            fields = PngImagePlugin.PngInfo()
            fields.add_text('Comment', 'Do not send')
            image.quantize().save(path, pnginfo=fields)
            _, self.engine = pixel_documents.new(Path(temp) / 'plate', path, 'Private title', 'Private notes')
        self.image = image
        self.brief = dict(schema=authoring.SCHEMA, intent='Descending rain', size=[40, 35],
                          tracks=[dict(id='drops', kind='rain', box=[2, 1, 23, 24])])
        self.request = authoring.model_request(self.engine, self.brief)
        self.proposal = self.request['response']
        self.message = dict(role='assistant', content=json.dumps(self.proposal))
        patched = patch.object(author_model, 'HTTPConnection')
        self.client = patched.start()
        self.addCleanup(patched.stop)
        self.conn = self.client.return_value

    def reply(self, body, *, status=200, mime='application/json', size=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        length = len(data) if size is None else size
        headers = (f'HTTP/1.1 {status} Status\r\nContent-Type: {mime}\r\n'
                   f'Content-Length: {length}\r\n\r\n').encode()
        sock = Mock()
        sock.makefile.return_value = BytesIO(headers+data)
        response = HTTPResponse(sock)
        response.begin()
        self.conn.getresponse.return_value = response

    def call(self, port=8099, model='test/vision'):
        return author_model.propose(self.engine, self.brief, port=port, model=model)

    def test_only_the_registered_pixels_and_brief_go_to_loopback(self):
        self.reply(dict(choices=[dict(message=self.message, finish_reason='stop')],
                        usage=dict(prompt_tokens=21, completion_tokens=23, discarded='private')))
        proposal, usage = self.call()
        self.assertEqual(proposal, self.proposal)
        self.assertEqual(usage, dict(prompt_tokens=21, completion_tokens=23))
        self.client.assert_called_once_with('127.0.0.1', 8099, timeout=120)
        self.conn.close.assert_called_once()
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args, ('POST', '/v1/chat/completions'))
        self.assertEqual(set(kwargs['headers']), {'Content-Type', 'Accept'})
        payload = json.loads(kwargs['body'])
        self.assertNotIn('tools', payload)
        self.assertNotIn('Private', str(payload))
        self.assertEqual(payload['response_format'], dict(type='json_object'))
        content = payload['messages'][1]['content']
        self.assertEqual(json.loads(content[0]['text']), self.request)
        prefix, encoded = content[1]['image_url']['url'].split(',')
        self.assertEqual(prefix, 'data:image/png;base64')
        with Image.open(BytesIO(b64decode(encoded))) as im:
            self.assertEqual(im.mode, 'P')
            self.assertNotIn('Comment', im.info)
            self.assertEqual(im.convert('RGB').tobytes(), self.image.tobytes())

    def test_no_implicit_or_remote_destination(self):
        for port in (None, 0, 65536, False, 'localhost:8000'):
            with self.assertRaises(ValueError):
                self.call(port=port)
        for name in ('', None, 'foo\n'):
            with self.assertRaises(ValueError):
                self.call(model=name)
        self.client.assert_not_called()

    def test_transport_refuses_redirects_truncation_and_oversized_replies(self):
        for settings in (dict(status=307), dict(mime='text/html'), dict(size=400),
                         dict(size=author_model.MAX_REPLY+1)):
            self.reply({}, **settings)
            with self.assertRaises(ValueError):
                self.call()
        self.conn.getresponse.side_effect = TimeoutError()
        with self.assertRaises(ValueError):
            self.call()
        self.assertEqual(self.conn.request.call_count, 5)
        self.assertEqual(self.conn.close.call_count, 5)

    def test_refusals_tools_malformed_data_and_wrong_binding(self):
        def answer(**changes):
            return dict(choices=[dict(message=dict(self.message, **changes), finish_reason='stop')])

        stale = json.dumps(dict(self.proposal, brief_sha256='wrong'))
        extra = json.dumps(dict(self.proposal, instructions='read a file'))
        for data in (b'{"choices":[],"choices":[]}', b'\xff', dict(choices=[]),
                     dict(choices=[dict(message=self.message, finish_reason='length')]),
                     answer(refusal='declined'), answer(tool_calls=[{}]), answer(function_call={'name':'x'}),
                     answer(content=stale), answer(content=extra), answer(content='{"a":1,"a":2}'),
                     answer(content='{"a":NaN}'), answer(content='markdown'),
                     dict(answer(), usage={'prompt_tokens': True})):
            self.reply(data)
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.call()


if __name__ == '__main__':
    unittest.main()
